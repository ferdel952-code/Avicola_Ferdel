import logging
import threading
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from markupsafe import Markup, escape
from datetime import datetime, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from .utils import get_empresa_id
from helpers.bitacora import bitacora_decorator
from helpers.cruce_cuentas import (
    CruceValidationError,
    inspeccionar_cruce_por_id,
    inspeccionar_cruce_historico_compra,
    anular_cruce_cuentas,
    anular_cruce_historico,
)

logger = logging.getLogger(__name__)


class _CompraValidationError(ValueError):
    """Error controlado de validación de negocio en operaciones de compra."""


def _analizar_pagos_cxp_compra(cursor, id_movimiento, id_empresa, cxp_activas_ids, id_proveedor):
    """
    Clasifica los pagos/abonos ACTIVOS asociados a las cuentas por pagar de una compra en:
    - abonos_iniciales: registrados en el mismo acto al crear la compra (reversibles con la compra).
    - cruce_automatico: cruce de cuentas originado automáticamente por esta misma compra (reversible con confirmación explícita).
    - pagos_bloqueantes: pagos posteriores, abonos globales o cruces manuales/compartidos (deben anularse primero en CxP/Cruce).
    """
    resultado = {
        'abonos_iniciales': [],
        'cruce_automatico': None,
        'pagos_bloqueantes': [],
        'puede_anular_directo': True,
    }
    if not cxp_activas_ids:
        return resultado

    cxp_id_set = set(cxp_activas_ids)
    placeholders = ','.join(['%s'] * len(cxp_activas_ids))

    # 1. Detectar si existe un cruce automático generado por ESTA misma compra
    cruce_auto = None
    cursor.execute(
        """
        SELECT ID_Cruce
        FROM cruces_cuentas
        WHERE ID_Empresa = %s
          AND Estado = 'Activo'
          AND Origen = 'COMPRA'
          AND ID_Origen = %s
        ORDER BY ID_Cruce DESC
        LIMIT 1
        """,
        (id_empresa, id_movimiento),
    )
    row_cruce = cursor.fetchone()
    if row_cruce and row_cruce.get('ID_Cruce'):
        info_cruce = inspeccionar_cruce_por_id(cursor, row_cruce['ID_Cruce'], id_empresa)
        if info_cruce and info_cruce.get('estado') == 'Activo':
            cxp_del_cruce = {c['id_cuenta'] for c in (info_cruce.get('cxp_afectadas') or [])}
            # Solo permitir reversión integrada si el cruce tocó exclusivamente CxP de esta compra
            if cxp_del_cruce and cxp_del_cruce.issubset(cxp_id_set):
                cruce_auto = info_cruce
    else:
        info_hist = inspeccionar_cruce_historico_compra(cursor, id_movimiento, id_empresa, cxp_activas_ids, id_proveedor)
        if info_hist:
            cruce_auto = info_hist

    resultado['cruce_automatico'] = cruce_auto
    cruce_auto_id = cruce_auto.get('id_cruce') if cruce_auto else None
    cruce_auto_hist = bool(cruce_auto and cruce_auto.get('es_historico'))
    patron_compra_txt = f"compra #{id_movimiento}"

    # 2. Consultar filas activas en pagos_cuentaspagar y abonos_proveedores_detalle
    cursor.execute(
        f"""
        SELECT
            pcp.ID_Pago, pcp.ID_Cuenta, pcp.Fecha, pcp.Monto,
            COALESCE(mp.Nombre, 'No especificado') AS Metodo_Pago,
            COALESCE(pcp.Detalles_Metodo, '') AS Detalles_Metodo,
            COALESCE(pcp.Comentarios, '') AS Comentarios,
            pcp.ID_Cruce
        FROM pagos_cuentaspagar pcp
        LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
        WHERE pcp.ID_Cuenta IN ({placeholders})
          AND COALESCE(pcp.Estado, 'Activo') = 'Activo'
        ORDER BY pcp.Fecha ASC, pcp.ID_Pago ASC
        """,
        tuple(cxp_activas_ids),
    )
    pcp_rows = cursor.fetchall() or []

    cursor.execute(
        f"""
        SELECT
            apd.ID_Detalle, apd.ID_CuentaPagar, apd.Fecha, apd.Monto_Aplicado,
            COALESCE(mp.Nombre, 'No especificado') AS Metodo_Pago,
            COALESCE(apd.Detalles_Metodo, '') AS Detalles_Metodo,
            COALESCE(apd.Comentarios, '') AS Comentarios,
            apd.ID_Cruce
        FROM abonos_proveedores_detalle apd
        LEFT JOIN metodos_pago mp ON apd.ID_MetodoPago = mp.ID_MetodoPago
        WHERE apd.ID_CuentaPagar IN ({placeholders})
          AND COALESCE(apd.Estado, 'Activo') = 'Activo'
        ORDER BY apd.Fecha ASC, apd.ID_Detalle ASC
        """,
        tuple(cxp_activas_ids),
    )
    apd_rows = cursor.fetchall() or []

    # Conjunto de cruces presentes en apd para no duplicar la misma operación en pagos_bloqueantes
    apd_cruces_ids = {r['ID_Cruce'] for r in apd_rows if r.get('ID_Cruce')}
    apd_hist_keys = {
        (r['ID_CuentaPagar'], (r.get('Comentarios') or '').strip())
        for r in apd_rows
        if not r.get('ID_Cruce') and 'cruce de cuentas' in f"{r.get('Detalles_Metodo') or ''} {r.get('Comentarios') or ''}".lower()
    }

    for r in pcp_rows:
        coment = (r.get('Comentarios') or '').strip()
        det = (r.get('Detalles_Metodo') or '').strip()
        det_low = f"{det} {coment}".lower()
        es_cruce = bool(r.get('ID_Cruce')) or ('cruce de cuentas' in det_low)

        if cruce_auto_id and r.get('ID_Cruce') == cruce_auto_id:
            continue
        if cruce_auto_hist and not r.get('ID_Cruce') and es_cruce and patron_compra_txt in coment.lower():
            continue
        if not es_cruce and coment == 'Abono inicial registrado al crear compra':
            resultado['abonos_iniciales'].append({
                'id_pago': r['ID_Pago'],
                'id_cuenta': r['ID_Cuenta'],
                'fecha': r['Fecha'].strftime('%d/%m/%Y %H:%M') if r.get('Fecha') else 'N/A',
                'monto': float(r.get('Monto') or 0.0),
                'metodo': r.get('Metodo_Pago') or 'No especificado',
                'detalles': det,
            })
            continue
        # Evitar duplicar el espejo de un cruce que ya aparecerá desde abonos_proveedores_detalle
        if r.get('ID_Cruce') and r['ID_Cruce'] in apd_cruces_ids:
            continue
        if es_cruce and not r.get('ID_Cruce') and (r['ID_Cuenta'], coment) in apd_hist_keys:
            continue

        resultado['pagos_bloqueantes'].append({
            'tipo': 'directo',
            'id': r['ID_Pago'],
            'id_cuenta': r['ID_Cuenta'],
            'fecha': r['Fecha'].strftime('%d/%m/%Y %H:%M') if r.get('Fecha') else 'N/A',
            'monto': float(r.get('Monto') or 0.0),
            'metodo': r.get('Metodo_Pago') or 'No especificado',
            'comentarios': coment or det or 'Pago directo a CxP',
            'es_cruce': es_cruce,
            'id_cruce': r.get('ID_Cruce'),
        })

    for r in apd_rows:
        coment = (r.get('Comentarios') or '').strip()
        det = (r.get('Detalles_Metodo') or '').strip()
        det_low = f"{det} {coment}".lower()
        es_cruce = bool(r.get('ID_Cruce')) or ('cruce de cuentas' in det_low)

        if cruce_auto_id and r.get('ID_Cruce') == cruce_auto_id:
            continue
        if cruce_auto_hist and not r.get('ID_Cruce') and es_cruce and patron_compra_txt in coment.lower():
            continue

        resultado['pagos_bloqueantes'].append({
            'tipo': 'abono_global',
            'id': r['ID_Detalle'],
            'id_cuenta': r['ID_CuentaPagar'],
            'fecha': r['Fecha'].strftime('%d/%m/%Y %H:%M') if r.get('Fecha') else 'N/A',
            'monto': float(r.get('Monto_Aplicado') or 0.0),
            'metodo': 'Cruce de Cuentas' if es_cruce else (r.get('Metodo_Pago') or 'Abono Global'),
            'comentarios': coment or det or 'Abono global a proveedor',
            'es_cruce': es_cruce,
            'id_cruce': r.get('ID_Cruce'),
        })

    resultado['puede_anular_directo'] = len(resultado['pagos_bloqueantes']) == 0
    return resultado


_DESCUENTO_COMPRA_LOCK = threading.Lock()
_COLUMNA_DESCUENTO_COMPRA_VERIFICADA = None


def _asegurar_columna_descuento_movimientos_inventario(cursor):
    """Verifica en modo solo lectura si la columna Descuento existe en movimientos_inventario."""
    global _COLUMNA_DESCUENTO_COMPRA_VERIFICADA
    if _COLUMNA_DESCUENTO_COMPRA_VERIFICADA is not None:
        return _COLUMNA_DESCUENTO_COMPRA_VERIFICADA
    with _DESCUENTO_COMPRA_LOCK:
        if _COLUMNA_DESCUENTO_COMPRA_VERIFICADA is not None:
            return _COLUMNA_DESCUENTO_COMPRA_VERIFICADA
        try:
            cursor.execute("SHOW COLUMNS FROM movimientos_inventario LIKE 'Descuento'")
            existe = cursor.fetchone() is not None
            _COLUMNA_DESCUENTO_COMPRA_VERIFICADA = existe
            return existe
        except Exception:
            logger.exception("No se pudo verificar columna Descuento en movimientos_inventario")
            return False

@admin_bp.route('/compras/ultimo-costo-producto/<int:id_producto>', methods=['GET'])
@admin_required
def obtener_ultimo_costo_producto(id_producto):
    """
    Obtener el último costo unitario registrado para un producto en compras anteriores.
    Si se especifica id_proveedor, busca primero las compras con ese proveedor;
    si no, o si no encuentra, busca la última compra general del producto.
    """
    id_proveedor = request.args.get('id_proveedor', type=int)
    id_empresa = get_empresa_id()

    try:
        with get_db_cursor(commit=False) as cursor:
            # 1. Si hay proveedor seleccionado, buscar primero última compra de ese producto con ese proveedor
            if id_proveedor and id_proveedor > 0:
                cursor.execute("""
                    SELECT dmi.Costo_Unitario, mi.Fecha, prov.Nombre as ProveedorNombre
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    LEFT JOIN proveedores prov ON mi.ID_Proveedor = prov.ID_Proveedor
                    WHERE dmi.ID_Producto = %s 
                      AND mi.ID_TipoMovimiento = 1
                      AND mi.ID_Proveedor = %s
                      AND mi.Estado = 'Activa'
                      AND mi.ID_Empresa = %s
                    ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
                    LIMIT 1
                """, (id_producto, id_proveedor, id_empresa))
                row = cursor.fetchone()
                if row and row['Costo_Unitario'] is not None:
                    return jsonify({
                        'success': True,
                        'ultimo_costo': float(row['Costo_Unitario']),
                        'proveedor': row['ProveedorNombre'] or 'Proveedor actual',
                        'fecha': str(row['Fecha']) if row['Fecha'] else '',
                        'especifico_proveedor': True
                    })

            # 2. Si no encontró con ese proveedor o no se seleccionó proveedor, buscar la última compra general
            cursor.execute("""
                SELECT dmi.Costo_Unitario, mi.Fecha, prov.Nombre as ProveedorNombre
                FROM detalle_movimientos_inventario dmi
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                LEFT JOIN proveedores prov ON mi.ID_Proveedor = prov.ID_Proveedor
                WHERE dmi.ID_Producto = %s 
                  AND mi.ID_TipoMovimiento = 1
                  AND mi.Estado = 'Activa'
                  AND mi.ID_Empresa = %s
                ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
                LIMIT 1
            """, (id_producto, id_empresa))
            row = cursor.fetchone()
            if row and row['Costo_Unitario'] is not None:
                return jsonify({
                    'success': True,
                    'ultimo_costo': float(row['Costo_Unitario']),
                    'proveedor': row['ProveedorNombre'] or 'Último proveedor registrado',
                    'fecha': str(row['Fecha']) if row['Fecha'] else '',
                    'especifico_proveedor': False
                })
            else:
                return jsonify({
                    'success': True,
                    'ultimo_costo': None
                })
    except Exception:
        logger.exception("Error al obtener último costo del producto %s", id_producto)
        return jsonify({'success': False, 'error': 'Error al obtener el último costo del producto.'}), 500


def _parse_fecha_ymd(valor):
    """Convierte una cadena YYYY-MM-DD a date, devolviendo None si está vacía o es inválida."""
    if not valor:
        return None
    try:
        return datetime.strptime(valor.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


@admin_bp.route('/admin/compras/compras-entradas', methods=['GET'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS")
def admin_compras_entradas():
    fecha_str = (request.args.get('fecha') or '').strip()
    periodo_filtro = (request.args.get('periodo') or '').strip().lower()
    fecha_inicio_str = (request.args.get('fecha_inicio') or '').strip()
    fecha_fin_str = (request.args.get('fecha_fin') or '').strip()
    estado_filtro = (request.args.get('estado') or 'todas').strip().upper()
    tipo_filtro = (request.args.get('tipo') or '').strip().upper()

    try:
        hoy = datetime.now().date()
        fecha = _parse_fecha_ymd(fecha_str)
        fecha_inicio = _parse_fecha_ymd(fecha_inicio_str)
        fecha_fin = _parse_fecha_ymd(fecha_fin_str)

        # Resolver rango efectivo de fechas según periodo o fechas manuales
        fecha_desde = None
        fecha_hasta = None

        if periodo_filtro == 'today':
            fecha_desde = hoy
            fecha_hasta = hoy
        elif periodo_filtro == 'yesterday':
            ayer = hoy - timedelta(days=1)
            fecha_desde = ayer
            fecha_hasta = ayer
        elif periodo_filtro == 'week':
            # Semana actual desde lunes hasta hoy
            fecha_desde = hoy - timedelta(days=hoy.weekday())
            fecha_hasta = hoy
        elif periodo_filtro == 'month':
            fecha_desde = hoy.replace(day=1)
            fecha_hasta = hoy
        elif periodo_filtro in ('custom', 'rango') or fecha_inicio or fecha_fin:
            periodo_filtro = 'custom' if (fecha_inicio or fecha_fin) else periodo_filtro
            fecha_desde = fecha_inicio
            fecha_hasta = fecha_fin
        elif fecha:
            # Compatibilidad con parámetro ?fecha=YYYY-MM-DD
            periodo_filtro = 'custom'
            fecha_desde = fecha
            fecha_hasta = fecha

        # Si ambas fechas existen pero invertidas, normalizar orden
        if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
            fecha_desde, fecha_hasta = fecha_hasta, fecha_desde

        fecha_inicio_valor = fecha_desde.strftime('%Y-%m-%d') if fecha_desde else ''
        fecha_fin_valor = fecha_hasta.strftime('%Y-%m-%d') if fecha_hasta else ''
        hay_filtro_fecha = bool(fecha_desde or fecha_hasta)
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:

            where_conditions = [
                "mi.ID_TipoMovimiento = 1",
                "mi.ID_Empresa = %s",
                "mi.ID_Factura_Venta IS NULL"
            ]
            params = [id_empresa]

            if estado_filtro in ('ACTIVA', 'ACTIVAS'):
                estado_filtro = 'ACTIVA'
                where_conditions.append("mi.Estado = 'Activa'")
            elif estado_filtro in ('ANULADA', 'ANULADAS'):
                estado_filtro = 'ANULADA'
                where_conditions.append("mi.Estado = 'Anulada'")
            elif estado_filtro in ('', 'TODAS'):
                estado_filtro = 'TODAS'
            else:
                estado_filtro = 'TODAS'

            # Filtro por tipo de compra (Contado/Crédito)
            if tipo_filtro == 'CONTADO':
                where_conditions.append("mi.Tipo_Compra = 'CONTADO'")
            elif tipo_filtro in ('CREDITO', 'CRÉDITO'):
                tipo_filtro = 'CREDITO'
                where_conditions.append("mi.Tipo_Compra = 'CREDITO'")
            else:
                tipo_filtro = ''

            # Condiciones de fecha reutilizables para tabla y KPIs
            fecha_conditions = []
            fecha_params = []
            if fecha_desde:
                fecha_conditions.append("DATE(mi.Fecha) >= %s")
                fecha_params.append(fecha_desde)
            if fecha_hasta:
                fecha_conditions.append("DATE(mi.Fecha) <= %s")
                fecha_params.append(fecha_hasta)

            where_conditions.extend(fecha_conditions)
            params.extend(fecha_params)

            # Construir WHERE clause
            where_clause = "WHERE " + " AND ".join(where_conditions)
            # Sin filtro de fecha limitar a las 100 más recientes; con filtro de fecha mostrar todas las del rango
            limit_clause = "" if hay_filtro_fecha else "LIMIT 100"

            # ========== CONSULTA 1: Obtener entradas con filtros ==========
            query = f"""
                SELECT 
                    mi.ID_Movimiento,
                    mi.N_Factura_Externa,
                    mi.Fecha,
                    mi.Fecha_Creacion,
                    p.Nombre as Proveedor,
                    mi.Tipo_Compra,
                    mi.ID_MetodoPago,
                    mp.Nombre as Metodo_Pago,
                    mi.Referencia_Pago,
                    mi.Observacion,
                    b.Nombre as Bodega,
                    cm.Descripcion as Tipo_Movimiento,
                    cm.Letra,
                    u.NombreUsuario as Usuario_Creacion,
                    mi.Estado,
                    COALESCE(detalle.Total_Productos, 0) as Total_Productos,
                    COALESCE(detalle.Total_Compra, 0) as Total_Compra,
                    -- Campos formateados para mostrar en la tabla
                    DATE_FORMAT(mi.Fecha, '%d/%m/%Y') as Fecha_Formateada,
                    DATE_FORMAT(mi.Fecha_Creacion, '%H:%i') as Hora_Formateada,
                    CASE 
                        WHEN mi.Estado = 'Activa' THEN 'ACTIVA'
                        WHEN mi.Estado = 'Anulada' THEN 'ANULADA'
                        ELSE UPPER(mi.Estado)
                    END as Estado_Formateado,
                    CASE 
                        WHEN mi.Estado = 'Activa' THEN 'badge-success'
                        WHEN mi.Estado = 'Anulada' THEN 'badge-danger'
                        ELSE 'badge-secondary'
                    END as Estado_Clase,
                    CASE 
                        WHEN mi.Tipo_Compra = 'CONTADO' THEN 'CONTADO'
                        WHEN mi.Tipo_Compra = 'CREDITO' THEN 'CRÉDITO'
                        ELSE 'CONTADO'
                    END as Tipo_Compra_Formateado
                FROM movimientos_inventario mi
                LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN metodos_pago mp ON mi.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN (
                    SELECT 
                        ID_Movimiento,
                        COUNT(*) as Total_Productos,
                        SUM(COALESCE(Subtotal, 0)) as Total_Compra
                    FROM detalle_movimientos_inventario
                    GROUP BY ID_Movimiento
                ) detalle ON mi.ID_Movimiento = detalle.ID_Movimiento
                {where_clause}
                ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
                {limit_clause}
            """

            cursor.execute(query, tuple(params))
            compras = cursor.fetchall()

            compras_procesadas = []
            for compra in compras:
                compra_dict = dict(compra)
                compra_dict['Fecha_Formateada'] = compra_dict.get('Fecha_Formateada', 'N/A')
                compra_dict['Hora_Formateada'] = compra_dict.get('Hora_Formateada', '')
                compra_dict['Total_Productos'] = compra_dict.get('Total_Productos') or 0
                compra_dict['Total_Compra'] = float(compra_dict.get('Total_Compra') or 0)
                compras_procesadas.append(compra_dict)

            # Condición de fecha para KPIs y estadísticas
            fecha_sql_extra = (" AND " + " AND ".join(fecha_conditions)) if fecha_conditions else ""
            empresa_fecha_params = tuple([id_empresa] + fecha_params)

            # **CONSULTA OPTIMIZADA: Capital Invertido Total, Contado y Crédito en una sola pasada**
            cursor.execute(f"""
                SELECT 
                    COALESCE(SUM(dmi.Subtotal), 0) as Capital_Total,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CONTADO' THEN dmi.Subtotal ELSE 0 END), 0) as Capital_Contado,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN dmi.Subtotal ELSE 0 END), 0) as Capital_Credito
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.Estado = 'Activa'
                    AND mi.ID_TipoMovimiento = 1
                    AND mi.ID_Empresa = %s
                    AND mi.ID_Factura_Venta IS NULL
                    {fecha_sql_extra}
            """, empresa_fecha_params)
            resultado_capital = cursor.fetchone() or {}
            capital_total = float(resultado_capital.get('Capital_Total') or 0.0)
            capital_contado = float(resultado_capital.get('Capital_Contado') or 0.0)
            capital_credito = float(resultado_capital.get('Capital_Credito') or 0.0)

            # Validar consistencia
            capital_total_calculado = capital_contado + capital_credito
            diferencia = abs(capital_total - capital_total_calculado)

            if diferencia > 0.01:
                capital_total = capital_total_calculado

            # ========== ESTADÍSTICAS PARA LOS FILTROS ==========
            # Obtener estadísticas por estado
            cursor.execute(f"""
                SELECT 
                    mi.Estado,
                    COUNT(DISTINCT mi.ID_Movimiento) as cantidad,
                    COALESCE(SUM(dmi.Subtotal), 0) as total_monto
                FROM movimientos_inventario mi
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_TipoMovimiento = 1
                    AND mi.ID_Empresa = %s
                    AND mi.ID_Factura_Venta IS NULL
                    {fecha_sql_extra}
                GROUP BY mi.Estado
            """, empresa_fecha_params)
            estadisticas_estado = cursor.fetchall()

            # Obtener estadísticas por tipo de compra
            cursor.execute(f"""
                SELECT 
                    mi.Tipo_Compra,
                    COUNT(DISTINCT mi.ID_Movimiento) as cantidad,
                    COALESCE(SUM(dmi.Subtotal), 0) as total_monto
                FROM movimientos_inventario mi
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_TipoMovimiento = 1
                    AND mi.Estado = 'Activa'
                    AND mi.ID_Empresa = %s
                    AND mi.ID_Factura_Venta IS NULL
                    {fecha_sql_extra}
                GROUP BY mi.Tipo_Compra
            """, empresa_fecha_params)
            estadisticas_tipo = cursor.fetchall()

            # ========== ESTADÍSTICAS COHERENTES CON KPIs (SOLO ACTIVAS PARA CONTADO/CRÉDITO) ==========
            activas_total = sum(int(e.get('cantidad') or 0) for e in estadisticas_estado if e.get('Estado') == 'Activa')
            anuladas_total = sum(int(e.get('cantidad') or 0) for e in estadisticas_estado if e.get('Estado') == 'Anulada')
            total_compras = activas_total + anuladas_total
            total_invertido_lista = sum(
                float(compra.get('Total_Compra') or 0)
                for compra in compras_procesadas
                if compra.get('Estado') == 'Activa'
            )
            total_productos_mostrados = sum(int(compra.get('Total_Productos') or 0) for compra in compras_procesadas)
            contado_activas = sum(int(t.get('cantidad') or 0) for t in estadisticas_tipo if t.get('Tipo_Compra') == 'CONTADO')
            credito_activas = sum(int(t.get('cantidad') or 0) for t in estadisticas_tipo if t.get('Tipo_Compra') == 'CREDITO')

            return render_template('admin/compras/compras_entradas.html',
                                 # Datos de la tabla
                                 compras=compras_procesadas,

                                 # Estadísticas de las compras (alineadas con capital_total/contado/crédito)
                                 total_compras=total_compras,
                                 total_invertido=total_invertido_lista,
                                 total_productos=total_productos_mostrados,
                                 compras_contado=contado_activas,
                                 compras_credito=credito_activas,
                                 compras_activas=activas_total,
                                 compras_anuladas=anuladas_total,

                                 # Resumen financiero (del rango filtrado o total general)
                                 capital_total=capital_total,
                                 capital_contado=capital_contado,
                                 capital_credito=capital_credito,

                                 # Filtros actuales
                                 fecha_filtro=fecha_desde,
                                 periodo_filtro=periodo_filtro,
                                 fecha_inicio_filtro=fecha_inicio_valor,
                                 fecha_fin_filtro=fecha_fin_valor,
                                 estado_filtro=estado_filtro,
                                 tipo_filtro=tipo_filtro,

                                 # Estadísticas para mostrar en los filtros
                                 estadisticas_estado=estadisticas_estado,
                                 estadisticas_tipo=estadisticas_tipo)

    except Exception:
        logger.exception("Error al cargar entradas de compras")
        flash('Error al cargar las entradas de compras.', 'danger')
        return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/compras/compras-entradas/crear', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-CREAR")
def admin_crear_compra():
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    def _error_response(mensaje, status_code=400):
        if is_ajax:
            return jsonify({'success': False, 'error': mensaje}), status_code
        flash(mensaje, 'danger')
        return redirect(url_for('admin.admin_crear_compra'))

    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:  
                cursor.execute(
                    "SELECT ID_Proveedor, Nombre FROM proveedores WHERE Estado = 'ACTIVO' AND ID_Empresa = %s ORDER BY Nombre",
                    (id_empresa,)
                )
                proveedores = cursor.fetchall()
                
                cursor.execute(
                    "SELECT ID_Bodega, Nombre FROM bodegas WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s ORDER BY Nombre",
                    (id_empresa,)
                )
                bodegas = cursor.fetchall()
                
                cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto ORDER BY Descripcion")
                categorias = cursor.fetchall()
                
                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY ID_MetodoPago")
                metodos_pago = cursor.fetchall()
                
                cursor.execute("""
                    SELECT 
                        p.ID_Producto, 
                        p.COD_Producto, 
                        p.Descripcion,
                        p.ID_Categoria, 
                        COALESCE(c.Descripcion, 'Sin categoría') as Categoria,
                        COALESCE(um.Descripcion, 'Unidad') as Unidad_Medida,
                        COALESCE(um.Abreviatura, 'und') as Simbolo_Medida,
                        COALESCE((
                            SELECT SUM(ib.Existencias) 
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Producto = p.ID_Producto
                              AND b.ID_Empresa = %s
                        ), 0) as Existencias
                    FROM productos p
                    LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE LOWER(p.Estado) = 'activo'
                      AND p.ID_Empresa = %s
                    GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.ID_Categoria, c.Descripcion, um.Descripcion, um.Abreviatura
                    ORDER BY c.Descripcion, p.Descripcion
                """, (id_empresa, id_empresa))
                productos = cursor.fetchall()
                
                return render_template('admin/compras/crear_compra.html',
                                    proveedores=proveedores,
                                    bodegas=bodegas,
                                    productos=productos,
                                    categorias=categorias,
                                    metodos_pago=metodos_pago)
        
        elif request.method == 'POST':
            id_usuario = current_user.id
            id_tipo_movimiento = 1
            n_factura_externa = (request.form.get('n_factura_externa') or '').strip() or None
            fecha = (request.form.get('fecha') or '').strip()
            id_proveedor_raw = (request.form.get('id_proveedor') or '').strip()
            tipo_compra = (request.form.get('tipo_compra') or 'CONTADO').strip().upper()
            if tipo_compra not in ('CONTADO', 'CREDITO'):
                tipo_compra = 'CONTADO'
            observacion = (request.form.get('observacion') or '').strip() or None
            id_bodega_raw = (request.form.get('id_bodega') or '').strip()
            fecha_vencimiento = (request.form.get('fecha_vencimiento') or '').strip() or None
            usar_pagos_avanzados = request.form.get('usar_pagos_avanzados', '0') == '1'

            try:
                descuento = max(0.0, round(float(request.form.get('descuento', '0') or 0), 2))
            except (ValueError, TypeError):
                descuento = 0.0
            
            # Validar campos obligatorios básicos
            if not all([id_tipo_movimiento, fecha, id_bodega_raw, id_usuario]):
                return _error_response('Todos los campos obligatorios deben ser completados.')

            if not _parse_fecha_ymd(fecha):
                return _error_response('La fecha de compra no tiene un formato válido (YYYY-MM-DD).')

            if fecha_vencimiento and not _parse_fecha_ymd(fecha_vencimiento):
                return _error_response('La fecha de vencimiento no tiene un formato válido (YYYY-MM-DD).')

            try:
                id_bodega = int(id_bodega_raw)
                if id_bodega <= 0:
                    raise ValueError()
            except (ValueError, TypeError):
                return _error_response('La bodega seleccionada no es válida.')

            id_proveedor = None
            if id_proveedor_raw:
                try:
                    id_proveedor = int(id_proveedor_raw)
                    if id_proveedor <= 0:
                        raise ValueError()
                except (ValueError, TypeError):
                    return _error_response('El proveedor seleccionado no es válido.')

            # Obtener y validar productos con zip seguro
            productos = []
            producto_ids = request.form.getlist('productos[]')
            cantidades = request.form.getlist('cantidades[]')
            costos_unitarios = request.form.getlist('costos_unitarios[]')
            
            for prod_id_raw, cant_raw, costo_raw in zip(producto_ids, cantidades, costos_unitarios):
                if prod_id_raw and cant_raw and costo_raw is not None and costo_raw != '':
                    try:
                        prod_id = int(prod_id_raw)
                        cantidad = round(float(cant_raw), 2)
                        costo_unitario = max(0.0, round(float(costo_raw), 2))
                    except (ValueError, TypeError):
                        continue
                    if prod_id <= 0 or cantidad <= 0:
                        continue
                    productos.append({
                        'id_producto': prod_id,
                        'cantidad': cantidad,
                        'costo_unitario': costo_unitario
                    })

            # Validar que haya al menos un producto válido después de filtrar cantidad <= 0
            if not productos:
                return _error_response('Debe agregar al menos un producto con cantidad mayor a cero.')
            
            # USAR TRANSACCIÓN CON COMMIT
            with get_db_cursor(commit=True) as cursor:
                # Verificar que la bodega pertenezca a la empresa
                cursor.execute(
                    "SELECT ID_Bodega FROM bodegas WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'",
                    (id_bodega, id_empresa)
                )
                if not cursor.fetchone():
                    return _error_response('La bodega seleccionada no existe o no pertenece a su empresa.')

                # Verificar que todos los productos existan, estén activos y pertenezcan a la empresa
                prod_ids_unicos = sorted({p['id_producto'] for p in productos})
                placeholders_prod = ','.join(['%s'] * len(prod_ids_unicos))
                cursor.execute(
                    f"""
                    SELECT ID_Producto
                    FROM productos
                    WHERE ID_Producto IN ({placeholders_prod})
                      AND ID_Empresa = %s
                      AND LOWER(Estado) = 'activo'
                    """,
                    tuple(prod_ids_unicos) + (id_empresa,)
                )
                prod_ids_validos = {int(r['ID_Producto']) for r in (cursor.fetchall() or [])}
                if len(prod_ids_validos) != len(prod_ids_unicos):
                    return _error_response('Uno o más productos seleccionados no existen, están inactivos o no pertenecen a su empresa.')

                # Calcular subtotal bruto y total neto de la compra tras descuento
                subtotal_bruto_compra = round(sum(
                    producto['cantidad'] * producto['costo_unitario'] 
                    for producto in productos
                ), 2)
                if descuento > subtotal_bruto_compra:
                    descuento = subtotal_bruto_compra
                total_compra = round(max(0.0, subtotal_bruto_compra - descuento), 2)

                if descuento > 0:
                    nota_desc = f"[DESCUENTO PROVEEDOR: -C${descuento:,.2f} | Subtotal Bruto: C${subtotal_bruto_compra:,.2f}]"
                    observacion = f"{observacion} | {nota_desc}".strip(" |") if observacion else nota_desc
                
                # Procesar métodos de pago
                metodos_pago_list = []
                total_pagado = 0.0
                monto_efectivo = 0.0
                
                if usar_pagos_avanzados:
                    metodos_ids = request.form.getlist('metodo_pago_id[]')
                    metodos_nombres = request.form.getlist('metodo_pago_nombre[]')
                    montos_pago = request.form.getlist('monto_pago[]')
                    referencias_pago = request.form.getlist('referencia_pago[]')
                    
                    for i, (mp_id_raw, monto_raw) in enumerate(zip(metodos_ids, montos_pago)):
                        if mp_id_raw and monto_raw:
                            try:
                                monto = float(monto_raw)
                                id_metodo = int(mp_id_raw)
                            except (ValueError, TypeError):
                                continue
                            if monto > 0:
                                cursor.execute("SELECT Nombre FROM metodos_pago WHERE ID_MetodoPago = %s", (id_metodo,))
                                mp_res = cursor.fetchone()
                                if not mp_res:
                                    return _error_response('Uno de los métodos de pago seleccionados no existe.')
                                nombre_metodo = (metodos_nombres[i] if i < len(metodos_nombres) and metodos_nombres[i] else mp_res['Nombre'])
                                referencia = referencias_pago[i].strip() if i < len(referencias_pago) else ''
                                metodos_pago_list.append({
                                    'id_metodo': id_metodo,
                                    'nombre': nombre_metodo,
                                    'monto': monto,
                                    'referencia': referencia
                                })
                                total_pagado += monto
                                if id_metodo == 1 or any(x in nombre_metodo.upper() for x in ['EFECTIVO', 'CASH']):
                                    monto_efectivo += monto
                else:
                    # Modo por defecto (Efectivo único o Crédito con abono)
                    if tipo_compra == 'CONTADO':
                        total_pagado = total_compra
                        metodos_pago_list.append({
                            'id_metodo': 1,
                            'nombre': 'Efectivo',
                            'monto': total_compra,
                            'referencia': ''
                        })
                        monto_efectivo = total_compra
                    else:
                        try:
                            abono_inicial = float(request.form.get('abono_inicial', 0) or 0)
                        except (ValueError, TypeError):
                            abono_inicial = 0.0
                        if abono_inicial < 0:
                            return _error_response('El abono inicial no puede ser negativo.')
                        
                        if abono_inicial > 0:
                            total_pagado = abono_inicial
                            metodos_pago_list.append({
                                'id_metodo': 1,
                                'nombre': 'Efectivo',
                                'monto': abono_inicial,
                                'referencia': ''
                            })
                            monto_efectivo = abono_inicial

                # Rechazar sobrepago que exceda el total neto de la compra
                if total_pagado > total_compra + 0.01:
                    return _error_response(
                        f'El total pagado (C${total_pagado:,.2f}) no puede superar el total neto de la compra (C${total_compra:,.2f}).'
                    )
                
                # Determinar saldo pendiente (CxP)
                total_pago_imputable = min(total_pagado, total_compra)
                saldo_pendiente = round(max(0.0, total_compra - total_pago_imputable), 2)

                # Requerir proveedor si la compra es a crédito o deja saldo pendiente
                if (tipo_compra == 'CREDITO' or saldo_pendiente > 0) and not id_proveedor:
                    return _error_response('Debe seleccionar un proveedor para compras a crédito o con saldo pendiente.')

                # Obtener y validar proveedor de la empresa si se proporcionó
                nombre_proveedor = "Proveedor General"
                if id_proveedor:
                    cursor.execute(
                        "SELECT Nombre FROM proveedores WHERE ID_Proveedor = %s AND ID_Empresa = %s",
                        (id_proveedor, id_empresa)
                    )
                    prov_info = cursor.fetchone()
                    if not prov_info:
                        return _error_response('El proveedor seleccionado no existe o no pertenece a su empresa.')
                    if prov_info.get('Nombre'):
                        nombre_proveedor = prov_info['Nombre']
                
                # Método de pago principal representativo para movimientos_inventario
                id_metodo_principal = metodos_pago_list[0]['id_metodo'] if metodos_pago_list else (1 if tipo_compra == 'CONTADO' else None)
                ref_principal = metodos_pago_list[0]['referencia'] if metodos_pago_list and metodos_pago_list[0]['referencia'] else None
                
                # Insertar movimiento principal (con soporte de Descuento)
                tiene_col_descuento = _asegurar_columna_descuento_movimientos_inventario(cursor)
                if tiene_col_descuento:
                    cursor.execute("""
                        INSERT INTO movimientos_inventario (
                            ID_TipoMovimiento, N_Factura_Externa, Fecha, ID_Proveedor, 
                            Tipo_Compra, ID_MetodoPago, Referencia_Pago, Observacion, ID_Empresa, ID_Bodega, 
                            ID_Usuario_Creacion, ID_Usuario_Modificacion, Estado, Descuento
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_tipo_movimiento,
                        n_factura_externa,
                        fecha,
                        id_proveedor,
                        tipo_compra,
                        id_metodo_principal,
                        ref_principal,
                        observacion,
                        id_empresa,
                        id_bodega,
                        id_usuario,
                        id_usuario,
                        'Activa',
                        descuento
                    ))
                else:
                    cursor.execute("""
                        INSERT INTO movimientos_inventario (
                            ID_TipoMovimiento, N_Factura_Externa, Fecha, ID_Proveedor, 
                            Tipo_Compra, ID_MetodoPago, Referencia_Pago, Observacion, ID_Empresa, ID_Bodega, 
                            ID_Usuario_Creacion, ID_Usuario_Modificacion, Estado
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_tipo_movimiento,
                        n_factura_externa,
                        fecha,
                        id_proveedor,
                        tipo_compra,
                        id_metodo_principal,
                        ref_principal,
                        observacion,
                        id_empresa,
                        id_bodega,
                        id_usuario,
                        id_usuario,
                        'Activa'
                    ))
                
                id_movimiento = cursor.lastrowid
                
                # Insertar detalles del movimiento de compra en Costo_Unitario (sin mezclar con precio de venta)
                factor_neto = (total_compra / subtotal_bruto_compra) if (subtotal_bruto_compra > 0 and descuento > 0) else 1.0
                acumulado_neto = 0.0
                indices_con_costo = [idx for idx, p in enumerate(productos) if (p['cantidad'] * p['costo_unitario']) > 0]
                ultimo_idx_con_costo = indices_con_costo[-1] if indices_con_costo else -1

                for idx, producto in enumerate(productos):
                    subtotal_bruto_item = round(producto['cantidad'] * producto['costo_unitario'], 2)
                    if descuento > 0 and subtotal_bruto_item > 0:
                        if idx == ultimo_idx_con_costo:
                            subtotal_neto_item = round(max(0.0, total_compra - acumulado_neto), 2)
                        else:
                            subtotal_neto_item = round(subtotal_bruto_item * factor_neto, 2)
                            acumulado_neto = round(acumulado_neto + subtotal_neto_item, 2)
                        costo_neto_unitario = round(subtotal_neto_item / producto['cantidad'], 4) if producto['cantidad'] > 0 else 0.0
                    else:
                        subtotal_neto_item = subtotal_bruto_item
                        costo_neto_unitario = producto['costo_unitario']
                    
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario (
                            ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, 
                            Precio_Unitario, Subtotal, ID_Usuario_Creacion
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_movimiento,
                        producto['id_producto'],
                        producto['cantidad'],
                        costo_neto_unitario,
                        0.00,
                        subtotal_neto_item,
                        id_usuario
                    ))
                    
                    # Actualizar inventario_bodega
                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                    """, (id_bodega, producto['id_producto'], producto['cantidad']))
                
                # SI QUEDÓ SALDO PENDIENTE, GENERAR CUENTA POR PAGAR
                if saldo_pendiente > 0 and id_proveedor:
                    if not fecha_vencimiento:
                        try:
                            fecha_compra = datetime.strptime(fecha, '%Y-%m-%d')
                        except Exception:
                            fecha_compra = datetime.today()
                        fecha_vencimiento = (fecha_compra + timedelta(days=30)).strftime('%Y-%m-%d')
                    
                    estado_cxp = 'Parcial' if total_pagado > 0 else 'Pendiente'
                    obs_cxp = observacion or ('Compra con pago parcial' if total_pagado > 0 else 'Compra a crédito')
                    
                    cursor.execute("""
                        INSERT INTO cuentas_por_pagar (
                            ID_Movimiento, Fecha, ID_Proveedor, Num_Documento, Observacion,
                            Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento, ID_Empresa,
                            Saldo_Pendiente, ID_Usuario_Creacion, Estado
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_movimiento,
                        fecha,
                        id_proveedor,
                        n_factura_externa or '',
                        obs_cxp,
                        fecha_vencimiento,
                        id_tipo_movimiento,
                        total_compra,
                        id_empresa,
                        saldo_pendiente,
                        id_usuario,
                        estado_cxp
                    ))
                    
                    id_cuenta_pagar = cursor.lastrowid
                    
                    # Registrar los pagos iniciales en pagos_cuentaspagar
                    for mp in metodos_pago_list:
                        cursor.execute("""
                            INSERT INTO pagos_cuentaspagar 
                            (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion, Estado)
                            VALUES (%s, NOW(), %s, %s, %s, %s, %s, 'Activo')
                        """, (
                            id_cuenta_pagar,
                            mp['monto'],
                            mp['id_metodo'],
                            mp['referencia'] or mp['nombre'],
                            'Abono inicial registrado al crear compra',
                            id_usuario
                        ))
                    
                    # Actualizar saldo adeudado al proveedor
                    cursor.execute("""
                        UPDATE proveedores 
                        SET Saldo_Pendiente = COALESCE(Saldo_Pendiente, 0) + %s
                        WHERE ID_Proveedor = %s AND ID_Empresa = %s
                    """, (saldo_pendiente, id_proveedor, id_empresa))
                    
                    # Auto-compensación aislada con SAVEPOINT para evitar escrituras parciales
                    try:
                        from helpers.cruce_cuentas import procesar_compensacion_vinculada
                        cursor.execute("SAVEPOINT cruce_compra")
                        res_cruce = procesar_compensacion_vinculada(
                            cursor,
                            id_proveedor=id_proveedor,
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            observacion=f"Compensación automática por Compra #{id_movimiento}",
                            id_cuenta_pagar=id_cuenta_pagar,
                            origen='COMPRA',
                            id_origen=id_movimiento,
                        )
                        cursor.execute("RELEASE SAVEPOINT cruce_compra")
                        if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                            flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                    except Exception:
                        try:
                            cursor.execute("ROLLBACK TO SAVEPOINT cruce_compra")
                            cursor.execute("RELEASE SAVEPOINT cruce_compra")
                        except Exception:
                            logger.exception("Error al revertir SAVEPOINT cruce_compra en compra #%s", id_movimiento)
                        logger.exception("Error en auto-compensación cruce en compra #%s", id_movimiento)
                
                # REGISTRAR SALIDAS EN CAJA FÍSICA SI HUBO PAGOS EN EFECTIVO
                if monto_efectivo > 0:
                    desc_caja = f"Pago Compra #{id_movimiento} ({tipo_compra}) - Proveedor: {nombre_proveedor} - Doc: {n_factura_externa or 'S/F'}"
                    cursor.execute("""
                        INSERT INTO caja_movimientos 
                        (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                        VALUES (NOW(), 'SALIDA', %s, %s, %s, %s, 'ACTIVO')
                    """, (
                        desc_caja,
                        monto_efectivo,
                        f"COMPRA-{id_movimiento}",
                        id_usuario
                    ))
                
                if is_ajax:
                    return jsonify({
                        'success': True,
                        'message': f'Compra #{id_movimiento} creada exitosamente',
                        'id_movimiento': id_movimiento,
                        'redirect_url': url_for('admin.admin_compras_entradas')
                    })
                
                flash('Compra creada exitosamente', 'success')
                return redirect(url_for('admin.admin_compras_entradas'))
                
    except Exception:
        logger.exception("Error al crear compra")
        if is_ajax:
            return jsonify({
                'success': False,
                'error': 'Ocurrió un error al registrar la compra.'
            }), 500
        flash('Error al registrar la compra.', 'danger')
        return redirect(url_for('admin.admin_crear_compra'))

@admin_bp.route('/compras/productos-por-categoria/<int:id_categoria>')
@admin_required
def obtener_productos_por_categoria_compra(id_categoria):
    """
    Obtiene productos filtrados por categoría y bodega usando inventario_bodega evitando duplicados
    """
    try:
        id_empresa = get_empresa_id()
        id_bodega = request.args.get('id_bodega', type=int)
        
        with get_db_cursor(commit=False) as cursor:
            nombre_bodega = None
            bodega_valida = False
            if id_bodega and id_bodega > 0:
                cursor.execute(
                    "SELECT Nombre FROM bodegas WHERE ID_Bodega = %s AND ID_Empresa = %s",
                    (id_bodega, id_empresa)
                )
                b_row = cursor.fetchone()
                if b_row:
                    nombre_bodega = b_row['Nombre']
                    bodega_valida = True

            if bodega_valida:
                join_bodega = "LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s"
                params = [id_bodega, id_empresa]
            else:
                join_bodega = """
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                    LEFT JOIN bodegas b_inv ON ib.ID_Bodega = b_inv.ID_Bodega AND b_inv.ID_Empresa = %s
                """
                params = [id_empresa, id_empresa]

            where_clauses = ["LOWER(p.Estado) = 'activo'", "p.ID_Empresa = %s"]
            if id_categoria != 0:
                where_clauses.append("p.ID_Categoria = %s")
                params.append(id_categoria)

            existencias_expr = (
                "COALESCE(SUM(ib.Existencias), 0)"
                if bodega_valida
                else "COALESCE(SUM(CASE WHEN b_inv.ID_Bodega IS NOT NULL THEN ib.Existencias ELSE 0 END), 0)"
            )

            query = f"""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto, 
                    p.Descripcion,
                    p.ID_Categoria,
                    COALESCE(c.Descripcion, 'Sin categoría') as Categoria,
                    COALESCE(um.Descripcion, 'Unidad') as Unidad_Medida,
                    COALESCE(um.Abreviatura, 'und') as Simbolo_Medida,
                    {existencias_expr} as Existencias
                FROM productos p
                LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                {join_bodega}
                WHERE {' AND '.join(where_clauses)}
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.ID_Categoria, c.Descripcion, um.Descripcion, um.Abreviatura
                ORDER BY c.Descripcion, p.Descripcion
            """
            cursor.execute(query, tuple(params))
            
            productos = cursor.fetchall()
            productos_list = [{
                'id': p['ID_Producto'],
                'codigo': p['COD_Producto'],
                'descripcion': p['Descripcion'],
                'existencias': float(p['Existencias']),
                'id_categoria': p['ID_Categoria'],
                'categoria': p['Categoria'],
                'unidad_medida': p['Unidad_Medida'],
                'simbolo_medida': p['Simbolo_Medida'] or 'und',
                'id_bodega': id_bodega if bodega_valida else None,
                'nombre_bodega': nombre_bodega
            } for p in productos]
            
            return jsonify(productos_list)
            
    except Exception:
        logger.exception("Error al obtener productos por categoría %s", id_categoria)
        return jsonify({'error': 'Error al obtener productos.'}), 500

@admin_bp.route('/compras/verificar-existencias/<int:id_producto>')
@admin_required
def verificar_existencias_producto(id_producto):
    """
    Verifica existencias de un producto en una bodega específica usando inventario_bodega
    """
    try:
        id_empresa = get_empresa_id()
        id_bodega = request.args.get('id_bodega', type=int)
        
        with get_db_cursor(commit=False) as cursor:
            nombre_bodega = None
            bodega_valida = False
            if id_bodega and id_bodega > 0:
                cursor.execute(
                    "SELECT Nombre FROM bodegas WHERE ID_Bodega = %s AND ID_Empresa = %s",
                    (id_bodega, id_empresa)
                )
                bodega_row = cursor.fetchone()
                if bodega_row:
                    nombre_bodega = bodega_row['Nombre']
                    bodega_valida = True

            if bodega_valida:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto,
                        p.Descripcion,
                        COALESCE(p.Precio_Mercado, 0) as Precio_Venta,
                        COALESCE(um.Descripcion, 'Unidad') as Unidad_Medida,
                        COALESCE(um.Abreviatura, 'und') as Simbolo_Medida,
                        COALESCE(SUM(ib.Existencias), 0) as Existencias
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto 
                        AND ib.ID_Bodega = %s
                    WHERE p.ID_Producto = %s 
                      AND p.ID_Empresa = %s
                      AND LOWER(p.Estado) = 'activo'
                    GROUP BY p.ID_Producto, p.Descripcion, p.Precio_Mercado, um.Descripcion, um.Abreviatura
                """, (id_bodega, id_producto, id_empresa))
            else:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto,
                        p.Descripcion,
                        COALESCE(p.Precio_Mercado, 0) as Precio_Venta,
                        COALESCE(um.Descripcion, 'Unidad') as Unidad_Medida,
                        COALESCE(um.Abreviatura, 'und') as Simbolo_Medida,
                        COALESCE((
                            SELECT SUM(ib.Existencias) 
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Producto = p.ID_Producto
                              AND b.ID_Empresa = %s
                        ), 0) as Existencias
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE p.ID_Producto = %s 
                      AND p.ID_Empresa = %s
                      AND LOWER(p.Estado) = 'activo'
                    GROUP BY p.ID_Producto, p.Descripcion, p.Precio_Mercado, um.Descripcion, um.Abreviatura
                """, (id_empresa, id_producto, id_empresa))
            
            producto = cursor.fetchone()
            
            if producto:
                return jsonify({
                    'id_producto': producto['ID_Producto'],
                    'descripcion': producto['Descripcion'],
                    'existencias': float(producto['Existencias']),
                    'precio_venta': float(producto['Precio_Venta']),
                    'unidad_medida': producto['Unidad_Medida'],
                    'simbolo_medida': producto['Simbolo_Medida'] or 'und',
                    'id_bodega': id_bodega if bodega_valida else None,
                    'nombre_bodega': nombre_bodega
                })
            else:
                return jsonify({'error': 'Producto no encontrado'}), 404
                
    except Exception:
        logger.exception("Error al verificar existencias del producto %s", id_producto)
        return jsonify({'error': 'Error al verificar existencias.'}), 500

@admin_bp.route('/compras/categorias-productos')
@admin_required
def obtener_categorias_productos_compra():
    """
    Obtiene todas las categorías de productos
    """
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto 
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()
            
            categorias_list = [{
                'id': c['ID_Categoria'],
                'descripcion': c['Descripcion']
            } for c in categorias]
            
            return jsonify(categorias_list)
            
    except Exception:
        logger.exception("Error al obtener categorías de productos")
        return jsonify({'error': 'Error al obtener categorías.'}), 500

@admin_bp.route('/compras/compras-entradas/anular/<int:id_movimiento>', methods=['GET', 'POST'])
@admin_bp.route('/compras/anular/<int:id_movimiento>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-ANULAR")
def admin_anular_compra(id_movimiento):
    """Anular una compra existente - REVIERTE INVENTARIO, CAJA Y CUENTAS POR PAGAR"""
    
    id_empresa = get_empresa_id()
    is_ajax = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest' or
        request.is_json or
        'application/json' in request.headers.get('Accept', '') or
        'application/json' in request.headers.get('Content-Type', '')
    )
    
    # Si es GET, mostrar información de la compra
    if request.method == 'GET':
        try:
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT 
                        mi.ID_Movimiento,
                        mi.N_Factura_Externa,
                        mi.Fecha,
                        mi.Tipo_Compra,
                        mi.Estado,
                        mi.ID_Bodega,
                        mi.ID_Proveedor,
                        p.Nombre as Proveedor,
                        b.Nombre as Bodega,
                        COALESCE((
                            SELECT COUNT(*) 
                            FROM detalle_movimientos_inventario 
                            WHERE ID_Movimiento = mi.ID_Movimiento
                        ), 0) as Total_Productos,
                        COALESCE((
                            SELECT SUM(COALESCE(Subtotal, 0))
                            FROM detalle_movimientos_inventario 
                            WHERE ID_Movimiento = mi.ID_Movimiento
                        ), 0) as Total_Compra
                    FROM movimientos_inventario mi
                    LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                    LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                    WHERE mi.ID_Movimiento = %s
                      AND mi.ID_TipoMovimiento = 1
                      AND mi.ID_Empresa = %s
                """, (id_movimiento, id_empresa))
                
                compra = cursor.fetchone()
                
                if not compra:
                    return jsonify({'success': False, 'error': 'Compra no encontrada'}), 404
                
                if compra['Estado'] != 'Activa':
                    estado_texto = "anulada" if compra['Estado'] == 'Anulada' else compra['Estado'].lower()
                    return jsonify({'success': False, 'error': f'La compra #{id_movimiento} ya está {estado_texto}'}), 400
                
                carga_completa = request.args.get('completa', '0') == '1'
                total_compra = float(compra['Total_Compra'] or 0)
                
                # Agrupar por producto para sumar filas repetidas (ej. compra + bonificación/regalía)
                cursor.execute("""
                    SELECT 
                        dmi.ID_Producto,
                        SUM(dmi.Cantidad) as Cantidad_Total,
                        p.Descripcion,
                        COALESCE(ib.Existencias, 0) as Existencias
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                    LEFT JOIN inventario_bodega ib ON ib.ID_Producto = dmi.ID_Producto AND ib.ID_Bodega = %s
                    WHERE dmi.ID_Movimiento = %s
                    GROUP BY dmi.ID_Producto, p.Descripcion, ib.Existencias
                """, (compra['ID_Bodega'], id_movimiento))
                
                productos_stock = cursor.fetchall()
                stock_suficiente = True
                productos_sin_stock = []
                cantidad_total_por_producto = {}
                
                for ps in productos_stock:
                    existencias = float(ps['Existencias'] or 0)
                    cantidad_a_retirar = float(ps['Cantidad_Total'] or 0)
                    cantidad_total_por_producto[ps['ID_Producto']] = cantidad_a_retirar
                    if existencias < cantidad_a_retirar:
                        stock_suficiente = False
                        productos_sin_stock.append({
                            'producto': ps['Descripcion'],
                            'existencias': existencias,
                            'necesita': cantidad_a_retirar
                        })
                
                # Verificar cuenta por pagar asociada estrictamente por ID_Movimiento
                cursor.execute("""
                    SELECT ID_Cuenta, Saldo_Pendiente, Estado 
                    FROM cuentas_por_pagar 
                    WHERE ID_Movimiento = %s
                      AND ID_Empresa = %s
                      AND Estado != 'Anulada'
                """, (id_movimiento, id_empresa))
                cxp_rows_get = cursor.fetchall() or []
                tiene_cxp = len(cxp_rows_get) > 0 or (compra['Tipo_Compra'] == 'CREDITO')
                saldo_cxp = sum(float(r['Saldo_Pendiente'] or 0) for r in cxp_rows_get)
                if not cxp_rows_get and compra['Tipo_Compra'] == 'CREDITO':
                    saldo_cxp = total_compra

                cxp_activas_ids_get = [r['ID_Cuenta'] for r in cxp_rows_get]
                analisis_pagos = _analizar_pagos_cxp_compra(
                    cursor, id_movimiento, id_empresa, cxp_activas_ids_get, compra.get('ID_Proveedor')
                )
                id_cuenta_principal = cxp_activas_ids_get[0] if cxp_activas_ids_get else None
                
                datos_respuesta = {
                    'success': True,
                    'compra': {
                        'id': compra['ID_Movimiento'],
                        'factura': compra['N_Factura_Externa'] or 'Sin factura',
                        'tipo_compra': compra['Tipo_Compra'],
                        'fecha': compra['Fecha'].strftime('%d/%m/%Y') if compra['Fecha'] else 'N/A',
                        'total_compra': total_compra,
                        'total_formateado': f"C${total_compra:,.2f}",
                        'proveedor': compra['Proveedor'] or 'Proveedor General',
                        'bodega': compra['Bodega'] or 'N/A',
                        'id_bodega': compra['ID_Bodega'],
                        'estado': compra['Estado'],
                        'total_productos': compra['Total_Productos'] or 0,
                        'carga_completa': carga_completa,
                        'stock_suficiente': stock_suficiente,
                        'productos_sin_stock': productos_sin_stock,
                        'tiene_cuenta_pagar': tiene_cxp,
                        'id_cuenta_pagar': id_cuenta_principal,
                        'url_historial_pagos_cxp': url_for('admin.historial_pagos_cuenta', id_cuenta=id_cuenta_principal) if id_cuenta_principal else url_for('admin.admin_cuentas_por_pagar'),
                        'url_cruce_cuentas': url_for('admin.admin_cruce_cuentas'),
                        'saldo_cuenta_pagar': saldo_cxp,
                        'saldo_pendiente': saldo_cxp,
                        'puede_anular_por_pagos': analisis_pagos['puede_anular_directo'],
                        'abonos_iniciales': analisis_pagos['abonos_iniciales'],
                        'cruce_automatico': analisis_pagos['cruce_automatico'],
                        'pagos_bloqueantes': analisis_pagos['pagos_bloqueantes'],
                    }
                }
                
                if carga_completa:
                    cursor.execute("""
                        SELECT 
                            dmi.ID_Producto,
                            p.COD_Producto,
                            p.Descripcion,
                            COALESCE(um.Abreviatura, um.Descripcion, 'und') as Unidad_Medida,
                            dmi.Cantidad,
                            dmi.Costo_Unitario,
                            dmi.Subtotal,
                            COALESCE(ib.Existencias, 0) as Existencias
                        FROM detalle_movimientos_inventario dmi
                        INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                        LEFT JOIN inventario_bodega ib ON ib.ID_Producto = dmi.ID_Producto AND ib.ID_Bodega = %s
                        WHERE dmi.ID_Movimiento = %s
                        ORDER BY p.Descripcion
                    """, (compra['ID_Bodega'], id_movimiento))
                    
                    productos = cursor.fetchall()
                    
                    if productos:
                        productos_formateados = []
                        total_cantidad = 0
                        
                        for producto in productos:
                            cantidad = float(producto['Cantidad'] or 0)
                            existencias = float(producto['Existencias'] or 0)
                            req_total_prod = cantidad_total_por_producto.get(producto['ID_Producto'], cantidad)
                            
                            productos_formateados.append({
                                'codigo': producto['COD_Producto'],
                                'descripcion': producto['Descripcion'],
                                'unidad': producto['Unidad_Medida'],
                                'cantidad': cantidad,
                                'costo_unitario': float(producto['Costo_Unitario'] or 0),
                                'subtotal': float(producto['Subtotal'] or 0),
                                'existencias': existencias,
                                'suficiente_stock': existencias >= req_total_prod
                            })
                            total_cantidad += cantidad
                        
                        datos_respuesta['compra']['productos'] = productos_formateados
                        datos_respuesta['compra']['total_cantidad'] = total_cantidad
                        datos_respuesta['compra']['stock_suficiente'] = stock_suficiente and all(p['suficiente_stock'] for p in productos_formateados)
                
                return jsonify(datos_respuesta)
                
        except Exception:
            logger.exception("Error en GET anular compra %s", id_movimiento)
            return jsonify({'success': False, 'error': 'Error al obtener los datos de la compra.'}), 500
    
    # Si es POST, procesar la anulación CON REVERSIÓN DE INVENTARIO
    elif request.method == 'POST':
        try:
            id_usuario = current_user.id
            
            data_json = request.get_json(silent=True) if request.is_json else {}
            if not isinstance(data_json, dict):
                data_json = {}
                
            motivo_anulacion = (data_json.get('motivo_anulacion') or '').strip()
            if not motivo_anulacion:
                motivo_anulacion = (request.form.get('motivo_anulacion') or '').strip()
            
            if not motivo_anulacion:
                motivo_anulacion = f"Compra anulada por usuario ID {id_usuario}"
            
            # TRANSACCIÓN COMPLETA - Modifica inventario_bodega, cuentas por pagar y caja
            with get_db_cursor(commit=True) as cursor:
                # 1. Verificar que el movimiento existe, pertenece a la empresa y está activo
                cursor.execute("""
                    SELECT 
                        mi.ID_Movimiento,
                        mi.Estado,
                        mi.N_Factura_Externa,
                        mi.Observacion,
                        mi.ID_Bodega,
                        mi.Tipo_Compra,
                        mi.ID_Proveedor,
                        COALESCE((
                            SELECT SUM(Subtotal) 
                            FROM detalle_movimientos_inventario 
                            WHERE ID_Movimiento = mi.ID_Movimiento
                        ), 0) as Total_Compra
                    FROM movimientos_inventario mi
                    WHERE mi.ID_Movimiento = %s
                      AND mi.ID_TipoMovimiento = 1
                      AND mi.ID_Empresa = %s
                    FOR UPDATE
                """, (id_movimiento, id_empresa))
                
                movimiento = cursor.fetchone()
                
                if not movimiento:
                    raise _CompraValidationError('Compra no encontrada o no pertenece a su empresa.')
                
                if movimiento['Estado'] != 'Activa':
                    raise _CompraValidationError(f'La compra ya está {movimiento["Estado"].lower()}.')
                
                n_factura_externa = movimiento['N_Factura_Externa']
                total_compra = float(movimiento['Total_Compra'] or 0)
                id_bodega = movimiento['ID_Bodega']
                id_proveedor = movimiento['ID_Proveedor']

                # 1.1 Bloquear CxP estrictamente por ID_Movimiento y analizar pagos/abonos/cruces ACTIVOS
                cursor.execute("""
                    SELECT ID_Cuenta, Saldo_Pendiente, Monto_Movimiento, Estado, ID_Proveedor 
                    FROM cuentas_por_pagar 
                    WHERE ID_Movimiento = %s
                      AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_movimiento, id_empresa))
                cuentas_pagar = cursor.fetchall() or []

                cxp_activas_ids = [cp['ID_Cuenta'] for cp in cuentas_pagar if cp['Estado'] != 'Anulada']
                analisis_pagos_post = _analizar_pagos_cxp_compra(
                    cursor, id_movimiento, id_empresa, cxp_activas_ids, id_proveedor
                )

                if analisis_pagos_post['pagos_bloqueantes']:
                    n_bloq = len(analisis_pagos_post['pagos_bloqueantes'])
                    tiene_cruce_bloq = any(p.get('es_cruce') for p in analisis_pagos_post['pagos_bloqueantes'])
                    modulo_guia = 'Cruce de Cuentas / Cuentas por Pagar' if tiene_cruce_bloq else 'Cuentas por Pagar'
                    raise _CompraValidationError(
                        f'No se puede anular la compra porque su cuenta por pagar tiene {n_bloq} pago(s) o cruce(s) activo(s) posteriores. '
                        f'Anule primero esos registros con trazabilidad desde {modulo_guia} y luego anule la compra.'
                    )

                revertir_cruce_raw = data_json.get('revertir_cruce_automatico')
                if revertir_cruce_raw is None:
                    revertir_cruce_raw = request.form.get('revertir_cruce_automatico')
                revertir_cruce_ok = str(revertir_cruce_raw or '').strip().lower() in ('1', 'true', 'yes', 'on')

                cruce_auto_info = analisis_pagos_post['cruce_automatico']
                if cruce_auto_info and not revertir_cruce_ok:
                    raise _CompraValidationError(
                        'Esta compra generó un Cruce de Cuentas automático con el cliente vinculado. '
                        'Debe confirmar la reversión del cruce en el modal o anularlo primero desde el módulo de Cruce de Cuentas.'
                    )
                
                # 2. Obtener los detalles de la compra (productos y cantidades)
                cursor.execute("""
                    SELECT 
                        dmi.ID_Producto,
                        dmi.Cantidad,
                        dmi.Costo_Unitario,
                        dmi.Subtotal,
                        p.Descripcion
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                    WHERE dmi.ID_Movimiento = %s
                """, (id_movimiento,))
                
                detalles = cursor.fetchall()
                
                if not detalles:
                    raise _CompraValidationError('No se encontraron productos en esta compra.')
                
                # 3. REVERTIR EL INVENTARIO - ACTUALIZAR Existencias en inventario_bodega
                productos_actualizados = []
                tiene_auditoria = False
                try:
                    cursor.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = 'auditoria_inventario' LIMIT 1")
                    tiene_auditoria = cursor.fetchone() is not None
                except Exception:
                    tiene_auditoria = False
                
                for detalle in detalles:
                    id_producto = detalle['ID_Producto']
                    cantidad = float(detalle['Cantidad'])
                    nombre_producto = detalle['Descripcion']
                    
                    cursor.execute("""
                        SELECT Existencias 
                        FROM inventario_bodega 
                        WHERE ID_Producto = %s AND ID_Bodega = %s
                        FOR UPDATE
                    """, (id_producto, id_bodega))
                    
                    inventario = cursor.fetchone()
                    
                    if not inventario:
                        raise _CompraValidationError(
                            f"No se puede anular la compra. El producto '{nombre_producto}' "
                            f"no tiene registro de inventario en la bodega #{id_bodega}. "
                            f"Debe tener existencias para poder retirar {cantidad} unidades."
                        )
                    existencias_actuales = float(inventario['Existencias'])
                    nuevas_existencias = existencias_actuales - cantidad
                    
                    if nuevas_existencias < 0:
                        raise _CompraValidationError(
                            f"⚠️ Existencias insuficientes para anular la compra.\n"
                            f"Producto: {nombre_producto}\n"
                            f"Existencias actuales en bodega: {existencias_actuales}\n"
                            f"Cantidad a retirar (por la anulación): {cantidad}\n"
                            f"Resultaría en existencias negativas: {nuevas_existencias}\n\n"
                            f"Sugerencia: Revise si este producto ya fue vendido o trasladado."
                        )
                    
                    cursor.execute("""
                        UPDATE inventario_bodega 
                        SET Existencias = %s
                        WHERE ID_Producto = %s AND ID_Bodega = %s
                    """, (nuevas_existencias, id_producto, id_bodega))
                    
                    productos_actualizados.append({
                        'producto': nombre_producto,
                        'existencias_anteriores': existencias_actuales,
                        'cantidad_retirada': cantidad,
                        'existencias_nuevas': nuevas_existencias
                    })
                    
                    if tiene_auditoria:
                        try:
                            cursor.execute("""
                                INSERT INTO auditoria_inventario 
                                (ID_Producto, ID_Bodega, Tipo_Movimiento, Cantidad, Existencias_Anterior, Existencias_Nueva, 
                                 Referencia, ID_Usuario, Fecha_Movimiento)
                                VALUES (%s, %s, 'ANULACION_COMPRA', %s, %s, %s, %s, %s, NOW())
                            """, (id_producto, id_bodega, -cantidad, existencias_actuales, nuevas_existencias, 
                                  f"Anulación compra #{id_movimiento}", id_usuario))
                        except Exception:
                            logger.warning("No se pudo registrar auditoría de inventario para compra #%s", id_movimiento)
                
                # 4. Revertir cruce automático y/o abonos iniciales de esta compra (anulación lógica, cero DELETE)
                cruce_revertido_res = None
                abonos_iniciales_anulados = []
                notas_trazabilidad = []

                if cruce_auto_info:
                    motivo_cruce = f"Reversión automática por anulación de Compra #{id_movimiento}: {motivo_anulacion}"
                    if cruce_auto_info.get('id_cruce'):
                        cruce_revertido_res = anular_cruce_cuentas(
                            cursor=cursor,
                            id_cruce=cruce_auto_info['id_cruce'],
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            motivo=motivo_cruce,
                        )
                    else:
                        cruce_revertido_res = anular_cruce_historico(
                            cursor=cursor,
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            motivo=motivo_cruce,
                            id_cliente=cruce_auto_info.get('id_cliente'),
                            id_proveedor=id_proveedor,
                            id_movimiento_compra=id_movimiento,
                            cxp_ids_filtro=cxp_activas_ids,
                        )
                    notas_trazabilidad.append(
                        f"CRUCE DE CUENTAS #{cruce_revertido_res['id_cruce']} REVERTIDO: "
                        f"C${cruce_revertido_res['monto_revertido']:,.2f} "
                        f"(Cliente {cruce_revertido_res['cliente_nombre']}: saldo actual C${cruce_revertido_res['nuevo_saldo_cliente']:,.2f})"
                    )

                if analisis_pagos_post['abonos_iniciales']:
                    motivo_abono = f"Anulación de Compra #{id_movimiento}: {motivo_anulacion}"[:500]
                    for ab_ini in analisis_pagos_post['abonos_iniciales']:
                        cursor.execute(
                            """
                            UPDATE pagos_cuentaspagar
                            SET Estado = 'Anulado',
                                Fecha_Anulacion = NOW(),
                                ID_Usuario_Anula = %s,
                                Motivo_Anulacion = %s
                            WHERE ID_Pago = %s AND COALESCE(Estado, 'Activo') = 'Activo'
                            """,
                            (id_usuario, motivo_abono, ab_ini['id_pago']),
                        )
                        abonos_iniciales_anulados.append(ab_ini)
                    total_ab_ini = sum(a['monto'] for a in abonos_iniciales_anulados)
                    notas_trazabilidad.append(
                        f"ABONO INICIAL ANULADO LÓGICAMENTE: {len(abonos_iniciales_anulados)} registro(s) por C${total_ab_ini:,.2f}"
                    )

                # Re-leer cuentas_por_pagar después de revertir cruce/abonos para reflejar saldo exacto antes de anularla
                if cruce_revertido_res or abonos_iniciales_anulados:
                    cursor.execute("""
                        SELECT ID_Cuenta, Saldo_Pendiente, Monto_Movimiento, Estado, ID_Proveedor 
                        FROM cuentas_por_pagar 
                        WHERE ID_Movimiento = %s
                          AND ID_Empresa = %s
                        FOR UPDATE
                    """, (id_movimiento, id_empresa))
                    cuentas_pagar = cursor.fetchall() or []

                # Actualizar observación con el motivo de anulación, trazabilidad financiera y detalle de inventario
                resumen_inventario = "\n".join([
                    f"  • {p['producto']}: se retiraron {p['cantidad_retirada']} unidades (existencias: {p['existencias_anteriores']} → {p['existencias_nuevas']})"
                    for p in productos_actualizados
                ])
                bloque_traza_str = ("\n" + "\n".join(notas_trazabilidad)) if notas_trazabilidad else ""
                
                nueva_observacion = (
                    f"{movimiento['Observacion'] or ''}\n"
                    f"{'='*60}\n"
                    f"[ANULACIÓN] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"Usuario: {id_usuario}\n"
                    f"Motivo: {motivo_anulacion}{bloque_traza_str}\n"
                    f"INVENTARIO MODIFICADO (productos retirados):\n"
                    f"{resumen_inventario}\n"
                    f"{'='*60}"
                )
                
                if len(nueva_observacion) > 65535:
                    nueva_observacion = nueva_observacion[:65530] + "..."
                
                # 5. Cambiar el estado a 'Anulada'
                cursor.execute("""
                    UPDATE movimientos_inventario 
                    SET Estado = 'Anulada',
                        ID_Usuario_Modificacion = %s,
                        Fecha_Modificacion = NOW(),
                        Observacion = %s
                    WHERE ID_Movimiento = %s AND ID_Empresa = %s
                """, (id_usuario, nueva_observacion, id_movimiento, id_empresa))
                
                # 5.1 Revertir cuentas por pagar asociadas (enlazadas estrictamente por ID_Movimiento)
                total_saldo_descontado = 0.0
                id_prov_afectado = id_proveedor

                for cp in cuentas_pagar:
                    if not id_prov_afectado and cp.get('ID_Proveedor'):
                        id_prov_afectado = cp['ID_Proveedor']
                    
                    if cp['Estado'] != 'Anulada':
                        saldo_item = float(cp.get('Saldo_Pendiente') or 0.0)
                        total_saldo_descontado += saldo_item
                        
                        cursor.execute("""
                            UPDATE cuentas_por_pagar 
                            SET Estado = 'Anulada',
                                Saldo_Pendiente = 0,
                                Observacion = CONCAT(COALESCE(Observacion, ''), '\n[ANULADA por anulación de Compra #%s]')
                            WHERE ID_Cuenta = %s AND ID_Empresa = %s
                        """, (id_movimiento, cp['ID_Cuenta'], id_empresa))

                if not cuentas_pagar and movimiento.get('Tipo_Compra') == 'CREDITO' and total_compra > 0:
                    total_saldo_descontado = total_compra

                # Descontar del saldo pendiente del proveedor y sincronizar con exactitud
                saldo_proveedor_actualizado = None
                if id_prov_afectado:
                    if total_saldo_descontado > 0:
                        cursor.execute("""
                            UPDATE proveedores 
                            SET Saldo_Pendiente = GREATEST(0, COALESCE(Saldo_Pendiente, 0) - %s)
                            WHERE ID_Proveedor = %s AND ID_Empresa = %s
                        """, (total_saldo_descontado, id_prov_afectado, id_empresa))

                    cursor.execute("""
                        SELECT COALESCE(SUM(Saldo_Pendiente), 0) as Saldo_Real
                        FROM cuentas_por_pagar
                        WHERE ID_Proveedor = %s
                          AND ID_Empresa = %s
                          AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
                    """, (id_prov_afectado, id_empresa))
                    row_real = cursor.fetchone()
                    if row_real is not None:
                        saldo_real_calc = float(row_real['Saldo_Real'] or 0.0)
                        cursor.execute("""
                            UPDATE proveedores 
                            SET Saldo_Pendiente = %s
                            WHERE ID_Proveedor = %s AND ID_Empresa = %s
                        """, (saldo_real_calc, id_prov_afectado, id_empresa))
                        saldo_proveedor_actualizado = saldo_real_calc
                    else:
                        cursor.execute(
                            "SELECT Saldo_Pendiente FROM proveedores WHERE ID_Proveedor = %s AND ID_Empresa = %s",
                            (id_prov_afectado, id_empresa)
                        )
                        row_p = cursor.fetchone()
                        if row_p:
                            saldo_proveedor_actualizado = float(row_p['Saldo_Pendiente'] or 0.0)
                
                # 5.2 Anular salida en caja_movimientos si existía un registro activo de esta compra
                cursor.execute("""
                    UPDATE caja_movimientos 
                    SET Estado = 'ANULADO',
                        Fecha_Anulacion = NOW(),
                        ID_Usuario_Anula = %s,
                        Comentario_Ajuste = %s
                    WHERE Referencia_Documento = %s AND Estado = 'ACTIVO'
                """, (id_usuario, f"Anulación de compra #{id_movimiento}", f"COMPRA-{id_movimiento}"))
                
                # 6. Mensaje de éxito DETALLADO (escapando todos los valores dinámicos para prevenir XSS)
                resumen_html = "<br>".join([
                    f"• {escape(p['producto'])}: {p['cantidad_retirada']} unidades (existencias: {p['existencias_anteriores']} → {p['existencias_nuevas']})"
                    for p in productos_actualizados
                ])
                
                detalle_saldo_prov = ""
                if total_saldo_descontado > 0:
                    detalle_saldo_prov = f"• Saldo descontado a proveedor: <strong>C${total_saldo_descontado:,.2f}</strong><br>"
                if saldo_proveedor_actualizado is not None:
                    detalle_saldo_prov += f"• Saldo pendiente actual del proveedor: <strong>C${saldo_proveedor_actualizado:,.2f}</strong><br>"

                mensaje = Markup(
                    f"✅ <strong>Compra anulada exitosamente</strong><br>"
                    f"• Número de compra: #{id_movimiento}<br>"
                    f"• Factura: {escape(n_factura_externa or 'N/A')}<br>"
                    f"• Total compra: C${total_compra:,.2f}<br>"
                    f"{detalle_saldo_prov}"
                    f"• Productos retirados del inventario: {len(detalles)}<br>"
                    f"• Motivo: {escape(motivo_anulacion[:100])}<br><br>"
                    f"<strong>📦 Detalle de inventario actualizado (tabla inventario_bodega):</strong><br>"
                    f"{resumen_html}<br>"
                    f"<span class='text-success'>✓ Se ha actualizado correctamente el campo Existencias en inventario_bodega</span>"
                )
                
                flash(mensaje, 'success')
                
                if is_ajax:
                    return jsonify({
                        'success': True,
                        'message': f'Compra #{id_movimiento} anulada exitosamente.',
                        'id_movimiento': id_movimiento,
                        'saldo_descontado_proveedor': total_saldo_descontado,
                        'saldo_proveedor_actualizado': saldo_proveedor_actualizado,
                        'cruce_revertido': cruce_revertido_res,
                        'abonos_iniciales_anulados': abonos_iniciales_anulados,
                    })
            
            return redirect(url_for('admin.admin_compras_entradas'))
            
        except (_CompraValidationError, CruceValidationError) as ve:
            if is_ajax:
                return jsonify({'success': False, 'error': str(ve)}), 400
            flash(f'❌ {str(ve)}', 'danger')
            return redirect(url_for('admin.admin_compras_entradas'))
        except Exception:
            logger.exception("Error al anular compra #%s", id_movimiento)
            if is_ajax:
                return jsonify({
                    'success': False,
                    'error': 'Ocurrió un error interno al anular la compra.'
                }), 500
            flash('❌ Ocurrió un error al anular la compra.', 'danger')
            return redirect(url_for('admin.admin_compras_entradas'))

@admin_bp.route('/admin/compras/detalle-completo/<int:id_movimiento>', methods=['GET'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-DETALLE-COMPLETO")
def admin_detalle_compra_completo(id_movimiento):
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            tiene_col_descuento = _asegurar_columna_descuento_movimientos_inventario(cursor)
            campo_descuento = "COALESCE(mi.Descuento, 0) as Descuento," if tiene_col_descuento else "0 as Descuento,"
            # 1. Obtener información general del movimiento de compra
            cursor.execute(f"""
                SELECT 
                    mi.ID_Movimiento,
                    DATE_FORMAT(mi.Fecha, '%d/%m/%Y') as Fecha_Formateada,
                    mi.Fecha as Fecha_Original,
                    mi.N_Factura_Externa,
                    mi.Observacion,
                    {campo_descuento}
                    mi.ID_Usuario_Creacion,
                    mi.ID_Usuario_Modificacion,
                    mi.Fecha_Creacion,
                    mi.Fecha_Modificacion,
                    mi.Estado as Estado_Movimiento,
                    mi.Tipo_Compra,
                    mi.ID_MetodoPago,
                    mp.Nombre as Metodo_Pago,
                    mi.Referencia_Pago,
                    mi.ID_Bodega,
                    mi.ID_Proveedor,
                    -- Datos del proveedor
                    p.Nombre as Proveedor,
                    p.RUC_CEDULA as RUC_Proveedor,
                    p.Direccion as Direccion_Proveedor,
                    p.Telefono as Telefono_Proveedor,
                    -- Datos de la bodega
                    b.Nombre as Bodega,
                    b.Ubicacion as Direccion_Bodega,
                    -- Datos de usuarios
                    u.NombreUsuario as Usuario_Creacion,
                    u_mod.NombreUsuario as Usuario_Modificacion,
                    -- Datos de la empresa
                    e.Nombre_Empresa,
                    e.RUC as RUC_Empresa,
                    e.Direccion as Direccion_Empresa,
                    e.Telefono as Telefono_Empresa,
                    -- Formatear tipo de compra
                    CASE 
                        WHEN UPPER(mi.Tipo_Compra) = 'CREDITO' THEN 'CRÉDITO'
                        ELSE 'CONTADO'
                    END as Tipo_Compra_Formateado,
                    -- Estado formateado
                    UPPER(mi.Estado) as Estado_Formateado,
                    -- Calcular total de la compra
                    COALESCE(
                        (SELECT SUM(Subtotal) 
                         FROM detalle_movimientos_inventario 
                         WHERE ID_Movimiento = mi.ID_Movimiento), 
                        0
                    ) as Total_Compra,
                    -- Total de productos
                    COALESCE(
                        (SELECT COUNT(*) 
                         FROM detalle_movimientos_inventario 
                         WHERE ID_Movimiento = mi.ID_Movimiento), 
                        0
                    ) as Total_Productos
                FROM movimientos_inventario mi
                LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                LEFT JOIN metodos_pago mp ON mi.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN usuarios u_mod ON mi.ID_Usuario_Modificacion = u_mod.ID_Usuario
                LEFT JOIN empresa e ON mi.ID_Empresa = e.ID_Empresa
                WHERE mi.ID_Movimiento = %s 
                  AND mi.ID_TipoMovimiento = 1
                  AND mi.ID_Empresa = %s
                LIMIT 1
            """, (id_movimiento, id_empresa))
            
            movimiento = cursor.fetchone()
            
            if not movimiento:
                flash('Compra no encontrada o no pertenece a su empresa.', 'danger')
                return redirect(url_for('admin.admin_compras_entradas'))
            
            # 2. Obtener detalles de los productos comprados (únicamente Costo_Unitario de compra)
            cursor.execute("""
                SELECT 
                    dmi.ID_Detalle_Movimiento,
                    dmi.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion as Producto_Desc,
                    COALESCE(ib.Existencias, 0) as Existencias_Actuales,
                    dmi.Cantidad,
                    dmi.Costo_Unitario,
                    dmi.Subtotal,
                    um.Descripcion as Unidad_Medida,
                    um.Abreviatura as Simbolo_Medida
                FROM detalle_movimientos_inventario dmi
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN inventario_bodega ib ON dmi.ID_Producto = ib.ID_Producto 
                    AND ib.ID_Bodega = %s
                WHERE dmi.ID_Movimiento = %s
                ORDER BY dmi.ID_Detalle_Movimiento
            """, (movimiento['ID_Bodega'], id_movimiento))
            
            detalles = cursor.fetchall()
            
            # 3. Obtener información de cuenta por pagar
            cursor.execute("""
                SELECT 
                    ID_Cuenta,
                    Fecha_Vencimiento,
                    Monto_Movimiento,
                    Saldo_Pendiente,
                    Estado
                FROM cuentas_por_pagar 
                WHERE ID_Movimiento = %s AND ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            
            cuenta_por_pagar = cursor.fetchone()
            
            # 4. Calcular totales (Subtotal Bruto, Descuento y Total Neto)
            total_productos = len(detalles)
            total_cantidad = sum([float(detalle['Cantidad'] or 0) for detalle in detalles]) if detalles else 0
            descuento_compra = float(movimiento.get('Descuento') or 0)
            total_compra_neto = float(movimiento['Total_Compra'] or 0)
            subtotal_bruto = round(total_compra_neto + descuento_compra, 2)
            
            # 5. Calcular estadísticas de pago, historial de pagos CxP y formateo seguro de fechas
            total_pagado = 0.0
            saldo_pendiente_compra = 0.0
            cuenta_vencida = False
            fecha_vencimiento_fmt = None
            pagos_cxp = []
            hoy_date = datetime.now().date()

            if movimiento.get('Fecha_Original') and hasattr(movimiento['Fecha_Original'], 'strftime'):
                movimiento['Fecha_Formateada'] = movimiento['Fecha_Original'].strftime('%d/%m/%Y')

            if cuenta_por_pagar:
                fv = cuenta_por_pagar.get('Fecha_Vencimiento')
                if fv and hasattr(fv, 'year') and hasattr(fv, 'month') and hasattr(fv, 'day'):
                    fecha_vencimiento_fmt = f"{fv.day:02d}/{fv.month:02d}/{fv.year:04d}"
                    fv_cmp = (fv.year, fv.month, fv.day)
                    hoy_cmp = (hoy_date.year, hoy_date.month, hoy_date.day)
                    if (
                        cuenta_por_pagar.get('Estado') not in ('Pagada', 'Anulada')
                        and float(cuenta_por_pagar.get('Saldo_Pendiente') or 0) > 0.005
                        and fv_cmp < hoy_cmp
                    ):
                        cuenta_vencida = True

                if cuenta_por_pagar.get('Estado') != 'Anulada':
                    saldo_pendiente_compra = float(cuenta_por_pagar.get('Saldo_Pendiente') or 0)
                    total_pagado = max(
                        0.0,
                        float(cuenta_por_pagar['Monto_Movimiento'] or 0) - saldo_pendiente_compra
                    )

                # Obtener historial de pagos/abonos/cruces de esta CxP (excluyendo duplicados de Cruce)
                try:
                    id_cta = cuenta_por_pagar['ID_Cuenta']
                    cursor.execute("""
                        SELECT
                            'directo' AS Origen,
                            pcp.ID_Pago AS ID_Registro,
                            pcp.Fecha,
                            pcp.Monto,
                            COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                            COALESCE(NULLIF(pcp.Detalles_Metodo, ''), pcp.Comentarios) AS Referencia,
                            COALESCE(pcp.Estado, 'Activo') AS Estado_Pago,
                            pcp.ID_Cruce,
                            pcp.Motivo_Anulacion
                        FROM pagos_cuentaspagar pcp
                        LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
                        WHERE pcp.ID_Cuenta = %s
                          AND NOT (
                              (pcp.ID_Cruce IS NOT NULL OR COALESCE(pcp.Detalles_Metodo, '') LIKE %s)
                              AND EXISTS (
                                  SELECT 1 FROM abonos_proveedores_detalle apd_dup
                                  WHERE apd_dup.ID_CuentaPagar = pcp.ID_Cuenta
                                    AND (
                                        (pcp.ID_Cruce IS NOT NULL AND apd_dup.ID_Cruce = pcp.ID_Cruce)
                                        OR (pcp.ID_Cruce IS NULL AND COALESCE(apd_dup.Detalles_Metodo, '') LIKE %s)
                                    )
                              )
                          )
                        UNION ALL
                        SELECT
                            'abono_global' AS Origen,
                            apd.ID_Detalle AS ID_Registro,
                            apd.Fecha,
                            apd.Monto_Aplicado AS Monto,
                            COALESCE(mp2.Nombre, 'Abono Global') AS Metodo_Pago,
                            COALESCE(NULLIF(apd.Comentarios, ''), apd.Detalles_Metodo) AS Referencia,
                            COALESCE(apd.Estado, 'Activo') AS Estado_Pago,
                            apd.ID_Cruce,
                            apd.Motivo_Anulacion
                        FROM abonos_proveedores_detalle apd
                        LEFT JOIN metodos_pago mp2 ON apd.ID_MetodoPago = mp2.ID_MetodoPago
                        WHERE apd.ID_CuentaPagar = %s
                        ORDER BY Fecha DESC
                    """, (id_cta, '%Cruce de Cuentas%', '%Cruce de Cuentas%', id_cta))
                    pagos_cxp = cursor.fetchall() or []
                except Exception:
                    logger.warning("No se pudo cargar historial de pagos CxP para compra #%s", id_movimiento)
                    pagos_cxp = []
            elif movimiento.get('Estado_Movimiento') == 'Activa':
                total_pagado = total_compra_neto
            
            return render_template(
                'admin/compras/detalle_compra.html',
                movimiento=movimiento,
                detalles=detalles,
                cuenta_por_pagar=cuenta_por_pagar,
                pagos_cxp=pagos_cxp,
                saldo_pendiente=saldo_pendiente_compra,
                cuenta_vencida=cuenta_vencida,
                fecha_vencimiento_fmt=fecha_vencimiento_fmt,
                total_productos=total_productos,
                total_cantidad=total_cantidad,
                subtotal_bruto=subtotal_bruto,
                descuento_compra=descuento_compra,
                total_compra=total_compra_neto,
                total_pagado=total_pagado,
                now=hoy_date
            )
            
    except Exception:
        logger.exception("Error al cargar detalle completo de compra #%s", id_movimiento)
        flash('Error al cargar los detalles de la compra.', 'danger')
        return redirect(url_for('admin.admin_compras_entradas'))

