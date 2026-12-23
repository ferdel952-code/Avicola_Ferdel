# -*- coding: utf-8 -*-
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from urllib.parse import quote
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)


def _parse_non_negative_decimal(raw_value, field_label="El saldo pendiente"):
    """Valida que el valor sea un Decimal finito >= 0."""
    if not raw_value:
        return Decimal('0.00'), None
    try:
        valor = Decimal(raw_value)
    except (InvalidOperation, ValueError):
        return None, f"{field_label} debe ser un valor numérico válido."
    if not valor.is_finite() or valor < 0:
        return None, f"{field_label} debe ser un número finito mayor o igual a 0."
    return valor.quantize(Decimal('0.01')), None


def _fecha_ordenamiento(val):
    """Normaliza valores date/datetime/None a datetime para evitar TypeError al ordenar."""
    if isinstance(val, datetime):
        return val
    if isinstance(val, date):
        return datetime.combine(val, time.min)
    return datetime.min


MESES_ES_COMPLETO = {
    1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
    5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
    9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
}

MESES_ES_CORTO = {
    1: 'Ene', 2: 'Feb', 3: 'Mar', 4: 'Abr',
    5: 'May', 6: 'Jun', 7: 'Jul', 8: 'Ago',
    9: 'Sep', 10: 'Oct', 11: 'Nov', 12: 'Dic'
}


def _normalizar_fecha_date(val):
    """Convierte datetime/date/str ISO a date para comparaciones seguras."""
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        raw = val.strip()[:10]
        try:
            return datetime.strptime(raw, '%Y-%m-%d').date()
        except ValueError:
            return None
    return None


def _parse_fecha_iso(raw_val):
    """Valida una fecha YYYY-MM-DD desde query params; retorna str o None."""
    if not raw_val:
        return None
    raw = str(raw_val).strip()
    try:
        return datetime.strptime(raw, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return None


def _limpiar_telefono_wa(telefono):
    """Normaliza un teléfono nicaragüense para wa.me sin duplicar el prefijo 505."""
    digits = re.sub(r'\D+', '', str(telefono or ''))
    if not digits:
        return ''
    if digits.startswith('00505'):
        digits = digits[2:]
    elif len(digits) == 8:
        digits = '505' + digits
    return digits


def _construir_wa_url_estado_cuenta(cliente, cuentas_pendientes, total_abonos_monto, saldo_total, nombre_empresa="FerDel"):
    """Construye un enlace wa.me limpio con resumen de saldo pendiente, facturas y abonos."""
    tel_wa = _limpiar_telefono_wa(cliente.get('Telefono'))
    if not tel_wa:
        return ''

    nombre_cli = (cliente.get('Nombre') or 'Cliente').strip()
    lineas = [
        f"Estimado/a {nombre_cli}, le saludamos cordialmente de {nombre_empresa}.",
        f"Le compartimos el resumen de su estado de cuenta al {datetime.now().strftime('%d/%m/%Y')}:",
        f"- Saldo pendiente total: C$ {float(saldo_total or 0):,.2f}",
        f"- Facturas pendientes: {len(cuentas_pendientes)}",
        f"- Total abonado registrado: C$ {float(total_abonos_monto or 0):,.2f}",
    ]
    if cuentas_pendientes:
        lineas.append("Detalle de facturas pendientes:")
        for c in cuentas_pendientes[:8]:
            doc = c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}"
            saldo_doc = float(c.get('Saldo_Pendiente') or 0)
            est = c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente'
            lineas.append(f"  * {doc}: C$ {saldo_doc:,.2f} ({est})")
        if len(cuentas_pendientes) > 8:
            lineas.append(f"  ... y {len(cuentas_pendientes) - 8} factura(s) adicional(es).")
    lineas.append("Quedamos a su disposicion para cualquier consulta.")

    mensaje = "\n".join(lineas)
    return f"https://wa.me/{tel_wa}?text={quote(mensaje)}"


def _obtener_datos_estado_cuenta_cliente(
    cursor,
    id_cliente,
    id_empresa,
    fecha_inicio=None,
    fecha_fin=None,
    limit_abonos=None,
    limit_saldadas=None
):
    """
    Obtiene de forma unificada y consistente los datos de estado de cuenta de un cliente:
    empresa, ficha del cliente, facturas pendientes (incluyendo monto abonado y mora real),
    cuentas saldadas, aging correcto e historial consolidado de abonos (ruta + oficina + directo CxC).
    """
    cursor.execute("""
        SELECT ID_Empresa, Nombre_Empresa, RUC, Telefono, Direccion
        FROM empresa
        WHERE ID_Empresa = %s
        LIMIT 1
    """, (id_empresa,))
    empresa = cursor.fetchone() or {'Nombre_Empresa': 'FERDEL'}

    # 1. Datos básicos del cliente (sin GROUP BY innecesario ni ONLY_FULL_GROUP_BY)
    cursor.execute("""
        SELECT c.*, r.Nombre_Ruta
        FROM clientes c
        LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
        WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s
        LIMIT 1
    """, (id_cliente, id_empresa))
    cliente = cursor.fetchone()
    if not cliente:
        return None

    hoy = date.today()

    # 2. Cuentas por cobrar pendientes (incluye Parcial y filtra por empresa y saldo > 0)
    cursor.execute("""
        SELECT
            cxc.ID_Movimiento,
            cxc.ID_Factura,
            cxc.ID_FacturaRuta,
            COALESCE(
                NULLIF(cxc.Num_Documento, ''),
                CASE
                    WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                    WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                    ELSE CONCAT('CXC-', cxc.ID_Movimiento)
                END
            ) AS Num_Documento,
            cxc.Fecha,
            cxc.Fecha_Vencimiento,
            COALESCE(cxc.Monto_Movimiento, 0) AS Monto_Movimiento,
            COALESCE(
                (SELECT SUM(df.Total) FROM detalle_facturacion df WHERE df.ID_Factura = cxc.ID_Factura),
                (SELECT SUM(dfr.Total) FROM detalle_facturacion_ruta dfr WHERE dfr.ID_FacturaRuta = cxc.ID_FacturaRuta),
                cxc.Monto_Movimiento,
                0
            ) AS Monto_Facturado,
            COALESCE(cxc.Saldo_Pendiente, 0) AS Saldo_Pendiente,
            GREATEST(0, COALESCE(cxc.Monto_Movimiento, 0) - COALESCE(cxc.Saldo_Pendiente, 0)) AS Monto_Abonado,
            cxc.Estado,
            cxc.Observacion,
            DATEDIFF(CURDATE(), cxc.Fecha_Vencimiento) AS Dias_Vencido
        FROM cuentas_por_cobrar cxc
        WHERE cxc.ID_Cliente = %s
          AND cxc.ID_Empresa = %s
          AND cxc.Estado IN ('Pendiente', 'Parcial', 'Vencida')
          AND COALESCE(cxc.Saldo_Pendiente, 0) > 0
        ORDER BY
            CASE WHEN cxc.Fecha_Vencimiento IS NULL THEN 1 ELSE 0 END ASC,
            cxc.Fecha_Vencimiento ASC,
            cxc.ID_Movimiento ASC
    """, (id_cliente, id_empresa))
    cuentas_pendientes = cursor.fetchall() or []

    facturas_vencidas_count = 0
    monto_vencido = 0.0
    saldo_documentado = 0.0
    total_facturado_pendiente = 0.0
    total_abonado_a_pendientes = 0.0

    for cuenta in cuentas_pendientes:
        monto_orig = float(cuenta.get('Monto_Movimiento') or 0)
        monto_fact = max(float(cuenta.get('Monto_Facturado') or 0), monto_orig)
        saldo_pend = float(cuenta.get('Saldo_Pendiente') or 0)
        monto_abon = max(0.0, monto_fact - saldo_pend)
        cuenta['Monto_Movimiento'] = monto_fact
        cuenta['Monto_Facturado'] = monto_fact
        cuenta['Saldo_Pendiente'] = saldo_pend
        cuenta['Monto_Abonado'] = monto_abon

        saldo_documentado += saldo_pend
        total_facturado_pendiente += monto_fact
        total_abonado_a_pendientes += monto_abon

        dias_raw = cuenta.get('Dias_Vencido')
        fecha_venc = _normalizar_fecha_date(cuenta.get('Fecha_Vencimiento'))
        if dias_raw is None and fecha_venc is not None:
            dias_raw = (hoy - fecha_venc).days
        dias_vencido = int(dias_raw) if dias_raw is not None else 0
        cuenta['Dias_Vencido'] = max(0, dias_vencido)
        cuenta['Dias_Para_Vencer'] = (fecha_venc - hoy).days if fecha_venc is not None else None

        esta_vencida = (cuenta.get('Estado') == 'Vencida') or (dias_vencido > 0)
        cuenta['Esta_Vencida'] = esta_vencida

        if esta_vencida:
            facturas_vencidas_count += 1
            monto_vencido += saldo_pend
            cuenta['Estado_Efectivo'] = 'Vencida'
            cuenta['Color_Estado'] = 'danger'
        else:
            por_vencer_7d = fecha_venc is not None and 0 <= (fecha_venc - hoy).days <= 7
            if cuenta.get('Estado') == 'Parcial' or monto_abon > 0.01:
                cuenta['Estado_Efectivo'] = 'Parcial'
                cuenta['Color_Estado'] = 'warning' if por_vencer_7d else 'info'
            else:
                cuenta['Estado_Efectivo'] = 'Pendiente'
                cuenta['Color_Estado'] = 'warning' if por_vencer_7d else 'success'

    # 2.1 Cuentas por cobrar ya saldadas/pagadas
    saldadas_sql = """
        SELECT
            cxc.ID_Movimiento,
            COALESCE(
                NULLIF(cxc.Num_Documento, ''),
                CASE
                    WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                    WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                    ELSE CONCAT('CXC-', cxc.ID_Movimiento)
                END
            ) AS Num_Documento,
            cxc.Fecha,
            cxc.Fecha_Vencimiento,
            COALESCE(cxc.Monto_Movimiento, 0) AS Monto_Movimiento,
            COALESCE(
                (SELECT SUM(df.Total) FROM detalle_facturacion df WHERE df.ID_Factura = cxc.ID_Factura),
                (SELECT SUM(dfr.Total) FROM detalle_facturacion_ruta dfr WHERE dfr.ID_FacturaRuta = cxc.ID_FacturaRuta),
                cxc.Monto_Movimiento,
                0
            ) AS Monto_Facturado,
            COALESCE(cxc.Saldo_Pendiente, 0) AS Saldo_Pendiente,
            cxc.Estado,
            cxc.Observacion
        FROM cuentas_por_cobrar cxc
        WHERE cxc.ID_Cliente = %s
          AND cxc.ID_Empresa = %s
          AND cxc.Estado IN ('Pagada', 'Cancelada', 'Saldada')
    """
    saldadas_params = [id_cliente, id_empresa]
    if fecha_inicio:
        saldadas_sql += " AND DATE(cxc.Fecha) >= %s"
        saldadas_params.append(fecha_inicio)
    if fecha_fin:
        saldadas_sql += " AND DATE(cxc.Fecha) <= %s"
        saldadas_params.append(fecha_fin)
    saldadas_sql += " ORDER BY cxc.Fecha DESC, cxc.ID_Movimiento DESC"
    if limit_saldadas:
        saldadas_sql += f" LIMIT {int(limit_saldadas)}"
    cursor.execute(saldadas_sql, tuple(saldadas_params))
    cuentas_saldadas = cursor.fetchall() or []
    for cs in cuentas_saldadas:
        monto_orig_cs = float(cs.get('Monto_Movimiento') or 0)
        monto_fact_cs = max(float(cs.get('Monto_Facturado') or 0), monto_orig_cs)
        saldo_pend_cs = float(cs.get('Saldo_Pendiente') or 0)
        cs['Monto_Movimiento'] = monto_fact_cs
        cs['Monto_Facturado'] = monto_fact_cs
        cs['Saldo_Pendiente'] = saldo_pend_cs
        cs['Monto_Abonado'] = max(0.0, monto_fact_cs - saldo_pend_cs)

    # 3. Antigüedad de saldos (Aging) consistente con empresa, estado Parcial y Sin Vencimiento
    cursor.execute("""
        SELECT
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento IS NOT NULL AND cxc.Fecha_Vencimiento < CURDATE()
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Vencido,
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 30 DAY)
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_0_30,
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 31 DAY) AND DATE_ADD(CURDATE(), INTERVAL 60 DAY)
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_31_60,
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 61 DAY) AND DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_61_90,
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento > DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Mas_90,
            COALESCE(SUM(CASE
                WHEN cxc.Fecha_Vencimiento IS NULL
                THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Sin_Vencimiento
        FROM cuentas_por_cobrar cxc
        WHERE cxc.ID_Cliente = %s
          AND cxc.ID_Empresa = %s
          AND cxc.Estado IN ('Pendiente', 'Parcial', 'Vencida')
          AND COALESCE(cxc.Saldo_Pendiente, 0) > 0
    """, (id_cliente, id_empresa))
    aging_row = cursor.fetchone() or {}
    aging = {
        'Vencido': float(aging_row.get('Vencido') or 0),
        'Rango_0_30': float(aging_row.get('Rango_0_30') or 0),
        'Rango_31_60': float(aging_row.get('Rango_31_60') or 0),
        'Rango_61_90': float(aging_row.get('Rango_61_90') or 0),
        'Mas_90': float(aging_row.get('Mas_90') or 0),
        'Sin_Vencimiento': float(aging_row.get('Sin_Vencimiento') or 0),
    }

    # 4. Historial unificado de abonos (Ruta + Oficina/General/Cruce/Ajuste + Pagos Directos CxC sin duplicar cruces)
    filtro_ad = ""
    params_ad = [id_cliente]
    if fecha_inicio:
        filtro_ad += " AND DATE(ad.Fecha) >= %s"
        params_ad.append(fecha_inicio)
    if fecha_fin:
        filtro_ad += " AND DATE(ad.Fecha) <= %s"
        params_ad.append(fecha_fin)

    filtro_ag = ""
    params_ag = [id_cliente]
    if fecha_inicio:
        filtro_ag += " AND DATE(ag.Fecha) >= %s"
        params_ag.append(fecha_inicio)
    if fecha_fin:
        filtro_ag += " AND DATE(ag.Fecha) <= %s"
        params_ag.append(fecha_fin)

    filtro_pc = ""
    params_pc = [id_cliente, id_empresa]
    if fecha_inicio:
        filtro_pc += " AND DATE(pc.Fecha) >= %s"
        params_pc.append(fecha_inicio)
    if fecha_fin:
        filtro_pc += " AND DATE(pc.Fecha) <= %s"
        params_pc.append(fecha_fin)

    cursor.execute(f"""
        SELECT * FROM (
            SELECT
                ad.ID_Detalle AS ID_Registro,
                ad.ID_CuentaCobrar AS ID_CuentaCobrar,
                COALESCE(ad.Monto_Aplicado, 0) AS Monto_Aplicado,
                ad.Fecha,
                ad.Saldo_Anterior,
                ad.Saldo_Nuevo,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                u.NombreUsuario AS Vendedor,
                r.Nombre_Ruta AS Ruta,
                COALESCE(
                    NULLIF(cxc.Num_Documento, ''),
                    CASE
                        WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                        WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                        ELSE NULL
                    END
                ) AS Documento,
                CASE
                    WHEN cxc.ID_Movimiento IS NULL THEN NULL
                    ELSE GREATEST(
                        COALESCE(cxc.Monto_Movimiento, 0),
                        COALESCE(
                            (SELECT SUM(df.Total) FROM detalle_facturacion df WHERE df.ID_Factura = cxc.ID_Factura),
                            (SELECT SUM(dfr.Total) FROM detalle_facturacion_ruta dfr WHERE dfr.ID_FacturaRuta = cxc.ID_FacturaRuta),
                            COALESCE(cxc.Monto_Movimiento, 0)
                        )
                    )
                END AS Monto_Facturado,
                cxc.Saldo_Pendiente AS Saldo_Pendiente_Factura,
                'Ruta' AS Origen,
                NULL AS Referencia
            FROM abonos_detalle ad
            LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
            LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
            LEFT JOIN usuarios u ON ad.ID_Usuario = u.ID_Usuario
            LEFT JOIN asignacion_vendedores av ON ad.ID_Asignacion = av.ID_Asignacion
            LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            LEFT JOIN cuentas_por_cobrar cxc ON ad.ID_CuentaCobrar = cxc.ID_Movimiento
            WHERE ad.ID_Cliente = %s
              AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
              {filtro_ad}

            UNION ALL

            SELECT
                ag.ID_Detalle AS ID_Registro,
                ag.ID_CuentaCobrar AS ID_CuentaCobrar,
                COALESCE(ag.Monto_Aplicado, 0) AS Monto_Aplicado,
                ag.Fecha,
                ag.Saldo_Anterior,
                ag.Saldo_Nuevo,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                u.NombreUsuario AS Vendedor,
                NULL AS Ruta,
                COALESCE(
                    NULLIF(cxc.Num_Documento, ''),
                    CASE
                        WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                        WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                        ELSE NULL
                    END
                ) AS Documento,
                CASE
                    WHEN cxc.ID_Movimiento IS NULL THEN NULL
                    ELSE GREATEST(
                        COALESCE(cxc.Monto_Movimiento, 0),
                        COALESCE(
                            (SELECT SUM(df.Total) FROM detalle_facturacion df WHERE df.ID_Factura = cxc.ID_Factura),
                            (SELECT SUM(dfr.Total) FROM detalle_facturacion_ruta dfr WHERE dfr.ID_FacturaRuta = cxc.ID_FacturaRuta),
                            COALESCE(cxc.Monto_Movimiento, 0)
                        )
                    )
                END AS Monto_Facturado,
                cxc.Saldo_Pendiente AS Saldo_Pendiente_Factura,
                CASE
                    WHEN COALESCE(ag.caja_movimientos, '') LIKE '%%Cruce%%'
                         OR COALESCE(mp.Nombre, '') LIKE '%%Cruce%%' THEN 'Cruce de Cuentas'
                    WHEN COALESCE(ag.caja_movimientos, '') = 'AJUSTE_SALDO'
                         OR COALESCE(mp.Nombre, '') LIKE '%%Ajuste%%' THEN 'Ajuste de Saldo'
                    ELSE 'Oficina / General'
                END AS Origen,
                ag.caja_movimientos AS Referencia
            FROM abonos_general ag
            LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
            LEFT JOIN usuarios u ON ag.ID_Usuario = u.ID_Usuario
            LEFT JOIN cuentas_por_cobrar cxc ON ag.ID_CuentaCobrar = cxc.ID_Movimiento
            WHERE ag.ID_Cliente = %s
              AND COALESCE(ag.Estado, 'Activo') = 'Activo'
              {filtro_ag}

            UNION ALL

            SELECT
                pc.ID_Pago AS ID_Registro,
                pc.ID_Movimiento AS ID_CuentaCobrar,
                COALESCE(pc.Monto, 0) AS Monto_Aplicado,
                pc.Fecha,
                NULL AS Saldo_Anterior,
                NULL AS Saldo_Nuevo,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                u.NombreUsuario AS Vendedor,
                NULL AS Ruta,
                COALESCE(
                    NULLIF(cxc.Num_Documento, ''),
                    CASE
                        WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                        WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                        ELSE NULL
                    END
                ) AS Documento,
                GREATEST(
                    COALESCE(cxc.Monto_Movimiento, 0),
                    COALESCE(
                        (SELECT SUM(df.Total) FROM detalle_facturacion df WHERE df.ID_Factura = cxc.ID_Factura),
                        (SELECT SUM(dfr.Total) FROM detalle_facturacion_ruta dfr WHERE dfr.ID_FacturaRuta = cxc.ID_FacturaRuta),
                        COALESCE(cxc.Monto_Movimiento, 0)
                    )
                ) AS Monto_Facturado,
                cxc.Saldo_Pendiente AS Saldo_Pendiente_Factura,
                'Directo CxC' AS Origen,
                COALESCE(NULLIF(pc.Comentarios, ''), pc.Detalles_Metodo) AS Referencia
            FROM pagos_cuentascobrar pc
            INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
            LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
            LEFT JOIN usuarios u ON pc.ID_Usuario_Creacion = u.ID_Usuario
            WHERE cxc.ID_Cliente = %s
              AND cxc.ID_Empresa = %s
              AND cxc.Estado != 'Anulada'
              AND COALESCE(pc.Estado, 'Activo') = 'Activo'
              AND COALESCE(pc.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
              AND COALESCE(pc.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
              {filtro_pc}
        ) AS todos_abonos
        ORDER BY Fecha DESC, ID_Registro DESC
    """, tuple(params_ad + params_ag + params_pc))

    todos_abonos = cursor.fetchall() or []
    for ab in todos_abonos:
        ab['Monto_Aplicado'] = float(ab.get('Monto_Aplicado') or 0)
        ab['Saldo_Anterior'] = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        ab['Saldo_Nuevo'] = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ab['Monto_Facturado'] = float(ab['Monto_Facturado']) if ab.get('Monto_Facturado') is not None else None
        ab['Saldo_Pendiente_Factura'] = float(ab['Saldo_Pendiente_Factura']) if ab.get('Saldo_Pendiente_Factura') is not None else None
        if ab['Monto_Facturado'] is not None and ab['Saldo_Pendiente_Factura'] is not None:
            ab['Total_Abonado_Factura'] = max(0.0, ab['Monto_Facturado'] - ab['Saldo_Pendiente_Factura'])
        else:
            ab['Total_Abonado_Factura'] = None

    total_abonos_count = len(todos_abonos)
    total_abonos_monto = sum(a['Monto_Aplicado'] for a in todos_abonos)
    historial_abonos = todos_abonos[:int(limit_abonos)] if limit_abonos else todos_abonos
    total_abonos_monto_mostrados = sum(a['Monto_Aplicado'] for a in historial_abonos)
    ultimo_abono = todos_abonos[0] if todos_abonos else None

    # 4.1 Asociar fechas de abono a cada factura pendiente y agrupar abonos por fecha y por factura
    abonos_por_cxc_map = defaultdict(list)
    grupos_fecha_dict = {}
    grupos_factura_dict = {}

    for ab in historial_abonos:
        fecha_raw = ab.get('Fecha')
        if hasattr(fecha_raw, 'strftime'):
            fecha_key = fecha_raw.strftime('%Y-%m-%d')
            fecha_label = fecha_raw.strftime('%d/%m/%Y')
            hora_label = fecha_raw.strftime('%H:%M')
        else:
            fecha_key = str(fecha_raw or 'SIN_FECHA')[:10]
            fecha_label = fecha_key if fecha_raw else 'Sin fecha'
            hora_label = ''

        id_cxc = ab.get('ID_CuentaCobrar')
        doc_label = ab.get('Documento') or 'Abono a cuenta'
        metodo = ab.get('Metodo_Pago') or 'Efectivo'
        vendedor = ab.get('Vendedor') or 'Sistema'

        if id_cxc is not None:
            abonos_por_cxc_map[id_cxc].append({
                'fecha': fecha_label,
                'monto': ab['Monto_Aplicado'],
                'metodo': metodo,
            })

        # Agrupar por fecha
        if fecha_key not in grupos_fecha_dict:
            grupos_fecha_dict[fecha_key] = {
                'fecha_key': fecha_key,
                'fecha_label': fecha_label,
                'total_abonado': 0.0,
                'cantidad': 0,
                'documentos': [],
                'facturas_unicas': {},
                'metodos': [],
                'vendedores': [],
                'items': [],
            }
        gf = grupos_fecha_dict[fecha_key]
        gf['total_abonado'] += ab['Monto_Aplicado']
        gf['cantidad'] += 1
        gf['items'].append(ab)
        if doc_label not in gf['documentos']:
            gf['documentos'].append(doc_label)
        if metodo not in gf['metodos']:
            gf['metodos'].append(metodo)
        if vendedor not in gf['vendedores']:
            gf['vendedores'].append(vendedor)
        if ab.get('Monto_Facturado') is not None:
            fac_key_dia = id_cxc if id_cxc is not None else doc_label
            if fac_key_dia not in gf['facturas_unicas']:
                gf['facturas_unicas'][fac_key_dia] = ab['Monto_Facturado']

        # Agrupar por factura
        fac_group_key = f"cxc_{id_cxc}" if id_cxc is not None else f"doc_{doc_label}"
        if fac_group_key not in grupos_factura_dict:
            grupos_factura_dict[fac_group_key] = {
                'documento': doc_label,
                'monto_facturado': ab.get('Monto_Facturado'),
                'saldo_pendiente': ab.get('Saldo_Pendiente_Factura'),
                'total_abonado': 0.0,
                'cantidad': 0,
                'ultima_fecha': fecha_label,
                'fechas': [],
                'items': [],
            }
        gfac = grupos_factura_dict[fac_group_key]
        gfac['total_abonado'] += ab['Monto_Aplicado']
        gfac['cantidad'] += 1
        if gfac['monto_facturado'] is None and ab.get('Monto_Facturado') is not None:
            gfac['monto_facturado'] = ab['Monto_Facturado']
        if gfac['saldo_pendiente'] is None and ab.get('Saldo_Pendiente_Factura') is not None:
            gfac['saldo_pendiente'] = ab['Saldo_Pendiente_Factura']
        gfac['fechas'].append({
            'fecha': fecha_label,
            'hora': hora_label,
            'monto': ab['Monto_Aplicado'],
            'metodo': metodo,
            'vendedor': vendedor,
        })
        gfac['items'].append(ab)

    abonos_por_fecha = []
    for gf in grupos_fecha_dict.values():
        gf['total_facturado'] = sum(gf['facturas_unicas'].values()) if gf['facturas_unicas'] else None
        gf['cantidad_facturas'] = len(gf['facturas_unicas'])
        del gf['facturas_unicas']
        abonos_por_fecha.append(gf)

    abonos_por_factura = list(grupos_factura_dict.values())

    # Consolidar el último pago recibido usando el total abonado en la fecha más reciente
    # (evita mostrar solo una fracción cuando un mismo abono se divide en varias facturas)
    if abonos_por_fecha:
        ult_grupo = abonos_por_fecha[0]
        ult_item = ult_grupo['items'][0]
        docs_ult = [d for d in ult_grupo['documentos'] if d and d != 'Abono a cuenta']
        if len(docs_ult) == 1:
            doc_ult_str = docs_ult[0]
        elif len(docs_ult) > 1:
            doc_ult_str = ", ".join(docs_ult[:2]) + (f" (+{len(docs_ult) - 2})" if len(docs_ult) > 2 else "")
        else:
            doc_ult_str = None
        ultimo_abono = {
            **ult_item,
            'Monto_Aplicado': ult_grupo['total_abonado'],
            'Metodo_Pago': ", ".join(ult_grupo['metodos']) if ult_grupo['metodos'] else (ult_item.get('Metodo_Pago') or 'Efectivo'),
            'Documento': doc_ult_str,
            'Cantidad_Abonos': ult_grupo['cantidad'],
        }

    for cuenta in cuentas_pendientes:
        cuenta['Abonos_Fechas'] = abonos_por_cxc_map.get(cuenta.get('ID_Movimiento'), [])

    # 5. Estado crediticio y conciliación de saldo
    saldo_total = float(cliente.get('Saldo_Pendiente_Total') or 0)
    saldo_sin_documento = max(0.0, saldo_total - saldo_documentado)
    if saldo_sin_documento <= 0.01:
        saldo_sin_documento = 0.0

    if saldo_total <= 0.001 and len(cuentas_pendientes) == 0:
        estado_crediticio = 'AL DÍA'
        color_crediticio = 'success'
    elif facturas_vencidas_count > 0 or monto_vencido > 0.01:
        estado_crediticio = 'EN MORA / VENCIDO'
        color_crediticio = 'danger'
    elif len(cuentas_pendientes) > 0 or saldo_total > 0.01:
        estado_crediticio = 'PENDIENTE AL CORRIENTE'
        color_crediticio = 'warning'
    else:
        estado_crediticio = 'SIN DEUDA'
        color_crediticio = 'info'

    monto_al_corriente = max(0.0, saldo_total - monto_vencido)
    if monto_al_corriente <= 0.01:
        monto_al_corriente = 0.0

    resumen = {
        'total_facturas_pendientes': len(cuentas_pendientes),
        'facturas_vencidas': facturas_vencidas_count,
        'saldo_total': saldo_total,
        'saldo_documentado': saldo_documentado,
        'saldo_sin_documento': saldo_sin_documento,
        'total_facturado_pendiente': total_facturado_pendiente,
        'total_abonado_a_pendientes': total_abonado_a_pendientes,
        'monto_vencido': monto_vencido,
        'monto_al_corriente': monto_al_corriente,
        'total_abonos_monto': total_abonos_monto,
        'total_abonos_monto_mostrados': total_abonos_monto_mostrados,
        'total_abonos_count': total_abonos_count,
        'abonos_mostrados_count': len(historial_abonos),
        'estado_crediticio': estado_crediticio,
        'color_crediticio': color_crediticio,
    }

    wa_url = _construir_wa_url_estado_cuenta(
        cliente=cliente,
        cuentas_pendientes=cuentas_pendientes,
        total_abonos_monto=total_abonos_monto,
        saldo_total=saldo_total,
        nombre_empresa=empresa.get('Nombre_Empresa') or 'FerDel'
    )

    return {
        'empresa': empresa,
        'cliente': cliente,
        'cuentas_pendientes': cuentas_pendientes,
        'cuentas_saldadas': cuentas_saldadas,
        'aging': aging,
        'historial_abonos': historial_abonos,
        'abonos_por_fecha': abonos_por_fecha,
        'abonos_por_factura': abonos_por_factura,
        'ultimo_abono': ultimo_abono,
        'resumen': resumen,
        'wa_url': wa_url,
    }


@admin_bp.route('/admin/catalog/client/clientes', methods=['GET'])
@admin_required
@bitacora_decorator("CLIENTES")
def admin_clientes():
    clientes = []
    rutas = []
    productos = []
    page = 1
    per_page = 20
    total = 0
    total_pages = 1
    search_query = ""
    ruta_id = ""
    estado = "ACTIVO"

    try:
        page = request.args.get("page", 1, type=int)
        if not page or page < 1:
            page = 1
        search_query = request.args.get("q", "").strip()
        ruta_id = request.args.get("ruta", "").strip()
        estado = request.args.get("estado", "ACTIVO").strip().upper()
        if estado not in ['ACTIVO', 'INACTIVO', 'TODOS']:
            estado = 'ACTIVO'

        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s
                  AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Producto, Descripcion AS Nombre
                FROM productos
                WHERE ID_Empresa = %s
                  AND Estado = 'Activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall()

            offset = (page - 1) * per_page

            base_query = """
                SELECT c.ID_Cliente, c.Nombre, c.Telefono,
                       c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                       c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                       c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                       c.tipo_cliente, c.perfil_cliente,
                       c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                       c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                       c.ID_Proveedor_Vinculado,
                       pv.Nombre AS Nombre_Proveedor_Vinculado,
                       pv.Saldo_Pendiente AS Saldo_Proveedor_Vinculado,
                       e.Nombre_Empresa, r.Nombre_Ruta,
                       p.Descripcion AS Nombre_Producto_Anticipado, p.COD_Producto AS Codigo_Producto_Anticipado
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                LEFT JOIN productos p ON c.Producto_Anticipado = p.ID_Producto
                LEFT JOIN proveedores pv ON c.ID_Proveedor_Vinculado = pv.ID_Proveedor
                WHERE c.ID_Empresa = %s
                  AND e.Estado = 'Activo'
            """
            params = [id_empresa]

            if estado != 'TODOS':
                base_query += " AND c.Estado = %s"
                params.append(estado)

            if search_query:
                base_query += " AND (c.Nombre LIKE %s OR c.Telefono LIKE %s)"
                search_param = f"%{search_query}%"
                params.extend([search_param, search_param])

            if ruta_id:
                base_query += " AND c.ID_Ruta = %s"
                params.append(ruta_id)

            count_query = """
                SELECT COUNT(*) AS total
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Empresa = %s
                  AND e.Estado = 'Activo'
            """
            count_params = [id_empresa]

            if estado != 'TODOS':
                count_query += " AND c.Estado = %s"
                count_params.append(estado)

            if search_query:
                count_query += " AND (c.Nombre LIKE %s OR c.Telefono LIKE %s)"
                count_params.extend([search_param, search_param])

            if ruta_id:
                count_query += " AND c.ID_Ruta = %s"
                count_params.append(ruta_id)

            cursor.execute(count_query, count_params)
            total_result = cursor.fetchone()
            total = total_result['total'] if total_result else 0

            total_pages = (total + per_page - 1) // per_page if total > 0 else 1

            if page > total_pages and total_pages > 0:
                page = total_pages
                offset = (page - 1) * per_page

            if total > 0:
                data_query = base_query + " ORDER BY c.Nombre LIMIT %s OFFSET %s"
                params.extend([per_page, offset])

                cursor.execute(data_query, params)
                clientes = cursor.fetchall()

    except Exception:
        logger.exception("Error en ruta /admin/catalog/client/clientes")
        flash("Ocurrió un error al cargar los clientes. Por favor intenta nuevamente.", "danger")

    return render_template(
        "admin/catalog/client/clientes.html",
        clientes=clientes,
        rutas=rutas,
        productos=productos,
        page=page,
        per_page=per_page,
        total=total,
        total_pages=total_pages,
        search=search_query,
        ruta_seleccionada=ruta_id,
        estado_seleccionado=estado
    )


@admin_bp.route('/admin/catalog/client/crear-cliente', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-CREAR")
def admin_crear_cliente():
    try:
        nombre = (request.form.get("nombre") or "").strip()
        telefono = (request.form.get("telefono") or "").strip()
        direccion = (request.form.get("direccion") or "").strip()
        ruc_cedula = (request.form.get("ruc_cedula") or "").strip().upper()
        tipo_cliente = (request.form.get("tipo_cliente") or "Comun").strip()
        perfil_cliente = (request.form.get("perfil_cliente") or "Mercado").strip()
        id_ruta = (request.form.get("id_ruta") or "").strip()

        anticipo_activo = (request.form.get("anticipo_activo") or "0").strip()
        limite_anticipo_cajas = (request.form.get("limite_anticipo_cajas") or "0").strip()
        saldo_anticipos = (request.form.get("saldo_anticipos") or "0").strip()
        producto_anticipado = (request.form.get("producto_anticipado") or "").strip()
        saldo_pendiente_raw = (request.form.get("saldo_pendiente") or "").strip()

        id_usuario = current_user.id
        id_empresa = get_empresa_id()

        if not nombre:
            flash("El nombre del cliente es obligatorio.", "danger")
            return redirect(url_for("admin.admin_clientes"))

        if not id_usuario:
            flash("Error de autenticación. Por favor, inicie sesión nuevamente.", "danger")
            return redirect(url_for("admin.admin_clientes"))

        saldo_pendiente, err_saldo = _parse_non_negative_decimal(saldo_pendiente_raw, "El saldo pendiente")
        if err_saldo:
            flash(err_saldo, "danger")
            return redirect(url_for("admin.admin_clientes"))

        anticipo_activo = 1 if anticipo_activo == "1" else 0

        try:
            limite_anticipo_cajas = int(limite_anticipo_cajas) if limite_anticipo_cajas else 0
            if limite_anticipo_cajas < 0:
                limite_anticipo_cajas = 0
        except ValueError:
            limite_anticipo_cajas = 0

        saldo_anticipos_dec, err_ant = _parse_non_negative_decimal(saldo_anticipos, "El saldo de anticipos")
        if err_ant:
            flash(err_ant, "danger")
            return redirect(url_for("admin.admin_clientes"))
        saldo_anticipos = saldo_anticipos_dec

        if producto_anticipado:
            try:
                producto_anticipado = int(producto_anticipado)
                if producto_anticipado <= 0:
                    producto_anticipado = None
            except (ValueError, TypeError):
                producto_anticipado = None
        else:
            producto_anticipado = None

        if tipo_cliente not in ['Comun', 'Especial']:
            tipo_cliente = 'Comun'

        if perfil_cliente not in ['Ruta', 'Mayorista', 'Mercado', 'Especial']:
            perfil_cliente = 'Mercado'

        if id_ruta:
            try:
                id_ruta = int(id_ruta)
                if id_ruta <= 0:
                    id_ruta = None
            except (ValueError, TypeError):
                id_ruta = None
        else:
            id_ruta = None

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT 1 FROM empresa WHERE ID_Empresa = %s AND Estado = 'Activo'",
                (id_empresa,)
            )
            if not cursor.fetchone():
                flash("Empresa no válida o inactiva.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            if id_ruta:
                cursor.execute(
                    """SELECT 1 FROM rutas
                    WHERE ID_Ruta = %s
                      AND ID_Empresa = %s
                      AND Estado = 'Activa'""",
                    (id_ruta, id_empresa)
                )
                if not cursor.fetchone():
                    flash("La ruta seleccionada no es válida o está inactiva.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if producto_anticipado:
                cursor.execute(
                    """SELECT 1 FROM productos
                    WHERE ID_Producto = %s AND ID_Empresa = %s AND Estado = 'Activo'""",
                    (producto_anticipado, id_empresa)
                )
                if not cursor.fetchone():
                    flash("El producto anticipado seleccionado no es válido.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if ruc_cedula:
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    flash("El RUC/Cédula debe contener al menos una letra.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM clientes
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                      AND ID_Empresa = %s
                      AND Estado = 'ACTIVO'""",
                    (clean_ruc, id_empresa)
                )
                if cursor.fetchone():
                    flash("Ya existe un cliente con este RUC/Cédula", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if anticipo_activo == 1:
                if limite_anticipo_cajas == 0 and saldo_anticipos == 0 and not producto_anticipado:
                    flash("Si activa anticipos, debe configurar al menos: límite de cajas, saldo o producto anticipado.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            cursor.execute("""
                INSERT INTO clientes
                (Nombre, Telefono, Direccion, RUC_CEDULA, ID_Empresa,
                 ID_Usuario_Creacion, tipo_cliente, perfil_cliente, ID_Ruta,
                 Saldo_Pendiente_Total, Estado,
                 Anticipo_Activo, Limite_Anticipo_Cajas, Saldo_Anticipos,
                 Producto_Anticipado, Cajas_Consumidas_Anticipo)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (nombre, telefono, direccion, ruc_cedula, id_empresa,
                  id_usuario, tipo_cliente, perfil_cliente, id_ruta,
                  saldo_pendiente, 'ACTIVO',
                  anticipo_activo, limite_anticipo_cajas, saldo_anticipos,
                  producto_anticipado, 0))

        flash("Cliente agregado correctamente.", "success")

    except Exception:
        logger.exception("Error al crear cliente")
        flash("Error al guardar el cliente", "danger")

    return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/client/editar-cliente/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CLIENTES-EDITAR")
def admin_editar_cliente(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Ruta, Nombre_Ruta
                    FROM rutas
                    WHERE ID_Empresa = %s
                      AND Estado = 'Activa'
                    ORDER BY Nombre_Ruta
                """, (id_empresa,))
                rutas = cursor.fetchall()

                cursor.execute("""
                    SELECT ID_Producto, Descripcion, COD_Producto
                    FROM productos
                    WHERE ID_Empresa = %s
                      AND Estado = 'Activo'
                    ORDER BY Descripcion
                """, (id_empresa,))
                productos = cursor.fetchall()

                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, RUC_CEDULA, Saldo_Pendiente
                    FROM proveedores
                    WHERE ID_Empresa = %s
                      AND Estado = 'ACTIVO'
                    ORDER BY Nombre
                """, (id_empresa,))
                proveedores = cursor.fetchall()

                cursor.execute(
                    """SELECT c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                              c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                              c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                              c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                              c.tipo_cliente, c.perfil_cliente,
                              c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                              c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                              c.ID_Proveedor_Vinculado,
                              r.Nombre_Ruta
                       FROM clientes c
                       INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                       LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                       WHERE c.ID_Cliente = %s
                         AND c.ID_Empresa = %s
                         AND e.Estado = 'Activo'
                    """,
                    (id, id_empresa)
                )
                cliente = cursor.fetchone()

                if not cliente:
                    flash("Cliente no encontrado.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente,
                    rutas=rutas,
                    productos=productos,
                    proveedores=proveedores
                )

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s
                  AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Producto, Descripcion, COD_Producto
                FROM productos
                WHERE ID_Empresa = %s
                  AND Estado = 'Activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Proveedor, Nombre, RUC_CEDULA, Saldo_Pendiente
                FROM proveedores
                WHERE ID_Empresa = %s
                  AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, (id_empresa,))
            proveedores = cursor.fetchall()

            cursor.execute(
                """SELECT c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                          c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                          c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                          c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                          c.tipo_cliente, c.perfil_cliente,
                          c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                          c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                          c.ID_Proveedor_Vinculado,
                          r.Nombre_Ruta
                   FROM clientes c
                   INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                   LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                   WHERE c.ID_Cliente = %s
                     AND c.ID_Empresa = %s
                     AND e.Estado = 'Activo'
                """,
                (id, id_empresa)
            )
            cliente = cursor.fetchone()

            if not cliente:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            return_to = (request.form.get("return_to") or "").strip().lower()

            def _error_response(msg, category="danger"):
                flash(msg, category)
                if return_to == "detalle":
                    return redirect(url_for("admin.admin_detalle_cliente", id=id))
                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                )

            nombre = (request.form.get("nombre") or "").strip()
            telefono = (request.form.get("telefono") or "").strip()
            direccion = (request.form.get("direccion") or "").strip()
            ruc_cedula = (request.form.get("ruc_cedula") or "").strip().upper()
            estado = (request.form.get("estado") or "ACTIVO").strip().upper()
            tipo_cliente = (request.form.get("tipo_cliente") or "Comun").strip()
            perfil_cliente = (request.form.get("perfil_cliente") or "Mercado").strip()
            id_ruta = (request.form.get("id_ruta") or "").strip()
            id_proveedor_vinculado = (request.form.get("id_proveedor_vinculado") or "").strip()

            anticipo_activo = (request.form.get("anticipo_activo") or "0").strip()
            limite_anticipo_cajas = (request.form.get("limite_anticipo_cajas") or "0").strip()
            saldo_anticipos = (request.form.get("saldo_anticipos") or "0").strip()
            producto_anticipado = (request.form.get("producto_anticipado") or "").strip()
            cajas_consumidas = (request.form.get("cajas_consumidas_anticipo") or "0").strip()
            saldo_pendiente_total_raw = (request.form.get("saldo_pendiente_total") or "").strip()

            if not nombre:
                return _error_response("El nombre del cliente es obligatorio.")

            if estado not in ['ACTIVO', 'INACTIVO']:
                estado = 'ACTIVO'

            if tipo_cliente not in ['Comun', 'Especial']:
                tipo_cliente = 'Comun'

            if perfil_cliente not in ['Ruta', 'Mayorista', 'Mercado', 'Especial']:
                perfil_cliente = 'Mercado'

            anticipo_activo = 1 if anticipo_activo == "1" else 0

            try:
                limite_anticipo_cajas = int(limite_anticipo_cajas) if limite_anticipo_cajas else 0
                if limite_anticipo_cajas < 0:
                    limite_anticipo_cajas = 0
            except ValueError:
                limite_anticipo_cajas = 0

            saldo_anticipos_dec, err_ant = _parse_non_negative_decimal(saldo_anticipos, "El saldo de anticipos")
            if err_ant:
                return _error_response(err_ant)
            saldo_anticipos = saldo_anticipos_dec

            try:
                cajas_consumidas = int(cajas_consumidas) if cajas_consumidas else 0
                if cajas_consumidas < 0:
                    cajas_consumidas = 0
                if cajas_consumidas > limite_anticipo_cajas and limite_anticipo_cajas > 0:
                    cajas_consumidas = limite_anticipo_cajas
            except ValueError:
                cajas_consumidas = 0

            if producto_anticipado:
                try:
                    producto_anticipado = int(producto_anticipado)
                    if producto_anticipado <= 0:
                        producto_anticipado = None
                except (ValueError, TypeError):
                    producto_anticipado = None
            else:
                producto_anticipado = None

            if id_ruta:
                try:
                    id_ruta = int(id_ruta)
                    if id_ruta <= 0:
                        id_ruta = None
                except (ValueError, TypeError):
                    id_ruta = None

                if id_ruta:
                    cursor.execute(
                        """SELECT 1 FROM rutas
                        WHERE ID_Ruta = %s
                          AND ID_Empresa = %s
                          AND Estado = 'Activa'""",
                        (id_ruta, id_empresa)
                    )
                    if not cursor.fetchone():
                        return _error_response("La ruta seleccionada no es válida o está inactiva.")
            else:
                id_ruta = None

            if producto_anticipado:
                cursor.execute(
                    """SELECT 1 FROM productos
                    WHERE ID_Producto = %s AND ID_Empresa = %s AND Estado = 'Activo'""",
                    (producto_anticipado, id_empresa)
                )
                if not cursor.fetchone():
                    return _error_response("El producto anticipado seleccionado no es válido.")

            if anticipo_activo == 1:
                if limite_anticipo_cajas == 0 and saldo_anticipos == 0 and not producto_anticipado:
                    return _error_response("Si activa anticipos, debe configurar al menos: límite de cajas, saldo o producto anticipado.")

            if ruc_cedula and estado == 'ACTIVO':
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    return _error_response("El RUC/Cédula debe contener al menos una letra")

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM clientes
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                      AND ID_Cliente != %s
                      AND ID_Empresa = %s
                      AND Estado = 'ACTIVO'""",
                    (clean_ruc, id, id_empresa)
                )
                if cursor.fetchone():
                    return _error_response("Ya existe otro cliente activo con este RUC/Cédula")

            saldo_pendiente_total, err_saldo = _parse_non_negative_decimal(
                saldo_pendiente_total_raw,
                "El saldo pendiente total"
            )
            if err_saldo:
                return _error_response(err_saldo)

            if id_proveedor_vinculado:
                try:
                    id_proveedor_vinculado = int(id_proveedor_vinculado)
                    if id_proveedor_vinculado <= 0:
                        id_proveedor_vinculado = None
                except (ValueError, TypeError):
                    id_proveedor_vinculado = None

                if id_proveedor_vinculado:
                    cursor.execute("""
                        SELECT 1 FROM proveedores
                        WHERE ID_Proveedor = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
                    """, (id_proveedor_vinculado, id_empresa))
                    if not cursor.fetchone():
                        id_proveedor_vinculado = None
            else:
                id_proveedor_vinculado = None

            # Evitar corrupción N:1 si el proveedor ya estaba vinculado a otro cliente
            if id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE clientes
                    SET ID_Proveedor_Vinculado = NULL
                    WHERE ID_Proveedor_Vinculado = %s AND ID_Cliente != %s AND ID_Empresa = %s
                """, (id_proveedor_vinculado, id, id_empresa))

            cursor.execute("""
                UPDATE clientes
                SET Nombre = %s,
                    Telefono = %s,
                    Direccion = %s,
                    RUC_CEDULA = %s,
                    Estado = %s,
                    tipo_cliente = %s,
                    perfil_cliente = %s,
                    ID_Ruta = %s,
                    Anticipo_Activo = %s,
                    Limite_Anticipo_Cajas = %s,
                    Saldo_Anticipos = %s,
                    Producto_Anticipado = %s,
                    Cajas_Consumidas_Anticipo = %s,
                    Saldo_Pendiente_Total = %s,
                    ID_Proveedor_Vinculado = %s
                WHERE ID_Cliente = %s
                  AND ID_Empresa = %s
            """, (nombre, telefono, direccion, ruc_cedula, estado,
                  tipo_cliente, perfil_cliente, id_ruta,
                  anticipo_activo, limite_anticipo_cajas, saldo_anticipos,
                  producto_anticipado, cajas_consumidas, saldo_pendiente_total,
                  id_proveedor_vinculado, id, id_empresa))

            # Si el saldo editado es menor a la suma de facturas activas en CxC,
            # descontar la diferencia en cascada FIFO como 'Ajuste de Saldo' (sin afectar caja)
            try:
                from helpers.ajuste_saldo import aplicar_ajuste_saldo_fifo
                res_ajuste = aplicar_ajuste_saldo_fifo(
                    cursor,
                    id_cliente=id,
                    id_empresa=id_empresa,
                    id_usuario=id_usuario,
                    nuevo_saldo_objetivo=saldo_pendiente_total
                )
                if res_ajuste.get('aplicado'):
                    cursor.execute("""
                        UPDATE clientes
                        SET Saldo_Pendiente_Total = %s,
                            Fecha_Ultimo_Movimiento = NOW()
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (res_ajuste['saldo_cxc_final'], id, id_empresa))
                    flash(
                        f"🔧 Ajuste de saldo aplicado automáticamente por C${res_ajuste['monto_ajustado']:,.2f} "
                        f"en {res_ajuste['facturas_afectadas']} factura(s) "
                        f"({res_ajuste['facturas_canceladas']} cancelada(s)), sin afectar caja.",
                        "info"
                    )
            except Exception:
                logger.exception("Error aplicando ajuste FIFO al editar cliente %s", id)
                raise

            # Sincronización bidireccional 1:1 en tabla proveedores
            id_proveedor_antiguo = cliente.get('ID_Proveedor_Vinculado')
            if id_proveedor_antiguo and id_proveedor_antiguo != id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE proveedores
                    SET ID_Cliente_Vinculado = NULL
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (id_proveedor_antiguo, id_empresa))

            if id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE proveedores
                    SET ID_Cliente_Vinculado = %s
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (id, id_proveedor_vinculado, id_empresa))

                try:
                    from helpers.cruce_cuentas import procesar_compensacion_vinculada
                    res_cruce = procesar_compensacion_vinculada(
                        cursor,
                        id_cliente=id,
                        id_proveedor=id_proveedor_vinculado,
                        id_empresa=id_empresa,
                        id_usuario=id_usuario,
                        observacion="Compensación automática por vinculación de cuentas"
                    )
                    if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                        flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                except Exception:
                    logger.exception("Error en auto-compensación vinculación cliente %s", id)

        accion = "actualizado" if estado == 'ACTIVO' else "desactivado"
        flash(f"Cliente {accion} correctamente.", "success")
        if return_to == "detalle":
            return redirect(url_for("admin.admin_detalle_cliente", id=id))
        return redirect(url_for("admin.admin_clientes"))

    except Exception:
        logger.exception("Error en edición de cliente %s", id)
        flash("Error al procesar la solicitud", "danger")
        if (request.form.get("return_to") or "").strip().lower() == "detalle":
            return redirect(url_for("admin.admin_detalle_cliente", id=id))
        return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/client/eliminar-cliente/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-ELIMINAR")
def admin_eliminar_cliente(id):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                """SELECT c.ID_Cliente
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND c.Estado = 'ACTIVO' AND e.Estado = 'Activo'""",
                (id, id_empresa)
            )
            cliente = cursor.fetchone()

            if not cliente:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            cursor.execute(
                "UPDATE clientes SET Estado = 'INACTIVO' WHERE ID_Cliente = %s AND ID_Empresa = %s",
                (id, id_empresa)
            )

        flash("Cliente eliminado correctamente.", "success")

    except Exception:
        logger.exception("Error al eliminar cliente %s", id)
        flash("Error al eliminar el cliente", "danger")

    return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/detalle-cliente/<int:id>', methods=['GET'])
@admin_required
@bitacora_decorator("DETALLE_CLIENTE")
def admin_detalle_cliente(id):
    try:
        id_empresa = get_empresa_id()
        hoy = date.today()

        with get_db_cursor(commit=False) as cursor:
            estado_data = _obtener_datos_estado_cuenta_cliente(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                limit_abonos=100,
                limit_saldadas=40
            )
            if not estado_data:
                flash("Cliente no encontrado", "danger")
                return redirect(url_for("admin.admin_clientes"))

            cliente = estado_data['cliente']
            cuentas_pendientes = estado_data['cuentas_pendientes']
            cuentas_saldadas = estado_data['cuentas_saldadas']
            aging = estado_data['aging']
            historial_abonos = estado_data['historial_abonos']
            ultimo_abono = estado_data['ultimo_abono']
            resumen_cxc = estado_data['resumen']
            wa_url = estado_data['wa_url']

            # Catálogos necesarios para el Modal de Edición Rápida (evita pérdida de datos al guardar)
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall() or []

            cursor.execute("""
                SELECT ID_Producto, Descripcion AS Nombre, COD_Producto
                FROM productos
                WHERE ID_Empresa = %s AND Estado = 'Activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall() or []

            cursor.execute("""
                SELECT ID_Proveedor, Nombre, RUC_CEDULA, Saldo_Pendiente
                FROM proveedores
                WHERE ID_Empresa = %s AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, (id_empresa,))
            proveedores = cursor.fetchall() or []

            # 3. Facturas (facturacion normal)
            cursor.execute("""
                SELECT
                    f.ID_Factura AS ID_Factura,
                    f.Fecha_Creacion AS Fecha,
                    f.Credito_Contado,
                    f.Observacion,
                    f.Estado,
                    'NORMAL' AS Tipo_Factura,
                    COALESCE(SUM(df.Total), 0) AS Total_Factura,
                    COUNT(df.ID_Detalle) AS Cantidad_Productos,
                    CASE
                        WHEN f.Credito_Contado = 0 THEN 'CONTADO'
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
                        ELSE 'DESCONOCIDO'
                    END AS Tipo_Pago
                FROM facturacion f
                LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY f.ID_Factura, f.Fecha_Creacion, f.Credito_Contado, f.Observacion, f.Estado
                ORDER BY f.Fecha_Creacion DESC
                LIMIT 50
            """, (id, id_empresa))

            facturas_normales = cursor.fetchall() or []

            # 4. Facturas (facturacion ruta)
            cursor.execute("""
                SELECT
                    fr.ID_FacturaRuta AS ID_Factura,
                    fr.Fecha_Creacion AS Fecha,
                    fr.Credito_Contado,
                    fr.Observacion,
                    fr.Estado,
                    'RUTA' AS Tipo_Factura,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Factura,
                    COUNT(dfr.ID_DetalleRuta) AS Cantidad_Productos,
                    CASE
                        WHEN fr.Credito_Contado = 1 THEN 'CONTADO'
                        WHEN fr.Credito_Contado = 2 THEN 'CRÉDITO'
                        ELSE 'DESCONOCIDO'
                    END AS Tipo_Pago
                FROM facturacion_ruta fr
                LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, fr.Credito_Contado, fr.Observacion, fr.Estado
                ORDER BY fr.Fecha_Creacion DESC
                LIMIT 50
            """, (id, id_empresa))

            facturas_ruta = cursor.fetchall() or []

            # Combinar y ordenar las facturas usando datetime.min (sin mezclar date y datetime)
            ultimas_facturas = list(facturas_normales) + list(facturas_ruta)
            ultimas_facturas.sort(key=lambda x: _fecha_ordenamiento(x.get('Fecha')), reverse=True)
            ultimas_facturas = ultimas_facturas[:50]
            for fac in ultimas_facturas:
                fac['Total_Factura'] = float(fac.get('Total_Factura') or 0)

            # 6. Ventas por mes (facturacion normal)
            cursor.execute("""
                SELECT
                    YEAR(f.Fecha_Creacion) AS Anio,
                    MONTH(f.Fecha_Creacion) AS Numero_Mes,
                    COUNT(DISTINCT f.ID_Factura) AS Cantidad_Facturas,
                    COUNT(DISTINCT CASE WHEN f.Credito_Contado = 0 THEN f.ID_Factura END) AS Cantidad_Contado,
                    COUNT(DISTINCT CASE WHEN f.Credito_Contado = 1 THEN f.ID_Factura END) AS Cantidad_Credito,
                    COALESCE(SUM(df.Total), 0) AS Total_Ventas,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado = 0 THEN df.Total ELSE 0 END), 0) AS Total_Contado,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado = 1 THEN df.Total ELSE 0 END), 0) AS Total_Credito,
                    MIN(f.Fecha_Creacion) AS Primera_Factura_Mes,
                    MAX(f.Fecha_Creacion) AS Ultima_Factura_Mes
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY YEAR(f.Fecha_Creacion), MONTH(f.Fecha_Creacion)
                ORDER BY YEAR(f.Fecha_Creacion) DESC, MONTH(f.Fecha_Creacion) DESC
            """, (id, id_empresa))

            ventas_normales = cursor.fetchall() or []

            # 7. Ventas por mes (facturacion ruta)
            cursor.execute("""
                SELECT
                    YEAR(fr.Fecha_Creacion) AS Anio,
                    MONTH(fr.Fecha_Creacion) AS Numero_Mes,
                    COUNT(DISTINCT fr.ID_FacturaRuta) AS Cantidad_Facturas,
                    COUNT(DISTINCT CASE WHEN fr.Credito_Contado = 1 THEN fr.ID_FacturaRuta END) AS Cantidad_Contado,
                    COUNT(DISTINCT CASE WHEN fr.Credito_Contado = 2 THEN fr.ID_FacturaRuta END) AS Cantidad_Credito,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Ventas,
                    COALESCE(SUM(CASE WHEN fr.Credito_Contado = 1 THEN dfr.Total ELSE 0 END), 0) AS Total_Contado,
                    COALESCE(SUM(CASE WHEN fr.Credito_Contado = 2 THEN dfr.Total ELSE 0 END), 0) AS Total_Credito,
                    MIN(fr.Fecha_Creacion) AS Primera_Factura_Mes,
                    MAX(fr.Fecha_Creacion) AS Ultima_Factura_Mes
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY YEAR(fr.Fecha_Creacion), MONTH(fr.Fecha_Creacion)
                ORDER BY YEAR(fr.Fecha_Creacion) DESC, MONTH(fr.Fecha_Creacion) DESC
            """, (id, id_empresa))

            ventas_ruta = cursor.fetchall() or []

            ventas_dict = defaultdict(lambda: {
                'Cantidad_Facturas': 0,
                'Cantidad_Contado': 0,
                'Cantidad_Credito': 0,
                'Total_Ventas': 0.0,
                'Total_Contado': 0.0,
                'Total_Credito': 0.0,
                'Primera_Factura_Mes': None,
                'Ultima_Factura_Mes': None,
                'Nombre_Mes': ''
            })

            for venta in list(ventas_normales) + list(ventas_ruta):
                key = f"{venta['Anio']}-{venta['Numero_Mes']}"
                num_mes = int(venta['Numero_Mes'] or 0)
                ventas_dict[key]['Anio'] = venta['Anio']
                ventas_dict[key]['Numero_Mes'] = num_mes
                ventas_dict[key]['Nombre_Mes'] = MESES_ES_COMPLETO.get(num_mes, str(num_mes))
                ventas_dict[key]['Cantidad_Facturas'] += int(venta['Cantidad_Facturas'] or 0)
                ventas_dict[key]['Cantidad_Contado'] += int(venta['Cantidad_Contado'] or 0)
                ventas_dict[key]['Cantidad_Credito'] += int(venta['Cantidad_Credito'] or 0)
                ventas_dict[key]['Total_Ventas'] += float(venta['Total_Ventas'] or 0)
                ventas_dict[key]['Total_Contado'] += float(venta['Total_Contado'] or 0)
                ventas_dict[key]['Total_Credito'] += float(venta['Total_Credito'] or 0)
                p_fac = _fecha_ordenamiento(venta.get('Primera_Factura_Mes')) if venta.get('Primera_Factura_Mes') else None
                u_fac = _fecha_ordenamiento(venta.get('Ultima_Factura_Mes')) if venta.get('Ultima_Factura_Mes') else None
                if p_fac and (not ventas_dict[key]['Primera_Factura_Mes'] or p_fac < _fecha_ordenamiento(ventas_dict[key]['Primera_Factura_Mes'])):
                    ventas_dict[key]['Primera_Factura_Mes'] = venta['Primera_Factura_Mes']
                if u_fac and (not ventas_dict[key]['Ultima_Factura_Mes'] or u_fac > _fecha_ordenamiento(ventas_dict[key]['Ultima_Factura_Mes'])):
                    ventas_dict[key]['Ultima_Factura_Mes'] = venta['Ultima_Factura_Mes']

            ventas_por_mes = sorted(ventas_dict.values(), key=lambda x: (x['Anio'], x['Numero_Mes']), reverse=True)

            # 8. Top productos comprados (facturacion normal)
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(SUM(df.Cantidad), 0) AS Cantidad_Total,
                    COALESCE(SUM(df.Total), 0) AS Total_Vendido
                FROM detalle_facturacion df
                INNER JOIN facturacion f ON df.ID_Factura = f.ID_Factura
                INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto
            """, (id, id_empresa))

            top_productos_normal = cursor.fetchall() or []

            # 9. Top productos comprados (facturacion ruta)
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(SUM(dfr.Cantidad), 0) AS Cantidad_Total,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Vendido
                FROM detalle_facturacion_ruta dfr
                INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto
            """, (id, id_empresa))

            top_productos_ruta = cursor.fetchall() or []

            productos_dict = defaultdict(lambda: {'Cantidad_Total': 0.0, 'Total_Vendido': 0.0})
            for prod in list(top_productos_normal) + list(top_productos_ruta):
                key = prod['ID_Producto']
                productos_dict[key]['ID_Producto'] = prod['ID_Producto']
                productos_dict[key]['Producto'] = prod['Producto']
                productos_dict[key]['COD_Producto'] = prod['COD_Producto']
                productos_dict[key]['Cantidad_Total'] += float(prod['Cantidad_Total'] or 0)
                productos_dict[key]['Total_Vendido'] += float(prod['Total_Vendido'] or 0)

            top_productos = sorted(productos_dict.values(), key=lambda x: x['Total_Vendido'], reverse=True)[:10]

            # 10. Anticipos activos del cliente (protegido contra división por cero y date vs datetime)
            cursor.execute("""
                SELECT
                    a.ID_Anticipo,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(a.Cantidad_Cajas, 0) AS Cantidad_Cajas,
                    COALESCE(a.Cajas_Consumidas, 0) AS Cajas_Consumidas,
                    GREATEST(0, COALESCE(a.Cantidad_Cajas, 0) - COALESCE(a.Cajas_Consumidas, 0)) AS Cajas_Restantes,
                    COALESCE(a.Monto_Pagado, 0) AS Monto_Pagado,
                    COALESCE(a.Saldo_Restante, 0) AS Saldo_Restante,
                    a.Fecha_Anticipo,
                    a.Fecha_Vencimiento,
                    a.Estado,
                    CASE
                        WHEN COALESCE(a.Cantidad_Cajas, 0) > 0
                        THEN ROUND(LEAST(100, GREATEST(0, (COALESCE(a.Cajas_Consumidas, 0) / a.Cantidad_Cajas) * 100)), 1)
                        ELSE 0
                    END AS Porcentaje_Consumido,
                    CASE
                        WHEN COALESCE(a.Cantidad_Cajas, 0) > 0
                        THEN ROUND(LEAST(100, GREATEST(0, ((a.Cantidad_Cajas - COALESCE(a.Cajas_Consumidas, 0)) / a.Cantidad_Cajas) * 100)), 1)
                        ELSE 0
                    END AS Porcentaje_Restante
                FROM anticipos_clientes a
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE a.ID_Cliente = %s AND a.Estado = 'ACTIVO'
                ORDER BY a.Fecha_Vencimiento ASC
            """, (id,))

            anticipos = cursor.fetchall() or []
            for ant in anticipos:
                fv_date = _normalizar_fecha_date(ant.get('Fecha_Vencimiento'))
                ant['Esta_Vencido'] = bool(fv_date and fv_date < hoy)
                ant['Monto_Pagado'] = float(ant.get('Monto_Pagado') or 0)
                ant['Saldo_Restante'] = float(ant.get('Saldo_Restante') or 0)
                ant['Porcentaje_Consumido'] = float(ant.get('Porcentaje_Consumido') or 0)
                ant['Porcentaje_Restante'] = float(ant.get('Porcentaje_Restante') or 0)

            # 11. Últimas entregas del cliente (consumos de anticipos)
            cursor.execute("""
                SELECT
                    e.ID_Entrega,
                    e.Fecha_Entrega,
                    COALESCE(e.Cantidad_Cajas, 0) AS Cantidad_Cajas,
                    COALESCE(e.Precio_Unitario, 0) AS Precio_Unitario,
                    COALESCE(e.Total, 0) AS Total,
                    e.Notas,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    e.Usa_Anticipo,
                    e.ID_Sucursal,
                    s.Nombre_Sucursal
                FROM entregas e
                INNER JOIN productos p ON e.ID_Producto = p.ID_Producto
                LEFT JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                WHERE e.ID_Cliente = %s
                  AND e.Usa_Anticipo = 1
                ORDER BY e.Fecha_Entrega DESC
                LIMIT 20
            """, (id,))

            ultimas_entregas = cursor.fetchall() or []
            for ent in ultimas_entregas:
                ent['Precio_Unitario'] = float(ent.get('Precio_Unitario') or 0)
                ent['Total'] = float(ent.get('Total') or 0)

            # 13. Sucursales del cliente
            cursor.execute("""
                SELECT ID_Sucursal, Nombre_Sucursal, Direccion, Telefono, Encargado, Estado, Fecha_Creacion
                FROM sucursales
                WHERE ID_Cliente = %s AND Estado = 'ACTIVO'
                ORDER BY Nombre_Sucursal ASC
            """, (id,))
            sucursales = cursor.fetchall() or []

            # 14. Totales de ventas históricas y último año
            cursor.execute("""
                SELECT COALESCE(SUM(df.Total), 0) AS total_ventas
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s AND f.ID_Empresa = %s AND f.Estado = 'Activa'
            """, (id, id_empresa))
            total_normal = cursor.fetchone()['total_ventas'] or 0

            cursor.execute("""
                SELECT COALESCE(SUM(dfr.Total), 0) AS total_ventas
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s AND fr.ID_Empresa = %s AND fr.Estado = 'Activa'
            """, (id, id_empresa))
            total_ruta = cursor.fetchone()['total_ventas'] or 0

            total_ventas = float(total_normal) + float(total_ruta)

            cursor.execute("""
                SELECT COALESCE(SUM(df.Total), 0) AS total
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                  AND f.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
            """, (id, id_empresa))
            anio_normal = cursor.fetchone()['total'] or 0

            cursor.execute("""
                SELECT COALESCE(SUM(dfr.Total), 0) AS total
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                  AND fr.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
            """, (id, id_empresa))
            anio_ruta = cursor.fetchone()['total'] or 0

            total_ultimo_anio = float(anio_normal) + float(anio_ruta)

            total_facturas_historicas = sum(m.get('Cantidad_Facturas', 0) for m in ventas_por_mes)
            ticket_promedio = (total_ventas / total_facturas_historicas) if total_facturas_historicas > 0 else 0.0

            stats = {
                **resumen_cxc,
                'anticipos_activos': len(anticipos),
                'total_anticipado': sum(float(a.get('Saldo_Restante') or 0) for a in anticipos),
                'total_ventas': total_ventas,
                'total_ultimo_anio': total_ultimo_anio,
                'ticket_promedio': ticket_promedio,
                'total_facturas_count': total_facturas_historicas,
                'total_sucursales': len(sucursales),
            }

            # 15. Datos para gráficos Chart.js
            ventas_chart_data = list(reversed(ventas_por_mes[:12]))
            chart_labels = [f"{MESES_ES_CORTO.get(v['Numero_Mes'], '')} {str(v['Anio'])[-2:]}" for v in ventas_chart_data]
            chart_contado = [float(v['Total_Contado']) for v in ventas_chart_data]
            chart_credito = [float(v['Total_Credito']) for v in ventas_chart_data]
            chart_totales = [float(v['Total_Ventas']) for v in ventas_chart_data]

            top_prod_labels = [p['Producto'][:18] + ('...' if len(p['Producto']) > 18 else '') for p in top_productos[:6]]
            top_prod_totals = [float(p['Total_Vendido']) for p in top_productos[:6]]

            chart_json = {
                'labels': chart_labels,
                'contado': chart_contado,
                'credito': chart_credito,
                'totales': chart_totales,
                'top_prod_labels': top_prod_labels,
                'top_prod_totals': top_prod_totals
            }

            # 16. Balance Cruzado con Proveedor Vinculado (búsqueda bidireccional, solo lectura en GET)
            balance_cruzado = None
            id_prov_vinc = cliente.get('ID_Proveedor_Vinculado')
            prov_vinculado = None
            if id_prov_vinc:
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, Telefono, RUC_CEDULA, Saldo_Pendiente, Estado
                    FROM proveedores
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                    LIMIT 1
                """, (id_prov_vinc, id_empresa))
                prov_vinculado = cursor.fetchone()
            if not prov_vinculado:
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, Telefono, RUC_CEDULA, Saldo_Pendiente, Estado
                    FROM proveedores
                    WHERE ID_Cliente_Vinculado = %s AND ID_Empresa = %s
                    LIMIT 1
                """, (id, id_empresa))
                prov_vinculado = cursor.fetchone()

            if prov_vinculado:
                saldo_cxc = float(cliente.get('Saldo_Pendiente_Total') or 0)
                saldo_cxp = float(prov_vinculado.get('Saldo_Pendiente') or 0)
                diferencia = saldo_cxc - saldo_cxp
                monto_compensable = min(saldo_cxc, saldo_cxp) if saldo_cxc > 0 and saldo_cxp > 0 else 0.0

                if diferencia > 0.001:
                    tipo_balance = 'FAVOR_EMPRESA'
                    estado_balance = 'Saldo a favor de FerDel (Cliente debe más de lo que se le adeuda)'
                    color_balance = 'primary'
                elif diferencia < -0.001:
                    tipo_balance = 'FAVOR_CONTRAPARTE'
                    estado_balance = 'Saldo a favor del Proveedor (FerDel le debe más de lo que el cliente adeuda)'
                    color_balance = 'warning'
                else:
                    tipo_balance = 'EQUILIBRADO'
                    estado_balance = 'Cuentas compensadas / Saldos en equilibrio'
                    color_balance = 'success'

                balance_cruzado = {
                    'proveedor': prov_vinculado,
                    'saldo_cxc': saldo_cxc,
                    'saldo_cxp': saldo_cxp,
                    'saldo_neto': abs(diferencia),
                    'diferencia_real': diferencia,
                    'tipo_balance': tipo_balance,
                    'estado_balance': estado_balance,
                    'color_balance': color_balance,
                    'monto_compensable': monto_compensable
                }

            return render_template(
                'admin/catalog/client/detalle_clientes.html',
                cliente=cliente,
                cuentas_pendientes=cuentas_pendientes,
                cuentas_saldadas=cuentas_saldadas,
                ultimas_facturas=ultimas_facturas,
                aging=aging,
                ventas_por_mes=ventas_por_mes,
                top_productos=top_productos,
                anticipos=anticipos,
                ultimas_entregas=ultimas_entregas,
                historial_abonos=historial_abonos,
                ultimo_abono=ultimo_abono,
                sucursales=sucursales,
                stats=stats,
                balance_cruzado=balance_cruzado,
                rutas=rutas,
                productos=productos,
                proveedores=proveedores,
                wa_url=wa_url,
                chart_json=json.dumps(chart_json),
                today=hoy
            )

    except Exception:
        logger.exception("Error al cargar detalle del cliente %s", id)
        flash("Error al cargar el detalle del cliente.", "danger")
        return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/detalle-cliente/<int:id>/estado-cuenta', methods=['GET'])
@admin_required
@bitacora_decorator("ESTADO_CUENTA_CLIENTE")
def admin_estado_cuenta_cliente(id):
    """Vista imprimible y formal del Estado de Cuenta del cliente (facturas pendientes, abonos y saldo)."""
    try:
        id_empresa = get_empresa_id()
        fecha_inicio = _parse_fecha_iso(request.args.get('fecha_inicio'))
        fecha_fin = _parse_fecha_iso(request.args.get('fecha_fin'))
        incluir_saldadas = (request.args.get('incluir_saldadas', '0').strip() == '1')

        with get_db_cursor(commit=False) as cursor:
            estado_data = _obtener_datos_estado_cuenta_cliente(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                fecha_inicio=fecha_inicio,
                fecha_fin=fecha_fin,
                limit_abonos=None,
                limit_saldadas=100
            )
            if not estado_data:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

        return render_template(
            'admin/catalog/client/estado_cuenta_cliente.html',
            empresa=estado_data['empresa'],
            cliente=estado_data['cliente'],
            cuentas_pendientes=estado_data['cuentas_pendientes'],
            cuentas_saldadas=estado_data['cuentas_saldadas'],
            aging=estado_data['aging'],
            historial_abonos=estado_data['historial_abonos'],
            abonos_por_fecha=estado_data['abonos_por_fecha'],
            abonos_por_factura=estado_data['abonos_por_factura'],
            ultimo_abono=estado_data['ultimo_abono'],
            resumen=estado_data['resumen'],
            wa_url=estado_data['wa_url'],
            fecha_inicio=fecha_inicio or '',
            fecha_fin=fecha_fin or '',
            incluir_saldadas=incluir_saldadas,
            fecha_emision=datetime.now().strftime('%d/%m/%Y %H:%M'),
            today=date.today()
        )
    except Exception:
        logger.exception("Error al generar vista de estado de cuenta para cliente %s", id)
        flash("Error al generar el estado de cuenta del cliente.", "danger")
        return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/admin/catalog/detalle-cliente/<int:id>/estado-cuenta/pdf', methods=['GET'])
@admin_required
@bitacora_decorator("ESTADO_CUENTA_CLIENTE_PDF")
def admin_estado_cuenta_cliente_pdf(id):
    """Descarga en PDF el Estado de Cuenta del cliente (facturas pendientes, abonos y saldo pendiente)."""
    try:
        id_empresa = get_empresa_id()
        fecha_inicio = _parse_fecha_iso(request.args.get('fecha_inicio'))
        fecha_fin = _parse_fecha_iso(request.args.get('fecha_fin'))
        incluir_saldadas = (request.args.get('incluir_saldadas', '0').strip() == '1')
        incluir_guia = (request.args.get('incluir_guia', '1').strip() != '0')
        agrupar_abonos = request.args.get('agrupar', 'fecha').strip().lower()
        if agrupar_abonos not in ('fecha', 'factura', 'lista'):
            agrupar_abonos = 'fecha'

        with get_db_cursor(commit=False) as cursor:
            estado_data = _obtener_datos_estado_cuenta_cliente(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                fecha_inicio=fecha_inicio,
                fecha_fin=fecha_fin,
                limit_abonos=None,
                limit_saldadas=100 if incluir_saldadas else 0
            )
            if not estado_data:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

        from helpers.export import exportar_pdf_estado_cuenta_cliente
        slug = re.sub(r'[^a-zA-Z0-9]+', '_', (estado_data['cliente'].get('Nombre') or f'cliente_{id}')).strip('_').lower()[:40]
        nombre_archivo = f"estado_cuenta_{slug or id}"
        context = {
            **estado_data,
            'fecha_inicio': fecha_inicio or '',
            'fecha_fin': fecha_fin or '',
            'incluir_saldadas': incluir_saldadas,
            'incluir_guia': incluir_guia,
            'agrupar_abonos': agrupar_abonos,
            'fecha_emision': datetime.now().strftime('%d/%m/%Y %H:%M'),
        }
        return exportar_pdf_estado_cuenta_cliente(context, nombre_archivo)
    except Exception:
        logger.exception("Error al exportar PDF estado de cuenta cliente %s", id)
        flash("Error al generar el PDF del estado de cuenta.", "danger")
        return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/admin/catalog/detalle-cliente/<int:id>/estado-cuenta/excel', methods=['GET'])
@admin_required
@bitacora_decorator("ESTADO_CUENTA_CLIENTE_EXCEL")
def admin_estado_cuenta_cliente_excel(id):
    """Descarga en Excel (.xlsx) el Estado de Cuenta del cliente."""
    try:
        id_empresa = get_empresa_id()
        fecha_inicio = _parse_fecha_iso(request.args.get('fecha_inicio'))
        fecha_fin = _parse_fecha_iso(request.args.get('fecha_fin'))
        incluir_guia = (request.args.get('incluir_guia', '1').strip() != '0')
        agrupar_abonos = request.args.get('agrupar', 'fecha').strip().lower()
        if agrupar_abonos not in ('fecha', 'factura', 'lista'):
            agrupar_abonos = 'fecha'

        with get_db_cursor(commit=False) as cursor:
            estado_data = _obtener_datos_estado_cuenta_cliente(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                fecha_inicio=fecha_inicio,
                fecha_fin=fecha_fin,
                limit_abonos=None,
                limit_saldadas=200
            )
            if not estado_data:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

        from helpers.export import exportar_excel_estado_cuenta_cliente
        slug = re.sub(r'[^a-zA-Z0-9]+', '_', (estado_data['cliente'].get('Nombre') or f'cliente_{id}')).strip('_').lower()[:40]
        nombre_archivo = f"estado_cuenta_{slug or id}"
        context = {
            **estado_data,
            'fecha_inicio': fecha_inicio or '',
            'fecha_fin': fecha_fin or '',
            'incluir_guia': incluir_guia,
            'agrupar_abonos': agrupar_abonos,
            'fecha_emision': datetime.now().strftime('%d/%m/%Y %H:%M'),
        }
        return exportar_excel_estado_cuenta_cliente(context, nombre_archivo)
    except Exception:
        logger.exception("Error al exportar Excel estado de cuenta cliente %s", id)
        flash("Error al generar el archivo Excel del estado de cuenta.", "danger")
        return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/admin/catalog/client/cruzar-cuentas/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-CRUCE-CUENTAS")
def admin_cruzar_cuentas_cliente(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        monto_cruce_str = (request.form.get("monto_cruce") or "0").strip()
        observacion = (request.form.get("observacion") or "").strip()

        monto_dec, err_monto = _parse_non_negative_decimal(monto_cruce_str, "El monto a cruzar")
        if err_monto or monto_dec <= 0:
            flash("El monto a cruzar / compensar debe ser mayor a 0.", "warning")
            return redirect(url_for("admin.admin_detalle_cliente", id=id))

        monto_cruce = float(monto_dec)

        from helpers.cruce_cuentas import procesar_compensacion_vinculada
        with get_db_cursor(commit=True) as cursor:
            res = procesar_compensacion_vinculada(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                id_usuario=id_usuario,
                monto_especifico=monto_cruce,
                observacion=observacion
            )

            if res.get('success') and res.get('monto_compensado', 0) > 0:
                flash(f"¡Cruce de cuentas aplicado con éxito! {res.get('mensaje')}", "success")
            else:
                flash(res.get('mensaje', 'No se pudo realizar la compensación.'), "info")

    except Exception:
        logger.exception("Error en cruce de cuentas cliente %s", id)
        flash("Error al procesar el cruce de cuentas.", "danger")

    return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/admin/catalog/client/saldar-proveedor-cruce/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-SALDAR-PROV-CRUCE")
def admin_saldar_proveedor_cruce(id):
    """
    Saldar la cuenta por pagar del proveedor vinculado cuando el monto de la compra
    ya fue amortizado / descontado del saldo del cliente, evitando el doble descuento.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT c.ID_Cliente, c.Nombre AS Nombre_Cliente, c.Saldo_Pendiente_Total, c.ID_Proveedor_Vinculado,
                       p.ID_Proveedor, p.Nombre AS Nombre_Proveedor, p.Saldo_Pendiente AS Saldo_PXP
                FROM clientes c
                INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE c.ID_Cliente = %s
                  AND c.ID_Empresa = %s
                  AND p.ID_Empresa = %s
                LIMIT 1
            """, (id, id_empresa, id_empresa))
            datos = cursor.fetchone()
            if not datos:
                flash("No se encontró proveedor vinculado para este cliente.", "warning")
                return redirect(url_for("admin.admin_detalle_cliente", id=id))

            id_prov = datos['ID_Proveedor']
            saldo_cxp = float(datos.get('Saldo_PXP') or 0)
            nombre_prov = datos.get('Nombre_Proveedor', 'Proveedor')
            nombre_cli = datos.get('Nombre_Cliente', 'Cliente')

            from helpers.cruce_cuentas import obtener_o_crear_metodo_pago_cruce, crear_registro_cruce
            id_metodo_pago = obtener_o_crear_metodo_pago_cruce(cursor)
            nota_cxp = f"Compensación contable por compra ya cruzada contra saldo de cliente #{id} ({nombre_cli})"

            cursor.execute("""
                SELECT ID_Cuenta, Saldo_Pendiente
                FROM cuentas_por_pagar
                WHERE ID_Proveedor = %s
                  AND ID_Empresa = %s
                  AND Estado IN ('Pendiente', 'Vencida', 'Parcial')
                  AND Saldo_Pendiente > 0
                ORDER BY ID_Cuenta ASC
                FOR UPDATE
            """, (id_prov, id_empresa))
            cuentas = cursor.fetchall()

            monto_saldado_total = sum(float(c['Saldo_Pendiente'] or 0) for c in cuentas if float(c['Saldo_Pendiente'] or 0) > 0)
            id_cruce_saldar = None
            if monto_saldado_total > 0:
                id_cruce_saldar = crear_registro_cruce(
                    cursor=cursor,
                    id_empresa=id_empresa,
                    id_cliente=id,
                    id_proveedor=id_prov,
                    monto_total=monto_saldado_total,
                    origen='SALDAR_PROVEEDOR',
                    id_origen=None,
                    observacion=nota_cxp,
                    id_usuario=id_usuario,
                )

            for c in cuentas:
                s_pend = float(c['Saldo_Pendiente'] or 0)
                if s_pend > 0:
                    cursor.execute("""
                        INSERT INTO pagos_cuentaspagar
                        (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion, Estado, ID_Cruce)
                        VALUES (%s, NOW(), %s, %s, %s, %s, %s, 'Activo', %s)
                    """, (c['ID_Cuenta'], s_pend, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp, id_usuario, id_cruce_saldar))

                    cursor.execute("""
                        INSERT INTO abonos_proveedores_detalle
                        (ID_Usuario, ID_Proveedor, ID_CuentaPagar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, Detalles_Metodo, Comentarios, Estado, ID_Cruce)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                    """, (id_usuario, id_prov, c['ID_Cuenta'], s_pend, s_pend, 0.0, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp, id_cruce_saldar))

                    cursor.execute("""
                        UPDATE cuentas_por_pagar
                        SET Saldo_Pendiente = 0.0, Estado = 'Pagada'
                        WHERE ID_Cuenta = %s AND ID_Empresa = %s
                    """, (c['ID_Cuenta'], id_empresa))

            cursor.execute("""
                UPDATE proveedores
                SET Saldo_Pendiente = 0.0
                WHERE ID_Proveedor = %s AND ID_Empresa = %s
            """, (id_prov, id_empresa))

        flash(
            f"✅ ¡Se saldó exitosamente la cuenta de {nombre_prov} por C$ {saldo_cxp:,.2f}! "
            f"El saldo adeudado al proveedor ahora es C$ 0.00 y el saldo a cobrar al cliente queda en "
            f"C$ {float(datos.get('Saldo_Pendiente_Total') or 0):,.2f} a favor de FerDel.",
            "success"
        )

    except Exception:
        logger.exception("Error al saldar proveedor en cruce para cliente %s", id)
        flash("Error al saldar la cuenta del proveedor.", "danger")

    return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/catalog/client/factura-detalle/<tipo>/<int:id_factura>', methods=['GET'])
@admin_bp.route('/admin/catalog/client/factura-detalle/<tipo>/<int:id_factura>', methods=['GET'])
@admin_required
def admin_cliente_factura_detalle(tipo, id_factura):
    try:
        tipo = tipo.upper()
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            if tipo == 'NORMAL':
                cursor.execute("""
                    SELECT f.ID_Factura, f.Fecha_Creacion AS Fecha, f.Credito_Contado, f.Observacion,
                           f.Estado, c.Nombre AS Cliente, u.NombreUsuario AS Vendedor
                    FROM facturacion f
                    INNER JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                    WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                """, (id_factura, id_empresa))
                factura = cursor.fetchone()
                if not factura:
                    return jsonify({'success': False, 'error': 'Factura no encontrada'}), 404

                cursor.execute("""
                    SELECT df.ID_Detalle, df.Cantidad, COALESCE(df.Costo, 0) AS Precio_Unitario, df.Total,
                           p.Descripcion AS Producto, p.COD_Producto
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            elif tipo == 'RUTA':
                cursor.execute("""
                    SELECT fr.ID_FacturaRuta AS ID_Factura, fr.Fecha_Creacion AS Fecha, fr.Credito_Contado,
                           fr.Observacion, fr.Estado, c.Nombre AS Cliente, u.NombreUsuario AS Vendedor,
                           r.Nombre_Ruta AS Ruta
                    FROM facturacion_ruta fr
                    INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                    LEFT JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    LEFT JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                    LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    WHERE fr.ID_FacturaRuta = %s AND fr.ID_Empresa = %s
                """, (id_factura, id_empresa))
                factura = cursor.fetchone()
                if not factura:
                    return jsonify({'success': False, 'error': 'Factura no encontrada'}), 404

                cursor.execute("""
                    SELECT dfr.ID_DetalleRuta AS ID_Detalle, dfr.Cantidad, COALESCE(dfr.Precio, dfr.Costo, 0) AS Precio_Unitario, dfr.Total,
                           p.Descripcion AS Producto, p.COD_Producto
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                    WHERE dfr.ID_FacturaRuta = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            else:
                return jsonify({'success': False, 'error': 'Tipo de factura inválido'}), 400

            factura_data = dict(factura)
            if factura_data.get('Fecha'):
                try:
                    factura_data['Fecha_Str'] = factura_data['Fecha'].strftime('%d/%m/%Y %H:%M')
                except Exception:
                    factura_data['Fecha_Str'] = str(factura_data['Fecha'])
            else:
                factura_data['Fecha_Str'] = 'N/A'

            detalles_data = []
            total_calculado = 0.0
            for d in detalles:
                item = dict(d)
                item['Precio_Unitario'] = float(item['Precio_Unitario'] or 0)
                item['Total'] = float(item['Total'] or 0)
                item['Cantidad'] = float(item['Cantidad'] or 0)
                total_calculado += item['Total']
                detalles_data.append(item)

            return jsonify({
                'success': True,
                'factura': factura_data,
                'detalles': detalles_data,
                'total_calculado': total_calculado,
                'tipo': tipo
            })
    except Exception:
        logger.exception("Error al obtener detalle de factura %s (%s)", id_factura, tipo)
        return jsonify({'success': False, 'error': 'Error al obtener el detalle de la factura'}), 500


@admin_bp.route('/admin/catalog/client/sucursales', methods=['GET'])
@admin_required
@bitacora_decorator("SUCURSALES_CLIENTES")
def admin_sucursales_clientes():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.Nombre_Sucursal, s.Direccion, s.Telefono,
                       s.Encargado, s.Estado, s.Fecha_Creacion,
                       s.ID_Cliente, c.Nombre AS Nombre_Cliente
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.Estado = 'ACTIVO' AND c.ID_Empresa = %s
                ORDER BY c.Nombre, s.Nombre_Sucursal
            """, (id_empresa,))
            sucursales = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Cliente, Nombre, RUC_CEDULA, Direccion
                FROM clientes
                WHERE Estado = 'ACTIVO' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()

            return render_template(
                "admin/catalog/client/sucursales_clientes.html",
                sucursales=sucursales,
                clientes=clientes
            )
    except Exception:
        logger.exception("Error al cargar sucursales de clientes")
        flash("Error al cargar las sucursales de clientes", "danger")
        return render_template(
            "admin/catalog/client/sucursales_clientes.html",
            sucursales=[], clientes=[]
        )


@admin_bp.route('/admin/catalog/client/sucursales/create', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_SUCURSAL")
def admin_sucursales_create():
    try:
        id_empresa = get_empresa_id()
        id_cliente_raw = (request.form.get('id_cliente') or '').strip()
        nombre_sucursal = (request.form.get('nombre_sucursal') or '').strip().upper()
        direccion = (request.form.get('direccion') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        encargado = (request.form.get('encargado') or '').strip().upper()

        if not id_cliente_raw:
            flash("Debe seleccionar un cliente", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        try:
            id_cliente = int(id_cliente_raw)
        except (ValueError, TypeError):
            flash("Cliente inválido", "danger")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        if not nombre_sucursal:
            flash("El nombre de la sucursal es obligatorio", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        if len(nombre_sucursal) < 3:
            flash("El nombre de la sucursal debe tener al menos 3 caracteres", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Cliente, Nombre FROM clientes
                WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
            """, (id_cliente, id_empresa))
            cliente = cursor.fetchone()

            if not cliente:
                flash("El cliente seleccionado no existe o está inactivo", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                SELECT s.ID_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND s.Nombre_Sucursal = %s AND s.Estado = 'ACTIVO'
            """, (id_cliente, id_empresa, nombre_sucursal))

            if cursor.fetchone():
                flash(
                    f"Ya existe una sucursal activa con el nombre '{nombre_sucursal}' para el cliente {cliente['Nombre']}",
                    "warning"
                )
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                INSERT INTO sucursales (ID_Cliente, Nombre_Sucursal, Direccion, Telefono, Encargado, Estado, Fecha_Creacion)
                VALUES (%s, %s, %s, %s, %s, 'ACTIVO', %s)
            """, (id_cliente, nombre_sucursal, direccion, telefono, encargado, datetime.now()))

        flash(f"Sucursal '{nombre_sucursal}' creada exitosamente para el cliente {cliente['Nombre']}", "success")

    except Exception:
        logger.exception("Error al crear sucursal")
        flash("Error al crear la sucursal. Por favor, intente nuevamente", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/edit/<int:id_sucursal>', methods=['POST'])
@admin_required
@bitacora_decorator("EDITAR_SUCURSAL")
def admin_sucursales_edit(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        nombre_sucursal = (request.form.get('nombre_sucursal') or '').strip().upper()
        direccion = (request.form.get('direccion') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        encargado = (request.form.get('encargado') or '').strip().upper()

        if not nombre_sucursal:
            flash("El nombre de la sucursal es obligatorio", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.ID_Cliente, s.Nombre_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))
            sucursal = cursor.fetchone()

            if not sucursal:
                flash("La sucursal no existe", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                SELECT s.ID_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND s.Nombre_Sucursal = %s AND s.ID_Sucursal != %s AND s.Estado = 'ACTIVO'
            """, (sucursal['ID_Cliente'], id_empresa, nombre_sucursal, id_sucursal))

            if cursor.fetchone():
                flash(f"Ya existe otra sucursal con el nombre '{nombre_sucursal}' para este cliente", "warning")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                UPDATE sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                SET s.Nombre_Sucursal = %s, s.Direccion = %s, s.Telefono = %s, s.Encargado = %s
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (nombre_sucursal, direccion, telefono, encargado, id_sucursal, id_empresa))

        flash("Sucursal actualizada exitosamente", "success")

    except Exception:
        logger.exception("Error al editar sucursal %s", id_sucursal)
        flash("Error al actualizar la sucursal", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/delete/<int:id_sucursal>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR_SUCURSAL")
def admin_sucursales_delete(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT s.Nombre_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))
            sucursal = cursor.fetchone()

            if not sucursal:
                flash("La sucursal no existe", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                UPDATE sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                SET s.Estado = 'INACTIVO'
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))

        flash(f"Sucursal '{sucursal['Nombre_Sucursal']}' desactivada exitosamente", "success")

    except Exception:
        logger.exception("Error al eliminar sucursal %s", id_sucursal)
        flash("Error al eliminar la sucursal", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/get/<int:id_sucursal>', methods=['GET'])
@admin_required
def admin_sucursales_get(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.ID_Cliente, s.Nombre_Sucursal, s.Direccion,
                       s.Telefono, s.Encargado, s.Estado
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))

            sucursal = cursor.fetchone()
            if sucursal:
                return jsonify({'success': True, 'data': sucursal})
            return jsonify({'success': False, 'error': 'Sucursal no encontrada'}), 404

    except Exception:
        logger.exception("Error al obtener sucursal %s", id_sucursal)
        return jsonify({'success': False, 'error': 'Error al obtener la sucursal'}), 500
