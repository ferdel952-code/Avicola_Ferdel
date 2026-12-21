# -*- coding: utf-8 -*-
"""
Utilidades para aplicar Ajustes de Saldo (conciliación FIFO) en cuentas_por_cobrar
cuando el saldo del cliente en la ficha es menor que la suma de sus facturas activas,
sin afectar caja_movimientos ni inflar reportes de cobros bancarios/efectivo.
"""
import logging
from datetime import date, datetime
from decimal import Decimal

logger = logging.getLogger(__name__)

AJUSTE_SALDO_CAJA_REF = 'AJUSTE_SALDO'


def obtener_o_crear_metodo_ajuste_saldo(cursor):
    """
    Obtiene el ID_MetodoPago para 'Ajuste de Saldo'.
    Si no existe en metodos_pago, lo crea automáticamente.
    """
    try:
        cursor.execute(
            "SELECT ID_MetodoPago FROM metodos_pago WHERE Nombre = 'Ajuste de Saldo' LIMIT 1"
        )
        mp = cursor.fetchone()
        if mp and mp.get('ID_MetodoPago'):
            return mp['ID_MetodoPago']

        cursor.execute(
            "SELECT ID_MetodoPago FROM metodos_pago WHERE LOWER(Nombre) LIKE '%%ajuste%%' LIMIT 1"
        )
        mp = cursor.fetchone()
        if mp and mp.get('ID_MetodoPago'):
            return mp['ID_MetodoPago']

        cursor.execute("INSERT INTO metodos_pago (Nombre) VALUES ('Ajuste de Saldo')")
        return cursor.lastrowid
    except Exception as exc:
        logger.warning("No se pudo obtener/crear método 'Ajuste de Saldo': %s", exc)
        try:
            cursor.execute("SELECT ID_MetodoPago FROM metodos_pago ORDER BY ID_MetodoPago ASC LIMIT 1")
            first_mp = cursor.fetchone()
            if first_mp and first_mp.get('ID_MetodoPago'):
                return first_mp['ID_MetodoPago']
        except Exception:
            pass
        return 1


def obtener_clientes_descuadrados(cursor, id_empresa):
    """
    Retorna los clientes de la empresa cuya suma de facturas activas en
    cuentas_por_cobrar supera su clientes.Saldo_Pendiente_Total.
    """
    cursor.execute("""
        SELECT
            c.ID_Cliente,
            c.Nombre,
            COALESCE(c.Telefono, '') AS Telefono,
            COALESCE(c.Saldo_Pendiente_Total, 0) AS Saldo_Cliente,
            COALESCE(cxc.Saldo_CxC, 0) AS Saldo_CxC,
            COALESCE(cxc.Cantidad_Facturas, 0) AS Cantidad_Facturas,
            (COALESCE(cxc.Saldo_CxC, 0) - COALESCE(c.Saldo_Pendiente_Total, 0)) AS Diferencia
        FROM clientes c
        INNER JOIN (
            SELECT
                ID_Cliente,
                SUM(COALESCE(Saldo_Pendiente, 0)) AS Saldo_CxC,
                COUNT(*) AS Cantidad_Facturas
            FROM cuentas_por_cobrar
            WHERE ID_Empresa = %s
              AND Estado IN ('Pendiente', 'Vencida')
              AND COALESCE(Saldo_Pendiente, 0) > 0
            GROUP BY ID_Cliente
        ) cxc ON c.ID_Cliente = cxc.ID_Cliente
        WHERE c.ID_Empresa = %s
          AND (COALESCE(cxc.Saldo_CxC, 0) - COALESCE(c.Saldo_Pendiente_Total, 0)) > 0.01
        ORDER BY Diferencia DESC, c.Nombre ASC
    """, (id_empresa, id_empresa))
    return cursor.fetchall() or []


def aplicar_ajuste_saldo_fifo(cursor, id_cliente, id_empresa, id_usuario, nuevo_saldo_objetivo):
    """
    Si el saldo objetivo del cliente es menor que la suma actual de sus facturas activas
    en cuentas_por_cobrar, descuenta la diferencia en cascada FIFO (vencidas/más antiguas
    primero) y registra la trazabilidad en abonos_general con caja_movimientos='AJUSTE_SALDO'
    y método 'Ajuste de Saldo', sin insertar movimientos en caja_movimientos.
    """
    objetivo = max(Decimal('0'), Decimal(str(nuevo_saldo_objetivo or 0)))

    cursor.execute("""
        SELECT
            ID_Movimiento,
            Num_Documento,
            COALESCE(Saldo_Pendiente, 0) AS Saldo_Pendiente,
            Fecha_Vencimiento,
            CASE
                WHEN Fecha_Vencimiento < CURDATE() THEN 1
                ELSE 2
            END AS Prioridad
        FROM cuentas_por_cobrar
        WHERE ID_Cliente = %s
          AND ID_Empresa = %s
          AND Estado IN ('Pendiente', 'Vencida')
          AND COALESCE(Saldo_Pendiente, 0) > 0
        ORDER BY Prioridad ASC, Fecha_Vencimiento ASC, ID_Movimiento ASC
        FOR UPDATE
    """, (id_cliente, id_empresa))
    facturas = cursor.fetchall() or []

    saldo_cxc_actual = sum(
        (Decimal(str(f['Saldo_Pendiente'] or 0)) for f in facturas),
        Decimal('0')
    )
    monto_descontar = saldo_cxc_actual - objetivo

    if monto_descontar <= Decimal('0.01') or not facturas:
        return {
            'aplicado': False,
            'monto_ajustado': 0.0,
            'facturas_afectadas': 0,
            'facturas_canceladas': 0,
            'saldo_cxc_anterior': float(saldo_cxc_actual),
            'saldo_cxc_final': float(saldo_cxc_actual),
            'detalle': []
        }

    id_metodo_ajuste = obtener_o_crear_metodo_ajuste_saldo(cursor)
    fecha_ajuste = datetime.now()
    hoy = date.today()

    monto_restante = monto_descontar
    monto_aplicado_total = Decimal('0')
    facturas_afectadas = 0
    facturas_canceladas = 0
    detalle = []

    for factura in facturas:
        if monto_restante <= Decimal('0.001'):
            break

        saldo_factura = Decimal(str(factura['Saldo_Pendiente'] or 0))
        if saldo_factura <= Decimal('0'):
            continue

        monto_aplicar = min(monto_restante, saldo_factura)
        nuevo_saldo_factura = saldo_factura - monto_aplicar

        fecha_venc = factura.get('Fecha_Vencimiento')
        if isinstance(fecha_venc, datetime):
            fecha_venc = fecha_venc.date()

        if nuevo_saldo_factura <= Decimal('0.01'):
            monto_aplicar = saldo_factura
            nuevo_saldo_factura = Decimal('0')
            nuevo_estado = 'Pagada'
            facturas_canceladas += 1
        elif fecha_venc and fecha_venc < hoy:
            nuevo_estado = 'Vencida'
        else:
            nuevo_estado = 'Pendiente'

        cursor.execute("""
            UPDATE cuentas_por_cobrar
            SET Saldo_Pendiente = %s,
                Estado = %s
            WHERE ID_Movimiento = %s
              AND ID_Empresa = %s
        """, (float(nuevo_saldo_factura), nuevo_estado, factura['ID_Movimiento'], id_empresa))

        cursor.execute("""
            INSERT INTO abonos_general (
                ID_Usuario,
                ID_Cliente,
                ID_CuentaCobrar,
                Monto_Aplicado,
                Saldo_Anterior,
                Saldo_Nuevo,
                Fecha,
                ID_MetodoPago,
                caja_movimientos
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            id_usuario,
            id_cliente,
            factura['ID_Movimiento'],
            float(monto_aplicar),
            float(saldo_factura),
            float(nuevo_saldo_factura),
            fecha_ajuste,
            id_metodo_ajuste,
            AJUSTE_SALDO_CAJA_REF
        ))

        facturas_afectadas += 1
        monto_aplicado_total += monto_aplicar
        monto_restante = max(Decimal('0'), monto_restante - monto_aplicar)
        detalle.append({
            'id_movimiento': factura['ID_Movimiento'],
            'num_documento': factura['Num_Documento'],
            'monto_aplicado': float(monto_aplicar),
            'saldo_anterior': float(saldo_factura),
            'saldo_nuevo': float(nuevo_saldo_factura),
            'estado_nuevo': nuevo_estado
        })

    # Recalcular saldo real resultante en CxC
    cursor.execute("""
        SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS saldo_final
        FROM cuentas_por_cobrar
        WHERE ID_Cliente = %s
          AND ID_Empresa = %s
          AND Estado IN ('Pendiente', 'Vencida')
    """, (id_cliente, id_empresa))
    row_final = cursor.fetchone() or {}
    saldo_cxc_final = Decimal(str(row_final.get('saldo_final') or 0))

    return {
        'aplicado': facturas_afectadas > 0,
        'monto_ajustado': float(monto_aplicado_total),
        'facturas_afectadas': facturas_afectadas,
        'facturas_canceladas': facturas_canceladas,
        'saldo_cxc_anterior': float(saldo_cxc_actual),
        'saldo_cxc_final': float(saldo_cxc_final),
        'detalle': detalle
    }
