"""
Blueprint de rutas del personal de bodega (dashboard, inventario, movimientos)
"""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
import re
import traceback

from flask import Blueprint, jsonify, render_template, flash, redirect, request, send_file, session, url_for
from flask_login import login_required, current_user
from config.database import get_db_cursor
from auth.decorators import bodega_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from helpers.formatters import format_cantidad
from helpers.notificaciones_pedidos import obtener_notificaciones_pedidos_pendientes
from helpers.movimientos_catalogo import (
    TipoMovimientoCatalogo,
    sql_es_entrada,
    sql_es_salida,
    sql_es_venta_real,
    es_tipo_entrada,
    es_tipo_salida,
)
from helpers.reclasificaciones import (
    ReclasificacionError,
    ejecutar_reclasificacion_bodega,
    anular_reclasificacion_bodega,
    buscar_reclasificacion_bodega_por_movimiento,
    listar_reclasificaciones_bodega,
)
from helpers.cargas_ruta_pendientes import (
    obtener_resumen_cargas_pendientes_empresa,
    anular_carga_pendiente_por_movimiento,
)

bodega_bp = Blueprint('bodega', __name__, url_prefix='/bodega')


def _parse_decimal_seguro(valor, default=None):
    """Parsea un valor numérico a Decimal de forma segura."""
    if valor is None:
        return default
    texto = str(valor).strip()
    if texto == '':
        return default
    try:
        return Decimal(texto)
    except (InvalidOperation, ValueError, TypeError):
        return default


def _obtener_ultimos_costos_batch(cursor, product_ids, id_empresa=None):
    """Obtiene en una sola consulta el último Costo_Unitario de entrada para una lista de productos."""
    ids_unicos = sorted({int(pid) for pid in product_ids if pid})
    if not ids_unicos:
        return {}
    placeholders = ','.join(['%s'] * len(ids_unicos))
    filtro_emp = " AND mi.ID_Empresa = %s" if id_empresa is not None else ""
    params = list(ids_unicos)
    if id_empresa is not None:
        params.append(id_empresa)
    cursor.execute(f"""
        SELECT t.ID_Producto, t.Costo_Unitario
        FROM (
            SELECT
                dmi.ID_Producto,
                dmi.Costo_Unitario,
                ROW_NUMBER() OVER (
                    PARTITION BY dmi.ID_Producto
                    ORDER BY mi.Fecha DESC, dmi.ID_Detalle_Movimiento DESC
                ) AS rn
            FROM detalle_movimientos_inventario dmi
            INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
            INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
            WHERE dmi.ID_Producto IN ({placeholders})
              AND mi.Estado = 'Activa'
              AND {sql_es_entrada('cm')}
              AND dmi.Costo_Unitario IS NOT NULL
              AND dmi.Costo_Unitario > 0
              {filtro_emp}
        ) t
        WHERE t.rn = 1
    """, tuple(params))
    return {
        int(row['ID_Producto']): Decimal(str(row['Costo_Unitario']))
        for row in (cursor.fetchall() or [])
        if row.get('Costo_Unitario') is not None
    }


def _recalcular_saldo_cliente_bodega(cursor, id_cliente, id_empresa=None):
    """Sincroniza clientes.Saldo_Pendiente_Total con cuentas_por_cobrar activas."""
    if not id_cliente:
        return
    if id_empresa is not None:
        cursor.execute("""
            SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Real
            FROM cuentas_por_cobrar
            WHERE ID_Cliente = %s
              AND ID_Empresa = %s
              AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
        """, (id_cliente, id_empresa))
    else:
        cursor.execute("""
            SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Real
            FROM cuentas_por_cobrar
            WHERE ID_Cliente = %s
              AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
        """, (id_cliente,))
    res = cursor.fetchone()
    saldo_real = Decimal(str(res['Saldo_Real'] or 0)) if res else Decimal('0')
    cursor.execute("""
        UPDATE clientes
        SET Saldo_Pendiente_Total = %s
        WHERE ID_Cliente = %s
    """, (saldo_real, id_cliente))


@bodega_bp.route('/dashboard')
@admin_or_bodega_required
def bodega_dashboard():
    """Dashboard del bodeguero con analítica en tiempo real, KPIs y operaciones (solo lectura)"""
    def _calc_delta_pct(actual, previo):
        actual_f = float(actual or 0)
        previo_f = float(previo or 0)
        if previo_f <= 0:
            return None
        return round(((actual_f - previo_f) / previo_f) * 100, 1)

    try:
        id_empresa = session.get('id_empresa', 1)
        es_admin = getattr(current_user, 'rol', '') == 'Administrador'
        pred_entrada_cm = sql_es_entrada('cm')
        pred_salida_cm = sql_es_salida('cm')
        pred_salida_cm2 = sql_es_salida('cm2')

        id_bodega_solicitada = request.args.get('id_bodega', type=int)

        with get_db_cursor(commit=False) as cursor:
            # 0. Información de todas las bodegas activas (base para selector y tarjetas por bodega)
            cursor.execute("""
                SELECT 
                    b.ID_Bodega,
                    b.Nombre,
                    COALESCE(b.Ubicacion, 'Sin ubicación') AS Ubicacion,
                    COUNT(DISTINCT CASE WHEN ib.Existencias > 0 THEN ib.ID_Producto END) AS total_productos,
                    COALESCE(SUM(GREATEST(ib.Existencias, 0)), 0) AS total_existencias,
                    COUNT(DISTINCT CASE WHEN ib.Existencias <= p.Stock_Minimo AND p.Stock_Minimo > 0 THEN ib.ID_Producto END) AS productos_criticos,
                    COUNT(DISTINCT CASE WHEN COALESCE(ib.Existencias, 0) <= 0 AND p.Stock_Minimo > 0 THEN ib.ID_Producto END) AS productos_agotados
                FROM bodegas b
                LEFT JOIN inventario_bodega ib ON b.ID_Bodega = ib.ID_Bodega
                LEFT JOIN productos p ON ib.ID_Producto = p.ID_Producto AND p.Estado = 'activo'
                WHERE LOWER(b.Estado) = 'activa' AND (b.ID_Empresa = %s OR b.ID_Empresa IS NULL)
                GROUP BY b.ID_Bodega, b.Nombre, b.Ubicacion
                ORDER BY b.Nombre
            """, (id_empresa,))
            info_bodegas = cursor.fetchall()

            # Validar filtro opcional por bodega dentro de las bodegas activas de la empresa
            bodega_seleccionada = None
            id_bodega_filtro = None
            if id_bodega_solicitada:
                for b in info_bodegas:
                    if int(b['ID_Bodega']) == id_bodega_solicitada:
                        id_bodega_filtro = id_bodega_solicitada
                        bodega_seleccionada = b
                        break

            filtro_mi_sql = " AND mi.ID_Bodega = %s" if id_bodega_filtro else ""
            filtro_mi_params = (id_bodega_filtro,) if id_bodega_filtro else ()
            filtro_ib_sql = " AND ib.ID_Bodega = %s" if id_bodega_filtro else ""
            filtro_ib_params = (id_bodega_filtro,) if id_bodega_filtro else ()

            # 1. Productos que han salido hoy
            cursor.execute(f"""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    SUM(dmi.Cantidad) AS Cantidad_Salida,
                    b.Nombre AS Bodega
                FROM productos p
                INNER JOIN detalle_movimientos_inventario dmi ON p.ID_Producto = dmi.ID_Producto
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                INNER JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha = CURDATE()
                    AND {pred_salida_cm}
                    AND mi.ID_Empresa = %s
                    {filtro_mi_sql}
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, um.Abreviatura, b.Nombre
                HAVING SUM(dmi.Cantidad) > 0
                ORDER BY SUM(dmi.Cantidad) DESC
                LIMIT 20
            """, (id_empresa,) + filtro_mi_params)
            productos_salidas_hoy = cursor.fetchall()

            # 2. Kardex de hoy completo con ID_Producto, Unidad y usuario
            cursor.execute(f"""
                SELECT 
                    DATE_FORMAT(mi.Fecha_Creacion, %s) AS Hora,
                    mi.ID_Movimiento,
                    cm.Descripcion AS Tipo_Movimiento,
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    dmi.Cantidad,
                    dmi.Subtotal,
                    CASE 
                        WHEN {pred_entrada_cm} THEN 'ENTRADA'
                        WHEN {pred_salida_cm} THEN 'SALIDA'
                        ELSE 'NEUTRO'
                    END AS Tipo,
                    b.Nombre AS Bodega,
                    COALESCE(u.NombreUsuario, 'Sistema') AS Usuario
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha = CURDATE()
                    AND mi.ID_Empresa = %s
                    {filtro_mi_sql}
                ORDER BY mi.ID_Movimiento DESC
                LIMIT 100
            """, ('%H:%i:%s', id_empresa) + filtro_mi_params)
            kardex_hoy = cursor.fetchall()
            if not es_admin:
                for mov in kardex_hoy:
                    mov.pop('Subtotal', None)

            # 3. Resumen de movimientos del día por bodega (siempre todas las bodegas para tarjetas)
            cursor.execute(f"""
                SELECT 
                    b.ID_Bodega,
                    b.Nombre AS Bodega,
                    COUNT(DISTINCT mi.ID_Movimiento) AS total_movimientos,
                    COUNT(DISTINCT dmi.ID_Producto) AS total_productos_movidos,
                    COALESCE(SUM(CASE WHEN {pred_entrada_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS total_entradas,
                    COALESCE(SUM(CASE WHEN {pred_salida_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS total_salidas
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                INNER JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha = CURDATE()
                    AND mi.ID_Empresa = %s
                GROUP BY b.ID_Bodega, b.Nombre
                ORDER BY total_movimientos DESC
            """, (id_empresa,))
            resumen_por_bodega = cursor.fetchall()

            # Enriquecer cada bodega con su actividad de hoy
            resumen_bodega_map = {int(r['ID_Bodega']): r for r in resumen_por_bodega if r.get('ID_Bodega') is not None}
            for b in info_bodegas:
                act = resumen_bodega_map.get(int(b['ID_Bodega']), {})
                b['movimientos_hoy'] = int(act.get('total_movimientos') or 0)
                b['entradas_hoy'] = float(act.get('total_entradas') or 0)
                b['salidas_hoy'] = float(act.get('total_salidas') or 0)
                b['productos_movidos_hoy'] = int(act.get('total_productos_movidos') or 0)

            # 3b. Resumen total de HOY vs AYER en una sola consulta (sin None)
            cursor.execute(f"""
                SELECT
                    COUNT(DISTINCT CASE WHEN mi.Fecha = CURDATE() THEN mi.ID_Movimiento END) AS total_movimientos,
                    COUNT(DISTINCT CASE WHEN mi.Fecha = CURDATE() THEN dmi.ID_Producto END) AS total_productos_movidos,
                    COUNT(DISTINCT CASE WHEN mi.Fecha = CURDATE() AND {pred_entrada_cm} THEN mi.ID_Movimiento END) AS movs_entrada,
                    COUNT(DISTINCT CASE WHEN mi.Fecha = CURDATE() AND {pred_salida_cm} THEN mi.ID_Movimiento END) AS movs_salida,
                    COALESCE(SUM(CASE WHEN mi.Fecha = CURDATE() AND {pred_entrada_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS total_entradas,
                    COALESCE(SUM(CASE WHEN mi.Fecha = CURDATE() AND {pred_salida_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS total_salidas,
                    COUNT(DISTINCT CASE WHEN mi.Fecha = DATE_SUB(CURDATE(), INTERVAL 1 DAY) THEN mi.ID_Movimiento END) AS ayer_movimientos,
                    COALESCE(SUM(CASE WHEN mi.Fecha = DATE_SUB(CURDATE(), INTERVAL 1 DAY) AND {pred_entrada_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS ayer_entradas,
                    COALESCE(SUM(CASE WHEN mi.Fecha = DATE_SUB(CURDATE(), INTERVAL 1 DAY) AND {pred_salida_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS ayer_salidas
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha >= DATE_SUB(CURDATE(), INTERVAL 1 DAY)
                    AND mi.Fecha <= CURDATE()
                    AND mi.ID_Empresa = %s
                    {filtro_mi_sql}
            """, (id_empresa,) + filtro_mi_params)
            row_resumen = cursor.fetchone() or {}
            total_ent_hoy = float(row_resumen.get('total_entradas') or 0)
            total_sal_hoy = float(row_resumen.get('total_salidas') or 0)
            total_mov_hoy = int(row_resumen.get('total_movimientos') or 0)
            ayer_ent = float(row_resumen.get('ayer_entradas') or 0)
            ayer_sal = float(row_resumen.get('ayer_salidas') or 0)
            ayer_mov = int(row_resumen.get('ayer_movimientos') or 0)

            resumen_dia_total = {
                'total_movimientos': total_mov_hoy,
                'total_productos_movidos': int(row_resumen.get('total_productos_movidos') or 0),
                'movs_entrada': int(row_resumen.get('movs_entrada') or 0),
                'movs_salida': int(row_resumen.get('movs_salida') or 0),
                'total_entradas': total_ent_hoy,
                'total_salidas': total_sal_hoy,
                'balance_neto': round(total_ent_hoy - total_sal_hoy, 2),
                'ayer_movimientos': ayer_mov,
                'ayer_entradas': ayer_ent,
                'ayer_salidas': ayer_sal,
                'delta_movimientos_pct': _calc_delta_pct(total_mov_hoy, ayer_mov),
                'delta_entradas_pct': _calc_delta_pct(total_ent_hoy, ayer_ent),
                'delta_salidas_pct': _calc_delta_pct(total_sal_hoy, ayer_sal),
            }

            # 3c. Desglose de movimientos de HOY por tipo de operación (Producción, Ventas, Cargas Ruta, Ajustes, etc.)
            cursor.execute(f"""
                SELECT
                    cm.ID_TipoMovimiento,
                    cm.Descripcion AS Tipo_Movimiento,
                    CASE
                        WHEN {pred_entrada_cm} THEN 'ENTRADA'
                        WHEN {pred_salida_cm} THEN 'SALIDA'
                        ELSE 'NEUTRO'
                    END AS Naturaleza,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Total_Operaciones,
                    COALESCE(SUM(dmi.Cantidad), 0) AS Total_Cantidad
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha = CURDATE()
                    AND mi.ID_Empresa = %s
                    {filtro_mi_sql}
                GROUP BY cm.ID_TipoMovimiento, cm.Descripcion, Naturaleza
                ORDER BY Total_Cantidad DESC, Total_Operaciones DESC
                LIMIT 8
            """, (id_empresa,) + filtro_mi_params)
            desglose_tipos_hoy = cursor.fetchall()

            # 4. Productos con stock bajo (respetando filtro de bodega si está activo)
            if id_bodega_filtro:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto,
                        p.COD_Producto,
                        p.Descripcion AS Producto,
                        COALESCE(um.Abreviatura, 'UND') AS Unidad,
                        COALESCE(ib.Existencias, 0) AS Stock_Actual,
                        p.Stock_Minimo AS Stock_Minimo,
                        b.Nombre AS Bodega,
                        NULL AS Bodegas_Detalle,
                        ROUND(CASE WHEN p.Stock_Minimo > 0 THEN (COALESCE(ib.Existencias, 0) / p.Stock_Minimo) * 100 ELSE 100 END, 1) AS Porcentaje_Stock,
                        CASE 
                            WHEN COALESCE(ib.Existencias, 0) <= 0 THEN 'AGOTADO'
                            WHEN COALESCE(ib.Existencias, 0) <= p.Stock_Minimo * 0.5 THEN 'CRÍTICO'
                            WHEN COALESCE(ib.Existencias, 0) <= p.Stock_Minimo THEN 'BAJO'
                            ELSE 'NORMAL'
                        END AS Nivel_Alerta
                    FROM inventario_bodega ib
                    INNER JOIN productos p ON p.ID_Producto = ib.ID_Producto
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE ib.ID_Bodega = %s
                        AND p.Estado = 'activo'
                        AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                        AND p.Stock_Minimo > 0
                        AND COALESCE(ib.Existencias, 0) <= p.Stock_Minimo
                    ORDER BY Porcentaje_Stock ASC, p.COD_Producto ASC
                    LIMIT 35
                """, (id_bodega_filtro, id_empresa))
            else:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto,
                        p.COD_Producto,
                        p.Descripcion AS Producto,
                        COALESCE(um.Abreviatura, 'UND') AS Unidad,
                        COALESCE(SUM(ib.Existencias), 0) AS Stock_Actual,
                        p.Stock_Minimo AS Stock_Minimo,
                        COALESCE(GROUP_CONCAT(DISTINCT CASE WHEN ib.Existencias <= p.Stock_Minimo THEN b.Nombre END ORDER BY b.Nombre SEPARATOR ', '), 'General') AS Bodega,
                        GROUP_CONCAT(CASE WHEN ib.Existencias <= p.Stock_Minimo THEN CONCAT(b.Nombre, ': ', FORMAT(ib.Existencias, 2), ' ', COALESCE(um.Abreviatura, 'UND'), CASE WHEN ib.Existencias <= 0 THEN ' (Sin stock)' ELSE ' (Stock bajo)' END) END SEPARATOR ' | ') AS Bodegas_Detalle,
                        ROUND(CASE WHEN p.Stock_Minimo > 0 THEN (COALESCE(SUM(ib.Existencias), 0) / p.Stock_Minimo) * 100 ELSE 100 END, 1) AS Porcentaje_Stock,
                        CASE 
                            WHEN COALESCE(SUM(ib.Existencias), 0) <= 0 THEN 'AGOTADO'
                            WHEN COALESCE(SUM(ib.Existencias), 0) <= p.Stock_Minimo * 0.5 THEN 'CRÍTICO'
                            WHEN COALESCE(SUM(ib.Existencias), 0) <= p.Stock_Minimo THEN 'BAJO'
                            ELSE 'NORMAL'
                        END AS Nivel_Alerta
                    FROM productos p
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                    LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega AND LOWER(b.Estado) = 'activa' AND (b.ID_Empresa = %s OR b.ID_Empresa IS NULL)
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE p.Estado = 'activo'
                        AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                        AND p.Stock_Minimo > 0
                    GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, um.Abreviatura, p.Stock_Minimo
                    HAVING COALESCE(SUM(ib.Existencias), 0) <= p.Stock_Minimo
                    ORDER BY Porcentaje_Stock ASC, p.COD_Producto ASC
                    LIMIT 35
                """, (id_empresa, id_empresa))
            productos_stock_bajo = cursor.fetchall()

            # 5. Top productos con salidas hoy (derivado de productos_salidas_hoy)
            top_productos_hoy = [
                {
                    'ID_Producto': r['ID_Producto'],
                    'COD_Producto': r['COD_Producto'],
                    'Producto': r['Producto'],
                    'Unidad': r['Unidad'],
                    'Bodega': r['Bodega'],
                    'Total_Salidas': r['Cantidad_Salida']
                }
                for r in productos_salidas_hoy[:10]
            ]

            # 6. Información adicional del sistema
            cursor.execute("""
                SELECT 
                    (SELECT COUNT(*) FROM productos WHERE Estado = 'activo' AND (ID_Empresa = %s OR ID_Empresa IS NULL)) AS total_productos_sistema,
                    (SELECT COUNT(*) FROM bodegas WHERE LOWER(Estado) = 'activa' AND (ID_Empresa = %s OR ID_Empresa IS NULL)) AS total_bodegas_sistema,
                    (SELECT COUNT(*) FROM movimientos_inventario WHERE Fecha = CURDATE() AND Estado = 'Activa' AND (ID_Empresa = %s OR ID_Empresa IS NULL)) AS movimientos_hoy_sistema
            """, (id_empresa, id_empresa, id_empresa))
            sistema_info = cursor.fetchone() or {}

            # 7. Cargas pendientes de recepción (filtrado por empresa)
            cursor.execute("""
                SELECT 
                    cp.ID_Carga,
                    cp.Num_Factura,
                    cp.Fecha_Carga,
                    cp.Estado,
                    COALESCE(p.Nombre, 'Sin proveedor') AS proveedor_nombre,
                    COALESCE(u.NombreUsuario, 'N/A') AS vendedor_nombre,
                    COUNT(cpd.ID_Detalle) AS total_productos,
                    COALESCE(SUM(cpd.Cantidad_Cargada), 0) AS total_cantidad,
                    COALESCE(SUM(cpd.Cantidad_Cargada * cpd.Costo_Unitario), 0) AS total_monto,
                    DATEDIFF(CURDATE(), cp.Fecha_Carga) AS dias_espera
                FROM cargas_pendientes_recepcion cp
                LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN movimientos_inventario mi ON cp.ID_Movimiento = mi.ID_Movimiento
                LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
                LEFT JOIN cargas_pendientes_detalle cpd ON cp.ID_Carga = cpd.ID_Carga
                WHERE cp.Estado = 'PENDIENTE'
                  AND (p.ID_Empresa = %s OR mi.ID_Empresa = %s)
                GROUP BY cp.ID_Carga, cp.Num_Factura, cp.Fecha_Carga, cp.Estado, 
                         p.Nombre, u.NombreUsuario
                ORDER BY cp.Fecha_Carga ASC
                LIMIT 15
            """, (id_empresa, id_empresa))
            cargas_pendientes_recepcion = cursor.fetchall()
            if not es_admin:
                for carga in cargas_pendientes_recepcion:
                    carga.pop('total_monto', None)

            resumen_cargas_pendientes = {
                'total_pendientes': len(cargas_pendientes_recepcion),
                'total_cantidad_pendiente': sum(float(c.get('total_cantidad', 0) or 0) for c in cargas_pendientes_recepcion),
                'total_monto_pendiente': sum(float(c.get('total_monto', 0) or 0) for c in cargas_pendientes_recepcion) if es_admin else 0.0,
                'cargas_atrasadas': sum(1 for c in cargas_pendientes_recepcion if (c.get('dias_espera') or 0) > 3)
            }

            # 8. Pedidos pendientes de despacho
            cursor.execute("""
                SELECT 
                    p.ID_Pedido,
                    p.Fecha,
                    p.Prioridad,
                    p.Tipo_Pedido,
                    p.Tipo_Entrega,
                    p.Observacion,
                    p.Estado,
                    COALESCE(c.Nombre, 'Consumidor Final') AS cliente_nombre,
                    COALESCE(r.Nombre_Ruta, 'Sin ruta asignada') AS ruta_nombre,
                    COALESCE(u.NombreUsuario, 'N/A') AS vendedor_nombre,
                    CASE 
                        WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                            SELECT COALESCE(SUM(pcp.Cantidad_Total), 0)
                            FROM pedidos_consolidados_productos pcp
                            WHERE pcp.ID_Pedido = p.ID_Pedido
                        )
                        ELSE COALESCE(SUM(dp.Cantidad), 0)
                    END AS total_cantidad,
                    CASE 
                        WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                            SELECT COUNT(DISTINCT pcp.ID_Producto)
                            FROM pedidos_consolidados_productos pcp
                            WHERE pcp.ID_Pedido = p.ID_Pedido
                        )
                        ELSE COUNT(DISTINCT dp.ID_Producto)
                    END AS total_productos,
                    DATEDIFF(CURDATE(), p.Fecha) AS dias_espera
                FROM pedidos p
                LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
                LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
                LEFT JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN detalle_pedidos dp ON p.ID_Pedido = dp.ID_Pedido AND p.Tipo_Pedido != 'Consolidado'
                WHERE p.Estado IN ('Pendiente', 'Aprobado')
                    AND p.ID_Empresa = %s
                GROUP BY p.ID_Pedido, p.Fecha, p.Prioridad, p.Tipo_Pedido, p.Tipo_Entrega, p.Observacion, p.Estado,
                         c.Nombre, r.Nombre_Ruta, u.NombreUsuario
                ORDER BY 
                    CASE p.Prioridad
                        WHEN 'Urgente' THEN 1
                        WHEN 'Normal' THEN 2
                        WHEN 'Bajo' THEN 3
                        ELSE 4
                    END,
                    p.Fecha ASC
                LIMIT 20
            """, (id_empresa,))
            pedidos_pendientes = cursor.fetchall()

            resumen_pedidos_pendientes = {
                'total_pendientes': len(pedidos_pendientes),
                'pendientes': sum(1 for p in pedidos_pendientes if p.get('Estado') == 'Pendiente'),
                'aprobados': sum(1 for p in pedidos_pendientes if p.get('Estado') == 'Aprobado'),
                'urgentes': sum(1 for p in pedidos_pendientes if p.get('Prioridad') == 'Urgente'),
                'consolidados': sum(1 for p in pedidos_pendientes if p.get('Tipo_Pedido') == 'Consolidado'),
                'total_unidades': sum(float(p.get('total_cantidad') or 0) for p in pedidos_pendientes),
            }

            # 9a. Flujo por hora de HOY
            cursor.execute(f"""
                SELECT 
                    DATE_FORMAT(mi.Fecha_Creacion, %s) AS Hora_Bloque,
                    COALESCE(SUM(CASE WHEN {pred_entrada_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS Entradas,
                    COALESCE(SUM(CASE WHEN {pred_salida_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS Salidas
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.Estado = 'Activa'
                  AND mi.Fecha = CURDATE()
                  AND mi.ID_Empresa = %s
                  {filtro_mi_sql}
                GROUP BY Hora_Bloque
                ORDER BY Hora_Bloque ASC
            """, ('%H:00', id_empresa) + filtro_mi_params)
            flujo_horas = cursor.fetchall()

            chart_horas = [h['Hora_Bloque'] for h in flujo_horas]
            chart_entradas_hora = [float(h['Entradas'] or 0) for h in flujo_horas]
            chart_salidas_hora = [float(h['Salidas'] or 0) for h in flujo_horas]

            # 9b. Flujo diario de los últimos 7 días (siempre rellena los 7 días calendario)
            cursor.execute(f"""
                SELECT 
                    DATE_FORMAT(mi.Fecha, %s) AS Dia_ISO,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Movimientos,
                    COALESCE(SUM(CASE WHEN {pred_entrada_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS Entradas,
                    COALESCE(SUM(CASE WHEN {pred_salida_cm} THEN dmi.Cantidad ELSE 0 END), 0) AS Salidas
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.Estado = 'Activa'
                  AND mi.Fecha >= DATE_SUB(CURDATE(), INTERVAL 6 DAY)
                  AND mi.Fecha <= CURDATE()
                  AND mi.ID_Empresa = %s
                  {filtro_mi_sql}
                GROUP BY Dia_ISO
                ORDER BY Dia_ISO ASC
            """, ('%Y-%m-%d', id_empresa) + filtro_mi_params)
            flujo_7d_rows = cursor.fetchall()
            flujo_7d_map = {r['Dia_ISO']: r for r in flujo_7d_rows if r.get('Dia_ISO')}

            hoy_date = date.today()
            chart_dias_labels = []
            chart_dias_entradas = []
            chart_dias_salidas = []
            chart_dias_movs = []
            for offset in range(6, -1, -1):
                d_iter = hoy_date - timedelta(days=offset)
                iso_key = d_iter.strftime('%Y-%m-%d')
                label = 'Hoy' if offset == 0 else ('Ayer' if offset == 1 else d_iter.strftime('%d/%m'))
                r_dia = flujo_7d_map.get(iso_key, {})
                chart_dias_labels.append(label)
                chart_dias_entradas.append(round(float(r_dia.get('Entradas') or 0), 2))
                chart_dias_salidas.append(round(float(r_dia.get('Salidas') or 0), 2))
                chart_dias_movs.append(int(r_dia.get('Movimientos') or 0))

            # Gráfico de Existencias por Bodega
            chart_bodegas_nombres = [b['Nombre'] for b in info_bodegas]
            chart_bodegas_existencias = [float(b['total_existencias'] or 0) for b in info_bodegas]
            chart_bodegas_criticos = [int(b['productos_criticos'] or 0) for b in info_bodegas]

            # 10. Stock Muerto (Sin salidas en > 45 días) — optimizado sin subconsulta correlacionada
            cursor.execute(f"""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    b.Nombre AS Bodega,
                    ib.Existencias,
                    DATE_FORMAT(us.Ultima_Salida, %s) AS Ultima_Salida_Fmt,
                    DATEDIFF(CURDATE(), us.Ultima_Salida) AS Dias_Sin_Salida
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN (
                    SELECT 
                        dmi2.ID_Producto,
                        mi2.ID_Bodega,
                        MAX(mi2.Fecha) AS Ultima_Salida
                    FROM movimientos_inventario mi2
                    INNER JOIN detalle_movimientos_inventario dmi2 ON mi2.ID_Movimiento = dmi2.ID_Movimiento
                    INNER JOIN catalogo_movimientos cm2 ON mi2.ID_TipoMovimiento = cm2.ID_TipoMovimiento
                    WHERE mi2.Estado = 'Activa'
                      AND mi2.ID_Empresa = %s
                      AND {pred_salida_cm2}
                    GROUP BY dmi2.ID_Producto, mi2.ID_Bodega
                ) us ON us.ID_Producto = p.ID_Producto AND us.ID_Bodega = ib.ID_Bodega
                WHERE ib.Existencias > 0
                  AND p.Estado = 'activo'
                  AND LOWER(b.Estado) = 'activa'
                  AND p.ID_Empresa = %s
                  {filtro_ib_sql}
                  AND (us.Ultima_Salida IS NULL OR DATEDIFF(CURDATE(), us.Ultima_Salida) > 45)
                ORDER BY ib.Existencias DESC
                LIMIT 15
            """, ('%d/%m/%Y', id_empresa, id_empresa) + filtro_ib_params)
            stock_muerto = cursor.fetchall()

            # 11. Top Operadores del Día
            cursor.execute(f"""
                SELECT 
                    u.NombreUsuario,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Total_Movimientos,
                    COALESCE(SUM(dmi.Cantidad), 0) AS Volumen_Procesado
                FROM usuarios u
                INNER JOIN movimientos_inventario mi ON u.ID_Usuario = mi.ID_Usuario_Creacion
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.Fecha = CURDATE()
                  AND mi.Estado = 'Activa'
                  AND (mi.ID_Empresa = %s OR mi.ID_Empresa IS NULL)
                  {filtro_mi_sql}
                GROUP BY u.ID_Usuario, u.NombreUsuario
                ORDER BY Total_Movimientos DESC, Volumen_Procesado DESC
                LIMIT 5
            """, (id_empresa,) + filtro_mi_params)
            top_operadores = cursor.fetchall()

            # 12. Distribución de Inventario por Categorías
            cursor.execute(f"""
                SELECT 
                    cp.Descripcion AS Categoria,
                    SUM(ib.Existencias) AS Total_Existencias
                FROM categorias_producto cp
                INNER JOIN productos p ON cp.ID_Categoria = p.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE LOWER(b.Estado) = 'activa'
                  AND p.Estado = 'activo'
                  AND LOWER(cp.Estado) = 'activo'
                  AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                  {filtro_ib_sql}
                GROUP BY cp.ID_Categoria, cp.Descripcion
                HAVING Total_Existencias > 0
                ORDER BY Total_Existencias DESC
            """, (id_empresa,) + filtro_ib_params)
            distribucion_categorias = cursor.fetchall()
            chart_categorias_nombres = [c['Categoria'] for c in distribucion_categorias]
            chart_categorias_valores = [float(c['Total_Existencias'] or 0) for c in distribucion_categorias]

            # 13. Proyección de Agotamiento (Days of Supply <= 7 días) — optimizado sin subconsulta correlacionada
            cursor.execute(f"""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    b.Nombre AS Bodega,
                    ib.Existencias,
                    ROUND(sal30.Total_Salidas_30d / 30, 2) AS Promedio_Diario,
                    ROUND(ib.Existencias / (sal30.Total_Salidas_30d / 30), 1) AS Dias_Restantes
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                INNER JOIN (
                    SELECT 
                        dmi2.ID_Producto,
                        mi2.ID_Bodega,
                        SUM(dmi2.Cantidad) AS Total_Salidas_30d
                    FROM movimientos_inventario mi2
                    INNER JOIN detalle_movimientos_inventario dmi2 ON mi2.ID_Movimiento = dmi2.ID_Movimiento
                    INNER JOIN catalogo_movimientos cm2 ON mi2.ID_TipoMovimiento = cm2.ID_TipoMovimiento
                    WHERE mi2.Estado = 'Activa'
                      AND mi2.ID_Empresa = %s
                      AND mi2.Fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                      AND {pred_salida_cm2}
                    GROUP BY dmi2.ID_Producto, mi2.ID_Bodega
                    HAVING SUM(dmi2.Cantidad) > 0
                ) sal30 ON sal30.ID_Producto = p.ID_Producto AND sal30.ID_Bodega = ib.ID_Bodega
                WHERE ib.Existencias > 0
                  AND p.Estado = 'activo'
                  AND LOWER(b.Estado) = 'activa'
                  AND p.ID_Empresa = %s
                  {filtro_ib_sql}
                  AND (ib.Existencias / (sal30.Total_Salidas_30d / 30)) <= 7
                ORDER BY Dias_Restantes ASC, ib.Existencias ASC
                LIMIT 15
            """, (id_empresa, id_empresa) + filtro_ib_params)
            proyeccion_agotamiento = cursor.fetchall()

            # 14. Inventario en Tránsito (Rutas activas con enlace al detalle del vendedor)
            cursor.execute("""
                SELECT 
                    av.ID_Usuario,
                    r.Nombre_Ruta,
                    u.NombreUsuario AS Vendedor,
                    v.Placa,
                    COUNT(DISTINCT ir.ID_Producto) AS Productos_Distintos,
                    SUM(ir.Cantidad * p.Precio_Ruta) AS Valor_Total,
                    SUM(ir.Cantidad) AS Unidades_Totales
                FROM inventario_ruta ir
                JOIN asignacion_vendedores av ON ir.ID_Asignacion = av.ID_Asignacion
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                JOIN productos p ON ir.ID_Producto = p.ID_Producto
                WHERE av.Estado = 'Activa'
                  AND ir.Cantidad > 0
                  AND av.ID_Empresa = %s
                GROUP BY av.ID_Usuario, r.ID_Ruta, r.Nombre_Ruta, u.NombreUsuario, v.Placa
                ORDER BY Unidades_Totales DESC
            """, (id_empresa,))
            inventario_transito = cursor.fetchall()
            if not es_admin:
                for ruta in inventario_transito:
                    ruta.pop('Valor_Total', None)

            # 15. Auditoría de Ajustes y Mermas Recientes (IDs 5, 6, 8, 19)
            cursor.execute(f"""
                SELECT 
                    mi.ID_Movimiento,
                    DATE_FORMAT(mi.Fecha_Creacion, %s) AS Fecha,
                    cm.Descripcion AS Tipo_Ajuste,
                    COALESCE(u.NombreUsuario, 'Sistema') AS Responsable,
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    COALESCE(b.Nombre, 'General') AS Bodega,
                    COALESCE(mi.Observacion, '') AS Observacion,
                    dmi.Cantidad,
                    cm.Adicion
                FROM movimientos_inventario mi
                JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                WHERE (cm.Descripcion LIKE %s OR cm.Descripcion LIKE %s OR mi.ID_TipoMovimiento IN (5, 6, 8, 19))
                  AND mi.Estado = 'Activa'
                  AND mi.ID_Empresa = %s
                  {filtro_mi_sql}
                ORDER BY mi.Fecha_Creacion DESC
                LIMIT 15
            """, ('%d/%m %H:%i', '%Ajuste%', '%Merma%', id_empresa) + filtro_mi_params)
            auditoria_ajustes = cursor.fetchall()

            # 16. Productos que más salen (últimos 30 días)
            cursor.execute(f"""
                SELECT 
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    SUM(dmi.Cantidad) AS Total_Salidas
                FROM productos p
                INNER JOIN detalle_movimientos_inventario dmi ON p.ID_Producto = dmi.ID_Producto
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE mi.Estado = 'Activa'
                    AND mi.Fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                    AND {pred_salida_cm}
                    AND mi.ID_Empresa = %s
                    {filtro_mi_sql}
                GROUP BY p.ID_Producto, p.Descripcion, um.Abreviatura
                HAVING SUM(dmi.Cantidad) > 0
                ORDER BY Total_Salidas DESC
                LIMIT 10
            """, (id_empresa,) + filtro_mi_params)
            top_historico = cursor.fetchall()
            chart_top_historico_nombres = [t['Producto'] for t in top_historico]
            chart_top_historico_valores = [float(t['Total_Salidas'] or 0) for t in top_historico]
            chart_top_historico_unidades = [t['Unidad'] for t in top_historico]

            # 17. Productos que menos salen (últimos 30 días, con stock; suma SOLO salidas válidas)
            cursor.execute(f"""
                SELECT 
                    p.Descripcion AS Producto,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad,
                    COALESCE(SUM(CASE WHEN mi.ID_Movimiento IS NOT NULL AND cm.ID_TipoMovimiento IS NOT NULL THEN dmi.Cantidad ELSE 0 END), 0) AS Total_Salidas
                FROM productos p
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                INNER JOIN (
                    SELECT ib.ID_Producto
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE b.ID_Empresa = %s AND LOWER(b.Estado) = 'activa' AND ib.Existencias > 0
                      {filtro_ib_sql}
                    GROUP BY ib.ID_Producto
                ) stock_act ON p.ID_Producto = stock_act.ID_Producto
                LEFT JOIN detalle_movimientos_inventario dmi ON p.ID_Producto = dmi.ID_Producto
                LEFT JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    AND mi.Estado = 'Activa'
                    AND mi.ID_Empresa = %s
                    AND mi.Fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                    {filtro_mi_sql}
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    AND {pred_salida_cm}
                WHERE p.Estado = 'activo'
                    AND p.ID_Empresa = %s
                GROUP BY p.ID_Producto, p.Descripcion, um.Abreviatura
                ORDER BY Total_Salidas ASC
                LIMIT 10
            """, (id_empresa,) + filtro_ib_params + (id_empresa,) + filtro_mi_params + (id_empresa,))
            bottom_historico = cursor.fetchall()
            chart_bottom_historico_nombres = [b['Producto'] for b in bottom_historico]
            chart_bottom_historico_valores = [float(b['Total_Salidas'] or 0) for b in bottom_historico]
            chart_bottom_historico_unidades = [b['Unidad'] for b in bottom_historico]

            # Stock muerto para gráfico
            chart_stock_muerto_nombres = [s['Producto'] for s in stock_muerto][:10]
            chart_stock_muerto_valores = [float(s['Existencias'] or 0) for s in stock_muerto][:10]
            chart_stock_muerto_unidades = [s.get('Unidad', 'UND') for s in stock_muerto][:10]

            # Resumen consolidado de inventario para KPIs y cabecera
            bodegas_scope = [bodega_seleccionada] if bodega_seleccionada else info_bodegas
            resumen_inventario = {
                'stock_total': round(sum(float(b.get('total_existencias') or 0) for b in bodegas_scope), 2),
                'bodegas_activas': len(info_bodegas),
                'productos_con_stock': sum(int(b.get('total_productos') or 0) for b in bodegas_scope),
                'productos_criticos': len(productos_stock_bajo),
                'productos_agotados': sum(1 for p in productos_stock_bajo if p.get('Nivel_Alerta') == 'AGOTADO'),
                'rutas_activas': len(inventario_transito),
                'unidades_transito': round(sum(float(r.get('Unidades_Totales') or 0) for r in inventario_transito), 2),
                'total_pendientes_atencion': (
                    resumen_cargas_pendientes['total_pendientes'] + resumen_pedidos_pendientes['total_pendientes']
                ),
            }

            fecha_hoy = datetime.now().strftime("%d/%m/%Y")
            pedidos_precio_personalizado = obtener_notificaciones_pedidos_pendientes(
                id_empresa, limit=10, cursor=cursor
            )

            return render_template('bodega/dashboard.html',
                                 pedidos_precio_personalizado=pedidos_precio_personalizado,
                                 productos_salidas_hoy=productos_salidas_hoy,
                                 kardex_hoy=kardex_hoy,
                                 resumen_por_bodega=resumen_por_bodega,
                                 resumen_dia_total=resumen_dia_total,
                                 resumen_inventario=resumen_inventario,
                                 desglose_tipos_hoy=desglose_tipos_hoy,
                                 productos_stock_bajo=productos_stock_bajo,
                                 top_productos_hoy=top_productos_hoy,
                                 info_bodegas=info_bodegas,
                                 id_bodega_filtro=id_bodega_filtro,
                                 bodega_seleccionada=bodega_seleccionada,
                                 sistema_info=sistema_info,
                                 cargas_pendientes_recepcion=cargas_pendientes_recepcion,
                                 resumen_cargas_pendientes=resumen_cargas_pendientes,
                                 pedidos_pendientes=pedidos_pendientes,
                                 resumen_pedidos_pendientes=resumen_pedidos_pendientes,
                                 stock_muerto=stock_muerto,
                                 top_operadores=top_operadores,
                                 proyeccion_agotamiento=proyeccion_agotamiento,
                                 inventario_transito=inventario_transito,
                                 auditoria_ajustes=auditoria_ajustes,
                                 fecha_hoy=fecha_hoy,
                                 # Datos para gráficos interactivos
                                 chart_horas=json.dumps(chart_horas),
                                 chart_entradas_hora=json.dumps(chart_entradas_hora),
                                 chart_salidas_hora=json.dumps(chart_salidas_hora),
                                 chart_dias_labels=json.dumps(chart_dias_labels),
                                 chart_dias_entradas=json.dumps(chart_dias_entradas),
                                 chart_dias_salidas=json.dumps(chart_dias_salidas),
                                 chart_dias_movs=json.dumps(chart_dias_movs),
                                 chart_bodegas_nombres=json.dumps(chart_bodegas_nombres),
                                 chart_bodegas_existencias=json.dumps(chart_bodegas_existencias),
                                 chart_bodegas_criticos=json.dumps(chart_bodegas_criticos),
                                 chart_categorias_nombres=json.dumps(chart_categorias_nombres),
                                 chart_categorias_valores=json.dumps(chart_categorias_valores),
                                 chart_top_historico_nombres=json.dumps(chart_top_historico_nombres),
                                 chart_top_historico_valores=json.dumps(chart_top_historico_valores),
                                 chart_top_historico_unidades=json.dumps(chart_top_historico_unidades),
                                 chart_bottom_historico_nombres=json.dumps(chart_bottom_historico_nombres),
                                 chart_bottom_historico_valores=json.dumps(chart_bottom_historico_valores),
                                 chart_bottom_historico_unidades=json.dumps(chart_bottom_historico_unidades),
                                 chart_stock_muerto_nombres=json.dumps(chart_stock_muerto_nombres),
                                 chart_stock_muerto_valores=json.dumps(chart_stock_muerto_valores),
                                 chart_stock_muerto_unidades=json.dumps(chart_stock_muerto_unidades),
                                 current_user=current_user)

    except Exception as e:
        flash(f'Error al cargar el dashboard: {str(e)}', 'error')
        print(f"ERROR en bodega_dashboard: {str(e)}")
        traceback.print_exc()
        return render_template('bodega/dashboard.html',
                             pedidos_precio_personalizado=[],
                             productos_salidas_hoy=[],
                             kardex_hoy=[],
                             resumen_por_bodega=[],
                             resumen_dia_total={
                                 'total_movimientos': 0, 'total_productos_movidos': 0,
                                 'movs_entrada': 0, 'movs_salida': 0,
                                 'total_entradas': 0, 'total_salidas': 0, 'balance_neto': 0,
                                 'ayer_movimientos': 0, 'ayer_entradas': 0, 'ayer_salidas': 0,
                                 'delta_movimientos_pct': None, 'delta_entradas_pct': None, 'delta_salidas_pct': None,
                             },
                             resumen_inventario={
                                 'stock_total': 0, 'bodegas_activas': 0, 'productos_con_stock': 0,
                                 'productos_criticos': 0, 'productos_agotados': 0,
                                 'rutas_activas': 0, 'unidades_transito': 0, 'total_pendientes_atencion': 0,
                             },
                             desglose_tipos_hoy=[],
                             productos_stock_bajo=[],
                             top_productos_hoy=[],
                             info_bodegas=[],
                             id_bodega_filtro=None,
                             bodega_seleccionada=None,
                             sistema_info={},
                             cargas_pendientes_recepcion=[],
                             resumen_cargas_pendientes={'total_pendientes': 0, 'total_cantidad_pendiente': 0, 'total_monto_pendiente': 0, 'cargas_atrasadas': 0},
                             pedidos_pendientes=[],
                             resumen_pedidos_pendientes={'total_pendientes': 0, 'pendientes': 0, 'aprobados': 0, 'urgentes': 0, 'consolidados': 0, 'total_unidades': 0},
                             stock_muerto=[],
                             top_operadores=[],
                             proyeccion_agotamiento=[],
                             inventario_transito=[],
                             auditoria_ajustes=[],
                             fecha_hoy=datetime.now().strftime("%d/%m/%Y"),
                             chart_horas="[]",
                             chart_entradas_hora="[]",
                             chart_salidas_hora="[]",
                             chart_dias_labels="[]",
                             chart_dias_entradas="[]",
                             chart_dias_salidas="[]",
                             chart_dias_movs="[]",
                             chart_bodegas_nombres="[]",
                             chart_bodegas_existencias="[]",
                             chart_bodegas_criticos="[]",
                             chart_categorias_nombres="[]",
                             chart_categorias_valores="[]",
                             chart_top_historico_nombres="[]",
                             chart_top_historico_valores="[]",
                             chart_top_historico_unidades="[]",
                             chart_bottom_historico_nombres="[]",
                             chart_bottom_historico_valores="[]",
                             chart_bottom_historico_unidades="[]",
                             chart_stock_muerto_nombres="[]",
                             chart_stock_muerto_valores="[]",
                             chart_stock_muerto_unidades="[]",
                             current_user=current_user)


TIPO_COMPRA = TipoMovimientoCatalogo.COMPRA
TIPO_VENTA = TipoMovimientoCatalogo.VENTA
TIPO_PRODUCCION = TipoMovimientoCatalogo.PRODUCCION_GRANJA
TIPO_AJUSTE_POSITIVO = TipoMovimientoCatalogo.AJUSTE_POSITIVO
TIPO_AJUSTE_NEGATIVO = TipoMovimientoCatalogo.AJUSTE_NEGATIVO
TIPO_AJUSTE = TipoMovimientoCatalogo.AJUSTE_POSITIVO
TIPO_TRASLADO = TipoMovimientoCatalogo.TRANSFERENCIA_BODEGAS
TIPO_AJUSTE_ENTRADA = TipoMovimientoCatalogo.AJUSTE_ENTRADA_AUDITORIA
TIPO_TS = TipoMovimientoCatalogo.TRANSFERENCIA_SALIDA
TIPO_TE = TipoMovimientoCatalogo.TRANSFERENCIA_ENTRADA

# 1. LISTADO MEJORADO CON FILTROS
@bodega_bp.route('/bodega/movimientos/listado')
@admin_or_bodega_required
@bitacora_decorator("HISTORIAL-MOVIMIENTOS")
def bodega_historial_movimientos():
    """Historial completo de movimientos con filtros y aislamiento multiempresa"""
    try:
        page = max(1, request.args.get('page', 1, type=int) or 1)
        per_page = 20
        offset = (page - 1) * per_page
        id_empresa = session.get('id_empresa', 1)

        # Filtros
        tipo_filtro = (request.args.get('tipo', 'todos') or 'todos').strip()
        estado_filtro = request.args.get('estado', 'todas')
        fecha_inicio = request.args.get('fecha_inicio', '')
        fecha_fin = request.args.get('fecha_fin', '')

        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT mi.ID_Movimiento,
                       mi.Fecha,
                       mi.ID_TipoMovimiento,
                       mi.Estado,
                       mi.Observacion,
                       cm.Descripcion as Tipo_Movimiento_Descripcion,
                       cm.Letra,
                       bo.Nombre as Bodega_Origen_Nombre,
                       bd.Nombre as Bodega_Destino_Nombre,
                       p.Nombre as Proveedor_Nombre,
                       u.NombreUsuario as Usuario_Creacion_Nombre,
                       (SELECT COUNT(*) FROM detalle_movimientos_inventario
                        WHERE ID_Movimiento = mi.ID_Movimiento) as Cantidad_Productos,
                       NULL as Total_Costo_Seguro
                FROM movimientos_inventario mi
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                    AND p.ID_Empresa = mi.ID_Empresa
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE mi.ID_Empresa = %s
            """

            count_query = """
                SELECT COUNT(*) as total
                FROM movimientos_inventario mi
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.ID_Empresa = %s
            """

            params = [id_empresa]
            count_params = [id_empresa]

            if estado_filtro != 'todas':
                query += " AND mi.Estado = %s"
                count_query += " AND mi.Estado = %s"
                params.append(estado_filtro)
                count_params.append(estado_filtro)

            # Soporta tanto ID numérico como atajos semánticos (entrada/salida/transferencia/carga_ruta)
            if tipo_filtro != 'todos':
                tipo_low = tipo_filtro.lower()
                if tipo_low == 'entrada':
                    clause = f" AND {sql_es_entrada('cm')}"
                    query += clause
                    count_query += clause
                elif tipo_low == 'salida':
                    clause = f" AND {sql_es_salida('cm')}"
                    query += clause
                    count_query += clause
                elif tipo_low == 'transferencia':
                    clause = " AND mi.ID_TipoMovimiento IN (7, 12, 13)"
                    query += clause
                    count_query += clause
                elif tipo_low == 'carga_ruta':
                    clause = " AND (mi.ID_TipoMovimiento IN (3, 15) OR (mi.ID_TipoMovimiento = 12 AND mi.ID_Bodega_Destino IS NULL))"
                    query += clause
                    count_query += clause
                elif tipo_filtro.isdigit():
                    query += " AND mi.ID_TipoMovimiento = %s"
                    count_query += " AND mi.ID_TipoMovimiento = %s"
                    params.append(int(tipo_filtro))
                    count_params.append(int(tipo_filtro))
            
            if fecha_inicio:
                query += " AND mi.Fecha >= %s"
                count_query += " AND mi.Fecha >= %s"
                params.append(fecha_inicio)
                count_params.append(fecha_inicio)
            
            if fecha_fin:
                query += " AND mi.Fecha <= %s"
                count_query += " AND mi.Fecha <= %s"
                params.append(fecha_fin)
                count_params.append(fecha_fin)
            
            # Ordenar y paginar
            query += " ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC LIMIT %s OFFSET %s"
            params.extend([per_page, offset])
            
            # Ejecutar consulta de conteo
            cursor.execute(count_query, tuple(count_params))
            total = cursor.fetchone()['total']
            
            # Ejecutar consulta principal
            cursor.execute(query, tuple(params))
            movimientos = cursor.fetchall()
            
            # Obtener tipos de movimiento para filtro
            cursor.execute("SELECT * FROM catalogo_movimientos ORDER BY Descripcion")
            tipos_movimiento = cursor.fetchall()
            
            total_pages = (total + per_page - 1) // per_page
            
            return render_template('bodega/movimientos/historial_movimientos.html',
                                 movimientos=movimientos,
                                 tipos_movimiento=tipos_movimiento,
                                 tipo_filtro=tipo_filtro,
                                 estado_filtro=estado_filtro,
                                 fecha_inicio=fecha_inicio,
                                 fecha_fin=fecha_fin,
                                 page=page,
                                 total_pages=total_pages,
                                 total=total)
    except Exception as e:
        flash(f"Error al cargar historial: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_dashboard'))

# 2. NUEVA ENTRADA (Compra/Producción)
@bodega_bp.route('/bodega/movimientos/entrada/nueva')
@admin_or_bodega_required
def bodega_nueva_entrada_form():
    """Mostrar formulario para nueva entrada (compra/producción) - SIN PRECIOS"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            # Mostrar todos los tipos válidos de entrada (excluyendo TE que es de traslados)
            cursor.execute(f"""
                SELECT * FROM catalogo_movimientos cm
                WHERE {sql_es_entrada('cm')}
                  AND cm.ID_TipoMovimiento != %s
                ORDER BY cm.Descripcion
            """, (TIPO_TE,))
            tipos_movimiento = cursor.fetchall()

            # Obtener proveedores activos de la empresa
            cursor.execute("""
                SELECT * FROM proveedores
                WHERE LOWER(Estado) = 'activo'
                  AND (ID_Empresa = %s OR ID_Empresa IS NULL)
                ORDER BY Nombre
            """, (id_empresa,))
            proveedores = cursor.fetchall()

            # Obtener bodegas activas de la empresa
            cursor.execute("""
                SELECT * FROM bodegas
                WHERE LOWER(Estado) = 'activa'
                  AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()

            # Obtener productos activos de la empresa - SIN PRECIOS
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    p.Unidad_Medida,
                    um.Descripcion as Unidad_Descripcion,
                    p.Stock_Minimo,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(SUM(ib.Existencias), 0) as Existencias_Totales
                FROM productos p
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                    AND ib.ID_Bodega IN (SELECT ID_Bodega FROM bodegas WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s)
                WHERE (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND p.ID_Empresa = %s
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion,
                         p.Unidad_Medida, p.Stock_Minimo,
                         um.Descripcion, cp.Descripcion
                ORDER BY p.COD_Producto
                LIMIT 200
            """, (id_empresa, id_empresa))
            productos = cursor.fetchall()

            # Precargar stock por bodega en UNA sola consulta (elimina N+1 de hasta 100 queries)
            stock_por_prod = {}
            prod_ids = [p['ID_Producto'] for p in productos]
            if prod_ids and bodegas:
                placeholders = ','.join(['%s'] * len(prod_ids))
                cursor.execute(f"""
                    SELECT ib.ID_Producto, ib.ID_Bodega, COALESCE(ib.Existencias, 0) AS Existencias
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE ib.ID_Producto IN ({placeholders})
                      AND LOWER(b.Estado) = 'activa'
                      AND b.ID_Empresa = %s
                """, tuple(prod_ids) + (id_empresa,))
                for row in cursor.fetchall():
                    stock_por_prod[(row['ID_Producto'], row['ID_Bodega'])] = row['Existencias']

            productos_con_stock = []
            for producto in productos:
                producto_dict = dict(producto)
                producto_dict['stock_bodegas'] = [
                    {
                        'ID_Bodega': b['ID_Bodega'],
                        'Bodega': b['Nombre'],
                        'Existencias': stock_por_prod.get((producto['ID_Producto'], b['ID_Bodega']), 0),
                    }
                    for b in bodegas
                ]
                productos_con_stock.append(producto_dict)

            fecha_hoy = datetime.now().strftime('%Y-%m-%d')

            # Obtener IDs de tipos de producción
            try:
                cursor.execute(f"""
                    SELECT ID_TipoMovimiento FROM catalogo_movimientos cm
                    WHERE {sql_es_entrada('cm')}
                      AND (UPPER(cm.Descripcion) LIKE '%%PRODUCCIÓN%%'
                           OR UPPER(cm.Descripcion) LIKE '%%FABRICACIÓN%%'
                           OR UPPER(cm.Descripcion) LIKE '%%PRODUCCION%%')
                """)
                tipos_produccion = [str(t['ID_TipoMovimiento']) for t in cursor.fetchall()]
            except Exception as e:
                print(f"Error al obtener tipos de producción: {e}")
                tipos_produccion = [str(TIPO_PRODUCCION)]

            return render_template('bodega/movimientos/nueva_entrada.html',
                                 tipos_movimiento=tipos_movimiento,
                                 proveedores=proveedores,
                                 bodegas=bodegas,
                                 productos=productos_con_stock,
                                 fecha_hoy=fecha_hoy,
                                 tipos_produccion=tipos_produccion)
    except Exception as e:
        print(f"Error al cargar formulario: {str(e)}")
        flash(f"Error al cargar formulario: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))

# 3. PROCESAR ENTRADA
@bodega_bp.route('/bodega/movimientos/entrada/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR-ENTRADA")
def bodega_procesar_entrada():
    """Procesar nueva entrada (compra/producción/ajuste positivo) - SIN PRECIO DE VENTA"""
    try:
        if not current_user.is_authenticated:
            flash("Debe iniciar sesión para realizar esta acción", 'error')
            return redirect(url_for('auth.login'))

        user_id = current_user.id
        id_empresa = session.get('id_empresa', 1)

        fecha = request.form.get('fecha')
        id_tipo_movimiento = request.form.get('id_tipo_movimiento')
        id_bodega = request.form.get('id_bodega')

        if not all([fecha, id_tipo_movimiento, id_bodega]):
            flash("Fecha, tipo de movimiento y bodega son requeridos", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        try:
            id_tipo_movimiento = int(id_tipo_movimiento)
            id_bodega = int(id_bodega)
        except ValueError:
            flash("ID de tipo de movimiento o bodega no válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        productos_json = request.form.get('productos')
        if not productos_json:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        try:
            productos = json.loads(productos_json)
        except json.JSONDecodeError:
            flash("Formato de productos no válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        if not isinstance(productos, list) or not productos:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        # Parsear y validar productos ANTES de abrir inserción (evita cabeceras huérfanas)
        items_parseados = []
        for prod in productos:
            if not isinstance(prod, dict) or not prod.get('id_producto'):
                continue
            try:
                id_producto = int(prod['id_producto'])
            except (TypeError, ValueError):
                flash("Producto inválido en el formulario", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            cantidad = _parse_decimal_seguro(prod.get('cantidad'))
            if cantidad is None or cantidad <= 0:
                flash(f"La cantidad del producto #{id_producto} debe ser mayor a 0", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            costo_unitario = _parse_decimal_seguro(prod.get('costo_unitario', 0), Decimal('0'))
            precio_unitario = _parse_decimal_seguro(prod.get('precio_unitario', 0), Decimal('0'))
            if costo_unitario < 0 or precio_unitario < 0:
                flash("Los costos y precios no pueden ser negativos", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            items_parseados.append({
                'id_producto': id_producto,
                'cantidad': cantidad,
                'costo_unitario': costo_unitario,
                'precio_unitario': precio_unitario,
            })

        if not items_parseados:
            flash("Debe agregar al menos un producto válido con cantidad mayor a 0", 'error')
            return redirect(url_for('bodega.bodega_nueva_entrada_form'))

        with get_db_cursor(commit=True) as cursor:
            # Validar tipo de movimiento
            cursor.execute("""
                SELECT ID_TipoMovimiento, Adicion, Letra
                FROM catalogo_movimientos
                WHERE ID_TipoMovimiento = %s
            """, (id_tipo_movimiento,))
            tipo_mov = cursor.fetchone()
            if not tipo_mov or not es_tipo_entrada(tipo_mov.get('Adicion'), tipo_mov.get('Letra')):
                flash("Tipo de movimiento no válido para entrada", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            # Obtener empresa del usuario y validar pertenencia de la bodega
            cursor.execute("SELECT ID_Empresa FROM usuarios WHERE ID_Usuario = %s", (user_id,))
            usuario_data = cursor.fetchone()
            id_empresa = usuario_data['ID_Empresa'] if usuario_data and usuario_data.get('ID_Empresa') else id_empresa

            cursor.execute("""
                SELECT ID_Bodega FROM bodegas
                WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
            """, (id_bodega, id_empresa))
            if not cursor.fetchone():
                flash("La bodega seleccionada no es válida o está inactiva", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            # Validar en lote que todos los productos existen, están activos y pertenecen a la empresa
            prod_ids_unicos = sorted({item['id_producto'] for item in items_parseados})
            placeholders = ','.join(['%s'] * len(prod_ids_unicos))
            cursor.execute(f"""
                SELECT ID_Producto FROM productos
                WHERE ID_Producto IN ({placeholders})
                  AND (Estado IS NULL OR LOWER(Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND ID_Empresa = %s
            """, tuple(prod_ids_unicos) + (id_empresa,))
            prods_validos = {row['ID_Producto'] for row in cursor.fetchall()}
            faltantes = [pid for pid in prod_ids_unicos if pid not in prods_validos]
            if faltantes:
                flash("Uno o más productos no existen, están inactivos o no pertenecen a su empresa", 'error')
                return redirect(url_for('bodega.bodega_nueva_entrada_form'))

            # Insertar movimiento principal
            cursor.execute("""
                INSERT INTO movimientos_inventario
                (ID_TipoMovimiento, Fecha, ID_Proveedor, Tipo_Compra,
                 ID_Bodega, N_Factura_Externa, Observacion,
                 ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (
                id_tipo_movimiento,
                fecha,
                request.form.get('id_proveedor') or None,
                request.form.get('tipo_compra') or None,
                id_bodega,
                request.form.get('n_factura_externa') or None,
                request.form.get('observacion') or None,
                id_empresa,
                user_id
            ))
            id_movimiento = cursor.lastrowid

            # Insertar detalles y actualizar inventario_bodega de forma atómica
            for item in items_parseados:
                subtotal = item['cantidad'] * item['costo_unitario']
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario,
                     Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_movimiento,
                    item['id_producto'],
                    item['cantidad'],
                    item['costo_unitario'],
                    item['precio_unitario'],
                    subtotal,
                    user_id
                ))

                cursor.execute("""
                    INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                    Existencias = Existencias + VALUES(Existencias)
                """, (id_bodega, item['id_producto'], item['cantidad']))

            flash(f"✅ Entrada registrada exitosamente! ID: {id_movimiento}", 'success')
            return redirect(url_for('bodega.bodega_detalle_movimiento', id_movimiento=id_movimiento))

    except Exception as e:
        print(f"Error completo: {e}")
        flash(f"❌ Error al procesar entrada: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_nueva_entrada_form'))

def obtener_existencias_producto(id_producto):
    """Obtener existencias totales de un producto sumando todas las bodegas"""
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT COALESCE(SUM(Existencias), 0) as Existencias_Totales
            FROM inventario_bodega
            WHERE ID_Producto = %s
        """, (id_producto,))
        
        result = cursor.fetchone()
        return result['Existencias_Totales'] if result else 0

# 4. NUEVA SALIDA (Venta/Consumo)
@bodega_bp.route('/bodega/movimientos/salida/nueva')
@admin_or_bodega_required
def bodega_nueva_salida_form():
    """Mostrar formulario para nueva salida (venta/consumo)"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            # Mostrar todos los tipos de salida válidos (excluyendo TS que es de traslados)
            cursor.execute(f"""
                SELECT * FROM catalogo_movimientos cm
                WHERE {sql_es_salida('cm')}
                  AND cm.ID_TipoMovimiento != %s
                ORDER BY cm.Descripcion
            """, (TIPO_TS,))
            tipos_movimiento = cursor.fetchall()

            # Obtener bodegas activas de la empresa
            cursor.execute("""
                SELECT * FROM bodegas
                WHERE LOWER(Estado) = 'activa'
                  AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()

            # Obtener clientes activos de la empresa
            cursor.execute("""
                SELECT * FROM clientes
                WHERE LOWER(Estado) = 'activo'
                  AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()
            
            # Obtener facturas pendientes - CORREGIDO: formateo de fecha
            cursor.execute("""
                SELECT f.ID_Factura, f.Fecha, c.Nombre as Cliente,
                       (SELECT COUNT(*) FROM detalle_facturacion 
                        WHERE ID_Factura = f.ID_Factura) as Items
                FROM facturacion f
                JOIN clientes c ON f.IDCliente = c.ID_Cliente
                WHERE f.ID_Empresa = %s
                AND f.Fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                ORDER BY f.Fecha DESC
                LIMIT 50
            """, (session.get('id_empresa', 1),))
            
            facturas = cursor.fetchall()
            
            # Formatear fechas para el template
            for factura in facturas:
                if factura['Fecha']:
                    factura['Fecha_formatted'] = factura['Fecha'].strftime('%Y-%m-%d')
                else:
                    factura['Fecha_formatted'] = ''

            fecha_hoy = datetime.now().strftime('%Y-%m-%d')
            
            return render_template('bodega/movimientos/nueva_salida.html',
                                 tipos_movimiento=tipos_movimiento,
                                 bodegas=bodegas,
                                 clientes=clientes,
                                 facturas=facturas,
                                 fecha_hoy=fecha_hoy)
    except Exception as e:
        flash(f"Error al cargar formulario: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))

# 5. PROCESAR SALIDA
@bodega_bp.route('/bodega/movimientos/salida/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR-SALIDA")
def bodega_procesar_salida():
    """Procesar nueva salida (venta/consumo/ajuste negativo)"""
    try:
        if not current_user.is_authenticated:
            flash("Debe iniciar sesión para realizar esta acción", 'error')
            return redirect(url_for('auth.login'))

        user_id = current_user.id
        id_empresa = session.get('id_empresa', 1)

        fecha = request.form.get('fecha')
        id_tipo_movimiento = request.form.get('id_tipo_movimiento')
        id_bodega = request.form.get('id_bodega')

        if not all([fecha, id_tipo_movimiento, id_bodega]):
            flash("Fecha, tipo de movimiento y bodega son requeridos", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        try:
            id_tipo_movimiento = int(id_tipo_movimiento)
            id_bodega = int(id_bodega)
        except ValueError:
            flash("ID de tipo de movimiento o bodega no válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        productos_json = request.form.get('productos')
        if not productos_json:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        try:
            productos = json.loads(productos_json)
        except json.JSONDecodeError:
            flash("Formato de productos no válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        if not isinstance(productos, list) or not productos:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        # Parsear y consolidar cantidades por producto (evita bypass por ítems duplicados y negativos)
        items_parseados = []
        totales_por_producto = {}
        for prod in productos:
            if not isinstance(prod, dict) or not prod.get('id_producto'):
                continue
            try:
                id_producto = int(prod['id_producto'])
            except (TypeError, ValueError):
                flash("Producto inválido en la salida", 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            cantidad = _parse_decimal_seguro(prod.get('cantidad'))
            if cantidad is None or cantidad <= 0:
                flash(f"La cantidad del producto #{id_producto} debe ser mayor a 0", 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            precio_unitario = _parse_decimal_seguro(prod.get('precio_unitario', 0), Decimal('0'))
            if precio_unitario < 0:
                flash("El precio unitario no puede ser negativo", 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            items_parseados.append({
                'id_producto': id_producto,
                'cantidad': cantidad,
                'precio_unitario': precio_unitario,
            })
            totales_por_producto[id_producto] = totales_por_producto.get(id_producto, Decimal('0')) + cantidad

        if not items_parseados:
            flash("Debe agregar al menos un producto válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_salida_form'))

        with get_db_cursor(commit=True) as cursor:
            # Validar tipo de salida
            cursor.execute("""
                SELECT ID_TipoMovimiento, Adicion, Letra
                FROM catalogo_movimientos
                WHERE ID_TipoMovimiento = %s
            """, (id_tipo_movimiento,))
            tipo_mov = cursor.fetchone()
            if not tipo_mov or not es_tipo_salida(tipo_mov.get('Adicion'), tipo_mov.get('Letra')):
                flash("Tipo de movimiento no válido para salida", 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            cursor.execute("SELECT ID_Empresa FROM usuarios WHERE ID_Usuario = %s", (user_id,))
            usuario_data = cursor.fetchone()
            id_empresa = usuario_data['ID_Empresa'] if usuario_data and usuario_data.get('ID_Empresa') else id_empresa

            # Validar pertenencia de la bodega
            cursor.execute("""
                SELECT ID_Bodega FROM bodegas
                WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
            """, (id_bodega, id_empresa))
            if not cursor.fetchone():
                flash("La bodega seleccionada no es válida o está inactiva", 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            # Bloquear filas de stock y validar en lote (FOR UPDATE + cantidades agregadas)
            prod_ids_ordenados = sorted(totales_por_producto.keys())
            placeholders = ','.join(['%s'] * len(prod_ids_ordenados))
            cursor.execute(f"""
                SELECT ID_Producto, Descripcion
                FROM productos
                WHERE ID_Producto IN ({placeholders})
                  AND (Estado IS NULL OR LOWER(Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND ID_Empresa = %s
            """, tuple(prod_ids_ordenados) + (id_empresa,))
            prods_map = {row['ID_Producto']: row['Descripcion'] for row in cursor.fetchall()}

            cursor.execute(f"""
                SELECT ID_Producto, COALESCE(Existencias, 0) AS Existencias
                FROM inventario_bodega
                WHERE ID_Bodega = %s AND ID_Producto IN ({placeholders})
                ORDER BY ID_Producto ASC
                FOR UPDATE
            """, (id_bodega,) + tuple(prod_ids_ordenados))
            stock_map = {row['ID_Producto']: Decimal(str(row['Existencias'])) for row in cursor.fetchall()}

            productos_insuficientes = []
            for pid in prod_ids_ordenados:
                if pid not in prods_map:
                    productos_insuficientes.append({
                        'producto': f'Producto #{pid}',
                        'solicitado': float(totales_por_producto[pid]),
                        'disponible': 0.0,
                    })
                    continue
                stock_disp = stock_map.get(pid, Decimal('0'))
                cant_nec = totales_por_producto[pid]
                if stock_disp < cant_nec:
                    productos_insuficientes.append({
                        'producto': prods_map[pid],
                        'solicitado': float(cant_nec),
                        'disponible': float(stock_disp),
                    })

            if productos_insuficientes:
                mensaje_error = "Stock insuficiente:<br>"
                for item in productos_insuficientes:
                    mensaje_error += f"- {item['producto']}: Solicitado {item['solicitado']:.2f}, Disponible {item['disponible']:.2f}<br>"
                flash(mensaje_error, 'error')
                return redirect(url_for('bodega.bodega_nueva_salida_form'))

            # Precargar costos reales de última entrada en lote (NO sobrescribir con precio de venta)
            costos_map = _obtener_ultimos_costos_batch(cursor, prod_ids_ordenados, id_empresa)

            id_factura_venta = None

            # SI ES VENTA, MANEJAR FACTURACIÓN Y CUENTAS POR COBRAR
            if id_tipo_movimiento == TIPO_VENTA:
                id_cliente = request.form.get('id_cliente')
                id_factura_existente = request.form.get('id_factura_venta')
                tipo_pago = (request.form.get('tipo_pago') or 'CONTADO').strip().upper()

                if not id_cliente and not id_factura_existente:
                    flash("Para ventas debe seleccionar un cliente o una factura existente", 'error')
                    return redirect(url_for('bodega.bodega_nueva_salida_form'))

                if id_factura_existente:
                    id_factura_venta = int(id_factura_existente)
                    cursor.execute("""
                        SELECT ID_Factura FROM facturacion
                        WHERE ID_Factura = %s AND ID_Empresa = %s
                    """, (id_factura_venta, id_empresa))
                    if not cursor.fetchone():
                        flash("Factura no encontrada o no pertenece a su empresa", 'error')
                        return redirect(url_for('bodega.bodega_nueva_salida_form'))

                elif id_cliente:
                    id_cliente = int(id_cliente)
                    cursor.execute("""
                        SELECT Nombre, COALESCE(Saldo_Pendiente_Total, 0) as Saldo_Pendiente_Total
                        FROM clientes
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (id_cliente, id_empresa))
                    cliente_res = cursor.fetchone()
                    if not cliente_res:
                        flash("Cliente no encontrado o no pertenece a su empresa", 'error')
                        return redirect(url_for('bodega.bodega_nueva_salida_form'))
                    saldo_anterior = float(cliente_res['Saldo_Pendiente_Total'] or 0)
                    nombre_cliente = cliente_res['Nombre']

                    cursor.execute("""
                        INSERT INTO facturacion
                        (Fecha, IDCliente, Credito_Contado, Observacion,
                         ID_Empresa, ID_Usuario_Creacion, Saldo_Anterior_Cliente)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (
                        fecha,
                        id_cliente,
                        1 if tipo_pago == 'CREDITO' else 0,
                        request.form.get('observacion_factura') or None,
                        id_empresa,
                        user_id,
                        saldo_anterior
                    ))
                    id_factura_venta = cursor.lastrowid

                    total_venta = Decimal('0')
                    for item in items_parseados:
                        total_item = item['cantidad'] * item['precio_unitario']
                        total_venta += total_item
                        cursor.execute("""
                            INSERT INTO detalle_facturacion
                            (ID_Factura, ID_Producto, Cantidad, Costo, Total)
                            VALUES (%s, %s, %s, %s, %s)
                        """, (
                            id_factura_venta,
                            item['id_producto'],
                            item['cantidad'],
                            item['precio_unitario'],
                            total_item
                        ))

                    if tipo_pago == 'CREDITO':
                        fecha_vencimiento = (datetime.strptime(fecha, '%Y-%m-%d') + timedelta(days=30)).strftime('%Y-%m-%d')
                        cursor.execute("""
                            INSERT INTO cuentas_por_cobrar
                            (Fecha, ID_Cliente, Num_Documento, Observacion,
                             Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                             ID_Empresa, Saldo_Pendiente, ID_Factura, ID_Usuario_Creacion)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """, (
                            fecha,
                            id_cliente,
                            f"FACT-{id_factura_venta:06d}",
                            f"Venta a crédito - Factura #{id_factura_venta}",
                            fecha_vencimiento,
                            1,
                            total_venta,
                            id_empresa,
                            total_venta,
                            id_factura_venta,
                            user_id
                        ))
                        cursor.execute("""
                            UPDATE clientes
                            SET Saldo_Pendiente_Total = COALESCE(Saldo_Pendiente_Total, 0) + %s,
                                Fecha_Ultimo_Movimiento = NOW(),
                                ID_Ultima_Factura = %s
                            WHERE ID_Cliente = %s
                        """, (total_venta, id_factura_venta, id_cliente))
                    else:
                        cursor.execute("""
                            INSERT INTO caja_movimientos (
                                Fecha, Tipo_Movimiento, Descripcion, Monto,
                                ID_Factura, ID_Usuario, Referencia_Documento
                            )
                            VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, %s)
                        """, (
                            f'Venta al contado - Factura #{id_factura_venta} - Cliente: {nombre_cliente}',
                            total_venta,
                            id_factura_venta,
                            user_id,
                            f'FAC-{id_factura_venta:05d}'
                        ))
                        cursor.execute("""
                            UPDATE clientes
                            SET Fecha_Ultimo_Movimiento = NOW(),
                                ID_Ultima_Factura = %s
                            WHERE ID_Cliente = %s
                        """, (id_factura_venta, id_cliente))

                    flash(f"✅ Factura #{id_factura_venta} creada exitosamente", 'success')
                    if tipo_pago == 'CREDITO':
                        flash(f"📝 Cuenta por cobrar registrada por C${total_venta:,.2f} - Vence: {fecha_vencimiento}", 'info')

            # Insertar movimiento de inventario (SALIDA)
            cursor.execute("""
                INSERT INTO movimientos_inventario
                (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Factura_Venta,
                 Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (
                id_tipo_movimiento,
                fecha,
                id_bodega,
                id_factura_venta,
                request.form.get('observacion') or None,
                id_empresa,
                user_id
            ))
            id_movimiento = cursor.lastrowid

            # Insertar detalles y descontar stock atómicamente (sin except silencioso)
            for item in items_parseados:
                id_producto = item['id_producto']
                cantidad = item['cantidad']
                precio_unitario = item['precio_unitario']
                costo_real = costos_map.get(id_producto, Decimal('0'))
                valor_unit_subtotal = precio_unitario if id_tipo_movimiento == TIPO_VENTA and precio_unitario > 0 else costo_real
                subtotal = cantidad * valor_unit_subtotal

                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario,
                     Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_movimiento,
                    id_producto,
                    cantidad,
                    costo_real,
                    precio_unitario,
                    subtotal,
                    user_id
                ))

                cursor.execute("""
                    UPDATE inventario_bodega
                    SET Existencias = Existencias - %s
                    WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                """, (cantidad, id_bodega, id_producto, cantidad))
                if cursor.rowcount == 0:
                    raise ValueError(f"Stock insuficiente para {prods_map.get(id_producto, f'producto #{id_producto}')}")

            flash(f"✅ Salida registrada exitosamente! ID Movimiento: {id_movimiento}", 'success')

            if id_tipo_movimiento == TIPO_VENTA and id_factura_venta:
                return redirect(url_for('admin.admin_detalles_venta', id_factura=id_factura_venta))
            return redirect(url_for('bodega.bodega_detalle_movimiento', id_movimiento=id_movimiento))

    except Exception as e:
        flash(f"❌ Error al procesar salida: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_nueva_salida_form'))

# API para obtener productos con stock por bodega (para salidas)
@bodega_bp.route('/api/productos/stock-bodega')
@admin_or_bodega_required
def api_productos_stock_bodega():
    """API para obtener productos con stock disponible en una bodega específica"""
    try:
        bodega_id = request.args.get('bodega') or request.args.get('id_bodega')
        
        if not bodega_id:
            return jsonify({'error': 'Se requiere ID de bodega', 'status': 'error', 'success': False}), 400
        
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            # Obtener productos activos con stock en la bodega específica (aislado por empresa)
            cursor.execute("""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto, 
                    p.Descripcion, 
                    p.Unidad_Medida, 
                    um.Descripcion as Unidad_Descripcion,
                    um.Abreviatura as Unidad_Abreviatura,
                    p.Precio_Mercado as Precio_Venta, 
                    p.Stock_Minimo,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(ib.Existencias, 0) as Stock_Bodega,
                    COALESCE(ib.Existencias, 0) as Existencias,
                    COALESCE((
                        SELECT SUM(ib_total.Existencias) 
                        FROM inventario_bodega ib_total
                        INNER JOIN bodegas b_tot ON ib_total.ID_Bodega = b_tot.ID_Bodega
                        WHERE ib_total.ID_Producto = p.ID_Producto
                          AND b_tot.ID_Empresa = %s
                          AND LOWER(b_tot.Estado) = 'activa'
                    ), 0) as Existencias_Totales
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto 
                    AND ib.ID_Bodega = %s
                INNER JOIN bodegas b_sel ON ib.ID_Bodega = b_sel.ID_Bodega
                    AND b_sel.ID_Empresa = %s
                    AND LOWER(b_sel.Estado) = 'activa'
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                WHERE (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0'))
                    AND p.ID_Empresa = %s
                    AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY p.Descripcion
            """, (id_empresa, bodega_id, id_empresa, id_empresa))
            
            productos = cursor.fetchall()
            
            # Convertir a lista de diccionarios y formatear números
            productos_list = []
            for producto in productos:
                producto_dict = dict(producto)
                producto_dict['Precio_Venta'] = float(producto_dict['Precio_Venta'] or 0)
                producto_dict['Stock_Bodega'] = float(producto_dict['Stock_Bodega'] or 0)
                producto_dict['Existencias'] = float(producto_dict['Existencias'] or 0)
                producto_dict['Existencias_Totales'] = float(producto_dict['Existencias_Totales'] or 0)
                producto_dict['Stock_Minimo'] = float(producto_dict['Stock_Minimo'] or 0)
                productos_list.append(producto_dict)
            
            return jsonify({
                'status': 'success',
                'success': True,
                'productos': productos_list,
                'total': len(productos_list)
            })
            
    except Exception as e:
        print(f"Error en API productos stock bodega: {e}")
        return jsonify({'error': str(e), 'status': 'error', 'success': False}), 500

# 6. FORMULARIO TRANSFERENCIA
@bodega_bp.route('/bodega/movimientos/transferencia/nueva')
@admin_or_bodega_required
def bodega_nueva_transferencia_form():
    """Mostrar formulario para transferencia entre bodegas"""
    try:
        with get_db_cursor(commit=False) as cursor:
            # Obtener bodegas de la empresa del usuario
            id_empresa = session.get('id_empresa', 1)
            cursor.execute("""
                SELECT ID_Bodega, Nombre, Ubicacion 
                FROM bodegas 
                WHERE Estado = 'activa' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()
            
            if not bodegas or len(bodegas) < 2:
                flash("Debe haber al menos 2 bodegas activas para hacer transferencias", 'error')
                return redirect(url_for('bodega.bodega_historial_movimientos'))
            
            # Obtener fecha actual
            from datetime import datetime
            fecha_actual = datetime.now().strftime('%Y-%m-%d')
            
            return render_template('bodega/movimientos/nueva_transferencia.html',
                                 bodegas=bodegas,
                                 fecha_actual=fecha_actual)
    except Exception as e:
        flash(f"Error al cargar formulario: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))

# 2. PROCESAR TRANSFERENCIA (CON TS Y TE SEPARADOS)
@bodega_bp.route('/bodega/movimientos/transferencia/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR-TRANSFERENCIA")
def bodega_procesar_transferencia():
    """Procesar transferencia entre bodegas - Crea TS (salida) y TE (entrada) separados"""
    try:
        # Obtener datos del formulario
        fecha = request.form.get('fecha')
        id_bodega_origen = request.form.get('id_bodega_origen')
        id_bodega_destino = request.form.get('id_bodega_destino')
        ubicacion_entrega = request.form.get('ubicacion_entrega', '').strip()
        observacion = request.form.get('observacion', '').strip()
        
        # Validaciones básicas
        if not all([fecha, id_bodega_origen, id_bodega_destino]):
            flash("Fecha y bodegas son requeridas", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
        
        try:
            id_bodega_origen = int(id_bodega_origen)
            id_bodega_destino = int(id_bodega_destino)
        except ValueError:
            flash("bodegas inválidas", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
        
        if id_bodega_origen == id_bodega_destino:
            flash("La bodega de origen y destino no pueden ser la misma", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
        
        # Validar productos
        productos_json = request.form.get('productos')
        if not productos_json or productos_json == '[]':
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
        
        productos = json.loads(productos_json)
        
        # Validar que haya productos
        if not productos:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
        
        # Obtener usuario y empresa
        id_usuario = current_user.id
        id_empresa = session.get('id_empresa', 1)

        ID_TS = TIPO_TS  # 12: Traslado Salida
        ID_TE = TIPO_TE  # 13: Traslado Entrada

        # Parsear y consolidar cantidades por producto (evita duplicados que burlen el stock y negativos)
        totales_por_producto = {}
        orden_productos = []
        for prod in productos:
            if not isinstance(prod, dict) or not prod.get('id_producto'):
                continue
            try:
                producto_id = int(prod['id_producto'])
            except (TypeError, ValueError):
                flash("Producto inválido en la transferencia", 'error')
                return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

            cantidad = _parse_decimal_seguro(prod.get('cantidad'))
            if cantidad is None or cantidad <= 0:
                flash(f"La cantidad para producto ID {producto_id} debe ser mayor a 0", 'error')
                return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

            if producto_id not in totales_por_producto:
                orden_productos.append(producto_id)
                totales_por_producto[producto_id] = Decimal('0')
            totales_por_producto[producto_id] += cantidad

        if not orden_productos:
            flash("Debe agregar al menos un producto válido", 'error')
            return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

        with get_db_cursor(commit=True) as cursor:
            # Validar que ambas bodegas existan, estén activas y pertenezcan a la empresa
            cursor.execute("""
                SELECT ID_Bodega, Nombre
                FROM bodegas
                WHERE ID_Bodega IN (%s, %s)
                  AND LOWER(Estado) = 'activa'
                  AND ID_Empresa = %s
            """, (id_bodega_origen, id_bodega_destino, id_empresa))

            bodegas_validas = cursor.fetchall()
            if len(bodegas_validas) != 2:
                flash("Una o ambas bodegas no son válidas", 'error')
                return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

            bodega_origen_nombre = next((b['Nombre'] for b in bodegas_validas if b['ID_Bodega'] == id_bodega_origen), 'Origen')
            bodega_destino_nombre = next((b['Nombre'] for b in bodegas_validas if b['ID_Bodega'] == id_bodega_destino), 'Destino')

            # Validar productos y bloquear stock origen con FOR UPDATE en una sola consulta
            prod_ids_ordenados = sorted(orden_productos)
            placeholders = ','.join(['%s'] * len(prod_ids_ordenados))
            cursor.execute(f"""
                SELECT ID_Producto, Descripcion, Precio_Mercado AS Precio_Venta, COD_Producto
                FROM productos
                WHERE ID_Producto IN ({placeholders})
                  AND (Estado IS NULL OR LOWER(Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND ID_Empresa = %s
            """, tuple(prod_ids_ordenados) + (id_empresa,))
            prods_map = {row['ID_Producto']: row for row in cursor.fetchall()}

            cursor.execute(f"""
                SELECT ID_Producto, COALESCE(Existencias, 0) AS Existencias
                FROM inventario_bodega
                WHERE ID_Bodega = %s AND ID_Producto IN ({placeholders})
                ORDER BY ID_Producto ASC
                FOR UPDATE
            """, (id_bodega_origen,) + tuple(prod_ids_ordenados))
            stock_map = {row['ID_Producto']: Decimal(str(row['Existencias'])) for row in cursor.fetchall()}

            productos_insuficientes = []
            productos_validos = []
            for producto_id in orden_productos:
                cantidad = totales_por_producto[producto_id]
                producto_existe = prods_map.get(producto_id)
                if not producto_existe:
                    productos_insuficientes.append({
                        'producto': f'ID {producto_id}',
                        'error': 'Producto no existe, está inactivo o no pertenece a su empresa'
                    })
                    continue

                stock_disponible = stock_map.get(producto_id, Decimal('0'))
                if stock_disponible < cantidad:
                    productos_insuficientes.append({
                        'producto': f"{producto_existe['COD_Producto'] or ''} {producto_existe['Descripcion']}",
                        'solicitado': float(cantidad),
                        'disponible': float(stock_disponible),
                        'faltante': float(cantidad - stock_disponible)
                    })
                else:
                    productos_validos.append({
                        'id_producto': producto_id,
                        'cantidad': cantidad,
                        'descripcion': producto_existe['Descripcion'],
                        'codigo': producto_existe['COD_Producto'],
                        'precio_venta': producto_existe['Precio_Venta'],
                        'stock_origen': stock_disponible
                    })

            if productos_insuficientes:
                mensaje_error = f"<strong>Stock insuficiente en bodega '{bodega_origen_nombre}':</strong><br><br>"
                for item in productos_insuficientes:
                    if 'error' in item:
                        mensaje_error += f"❌ <strong>{item['producto']}</strong>: {item['error']}<br>"
                    else:
                        mensaje_error += f"❌ <strong>{item['producto']}</strong>:<br>"
                        mensaje_error += f"&nbsp;&nbsp;Solicitado: {item['solicitado']:.2f}<br>"
                        mensaje_error += f"&nbsp;&nbsp;Disponible: {item['disponible']:.2f}<br>"
                        mensaje_error += f"&nbsp;&nbsp;<strong>Faltan: {item['faltante']:.2f}</strong><br>"
                flash(mensaje_error, 'error')
                return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

            if not productos_validos:
                flash("No hay productos válidos para transferir", 'error')
                return redirect(url_for('bodega.bodega_nueva_transferencia_form'))

            # Precargar costos de última entrada en lote (elimina N+1)
            costos_map = _obtener_ultimos_costos_batch(cursor, prod_ids_ordenados, id_empresa)

            # 1. CREAR MOVIMIENTO DE SALIDA (TS - ID 12)
            obs_salida = f"Salida por traslado a {bodega_destino_nombre}"
            if observacion:
                obs_salida += f" - {observacion}"

            cursor.execute("""
                INSERT INTO movimientos_inventario
                (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino,
                 UbicacionEntrega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (
                ID_TS, fecha, id_bodega_origen, id_bodega_destino,
                ubicacion_entrega, obs_salida, id_empresa, id_usuario
            ))
            id_movimiento_salida = cursor.lastrowid

            # 2. CREAR MOVIMIENTO DE ENTRADA (TE - ID 13) ENLAZADO AL TS
            obs_entrada = f"Entrada por traslado desde {bodega_origen_nombre}"
            if observacion:
                obs_entrada += f" - {observacion}"
            obs_entrada += f" [PAR-TS:#{id_movimiento_salida}]"

            cursor.execute("""
                INSERT INTO movimientos_inventario
                (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino,
                 UbicacionEntrega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (
                ID_TE, fecha, id_bodega_destino, id_bodega_origen,
                ubicacion_entrega, obs_entrada, id_empresa, id_usuario
            ))
            id_movimiento_entrada = cursor.lastrowid

            # Enlazar TS -> TE en Observacion para anulación atómica de pares
            cursor.execute("""
                UPDATE movimientos_inventario
                SET Observacion = CONCAT(COALESCE(Observacion, ''), ' [PAR-TE:#', %s, ']')
                WHERE ID_Movimiento = %s
            """, (id_movimiento_entrada, id_movimiento_salida))

            # 3. PROCESAR CADA PRODUCTO (PARA AMBOS MOVIMIENTOS)
            total_productos = 0
            total_unidades = Decimal('0')

            for prod in productos_validos:
                producto_id = prod['id_producto']
                cantidad = prod['cantidad']
                costo_unitario = costos_map.get(producto_id, Decimal('0'))
                subtotal = cantidad * costo_unitario

                # A. INSERTAR EN SALIDA (TS)
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario,
                     Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_movimiento_salida, producto_id, cantidad,
                    costo_unitario, prod['precio_venta'], subtotal, id_usuario
                ))

                # B. INSERTAR EN ENTRADA (TE)
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario,
                     Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_movimiento_entrada, producto_id, cantidad,
                    costo_unitario, prod['precio_venta'], subtotal, id_usuario
                ))

                # A. DESCONTAR de bodega origen (lanzar error si falla para hacer rollback completo)
                cursor.execute("""
                    UPDATE inventario_bodega
                    SET Existencias = Existencias - %s
                    WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                """, (cantidad, id_bodega_origen, producto_id, cantidad))

                if cursor.rowcount == 0:
                    raise ValueError(f"Stock insuficiente o producto {prod['codigo']} no encontrado en bodega origen")

                # B. AGREGAR a bodega destino
                cursor.execute("""
                    INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                    Existencias = Existencias + VALUES(Existencias)
                """, (id_bodega_destino, producto_id, cantidad))

                total_productos += 1
                total_unidades += cantidad

            flash(
                f"✅ <strong>Transferencia completada exitosamente!</strong><br><br>"
                f"📤 <strong>Salida #{id_movimiento_salida}</strong> (Traslado Salida)<br>"
                f"&nbsp;&nbsp;Desde: {bodega_origen_nombre}<br>"
                f"📥 <strong>Entrada #{id_movimiento_entrada}</strong> (Traslado Entrada)<br>"
                f"&nbsp;&nbsp;Hacia: {bodega_destino_nombre}<br>"
                f"📦 Productos transferidos: {total_productos}<br>"
                f"📊 Total unidades: {total_unidades:.2f}<br><br>"
                f"<small>Se registraron 2 movimientos enlazados para trazabilidad y anulación atómica</small>",
                'success'
            )

            return redirect(url_for('bodega.bodega_detalle_movimiento', id_movimiento=id_movimiento_salida))
            
    except Exception as e:
        import traceback
        print(f"Error en procesar transferencia: {str(e)}")
        print(traceback.format_exc())
        flash(f"❌ Error al procesar transferencia: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_nueva_transferencia_form'))
    
# Función auxiliar para verificar transferencias (opcional)
@bodega_bp.route('/bodega/verificar-transferencia/<int:id_movimiento>')
@admin_or_bodega_required
def verificar_transferencia(id_movimiento):
    """Verificar consistencia de una transferencia"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    mi.ID_Movimiento,
                    mi.Fecha,
                    bo.ID_Bodega as Origen_ID,
                    bo.Nombre as Origen_Nombre,
                    bd.ID_Bodega as Destino_ID,
                    bd.Nombre as Destino_Nombre,
                    dmi.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    dmi.Cantidad,
                    (SELECT ib.Existencias FROM inventario_bodega ib 
                     WHERE ib.ID_Bodega = bo.ID_Bodega AND ib.ID_Producto = dmi.ID_Producto) as Existencia_Origen,
                    (SELECT ib.Existencias FROM inventario_bodega ib 
                     WHERE ib.ID_Bodega = bd.ID_Bodega AND ib.ID_Producto = dmi.ID_Producto) as Existencia_Destino
                FROM movimientos_inventario mi
                JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                WHERE mi.ID_Movimiento = %s AND mi.ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            
            detalles = cursor.fetchall()
            
            if not detalles:
                return jsonify({'error': 'Transferencia no encontrada'}), 404
            
            # Verificar consistencia
            consistente = True
            mensajes = []
            
            for detalle in detalles:
                cantidad = Decimal(str(detalle['Cantidad']))
                origen_actual = Decimal(str(detalle['Existencia_Origen'] or 0))
                destino_actual = Decimal(str(detalle['Existencia_Destino'] or 0))
                
                # La lógica debería ser: destino_actual debería incluir la cantidad transferida
                if destino_actual < cantidad:
                    consistente = False
                    mensajes.append(f"❌ Producto {detalle['COD_Producto']}: "
                                  f"Destino tiene {destino_actual:.2f} pero debería tener al menos {cantidad:.2f}")
                else:
                    mensajes.append(f"✅ Producto {detalle['COD_Producto']}: "
                                  f"Correcto (Origen: {origen_actual:.2f}, Destino: {destino_actual:.2f})")
            
            return jsonify({
                'transferencia_id': id_movimiento,
                'consistente': consistente,
                'detalles': detalles,
                'mensajes': mensajes
            })
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@bodega_bp.route('/bodega/api/inventario/productos-bodega/<int:id_bodega>')
@admin_or_bodega_required
def api_productos_bodega_con_stock(id_bodega):
    """Obtener productos con stock en una bodega específica"""
    try:
        id_empresa = session.get('id_empresa', 1)
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener productos activos con stock en la bodega (aislado por empresa)
            cursor.execute("""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto,
                    p.Descripcion, 
                    p.ID_Categoria,
                    p.Unidad_Medida,
                    p.Precio_Mercado as Precio_Venta,
                    p.Precio_Ruta,
                    um.Descripcion as Unidad_Descripcion,
                    um.Abreviatura as Unidad_Abreviatura,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(ib.Existencias, 0) as Existencias,
                    COALESCE(ib.Existencias, 0) as Stock_Bodega,
                    (SELECT COALESCE(SUM(ib2.Existencias), 0)
                     FROM inventario_bodega ib2
                     INNER JOIN bodegas b2 ON ib2.ID_Bodega = b2.ID_Bodega
                     WHERE ib2.ID_Producto = p.ID_Producto
                       AND b2.ID_Empresa = %s
                       AND LOWER(b2.Estado) = 'activa') as Existencias_Total
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                INNER JOIN bodegas b_sel ON ib.ID_Bodega = b_sel.ID_Bodega
                    AND b_sel.ID_Empresa = %s
                    AND LOWER(b_sel.Estado) = 'activa'
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                WHERE (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0')) 
                    AND p.ID_Empresa = %s
                    AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY p.Descripcion
            """, (id_empresa, id_bodega, id_empresa, id_empresa))
            
            productos = cursor.fetchall()
            productos_con_stock = []
            
            for producto in productos:
                p_dict = dict(producto)
                p_dict['Existencias'] = float(p_dict['Existencias'] or 0)
                p_dict['Existencias_Fmt'] = format_cantidad(
                    p_dict['Existencias'],
                    p_dict.get('Unidad_Descripcion') or p_dict.get('Unidad_Abreviatura') or 'UND'
                )
                p_dict['Stock_Bodega'] = float(p_dict['Stock_Bodega'] or 0)
                p_dict['Existencias_Total'] = float(p_dict['Existencias_Total'] or 0)
                if p_dict.get('Precio_Venta') is not None:
                    p_dict['Precio_Venta'] = float(p_dict['Precio_Venta'])
                productos_con_stock.append(p_dict)
            
            return jsonify({
                'success': True,
                'status': 'success',
                'productos': productos_con_stock,
                'total': len(productos_con_stock)
            })
            
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e), 'success': False, 'productos': []}), 500

@bodega_bp.route('/bodega/api/productos-categoria/<int:id_categoria>')
@admin_or_bodega_required
def api_productos_categoria_con_stock(id_categoria):
    """Obtener productos de una categoría con stock total en todas las bodegas"""
    try:
        id_empresa = session.get('id_empresa', 1)
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener productos activos de la categoría con stock consolidado de la empresa
            cursor.execute("""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto,
                    p.Descripcion, 
                    p.Unidad_Medida,
                    p.Precio_Mercado as Precio_Venta,
                    p.Precio_Ruta,
                    um.Descripcion as Unidad_Descripcion,
                    um.Abreviatura as Unidad_Abreviatura,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(SUM(ib.Existencias), 0) as Existencias_Total
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    AND b.ID_Empresa = %s
                    AND LOWER(b.Estado) = 'activa'
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                WHERE (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0')) 
                    AND p.ID_Empresa = %s
                    AND p.ID_Categoria = %s
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.Unidad_Medida, p.Precio_Mercado,
                         p.Precio_Ruta, um.Descripcion, um.Abreviatura, cp.Descripcion
                HAVING Existencias_Total > 0
                ORDER BY p.Descripcion
            """, (id_empresa, id_empresa, id_categoria))
            
            productos = cursor.fetchall()
            productos_con_stock = []
            
            for producto in productos:
                p_dict = dict(producto)
                # Existencias y Stock_Bodega mapean al total para mantener compatibilidad con el frontend
                p_dict['Existencias'] = float(p_dict['Existencias_Total'] or 0)
                p_dict['Stock_Bodega'] = float(p_dict['Existencias_Total'] or 0)
                p_dict['Existencias_Total'] = float(p_dict['Existencias_Total'] or 0)
                if p_dict.get('Precio_Venta') is not None:
                    p_dict['Precio_Venta'] = float(p_dict['Precio_Venta'])
                productos_con_stock.append(p_dict)
            
            return jsonify({
                'success': True,
                'status': 'success',
                'productos': productos_con_stock,
                'total': len(productos_con_stock)
            })
            
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e), 'success': False, 'productos': []}), 500

# 8. DETALLE DE MOVIMIENTO
@bodega_bp.route('/bodega/movimientos/detalle/<int:id_movimiento>')
@admin_or_bodega_required
def bodega_detalle_movimiento(id_movimiento):
    """Ver detalle completo de un movimiento"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT mi.*, 
                       cm.Descripcion as Tipo_Movimiento_Descripcion,
                       cm.Letra,
                       bo.Nombre as Bodega_Origen_Nombre,
                       bd.Nombre as Bodega_Destino_Nombre,
                       p.Nombre as Proveedor_Nombre,
                       cl.Nombre as Cliente_Nombre,
                       f.Fecha as Factura_Fecha,
                       u.NombreUsuario as Usuario_Creacion_Nombre,
                       emp.Nombre_Empresa
                FROM movimientos_inventario mi
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN facturacion f ON mi.ID_Factura_Venta = f.ID_Factura
                LEFT JOIN clientes cl ON f.IDCliente = cl.ID_Cliente
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN empresa emp ON mi.ID_Empresa = emp.ID_Empresa
                WHERE mi.ID_Movimiento = %s AND mi.ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            
            movimiento = cursor.fetchone()
            
            if not movimiento:
                flash("Movimiento no encontrado", 'error')
                return redirect(url_for('bodega.bodega_historial_movimientos'))
            
            import os
            from flask import current_app

            foto_url = None
            _cache_dirs = {}

            def extraer_ruta_archivo(texto):
                if not texto:
                    return None
                match = re.search(r'(?:Factura|Foto):\s*(uploads/[^\s|]+)', texto, re.IGNORECASE)
                if not match:
                    match = re.search(r'(uploads/[^\s|]+\.(?:jpg|jpeg|png|webp|pdf))', texto, re.IGNORECASE)
                if not match:
                    match = re.search(r'([a-zA-Z0-9_/-]+\.(?:jpg|jpeg|png|webp|pdf))', texto, re.IGNORECASE)
                if match:
                    ruta = match.group(1).replace('\\', '/').strip().lstrip('/')
                    ruta_fisica = os.path.join(current_app.root_path, 'static', ruta)
                    if os.path.exists(ruta_fisica):
                        return ruta
                return None

            def buscar_en_disco(id_mov, num_factura=None):
                carpetas = ('uploads/facturas', 'uploads/facturas_proveedor')
                for rel_folder in carpetas:
                    if rel_folder not in _cache_dirs:
                        abs_folder = os.path.join(current_app.root_path, 'static', rel_folder)
                        try:
                            _cache_dirs[rel_folder] = os.listdir(abs_folder) if os.path.exists(abs_folder) else []
                        except Exception:
                            _cache_dirs[rel_folder] = []
                    archivos = _cache_dirs[rel_folder]
                    if id_mov:
                        prefijo = f"factura_{id_mov}_"
                        for arch in archivos:
                            if arch.startswith(prefijo):
                                return f"{rel_folder}/{arch}"
                    if num_factura and len(str(num_factura).strip()) >= 3:
                        fact_sanitized = str(num_factura).strip().lower().replace('/', '_').replace(' ', '_')
                        for arch in archivos:
                            if fact_sanitized in arch.lower():
                                return f"{rel_folder}/{arch}"
                return None

            # 1. Buscar en el movimiento actual
            foto_url = extraer_ruta_archivo(movimiento.get('Observacion'))

            # 2. Si es un traslado (TS/TE/TB), buscar en la compra original de la misma empresa
            if not foto_url and movimiento.get('ID_TipoMovimiento') in (TIPO_TRASLADO, TIPO_TS, TIPO_TE):
                match_fact = re.search(r'Factura:\s*([^|]+)', movimiento.get('Observacion') or '')
                n_factura = movimiento.get('N_Factura_Externa') or (match_fact.group(1).strip() if match_fact else None)
                if n_factura:
                    cursor.execute("""
                        SELECT ID_Movimiento, Observacion
                        FROM movimientos_inventario
                        WHERE ID_TipoMovimiento = %s
                          AND ID_Empresa = %s
                          AND TRIM(N_Factura_Externa) = %s
                          AND Estado != 'Anulada'
                        ORDER BY ID_Movimiento DESC LIMIT 1
                    """, (TIPO_COMPRA, id_empresa, n_factura))
                    mov_compra = cursor.fetchone()
                    if mov_compra:
                        foto_url = extraer_ruta_archivo(mov_compra.get('Observacion'))
                        if not foto_url:
                            foto_url = buscar_en_disco(mov_compra.get('ID_Movimiento'), n_factura)

            # 3. Respaldo final en disco (cacheado en memoria durante la petición)
            if not foto_url:
                foto_url = buscar_en_disco(id_movimiento, movimiento.get('N_Factura_Externa'))
            
            # Detalle de productos
            cursor.execute("""
                SELECT dmi.ID_Producto,
                       dmi.Cantidad,
                       dmi.Costo_Unitario,
                       dmi.Subtotal,
                       p.COD_Producto, 
                       p.Descripcion as Producto_Descripcion,
                       um.Descripcion as Unidad_Medida_Descripcion,
                       um.Abreviatura as Unidad_Abreviatura,
                       cp.Descripcion as Categoria_Descripcion,
                       u.NombreUsuario as Usuario_Creacion_Nombre,
                       ib.Existencias as Stock_Actual
                FROM detalle_movimientos_inventario dmi
                JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN usuarios u ON dmi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto 
                    AND ib.ID_Bodega = %s
                WHERE dmi.ID_Movimiento = %s
                ORDER BY dmi.ID_Detalle_Movimiento
            """, (movimiento['ID_Bodega'], id_movimiento))
            
            detalle = cursor.fetchall()
            
            # Calcular totales
            from decimal import Decimal
            total_cantidad = sum(Decimal(str(d['Cantidad'])) for d in detalle if d['Cantidad'])
            total_costo = sum(Decimal(str(d.get('Subtotal', 0))) for d in detalle if d.get('Subtotal'))
            
            return render_template('bodega/movimientos/detalle_movimiento.html',
                                 movimiento=movimiento,
                                 detalle=detalle,
                                 total_cantidad=total_cantidad,
                                 total_costo=total_costo,
                                 foto_url=foto_url)
            
    except Exception as e:
        print(f"Error al cargar detalle: {str(e)}")
        import traceback
        traceback.print_exc()
        flash(f"Error al cargar detalle: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))

# 9. REPORTES PRINCIPAL
@bodega_bp.route('/bodega/movimientos/reportes')
@admin_or_bodega_required
def bodega_reportes_movimientos():
    """Página principal de reportes (aislado por empresa y fechas indexables)"""
    try:
        id_empresa = session.get('id_empresa', 1)
        inicio_mes = date.today().replace(day=1).isoformat()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("SELECT * FROM catalogo_movimientos ORDER BY Descripcion")
            tipos_movimiento = cursor.fetchall()

            cursor.execute("""
                SELECT * FROM bodegas
                WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()

            # Estadísticas del mes (rango sargable, Estado = 'Activa', catálogo normalizado)
            cursor.execute(f"""
                SELECT
                    COUNT(*) as total_movimientos,
                    COALESCE(SUM(CASE WHEN {sql_es_entrada('cm')} THEN 1 ELSE 0 END), 0) as entradas,
                    COALESCE(SUM(CASE WHEN {sql_es_salida('cm')} THEN 1 ELSE 0 END), 0) as salidas,
                    COALESCE(SUM(CASE WHEN cm.ID_TipoMovimiento IN (7, 12, 13) THEN 1 ELSE 0 END), 0) as transferencias,
                    COALESCE((
                        SELECT SUM(dmi.Subtotal)
                        FROM detalle_movimientos_inventario dmi
                        JOIN movimientos_inventario mi2 ON dmi.ID_Movimiento = mi2.ID_Movimiento
                        WHERE mi2.Estado = 'Activa'
                          AND mi2.ID_Empresa = %s
                          AND mi2.ID_TipoMovimiento = %s
                          AND mi2.Fecha >= %s
                    ), 0) as total_compras,
                    COALESCE((
                        SELECT SUM(COALESCE(dmi.Subtotal, dmi.Precio_Unitario * dmi.Cantidad))
                        FROM detalle_movimientos_inventario dmi
                        JOIN movimientos_inventario mi2 ON dmi.ID_Movimiento = mi2.ID_Movimiento
                        JOIN catalogo_movimientos cm2 ON mi2.ID_TipoMovimiento = cm2.ID_TipoMovimiento
                        WHERE mi2.Estado = 'Activa'
                          AND mi2.ID_Empresa = %s
                          AND {sql_es_venta_real('mi2', 'cm2')}
                          AND mi2.Fecha >= %s
                    ), 0) as total_ventas
                FROM movimientos_inventario mi
                JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.Estado = 'Activa'
                  AND mi.ID_Empresa = %s
                  AND mi.Fecha >= %s
            """, (id_empresa, TIPO_COMPRA, inicio_mes, id_empresa, inicio_mes, id_empresa, inicio_mes))
            estadisticas = cursor.fetchone()

            # Últimos movimientos activos de la empresa
            cursor.execute("""
                SELECT mi.ID_Movimiento, mi.Fecha, cm.Descripcion as Tipo,
                       cm.Letra, bo.Nombre as Bodega_Origen, bd.Nombre as Bodega_Destino,
                       u.NombreUsuario as Usuario,
                       COUNT(dmi.ID_Detalle_Movimiento) as Productos,
                       COALESCE(SUM(dmi.Subtotal), 0) as Total_Costo
                FROM movimientos_inventario mi
                JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE mi.Estado = 'Activa' AND mi.ID_Empresa = %s
                GROUP BY mi.ID_Movimiento, mi.Fecha, cm.Descripcion, cm.Letra,
                         bo.Nombre, bd.Nombre, u.NombreUsuario
                ORDER BY mi.ID_Movimiento DESC
                LIMIT 10
            """, (id_empresa,))
            ultimos_movimientos = cursor.fetchall()

            # Productos con stock bajo de la empresa
            cursor.execute("""
                SELECT p.Descripcion, p.COD_Producto,
                       COALESCE(SUM(ib.Existencias), 0) as Existencias_Totales,
                       p.Stock_Minimo,
                       um.Descripcion as Unidad_Medida,
                       COUNT(DISTINCT CASE WHEN ib.Existencias > 0 THEN ib.ID_Bodega END) as bodegas_Con_Stock
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega AND b.ID_Empresa = %s AND LOWER(b.Estado) = 'activa'
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE LOWER(COALESCE(p.Estado, 'activo')) = 'activo'
                  AND p.ID_Empresa = %s
                  AND p.Stock_Minimo > 0
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto,
                         p.Stock_Minimo, um.Descripcion
                HAVING COALESCE(SUM(ib.Existencias), 0) <= p.Stock_Minimo
                ORDER BY (COALESCE(SUM(ib.Existencias), 0) / NULLIF(p.Stock_Minimo, 0)) ASC
                LIMIT 10
            """, (id_empresa, id_empresa))
            productos_stock_bajo = cursor.fetchall()

            return render_template('bodega/movimientos/reportes.html',
                                 tipos_movimiento=tipos_movimiento,
                                 bodegas=bodegas,
                                 estadisticas=estadisticas,
                                 ultimos_movimientos=ultimos_movimientos,
                                 productos_stock_bajo=productos_stock_bajo)

    except Exception as e:
        flash(f"Error al cargar reportes: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_dashboard'))

# 10. REPORTE FILTRADO
@bodega_bp.route('/bodega/movimientos/reporte/filtrar', methods=['POST'])
@admin_or_bodega_required
def bodega_reporte_filtrado():
    """Generar reporte con filtros (aislado por empresa y paginado con límite seguro)"""
    try:
        id_empresa = session.get('id_empresa', 1)
        fecha_inicio = request.form.get('fecha_inicio')
        fecha_fin = request.form.get('fecha_fin')
        id_tipo_movimiento = request.form.get('id_tipo_movimiento')
        id_bodega = request.form.get('id_bodega')

        query = """
            SELECT mi.ID_Movimiento, mi.Fecha, cm.Descripcion as Tipo_Movimiento,
                   cm.Letra, bo.Nombre as Bodega_Origen, bd.Nombre as Bodega_Destino,
                   p.Nombre as Proveedor, u.NombreUsuario as Usuario,
                   mi.Observacion, mi.Tipo_Compra, mi.N_Factura_Externa,
                   COUNT(dmi.ID_Detalle_Movimiento) as Cantidad_Productos,
                   COALESCE(SUM(dmi.Subtotal), 0) as Total_Costo,
                   COALESCE(SUM(dmi.Precio_Unitario * dmi.Cantidad), 0) as Total_Precio
            FROM movimientos_inventario mi
            LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
            LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
            LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
            LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
            WHERE mi.Estado = 'Activa'
              AND mi.ID_Empresa = %s
        """

        params = [id_empresa]

        if fecha_inicio:
            query += " AND mi.Fecha >= %s"
            params.append(fecha_inicio)
        if fecha_fin:
            query += " AND mi.Fecha <= %s"
            params.append(fecha_fin)
        if id_tipo_movimiento and id_tipo_movimiento != 'todos':
            query += " AND mi.ID_TipoMovimiento = %s"
            params.append(id_tipo_movimiento)
        if id_bodega and id_bodega != 'todas':
            query += " AND (mi.ID_Bodega = %s OR mi.ID_Bodega_Destino = %s)"
            params.extend([id_bodega, id_bodega])

        query += """
            GROUP BY mi.ID_Movimiento, mi.Fecha, cm.Descripcion, cm.Letra,
                     bo.Nombre, bd.Nombre, p.Nombre, u.NombreUsuario,
                     mi.Observacion, mi.Tipo_Compra, mi.N_Factura_Externa
            ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
            LIMIT 500
        """

        with get_db_cursor(commit=False) as cursor:
            cursor.execute(query, tuple(params))
            movimientos = cursor.fetchall()

            total_movimientos = len(movimientos)
            total_costo = sum(Decimal(str(m['Total_Costo'] or 0)) for m in movimientos)
            total_precio = sum(Decimal(str(m['Total_Precio'] or 0)) for m in movimientos)

            return render_template('bodega/movimientos/reporte_filtrado.html',
                                 movimientos=movimientos,
                                 fecha_inicio=fecha_inicio,
                                 fecha_fin=fecha_fin,
                                 fecha_generacion=datetime.now().strftime('%d/%m/%Y %H:%M:%S'),
                                 total_movimientos=total_movimientos,
                                 total_costo=total_costo,
                                 total_precio=total_precio)

    except Exception as e:
        flash(f"Error al generar reporte: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_reportes_movimientos'))

# RECLASIFICACIÓN DE PRODUCTOS EN BODEGA CENTRAL
@bodega_bp.route('/bodega/movimientos/reclasificacion/nueva', methods=['GET'])
@admin_or_bodega_required
def bodega_nueva_reclasificacion_form():
    """Formulario e historial reciente de reclasificaciones de producto en bodega."""
    try:
        id_empresa = session.get('id_empresa', 1)
        bodega_filtro = request.args.get('id_bodega', type=int)
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Bodega, Nombre, Ubicacion
                FROM bodegas
                WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall() or []

            cursor.execute("""
                SELECT p.ID_Producto, p.COD_Producto, p.Descripcion,
                       p.ID_Categoria, p.Unidad_Medida,
                       COALESCE(p.Precio_Mercado, 0) AS Precio_Mercado,
                       COALESCE(um.Descripcion, 'Unidad') AS Unidad_Descripcion,
                       COALESCE(um.Abreviatura, 'UND') AS Unidad_Abreviatura,
                       COALESCE(cp.Descripcion, '') AS Categoria_Descripcion
                FROM productos p
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                WHERE p.ID_Empresa = %s
                  AND LOWER(p.Estado) = 'activo'
                  AND p.ID_Categoria IS NOT NULL
                  AND p.Unidad_Medida IS NOT NULL
                ORDER BY cp.Descripcion, p.Descripcion
            """, (id_empresa,))
            productos_activos = cursor.fetchall() or []
            for p in productos_activos:
                p['Precio_Mercado'] = float(p['Precio_Mercado'] or 0)

            reclasificaciones = listar_reclasificaciones_bodega(
                cursor, id_empresa=id_empresa, id_bodega=bodega_filtro, limit=50
            )

        return render_template(
            'bodega/movimientos/nueva_reclasificacion.html',
            bodegas=bodegas,
            productos_activos=productos_activos,
            reclasificaciones=reclasificaciones,
            bodega_filtro=bodega_filtro,
            fecha_actual=datetime.now().strftime('%Y-%m-%d'),
        )
    except Exception as e:
        traceback.print_exc()
        flash(f"Error al cargar módulo de reclasificación: {str(e)}", 'danger')
        return redirect(url_for('bodega.bodega_historial_movimientos'))


@bodega_bp.route('/bodega/movimientos/reclasificacion/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("RECLASIFICAR_PRODUCTO_BODEGA")
def bodega_procesar_reclasificacion():
    """Procesa una reclasificación atómica de producto en bodega central."""
    id_empresa = session.get('id_empresa', 1)
    id_usuario = current_user.id if current_user.is_authenticated else session.get('user_id')

    try:
        with get_db_cursor(commit=True) as cursor:
            res = ejecutar_reclasificacion_bodega(
                cursor=cursor,
                id_bodega=request.form.get('id_bodega'),
                id_producto_origen=request.form.get('id_producto_origen'),
                id_producto_destino=request.form.get('id_producto_destino'),
                id_usuario=id_usuario,
                id_empresa=id_empresa,
                cajillas=request.form.get('cajillas'),
                unidades=request.form.get('unidades'),
                cantidad_decimal=request.form.get('cantidad'),
                observacion=request.form.get('observacion') or '',
                fecha=request.form.get('fecha'),
            )
        flash(
            f"Reclasificación {res['codigo']} registrada en {res['bodega']}: "
            f"{res['cantidad_texto']} de {res['origen']} → {res['destino']}.",
            'success',
        )
    except ReclasificacionError as re_err:
        flash(str(re_err), 'danger')
    except Exception as e:
        traceback.print_exc()
        flash(f"Error interno al procesar la reclasificación: {str(e)}", 'danger')

    return redirect(url_for('bodega.bodega_nueva_reclasificacion_form'))


@bodega_bp.route('/bodega/movimientos/reclasificacion/anular/<int:id_reclasificacion>', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("ANULAR_RECLASIFICACION_BODEGA")
def bodega_anular_reclasificacion(id_reclasificacion):
    """Revierte una reclasificación activa de bodega central."""
    id_empresa = session.get('id_empresa', 1)
    id_usuario = current_user.id if current_user.is_authenticated else session.get('user_id')
    motivo = (request.form.get('motivo') or 'Revertida desde bodega').strip()

    try:
        with get_db_cursor(commit=True) as cursor:
            res = anular_reclasificacion_bodega(
                cursor=cursor,
                id_reclasificacion=id_reclasificacion,
                id_usuario=id_usuario,
                id_empresa=id_empresa,
                motivo=motivo,
            )
        flash(
            f"Reclasificación {res['codigo']} revertida en {res['bodega']} "
            f"({res['cantidad_texto']} devueltos a {res['origen']}).",
            'success',
        )
    except ReclasificacionError as re_err:
        flash(str(re_err), 'danger')
    except Exception as e:
        traceback.print_exc()
        flash(f"Error interno al revertir reclasificación: {str(e)}", 'danger')

    return redirect(url_for('bodega.bodega_nueva_reclasificacion_form'))


# 11. ANULAR MOVIMIENTO
@bodega_bp.route('/bodega/movimientos/anular/<int:id_movimiento>', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("ANULAR-MOVIMIENTO")
def bodega_anular_movimiento(id_movimiento):
    """Anular un movimiento y revertir inventario, CxC/CxP, caja y traslados enlazados de forma atómica"""
    try:
        motivo = (request.form.get('motivo') or 'Sin motivo especificado').strip()
        id_empresa = session.get('id_empresa', 1)
        user_id_mod = current_user.id if current_user.is_authenticated else session.get('user_id')

        with get_db_cursor(commit=True) as cursor:
            # Bloquear el movimiento y validar pertenencia a la empresa
            cursor.execute("""
                SELECT mi.*, cm.Descripcion, cm.Adicion, cm.Letra
                FROM movimientos_inventario mi
                JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mi.ID_Movimiento = %s
                  AND mi.ID_Empresa = %s
                  AND (mi.Estado = 'Activa' OR mi.Estado = '1' OR mi.Estado = 1)
                FOR UPDATE
            """, (id_movimiento, id_empresa))

            movimiento = cursor.fetchone()
            if not movimiento:
                flash("Movimiento no encontrado, no pertenece a su empresa o ya está anulado", 'warning')
                return redirect(url_for('bodega.bodega_historial_movimientos'))

            # Si pertenece a una reclasificación (RS / RE), delegar la reversión atómica completa
            letra_mov = (movimiento.get('Letra') or '').strip().upper()
            id_recl_bodega = None
            if letra_mov in ('RS', 'RE'):
                id_recl_bodega = buscar_reclasificacion_bodega_por_movimiento(cursor, id_movimiento, id_empresa)
            if id_recl_bodega:
                try:
                    res_recl = anular_reclasificacion_bodega(
                        cursor=cursor,
                        id_reclasificacion=id_recl_bodega,
                        id_usuario=user_id_mod,
                        id_empresa=id_empresa,
                        motivo=motivo,
                    )
                    flash(
                        f"Reclasificación {res_recl['codigo']} anulada junto con su par "
                        f"(#{res_recl['id_movimiento_salida']} / #{res_recl['id_movimiento_entrada']}). "
                        f"{res_recl['cantidad_texto']} devueltos a {res_recl['origen']}.",
                        'success',
                    )
                except ReclasificacionError as re_err:
                    flash(str(re_err), 'danger')
                return redirect(url_for('bodega.bodega_historial_movimientos'))

            def _revertir_movimiento_individual(mov_row):
                """Revierte existencias de un movimiento y lo marca Anulada."""
                mov_id = mov_row['ID_Movimiento']
                cursor.execute("""
                    SELECT ID_Producto, Cantidad
                    FROM detalle_movimientos_inventario
                    WHERE ID_Movimiento = %s
                """, (mov_id,))
                detalles_mov = cursor.fetchall() or []

                adicion_m = mov_row.get('Adicion')
                letra_m = (mov_row.get('Letra') or '').strip().upper()
                tipo_m = mov_row.get('ID_TipoMovimiento')
                id_bodega_m = mov_row.get('ID_Bodega')

                for det in detalles_mov:
                    cantidad = Decimal(str(det['Cantidad'] or 0))
                    id_producto = det['ID_Producto']
                    if cantidad <= 0:
                        continue

                    if tipo_m == TIPO_TRASLADO or letra_m == 'TB':
                        id_bodega_dest = mov_row.get('ID_Bodega_Destino')
                        cursor.execute("""
                            INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                            VALUES (%s, %s, %s)
                            ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                        """, (id_bodega_m, id_producto, cantidad))
                        if id_bodega_dest:
                            cursor.execute("""
                                UPDATE inventario_bodega
                                SET Existencias = GREATEST(0, Existencias - %s)
                                WHERE ID_Bodega = %s AND ID_Producto = %s
                            """, (cantidad, id_bodega_dest, id_producto))
                    elif tipo_m == TipoMovimientoCatalogo.CARGA_RUTA or letra_m == 'CR':
                        # Carga a ruta: devolver stock a la bodega origen
                        cursor.execute("""
                            INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                            VALUES (%s, %s, %s)
                            ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                        """, (id_bodega_m, id_producto, cantidad))
                    elif es_tipo_entrada(adicion_m, letra_m):
                        cursor.execute("""
                            UPDATE inventario_bodega
                            SET Existencias = GREATEST(0, Existencias - %s)
                            WHERE ID_Bodega = %s AND ID_Producto = %s
                        """, (cantidad, id_bodega_m, id_producto))
                    elif es_tipo_salida(adicion_m, letra_m):
                        cursor.execute("""
                            INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                            VALUES (%s, %s, %s)
                            ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                        """, (id_bodega_m, id_producto, cantidad))

                cursor.execute("""
                    UPDATE movimientos_inventario
                    SET Estado = 'Anulada',
                        Fecha_Modificacion = NOW(),
                        ID_Usuario_Modificacion = %s,
                        Observacion = CONCAT(COALESCE(Observacion, ''), ' | ANULADO: ', %s)
                    WHERE ID_Movimiento = %s
                """, (user_id_mod, motivo, mov_id))

            # Revertir el movimiento principal
            _revertir_movimiento_individual(movimiento)

            # Si era una salida TS asociada a una pre-carga de ruta en estado PENDIENTE, cancelarla también
            precargas_anuladas = 0
            if movimiento.get('ID_TipoMovimiento') == TIPO_TS:
                try:
                    precargas_anuladas = anular_carga_pendiente_por_movimiento(
                        cursor, id_movimiento, id_empresa, motivo
                    )
                except Exception:
                    precargas_anuladas = 0

            # Si es TS (12) o TE (13) de transferencia entre bodegas, anular también su contraparte atómicamente
            mov_par_anulado = None
            if movimiento.get('ID_TipoMovimiento') in (TIPO_TS, TIPO_TE) and movimiento.get('ID_Bodega_Destino'):
                tipo_contraparte = TIPO_TE if movimiento['ID_TipoMovimiento'] == TIPO_TS else TIPO_TS
                obs_actual = movimiento.get('Observacion') or ''
                match_par = re.search(r'\[PAR-(?:TE|TS):#(\d+)\]', obs_actual)
                mov_contraparte = None
                if match_par:
                    par_id = int(match_par.group(1))
                    cursor.execute("""
                        SELECT mi.*, cm.Descripcion, cm.Adicion, cm.Letra
                        FROM movimientos_inventario mi
                        JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                        WHERE mi.ID_Movimiento = %s
                          AND mi.ID_Empresa = %s
                          AND mi.ID_TipoMovimiento = %s
                          AND (mi.Estado = 'Activa' OR mi.Estado = '1' OR mi.Estado = 1)
                        FOR UPDATE
                    """, (par_id, id_empresa, tipo_contraparte))
                    mov_contraparte = cursor.fetchone()
                if not mov_contraparte:
                    cursor.execute("""
                        SELECT mi.*, cm.Descripcion, cm.Adicion, cm.Letra
                        FROM movimientos_inventario mi
                        JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                        WHERE mi.ID_Empresa = %s
                          AND mi.ID_TipoMovimiento = %s
                          AND mi.Fecha = %s
                          AND mi.ID_Bodega = %s
                          AND mi.ID_Bodega_Destino = %s
                          AND (mi.Estado = 'Activa' OR mi.Estado = '1' OR mi.Estado = 1)
                        ORDER BY ABS(mi.ID_Movimiento - %s) ASC
                        LIMIT 1
                        FOR UPDATE
                    """, (
                        id_empresa, tipo_contraparte, movimiento['Fecha'],
                        movimiento['ID_Bodega_Destino'], movimiento['ID_Bodega'],
                        id_movimiento
                    ))
                    mov_contraparte = cursor.fetchone()
                if mov_contraparte:
                    _revertir_movimiento_individual(mov_contraparte)
                    mov_par_anulado = mov_contraparte['ID_Movimiento']

            # Si pertenecía a una factura de venta: anular factura, caja Y cuentas_por_cobrar + saldo cliente
            if movimiento.get('ID_Factura_Venta'):
                id_fac_venta = movimiento['ID_Factura_Venta']
                cursor.execute("""
                    SELECT IDCliente
                    FROM facturacion
                    WHERE ID_Factura = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_fac_venta, id_empresa))
                fac_row = cursor.fetchone()
                id_cliente_fac = fac_row['IDCliente'] if fac_row else None

                cursor.execute("""
                    UPDATE facturacion
                    SET Estado = 'Anulada',
                        Observacion = CONCAT(COALESCE(Observacion, ''), ' | [ANULADA POR ANULACION DE MOVIMIENTO #', %s, ']')
                    WHERE ID_Factura = %s AND ID_Empresa = %s
                """, (id_movimiento, id_fac_venta, id_empresa))

                cursor.execute("""
                    UPDATE caja_movimientos
                    SET Estado = 'ANULADO',
                        Fecha_Anulacion = NOW(),
                        ID_Usuario_Anula = %s,
                        Comentario_Ajuste = CONCAT(
                            COALESCE(Comentario_Ajuste, ''),
                            CASE WHEN Comentario_Ajuste IS NOT NULL AND Comentario_Ajuste != '' THEN ' | ' ELSE '' END,
                            'ANULADO POR ANULACIÓN DE MOVIMIENTO #', %s
                        )
                    WHERE (ID_Factura = %s OR Referencia_Documento = %s) AND Estado = 'ACTIVO'
                """, (user_id_mod, id_movimiento, id_fac_venta, f'FAC-{id_fac_venta:05d}'))

                # Anular cuentas por cobrar asociadas a esta factura y recalcular saldo del cliente
                cursor.execute("""
                    SELECT ID_Cuenta, ID_Cliente
                    FROM cuentas_por_cobrar
                    WHERE ID_Factura = %s AND ID_Empresa = %s AND Estado != 'Anulada'
                    FOR UPDATE
                """, (id_fac_venta, id_empresa))
                cxc_rows = cursor.fetchall() or []
                for cxc in cxc_rows:
                    if not id_cliente_fac and cxc.get('ID_Cliente'):
                        id_cliente_fac = cxc['ID_Cliente']
                    cursor.execute("""
                        UPDATE cuentas_por_cobrar
                        SET Estado = 'Anulada', Saldo_Pendiente = 0
                        WHERE ID_Cuenta = %s
                    """, (cxc['ID_Cuenta'],))

                if id_cliente_fac:
                    _recalcular_saldo_cliente_bodega(cursor, id_cliente_fac, id_empresa)

            # Si correspondía a una compra con proveedor, revertir cuentas por pagar y saldo de proveedor
            id_prov_bod = movimiento.get('ID_Proveedor')
            n_fac_bod = movimiento.get('N_Factura_Externa')
            conds_cxp_bod = ["ID_Movimiento = %s"]
            params_cxp_bod = [id_movimiento]
            if n_fac_bod and id_prov_bod:
                conds_cxp_bod.append("(Num_Documento = %s AND ID_Proveedor = %s)")
                params_cxp_bod.extend([n_fac_bod, id_prov_bod])

            cursor.execute(f"""
                SELECT ID_Cuenta, Saldo_Pendiente, Estado, ID_Proveedor
                FROM cuentas_por_pagar
                WHERE ({' OR '.join(conds_cxp_bod)})
                  AND ID_Empresa = %s
                FOR UPDATE
            """, tuple(params_cxp_bod) + (id_empresa,))
            cxp_bod_rows = cursor.fetchall() or []

            saldo_desc_bod = Decimal('0')
            for c_bod in cxp_bod_rows:
                if not id_prov_bod and c_bod.get('ID_Proveedor'):
                    id_prov_bod = c_bod['ID_Proveedor']
                if c_bod.get('Estado') != 'Anulada':
                    saldo_desc_bod += Decimal(str(c_bod.get('Saldo_Pendiente') or 0))
                    cursor.execute("""
                        UPDATE cuentas_por_pagar
                        SET Estado = 'Anulada', Saldo_Pendiente = 0
                        WHERE ID_Cuenta = %s
                    """, (c_bod['ID_Cuenta'],))

            if id_prov_bod:
                cursor.execute("""
                    SELECT COALESCE(SUM(Saldo_Pendiente), 0) as Saldo_Real
                    FROM cuentas_por_pagar
                    WHERE ID_Proveedor = %s AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
                """, (id_prov_bod,))
                r_real = cursor.fetchone()
                if r_real is not None:
                    cursor.execute("""
                        UPDATE proveedores
                        SET Saldo_Pendiente = %s
                        WHERE ID_Proveedor = %s
                    """, (float(r_real['Saldo_Real'] or 0.0), id_prov_bod))

            msg_par = f" (y su contraparte de traslado #{mov_par_anulado})" if mov_par_anulado else ""
            msg_precarga = f" y se anuló {precargas_anuladas} pre-carga(s) pendiente(s) en ruta" if precargas_anuladas else ""
            flash(f"✅ Movimiento #{id_movimiento}{msg_par}{msg_precarga} anulado exitosamente", 'success')

    except Exception as e:
        flash(f"❌ Error al anular movimiento: {str(e)}", 'error')

    return redirect(url_for('bodega.bodega_historial_movimientos'))

# 12. API PARA OBTENER STOCK
@bodega_bp.route('/api/inventario/stock/<int:id_producto>/<int:id_bodega>')
@admin_or_bodega_required
def api_obtener_stock(id_producto, id_bodega):
    """Obtener stock de un producto en una bodega específica"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT p.ID_Producto, p.Descripcion, p.COD_Producto,
                       COALESCE(ib.Existencias, 0) as Existencias,
                       COALESCE(ib.Existencias, 0) as Stock_Bodega,
                       COALESCE((
                           SELECT SUM(ib_t.Existencias)
                           FROM inventario_bodega ib_t
                           INNER JOIN bodegas b_t ON ib_t.ID_Bodega = b_t.ID_Bodega
                           WHERE ib_t.ID_Producto = p.ID_Producto
                             AND b_t.ID_Empresa = %s
                             AND LOWER(b_t.Estado) = 'activa'
                       ), 0) as Total_General,
                       p.Precio_Mercado as Precio_Venta, p.Stock_Minimo,
                       um.Descripcion as Unidad_Medida,
                       um.Abreviatura as Unidad_Abreviatura
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                    AND ib.ID_Bodega = %s
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE p.ID_Producto = %s
                  AND p.ID_Empresa = %s
                  AND (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0'))
            """, (id_empresa, id_bodega, id_producto, id_empresa))
            
            producto = cursor.fetchone()
            
            if not producto:
                return jsonify({'error': 'Producto no encontrado', 'success': False}), 404
            
            producto_dict = dict(producto)
            producto_dict['Existencias'] = float(producto_dict['Existencias'] or 0)
            producto_dict['Stock_Bodega'] = float(producto_dict['Stock_Bodega'] or 0)
            producto_dict['Total_General'] = float(producto_dict['Total_General'] or 0)
            if producto_dict.get('Precio_Venta') is not None:
                producto_dict['Precio_Venta'] = float(producto_dict['Precio_Venta'])
            
            return jsonify({
                'success': True,
                'producto': producto_dict
            })
            
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# 13. API PARA BUSCAR PRODUCTOS
@bodega_bp.route('/api/productos/buscar')
@admin_or_bodega_required
def api_buscar_productos():
    """Buscar productos por código o descripción con stock filtrado por bodega opcional"""
    try:
        termino = request.args.get('q', '')
        id_bodega = request.args.get('bodega') or request.args.get('id_bodega')
        
        if not termino:
            return jsonify([])
        
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            params = [id_empresa]
            if id_bodega:
                query = """
                    SELECT p.ID_Producto, p.COD_Producto, p.Descripcion,
                           p.Unidad_Medida, um.Descripcion as Unidad_Descripcion,
                           um.Abreviatura as Unidad_Abreviatura,
                           p.Precio_Mercado as Precio_Venta,
                           COALESCE((
                               SELECT SUM(ib_t.Existencias)
                               FROM inventario_bodega ib_t
                               INNER JOIN bodegas b_t ON ib_t.ID_Bodega = b_t.ID_Bodega
                               WHERE ib_t.ID_Producto = p.ID_Producto
                                 AND b_t.ID_Empresa = %s
                                 AND LOWER(b_t.Estado) = 'activa'
                           ), 0) as Stock_General,
                           COALESCE(ib.Existencias, 0) as Stock_Bodega,
                           COALESCE(ib.Existencias, 0) as Existencias,
                           p.Stock_Minimo
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                    WHERE (p.COD_Producto LIKE %s OR p.Descripcion LIKE %s)
                      AND (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0'))
                      AND p.ID_Empresa = %s
                    ORDER BY p.Descripcion
                    LIMIT 50
                """
                params.extend([id_bodega, f"%{termino}%", f"%{termino}%", id_empresa])
            else:
                query = """
                    SELECT p.ID_Producto, p.COD_Producto, p.Descripcion,
                           p.Unidad_Medida, um.Descripcion as Unidad_Descripcion,
                           um.Abreviatura as Unidad_Abreviatura,
                           p.Precio_Mercado as Precio_Venta,
                           COALESCE(SUM(ib.Existencias), 0) as Stock_General,
                           COALESCE(SUM(ib.Existencias), 0) as Stock_Bodega,
                           COALESCE(SUM(ib.Existencias), 0) as Existencias,
                           p.Stock_Minimo
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                        AND ib.ID_Bodega IN (SELECT ID_Bodega FROM bodegas WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa')
                    WHERE (p.COD_Producto LIKE %s OR p.Descripcion LIKE %s)
                      AND (p.Estado IS NULL OR LOWER(p.Estado) NOT IN ('inactivo', 'eliminado', '0'))
                      AND p.ID_Empresa = %s
                    GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.Unidad_Medida,
                             um.Descripcion, um.Abreviatura, p.Precio_Mercado, p.Stock_Minimo
                    ORDER BY p.Descripcion
                    LIMIT 50
                """
                params.extend([f"%{termino}%", f"%{termino}%", id_empresa])

            cursor.execute(query, tuple(params))
            productos = cursor.fetchall()
            return jsonify(productos)
            
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# 14. IMPRIMIR MOVIMIENTO
@bodega_bp.route('/bodega/movimientos/imprimir/<int:id_movimiento>')
@admin_or_bodega_required
def bodega_imprimir_movimiento(id_movimiento):
    """Generar vista imprimible del movimiento"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT mi.*, cm.Descripcion as Tipo_Movimiento, cm.Letra,
                       bo.Nombre as Bodega_Origen, bd.Nombre as Bodega_Destino,
                       p.Nombre as Proveedor, u.NombreUsuario as Usuario,
                       emp.Nombre_Empresa, emp.RUC, emp.Direccion, emp.Telefono
                FROM movimientos_inventario mi
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN empresa emp ON mi.ID_Empresa = emp.ID_Empresa
                WHERE mi.ID_Movimiento = %s AND mi.ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            
            movimiento = cursor.fetchone()
            
            if not movimiento:
                flash("Movimiento no encontrado", 'error')
                return redirect(url_for('bodega.bodega_historial_movimientos'))
            
            # Detalle
            cursor.execute("""
                SELECT dmi.*, p.Descripcion as Producto, p.COD_Producto,
                       um.Abreviatura as Unidad
                FROM detalle_movimientos_inventario dmi
                JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE dmi.ID_Movimiento = %s
                ORDER BY dmi.ID_Detalle_Movimiento
            """, (id_movimiento,))
            
            detalle = cursor.fetchall()
            
            # Aquí normalmente generarías un PDF
            # Por ahora, redirigimos a una página de impresión
            return render_template('bodega/movimientos/imprimir_movimiento.html',
                                 movimiento=movimiento,
                                 detalle=detalle)
            
    except Exception as e:
        flash(f"Error al generar impresión: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_detalle_movimiento', id_movimiento=id_movimiento))

## MODULO BODEGA
# REPORTES AVANZADOS
@bodega_bp.route('/bodega/movimientos/reportes/avanzados', methods=['GET', 'POST'])
@admin_or_bodega_required
def bodega_reportes_avanzados():
    """Mostrar reportes avanzados de inventario y movimientos con KPIs y analítica"""
    try:
        id_empresa = session.get('id_empresa', 1)
        
        # Filtros (compatibles con GET y POST)
        fecha_inicio = request.values.get('fecha_inicio') or (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
        fecha_fin = request.values.get('fecha_fin') or datetime.now().strftime('%Y-%m-%d')
        categoria_id = request.values.get('categoria_id')
        bodega_id = request.values.get('bodega_id')
        tipo_reporte = request.values.get('tipo_reporte', 'resumen_diario')
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener bodegas para el filtro
            cursor.execute("""
                SELECT ID_Bodega, Nombre 
                FROM bodegas 
                WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()
            
            # Obtener categorías para el dropdown
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto 
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()

            # Construir condiciones dinámicas
            filtro_cat_inv = ""
            filtro_bod_inv = ""
            params_inv = [id_empresa]

            if categoria_id and categoria_id != 'todas':
                filtro_cat_inv = " AND p.ID_Categoria = %s"
                params_inv.append(categoria_id)

            if bodega_id and bodega_id != 'todas':
                filtro_bod_inv = " AND b.ID_Bodega = %s"
                params_inv.append(bodega_id)

            pred_entrada_cm = sql_es_entrada('cm')
            pred_venta_real = sql_es_venta_real('mi', 'cm')

            # Consulta 1: Control de Productos (ROW_NUMBER para último costo determinista sin subconsultas correlacionadas)
            query_inv = f"""
                WITH cte_ultimo_costo AS (
                    SELECT ID_Producto, Costo_Unitario
                    FROM (
                        SELECT
                            dmi.ID_Producto,
                            dmi.Costo_Unitario,
                            ROW_NUMBER() OVER (
                                PARTITION BY dmi.ID_Producto
                                ORDER BY mi.Fecha DESC, dmi.ID_Detalle_Movimiento DESC
                            ) AS rn
                        FROM detalle_movimientos_inventario dmi
                        INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                        INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                        WHERE {pred_entrada_cm}
                          AND mi.Estado = 'Activa'
                          AND mi.ID_Empresa = %s
                          AND dmi.Costo_Unitario IS NOT NULL
                          AND dmi.Costo_Unitario > 0
                    ) ranked
                    WHERE ranked.rn = 1
                )
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Abreviatura, um.Descripcion, 'UND') AS Unidad_Medida,
                    GROUP_CONCAT(CONCAT(b.Nombre, ': ', FORMAT(COALESCE(ib.Existencias, 0), 2)) ORDER BY b.Nombre SEPARATOR ' | ') AS Bodega,
                    SUM(COALESCE(ib.Existencias, 0)) AS Stock_Actual,
                    p.Stock_Minimo,
                    COALESCE(p.Precio_Mercado, 0) AS Precio_Venta,
                    COALESCE(uc.Costo_Unitario, 0) AS Ultimo_Costo,
                    (SUM(COALESCE(ib.Existencias, 0)) * COALESCE(p.Precio_Mercado, 0)) AS Valor_Total_Venta,
                    (SUM(COALESCE(ib.Existencias, 0)) * COALESCE(uc.Costo_Unitario, 0)) AS Valor_Total_Costo,
                    CASE 
                        WHEN SUM(COALESCE(ib.Existencias, 0)) <= 0 THEN 'AGOTADO'
                        WHEN SUM(COALESCE(ib.Existencias, 0)) <= p.Stock_Minimo THEN 'BAJO STOCK'
                        ELSE 'OK'
                    END AS Estado_Stock
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                LEFT JOIN cte_ultimo_costo uc ON p.ID_Producto = uc.ID_Producto
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE LOWER(COALESCE(p.Estado, 'activo')) = 'activo'
                  AND LOWER(b.Estado) = 'activa'
                  AND p.ID_Empresa = %s
                  {filtro_cat_inv}
                  {filtro_bod_inv}
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, cp.Descripcion, um.Abreviatura, um.Descripcion, p.Stock_Minimo, p.Precio_Mercado, uc.Costo_Unitario
                ORDER BY p.COD_Producto ASC, p.Descripcion ASC
            """
            cursor.execute(query_inv, tuple([id_empresa] + params_inv))
            inventario = cursor.fetchall()
            
            # Consulta 2: Productos Más Vendidos en el Período (solo ventas reales; excluye Regalías/Cambios/Anticipos)
            filtro_bod_ventas = "AND mi.ID_Bodega = %s" if (bodega_id and bodega_id != 'todas') else ""
            params_mas_vendidos = [id_empresa, fecha_inicio, fecha_fin]
            if bodega_id and bodega_id != 'todas':
                params_mas_vendidos.append(bodega_id)

            cursor.execute(f"""
                WITH cte_ventas AS (
                    SELECT 
                        dmi.ID_Producto,
                        SUM(dmi.Cantidad) AS Total_Vendido,
                        SUM(dmi.Subtotal) AS Total_Ingresos,
                        COUNT(DISTINCT mi.ID_Movimiento) AS Total_Ventas
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    WHERE {pred_venta_real}
                        AND mi.Estado = 'Activa'
                        AND mi.ID_Empresa = %s
                        AND mi.Fecha BETWEEN %s AND %s
                        {filtro_bod_ventas}
                    GROUP BY dmi.ID_Producto
                )
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad_Medida,
                    v.Total_Vendido,
                    v.Total_Ingresos,
                    v.Total_Ventas
                FROM cte_ventas v
                INNER JOIN productos p ON v.ID_Producto = p.ID_Producto
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                ORDER BY v.Total_Vendido DESC
                LIMIT 15
            """, tuple(params_mas_vendidos))
            mas_vendidos = cursor.fetchall()
            
            # Consulta 3: Ventas Agrupadas por Categoría (solo ventas reales)
            query_categorias = f"""
                WITH cte_ventas_cat AS (
                    SELECT 
                        p.ID_Categoria,
                        mi.Fecha AS Fecha_Venta,
                        CASE 
                            WHEN f.Credito_Contado = 1 OR UPPER(COALESCE(mi.Tipo_Compra, '')) = 'CREDITO' THEN 'CRÉDITO'
                            WHEN f.Credito_Contado = 2 THEN 'REPARTO'
                            ELSE 'CONTADO'
                        END AS Tipo_Pago,
                        COUNT(DISTINCT p.ID_Producto) AS Cantidad_Productos_Diferentes,
                        SUM(dmi.Cantidad) AS Total_Unidades_Vendidas,
                        SUM(dmi.Subtotal) AS Total_Ventas
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    LEFT JOIN facturacion f ON mi.ID_Factura_Venta = f.ID_Factura
                    INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                    INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    WHERE {pred_venta_real}
                        AND mi.Estado = 'Activa'
                        AND mi.ID_Empresa = %s
                        AND mi.Fecha BETWEEN %s AND %s
                        {filtro_bod_ventas}
                    GROUP BY p.ID_Categoria, mi.Fecha, Tipo_Pago
                )
                SELECT 
                    c.ID_Categoria,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    c.Fecha_Venta,
                    c.Tipo_Pago,
                    c.Cantidad_Productos_Diferentes,
                    c.Total_Unidades_Vendidas,
                    c.Total_Ventas
                FROM cte_ventas_cat c
                LEFT JOIN categorias_producto cp ON c.ID_Categoria = cp.ID_Categoria
                WHERE 1=1
            """
            params_categorias = [id_empresa, fecha_inicio, fecha_fin]
            if bodega_id and bodega_id != 'todas':
                params_categorias.append(bodega_id)
            
            if categoria_id and categoria_id != 'todas':
                query_categorias += " AND cp.ID_Categoria = %s"
                params_categorias.append(categoria_id)
            
            query_categorias += " ORDER BY c.Fecha_Venta DESC, c.Total_Ventas DESC"
            
            cursor.execute(query_categorias, tuple(params_categorias))
            ventas_categorias = cursor.fetchall()
            
            # Consulta 4: Productos con Bajo Stock o Agotados (derivado de inventario o consulta filtrada)
            cursor.execute(f"""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad_Medida,
                    GROUP_CONCAT(CONCAT(b.Nombre, ': ', FORMAT(COALESCE(ib.Existencias, 0), 2)) ORDER BY b.Nombre SEPARATOR ' | ') AS Bodega,
                    SUM(COALESCE(ib.Existencias, 0)) AS Stock_Actual,
                    p.Stock_Minimo AS Stock_Minimo,
                    GREATEST(p.Stock_Minimo - SUM(COALESCE(ib.Existencias, 0)), 0) AS Faltante_Sugerido,
                    ROUND(CASE WHEN p.Stock_Minimo > 0 THEN (SUM(COALESCE(ib.Existencias, 0)) / p.Stock_Minimo) * 100 ELSE 100 END, 2) AS Porcentaje_Stock,
                    CASE 
                        WHEN SUM(COALESCE(ib.Existencias, 0)) <= 0 THEN 'AGOTADO'
                        WHEN SUM(COALESCE(ib.Existencias, 0)) <= p.Stock_Minimo THEN 'BAJO STOCK'
                        ELSE 'NORMAL'
                    END AS Alerta
                FROM productos p
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE LOWER(COALESCE(p.Estado, 'activo')) = 'activo'
                  AND LOWER(b.Estado) = 'activa'
                  AND p.ID_Empresa = %s
                  {filtro_cat_inv}
                  {filtro_bod_inv}
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, cp.Descripcion, um.Abreviatura, p.Stock_Minimo
                HAVING SUM(COALESCE(ib.Existencias, 0)) <= p.Stock_Minimo
                ORDER BY Stock_Actual ASC, p.Stock_Minimo DESC
            """, tuple(params_inv))
            bajo_stock = cursor.fetchall()
            
            # Consulta 5: Productos Sin Ventas en más de 4 Días (solo ventas reales)
            cursor.execute(f"""
                WITH cte_ultima_venta AS (
                    SELECT 
                        dmi.ID_Producto, 
                        MAX(mi.Fecha) AS Ultima_Venta,
                        DATEDIFF(CURDATE(), MAX(mi.Fecha)) AS Dias_Sin_Venta
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    WHERE mi.Estado = 'Activa' 
                      AND {pred_venta_real}
                      AND mi.ID_Empresa = %s
                    GROUP BY dmi.ID_Producto
                ),
                cte_stock_prod AS (
                    SELECT 
                        ib.ID_Producto,
                        SUM(COALESCE(ib.Existencias, 0)) AS Stock_Actual
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s
                    GROUP BY ib.ID_Producto
                )
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad_Medida,
                    v.Ultima_Venta,
                    COALESCE(v.Dias_Sin_Venta, 9999) AS Dias_Sin_Venta,
                    COALESCE(sp.Stock_Actual, 0) AS Stock_Actual,
                    COALESCE(p.Precio_Mercado, 0) AS Precio_Venta,
                    (COALESCE(sp.Stock_Actual, 0) * COALESCE(p.Precio_Mercado, 0)) AS Valor_Inmovilizado
                FROM productos p
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN cte_stock_prod sp ON p.ID_Producto = sp.ID_Producto
                LEFT JOIN cte_ultima_venta v ON p.ID_Producto = v.ID_Producto
                WHERE LOWER(COALESCE(p.Estado, 'activo')) = 'activo'
                  AND p.ID_Empresa = %s
                  AND (v.Ultima_Venta IS NULL OR v.Dias_Sin_Venta > 4)
                  {filtro_cat_inv}
                ORDER BY 
                    CASE WHEN v.Ultima_Venta IS NULL THEN 1 ELSE 0 END DESC, 
                    Dias_Sin_Venta DESC,
                    Stock_Actual DESC
            """, tuple([id_empresa, id_empresa, id_empresa] + ([categoria_id] if categoria_id and categoria_id != 'todas' else [])))
            sin_ventas = cursor.fetchall()
            
            # Consulta 6: Total Productos Vendidos a Contado y Crédito (solo ventas reales)
            cursor.execute(f"""
                WITH cte_ventas_detalle AS (
                    SELECT 
                        mi.Fecha,
                        dmi.ID_Producto,
                        CASE 
                            WHEN f.Credito_Contado = 1 OR UPPER(COALESCE(mi.Tipo_Compra, '')) = 'CREDITO' THEN 'CRÉDITO'
                            WHEN f.Credito_Contado = 2 THEN 'REPARTO'
                            ELSE 'CONTADO'
                        END AS Tipo_Pago,
                        SUM(dmi.Cantidad) AS Cantidad_Vendida,
                        SUM(dmi.Subtotal) AS Total_Venta,
                        GROUP_CONCAT(
                            CONCAT('Venta #', mi.ID_Movimiento, ' (', FORMAT(dmi.Cantidad, 2), ' un)')
                            SEPARATOR '; '
                        ) AS Detalle_Ventas
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                    LEFT JOIN facturacion f ON mi.ID_Factura_Venta = f.ID_Factura
                    INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    WHERE {pred_venta_real}
                        AND mi.Estado = 'Activa'
                        AND mi.ID_Empresa = %s
                        AND mi.Fecha BETWEEN %s AND %s
                        {filtro_bod_ventas}
                    GROUP BY mi.Fecha, dmi.ID_Producto, Tipo_Pago
                )
                SELECT 
                    d.Fecha,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad_Medida,
                    d.Tipo_Pago,
                    d.Cantidad_Vendida,
                    d.Total_Venta,
                    d.Detalle_Ventas
                FROM cte_ventas_detalle d
                INNER JOIN productos p ON d.ID_Producto = p.ID_Producto
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                ORDER BY d.Fecha DESC, Producto, d.Tipo_Pago
            """, tuple(params_mas_vendidos))
            ventas_contado_credito = cursor.fetchall()
            
            # Consulta 7: Evolución Diaria de Ventas (solo ventas reales; incluye Reparto = 2)
            cursor.execute(f"""
                SELECT 
                    mi.Fecha,
                    SUM(CASE WHEN f.Credito_Contado IN (1, 2) OR UPPER(COALESCE(mi.Tipo_Compra, '')) = 'CREDITO' THEN dmi.Subtotal ELSE 0 END) AS Ventas_Credito,
                    SUM(CASE WHEN (f.Credito_Contado = 0 OR f.Credito_Contado IS NULL) AND UPPER(COALESCE(mi.Tipo_Compra, '')) != 'CREDITO' THEN dmi.Subtotal ELSE 0 END) AS Ventas_Contado,
                    SUM(dmi.Subtotal) AS Total_Dia,
                    SUM(dmi.Cantidad) AS Cantidad_Dia,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Transacciones_Dia
                FROM detalle_movimientos_inventario dmi
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                LEFT JOIN facturacion f ON mi.ID_Factura_Venta = f.ID_Factura
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE {pred_venta_real}
                  AND mi.Estado = 'Activa'
                  AND mi.ID_Empresa = %s
                  AND mi.Fecha BETWEEN %s AND %s
                  {filtro_bod_ventas}
                GROUP BY mi.Fecha
                ORDER BY mi.Fecha ASC
            """, tuple(params_mas_vendidos))
            evolucion_ventas = cursor.fetchall()
            
            # Resumen Estadístico y Financiero Consolidado derivado del inventario filtrado (0 queries extra y respeta filtros!)
            resumen_kpi = {
                'total_productos': len(inventario),
                'productos_bajo_stock': sum(1 for it in inventario if (it.get('Estado_Stock') in ('BAJO STOCK', 'AGOTADO'))),
                'productos_agotados': sum(1 for it in inventario if (Decimal(str(it.get('Stock_Actual') or 0)) <= 0)),
                'total_unidades_inventario': sum((Decimal(str(it.get('Stock_Actual') or 0)) for it in inventario), Decimal('0')),
                'valor_inventario_venta': sum((Decimal(str(it.get('Valor_Total_Venta') or 0)) for it in inventario), Decimal('0')),
                'valor_inventario_costo': sum((Decimal(str(it.get('Valor_Total_Costo') or 0)) for it in inventario), Decimal('0')),
            }

            # Totales reales del período completo (calculados desde evolucion_ventas, NO truncados a LIMIT 15!)
            total_ingresos_periodo = sum((Decimal(str(e.get('Total_Dia') or 0)) for e in evolucion_ventas), Decimal('0'))
            total_unidades_vendidas_periodo = sum((Decimal(str(e.get('Cantidad_Dia') or 0)) for e in evolucion_ventas), Decimal('0'))

            # Preparar datos serializables para los Gráficos de Chart.js
            chart_fechas = [e['Fecha'].strftime('%d/%m/%Y') if e.get('Fecha') else '' for e in evolucion_ventas]
            chart_ventas_contado = [float(e['Ventas_Contado'] or 0) for e in evolucion_ventas]
            chart_ventas_credito = [float(e['Ventas_Credito'] or 0) for e in evolucion_ventas]
            chart_ventas_totales = [float(e['Total_Dia'] or 0) for e in evolucion_ventas]

            # Categorías agrupadas para gráfico de dona
            cat_totales = {}
            for vc in ventas_categorias:
                cat_nombre = vc.get('Categoria') or 'Sin categoría'
                cat_totales[cat_nombre] = cat_totales.get(cat_nombre, 0.0) + float(vc.get('Total_Ventas') or 0)
            
            chart_cat_labels = list(cat_totales.keys())[:8]
            chart_cat_values = [round(cat_totales[k], 2) for k in chart_cat_labels]

            # Top productos para gráfico de barras
            chart_top_prod_labels = [p.get('Producto', '')[:25] for p in mas_vendidos[:7]]
            chart_top_prod_cantidades = [float(p.get('Total_Vendido') or 0) for p in mas_vendidos[:7]]
            chart_top_prod_ingresos = [float(p.get('Total_Ingresos') or 0) for p in mas_vendidos[:7]]

            # Totales Contado vs Crédito
            total_contado_monto = sum(float(e['Ventas_Contado'] or 0) for e in evolucion_ventas)
            total_credito_monto = sum(float(e['Ventas_Credito'] or 0) for e in evolucion_ventas)

        return render_template('bodega/reportes_avanzados.html',
                             inventario=inventario,
                             mas_vendidos=mas_vendidos,
                             ventas_categorias=ventas_categorias,
                             bajo_stock=bajo_stock,
                             sin_ventas=sin_ventas,
                             ventas_contado_credito=ventas_contado_credito,
                             bodegas=bodegas,
                             categorias=categorias,
                             resumen=resumen_kpi,
                             total_ingresos_periodo=total_ingresos_periodo,
                             total_unidades_vendidas_periodo=total_unidades_vendidas_periodo,
                             fecha_inicio=fecha_inicio,
                             fecha_fin=fecha_fin,
                             bodega_seleccionada=bodega_id,
                             categoria_seleccionada=categoria_id,
                             tipo_reporte=tipo_reporte,
                             # Datos para gráficos
                             chart_fechas=json.dumps(chart_fechas),
                             chart_ventas_contado=json.dumps(chart_ventas_contado),
                             chart_ventas_credito=json.dumps(chart_ventas_credito),
                             chart_ventas_totales=json.dumps(chart_ventas_totales),
                             chart_cat_labels=json.dumps(chart_cat_labels),
                             chart_cat_values=json.dumps(chart_cat_values),
                             chart_top_prod_labels=json.dumps(chart_top_prod_labels),
                             chart_top_prod_cantidades=json.dumps(chart_top_prod_cantidades),
                             chart_top_prod_ingresos=json.dumps(chart_top_prod_ingresos),
                             total_contado_monto=total_contado_monto,
                             total_credito_monto=total_credito_monto)
            
    except Exception as e:
        traceback.print_exc()
        flash(f"Error al cargar reportes avanzados: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))


# API Kardex Rápido para Modal de Reportes Avanzados
@bodega_bp.route('/api/producto/<int:id_producto>/kardex-rapido')
@bodega_bp.route('/bodega/api/producto/<int:id_producto>/kardex-rapido')
@admin_or_bodega_required
def api_producto_kardex_rapido(id_producto):
    """API para obtener información rápida y los últimos movimientos de un producto"""
    try:
        id_empresa = session.get('id_empresa', 1)
        with get_db_cursor(commit=False) as cursor:
            # 1. Info del producto
            cursor.execute("""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    p.Precio_Mercado,
                    p.Precio_Ruta,
                    p.Stock_Minimo,
                    COALESCE(cp.Descripcion, 'Sin categoría') AS Categoria,
                    COALESCE(um.Descripcion, 'Unidad') AS Unidad_Medida,
                    COALESCE(um.Abreviatura, 'UND') AS Unidad_Abrev,
                    COALESCE(SUM(ib.Existencias), 0) AS Stock_Total
                FROM productos p
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                WHERE p.ID_Producto = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.Precio_Mercado, p.Precio_Ruta, p.Stock_Minimo, cp.Descripcion, um.Descripcion, um.Abreviatura
            """, (id_producto, id_empresa))
            producto = cursor.fetchone()
            
            if not producto:
                return jsonify({'success': False, 'message': 'Producto no encontrado'}), 404
                
            es_admin = (getattr(current_user, 'rol', '') == 'Administrador')
            prod_dict = dict(producto)
            prod_dict['Stock_Minimo'] = float(prod_dict.get('Stock_Minimo') or 0)
            prod_dict['Stock_Total'] = float(prod_dict.get('Stock_Total') or 0)
            if es_admin:
                prod_dict['Precio_Mercado'] = float(prod_dict.get('Precio_Mercado') or 0)
                prod_dict['Precio_Ruta'] = float(prod_dict.get('Precio_Ruta') or 0)
            else:
                prod_dict.pop('Precio_Mercado', None)
                prod_dict.pop('Precio_Ruta', None)

            # 2. Stock por bodega
            cursor.execute("""
                SELECT b.Nombre AS Bodega, COALESCE(ib.Existencias, 0) AS Existencias
                FROM bodegas b
                LEFT JOIN inventario_bodega ib ON b.ID_Bodega = ib.ID_Bodega AND ib.ID_Producto = %s
                WHERE b.ID_Empresa = %s AND b.Estado = 'activa'
                ORDER BY b.Nombre
            """, (id_producto, id_empresa))
            stock_bodegas_raw = cursor.fetchall()
            
            stock_bodegas = []
            for sb in stock_bodegas_raw:
                sb_dict = dict(sb)
                sb_dict['Existencias'] = float(sb_dict.get('Existencias') or 0)
                stock_bodegas.append(sb_dict)

            # 3. Últimos 15 movimientos
            cursor.execute("""
                SELECT 
                    mi.ID_Movimiento,
                    mi.Fecha,
                    cm.Descripcion AS Tipo_Movimiento,
                    cm.Letra,
                    cm.Adicion,
                    dmi.Cantidad,
                    dmi.Costo_Unitario,
                    dmi.Precio_Unitario,
                    dmi.Subtotal,
                    bo.Nombre AS Bodega_Origen,
                    bd.Nombre AS Bodega_Destino,
                    u.NombreUsuario AS Usuario
                FROM detalle_movimientos_inventario dmi
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                LEFT JOIN bodegas bo ON mi.ID_Bodega = bo.ID_Bodega
                LEFT JOIN bodegas bd ON mi.ID_Bodega_Destino = bd.ID_Bodega
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE dmi.ID_Producto = %s 
                  AND mi.Estado = 'Activa'
                  AND mi.ID_Empresa = %s
                ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
                LIMIT 15
            """, (id_producto, id_empresa))
            movimientos_raw = cursor.fetchall()
            
            movimientos = []
            for m in movimientos_raw:
                mov_dict = dict(m)
                if mov_dict.get('Fecha'):
                    mov_dict['Fecha_Formateada'] = mov_dict['Fecha'].strftime('%d/%m/%Y')
                mov_dict['Cantidad'] = float(mov_dict.get('Cantidad') or 0)
                if es_admin:
                    mov_dict['Costo_Unitario'] = float(mov_dict.get('Costo_Unitario') or 0)
                    mov_dict['Precio_Unitario'] = float(mov_dict.get('Precio_Unitario') or 0)
                    mov_dict['Subtotal'] = float(mov_dict.get('Subtotal') or 0)
                else:
                    mov_dict.pop('Costo_Unitario', None)
                    mov_dict.pop('Precio_Unitario', None)
                    mov_dict.pop('Subtotal', None)
                movimientos.append(mov_dict)
                
            return jsonify({
                'success': True,
                'puede_ver_precios': es_admin,
                'producto': prod_dict,
                'stock_bodegas': stock_bodegas,
                'movimientos': movimientos
            })
            
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500

@bodega_bp.route('/movimientos')
@admin_or_bodega_required
def bodega_listar_movimientos():
    """Redirección limpia desde ruta heredada al historial oficial de movimientos"""
    return redirect(url_for('bodega.bodega_historial_movimientos'))

## INVENTARIO DE VENDEDORES ##
@bodega_bp.route('/inventario-vendedores')
@admin_or_bodega_required
def inventario_vendedores():
    try:
        with get_db_cursor(commit=False) as cursor:
            # Obtener vendedores activos con asignación activa usando un CTE para el inventario agrupado
            cursor.execute("""
                WITH cte_inventario AS (
                    SELECT 
                        ID_Asignacion,
                        COUNT(CASE WHEN Cantidad > 0 THEN ID_Producto END) AS Total_Productos,
                        COALESCE(SUM(Cantidad), 0) AS Total_Unidades
                    FROM inventario_ruta
                    GROUP BY ID_Asignacion
                )
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    u.Estado AS Estado_Usuario,
                    av.ID_Asignacion,
                    rut.Nombre_Ruta,
                    av.Fecha_Asignacion,
                    av.Hora_Inicio,
                    av.Hora_Fin,
                    v.Placa AS Vehiculo,
                    av.Estado AS Estado_Asignacion,
                    COALESCE(inv.Total_Productos, 0) AS Total_Productos,
                    COALESCE(inv.Total_Unidades, 0) AS Total_Unidades
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                INNER JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario
                LEFT JOIN rutas rut ON av.ID_Ruta = rut.ID_Ruta
                LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN cte_inventario inv ON av.ID_Asignacion = inv.ID_Asignacion
                WHERE r.Nombre_Rol = 'Vendedor'
                    AND u.Estado = 'ACTIVO'
                    AND av.Estado IN ('Activa', 'Cargada')
                    AND u.ID_Empresa = %s
                ORDER BY CASE WHEN av.Estado = 'Cargada' THEN 0 ELSE 1 END, u.NombreUsuario
            """, (session.get('id_empresa', 1),))
            vendedores_raw = cursor.fetchall()
            
            from datetime import date, datetime
            vendedores = []
            for v in vendedores_raw:
                v_dict = dict(v)
                if v_dict.get('Fecha_Asignacion') and isinstance(v_dict['Fecha_Asignacion'], str):
                    try:
                        v_dict['Fecha_Asignacion'] = datetime.strptime(v_dict['Fecha_Asignacion'][:10], '%Y-%m-%d').date()
                    except ValueError:
                        pass
                elif isinstance(v_dict.get('Fecha_Asignacion'), (datetime, date)):
                    if isinstance(v_dict['Fecha_Asignacion'], datetime):
                        v_dict['Fecha_Asignacion'] = v_dict['Fecha_Asignacion'].date()
                vendedores.append(v_dict)
        
        return render_template('bodega/ruta/inventario_vendedores.html', vendedores=vendedores)
    except Exception as e:
        flash(f"Error al cargar vendedores: {e}", "danger")
        return redirect(url_for('bodega.bodega_dashboard'))
    
@bodega_bp.route('/inventario-vendedor/<int:id_usuario>')
@admin_or_bodega_required
def inventario_vendedor_detalle(id_usuario):
    try:
        with get_db_cursor(commit=False) as cursor:
            # Datos del vendedor y su asignación activa
            cursor.execute("""
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario,
                    r.Nombre_Rol,
                    av.ID_Asignacion,
                    av.Estado AS Estado_Asignacion,
                    rut.Nombre_Ruta,
                    av.Fecha_Asignacion,
                    av.Hora_Inicio,
                    av.Hora_Fin,
                    v.Placa AS Vehiculo
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                LEFT JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario 
                    AND av.Estado IN ('Activa', 'Cargada')
                LEFT JOIN rutas rut ON av.ID_Ruta = rut.ID_Ruta
                LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                WHERE u.ID_Usuario = %s AND u.ID_Empresa = %s
                ORDER BY CASE WHEN av.Estado = 'Activa' THEN 0 WHEN av.Estado = 'Cargada' THEN 1 ELSE 2 END, av.ID_Asignacion DESC
                LIMIT 1
            """, (id_usuario, session.get('id_empresa', 1)))
            vendedor_row = cursor.fetchone()
            
            if not vendedor_row:
                flash("Vendedor no encontrado", "warning")
                return redirect(url_for('bodega.inventario_vendedores'))
            
            from datetime import date, datetime
            vendedor = dict(vendedor_row)
            if vendedor.get('Fecha_Asignacion') and isinstance(vendedor['Fecha_Asignacion'], str):
                try:
                    vendedor['Fecha_Asignacion'] = datetime.strptime(vendedor['Fecha_Asignacion'][:10], '%Y-%m-%d').date()
                except ValueError:
                    pass
            elif isinstance(vendedor.get('Fecha_Asignacion'), datetime):
                vendedor['Fecha_Asignacion'] = vendedor['Fecha_Asignacion'].date()
            
            # Filtros de fecha
            fecha_inicio = (request.args.get('fecha_inicio') or '').strip()
            fecha_fin = (request.args.get('fecha_fin') or '').strip()
            
            # Por defecto, hoy
            if not fecha_inicio:
                fecha_inicio = date.today().isoformat()
            if not fecha_fin:
                fecha_fin = date.today().isoformat()
            if fecha_inicio > fecha_fin:
                fecha_inicio, fecha_fin = fecha_fin, fecha_inicio

            id_asignacion = vendedor.get('ID_Asignacion')
            inventario = []
            movimientos_agrupados = []
            resumen = {
                'Productos_Diferentes': 0,
                'Total_Entradas': 0.0,
                'Total_Salidas': 0.0,
                'Total_Ventas': 0.0,
                'Total_Devoluciones': 0.0,
                'Total_Otros_Salidas': 0.0,
                'Stock_Actual_Total': 0.0,
            }
            total_movimientos = 0

            if id_asignacion:
                # 1. Inventario y movimientos agrupados por producto (sin precios de venta)
                # Desde la perspectiva de la ruta del vendedor:
                # Entradas a ruta: 1 (Compra/Carga directa), 3 (Carga a Ruta), 5 (Ajuste Positivo),
                #                  8 (Ajuste Entrada Auditoría), 13 (TE), 14 (Producción), 15 (Entrada por Carga)
                # Salidas de ruta: 2 (Venta), 4/11 (Devolución a Bodega), 16 (Regalías), 17 (Cambio),
                #                  19 (Merma), 6/12/18/20 (Otras salidas)
                cursor.execute("""
                    SELECT
                        p.ID_Producto,
                        p.COD_Producto,
                        p.Descripcion AS Producto,
                        COALESCE(um.Descripcion, 'Unidad') AS Unidad_Medida,
                        COALESCE(um.Abreviatura, 'und') AS Unidad_Abrev,
                        COALESCE(ir.Cantidad, 0) AS Stock_Actual,
                        COALESCE(p.Stock_Minimo, 0) AS Stock_Minimo,
                        COALESCE(mov.Total_Entradas, 0) AS Total_Entradas,
                        COALESCE(mov.Total_Ventas, 0) AS Total_Ventas,
                        COALESCE(mov.Total_Devoluciones, 0) AS Total_Devoluciones,
                        COALESCE(mov.Total_Mermas, 0) AS Total_Mermas,
                        COALESCE(mov.Total_Cambios, 0) AS Total_Cambios,
                        COALESCE(mov.Total_Regalias, 0) AS Total_Regalias,
                        COALESCE(mov.Otras_Salidas, 0) AS Otras_Salidas,
                        COALESCE(mov.Total_Salidas, 0) AS Total_Salidas,
                        COALESCE(mov.Cantidad_Movimientos, 0) AS Cantidad_Movimientos,
                        COALESCE(ir.Fecha_Actualizacion, mov.Ultima_Fecha) AS Fecha_Actualizacion
                    FROM (
                        SELECT ID_Producto FROM inventario_ruta WHERE ID_Asignacion = %s
                        UNION
                        SELECT DISTINCT mrd.ID_Producto
                        FROM movimientos_ruta_cabecera mrc
                        INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                        WHERE mrc.ID_Asignacion = %s
                          AND mrc.Estado = 'ACTIVO'
                          AND mrc.Fecha_Movimiento >= %s
                          AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                    ) prod_ids
                    INNER JOIN productos p ON prod_ids.ID_Producto = p.ID_Producto
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN inventario_ruta ir
                        ON ir.ID_Producto = p.ID_Producto AND ir.ID_Asignacion = %s
                    LEFT JOIN (
                        SELECT
                            mrd.ID_Producto,
                            COUNT(DISTINCT mrc.ID_Movimiento) AS Cantidad_Movimientos,
                            MAX(mrc.Fecha_Movimiento) AS Ultima_Fecha,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento IN (1, 3, 5, 8, 13, 14, 15) THEN mrd.Cantidad ELSE 0 END) AS Total_Entradas,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento = 2 THEN mrd.Cantidad ELSE 0 END) AS Total_Ventas,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento IN (4, 11) THEN mrd.Cantidad ELSE 0 END) AS Total_Devoluciones,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento = 19 THEN mrd.Cantidad ELSE 0 END) AS Total_Mermas,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento = 17 THEN mrd.Cantidad ELSE 0 END) AS Total_Cambios,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento = 16 THEN mrd.Cantidad ELSE 0 END) AS Total_Regalias,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento IN (6, 12, 18, 20) THEN mrd.Cantidad ELSE 0 END) AS Otras_Salidas,
                            SUM(CASE WHEN mrc.ID_TipoMovimiento NOT IN (1, 3, 5, 8, 13, 14, 15) THEN mrd.Cantidad ELSE 0 END) AS Total_Salidas
                        FROM movimientos_ruta_cabecera mrc
                        INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                        WHERE mrc.ID_Asignacion = %s
                          AND mrc.Estado = 'ACTIVO'
                          AND mrc.Fecha_Movimiento >= %s
                          AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                        GROUP BY mrd.ID_Producto
                    ) mov ON mov.ID_Producto = p.ID_Producto
                    WHERE p.Estado = 'activo'
                      AND (
                          COALESCE(ir.Cantidad, 0) > 0
                          OR COALESCE(mov.Total_Entradas, 0) > 0
                          OR COALESCE(mov.Total_Salidas, 0) > 0
                      )
                    ORDER BY p.Descripcion
                """, (
                    id_asignacion,
                    id_asignacion, fecha_inicio, fecha_fin,
                    id_asignacion,
                    id_asignacion, fecha_inicio, fecha_fin
                ))
                inventario_raw = cursor.fetchall() or []

                for item in inventario_raw:
                    item_dict = dict(item)
                    for campo_num in (
                        'Stock_Actual', 'Stock_Minimo', 'Total_Entradas', 'Total_Ventas',
                        'Total_Devoluciones', 'Total_Mermas', 'Total_Cambios',
                        'Total_Regalias', 'Otras_Salidas', 'Total_Salidas'
                    ):
                        item_dict[campo_num] = float(item_dict.get(campo_num) or 0)
                    item_dict['Total_Otros_Salidas'] = (
                        item_dict['Total_Mermas']
                        + item_dict['Total_Cambios']
                        + item_dict['Total_Regalias']
                        + item_dict['Otras_Salidas']
                    )
                    item_dict['Cantidad_Movimientos'] = int(item_dict.get('Cantidad_Movimientos') or 0)
                    if item_dict.get('Fecha_Actualizacion') and isinstance(item_dict['Fecha_Actualizacion'], str):
                        try:
                            item_dict['Fecha_Actualizacion'] = datetime.strptime(item_dict['Fecha_Actualizacion'][:19], '%Y-%m-%d %H:%M:%S')
                        except ValueError:
                            try:
                                item_dict['Fecha_Actualizacion'] = datetime.strptime(item_dict['Fecha_Actualizacion'][:16], '%Y-%m-%d %H:%M')
                            except ValueError:
                                pass
                    inventario.append(item_dict)

                # 2. Resumen agrupado por tipo de movimiento en el rango seleccionado
                cursor.execute("""
                    SELECT
                        mrc.ID_TipoMovimiento,
                        COALESCE(cm.Descripcion, CONCAT('Tipo #', mrc.ID_TipoMovimiento)) AS Tipo_Movimiento,
                        COALESCE(cm.Letra, '') AS Letra,
                        CASE
                            WHEN mrc.ID_TipoMovimiento IN (1, 3, 5, 8, 13, 14, 15) THEN 'ENTRADA'
                            ELSE 'SALIDA'
                        END AS Direccion,
                        COUNT(DISTINCT mrc.ID_Movimiento) AS Cantidad_Movimientos,
                        COUNT(DISTINCT mrd.ID_Producto) AS Productos_Distintos,
                        COALESCE(SUM(mrd.Cantidad), 0) AS Total_Cantidad
                    FROM movimientos_ruta_cabecera mrc
                    INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                    LEFT JOIN catalogo_movimientos cm ON mrc.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    WHERE mrc.ID_Asignacion = %s
                      AND mrc.Estado = 'ACTIVO'
                      AND mrc.Fecha_Movimiento >= %s
                      AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                    GROUP BY mrc.ID_TipoMovimiento, cm.Descripcion, cm.Letra, Direccion
                    ORDER BY FIELD(Direccion, 'ENTRADA', 'SALIDA'), Total_Cantidad DESC
                """, (id_asignacion, fecha_inicio, fecha_fin))
                for m_row in (cursor.fetchall() or []):
                    m_dict = dict(m_row)
                    m_dict['Cantidad_Movimientos'] = int(m_dict.get('Cantidad_Movimientos') or 0)
                    m_dict['Productos_Distintos'] = int(m_dict.get('Productos_Distintos') or 0)
                    m_dict['Total_Cantidad'] = float(m_dict.get('Total_Cantidad') or 0)
                    movimientos_agrupados.append(m_dict)

                # 3. Totales KPI (sin precios)
                resumen = {
                    'Productos_Diferentes': len(inventario),
                    'Total_Entradas': sum(i['Total_Entradas'] for i in inventario),
                    'Total_Salidas': sum(i['Total_Salidas'] for i in inventario),
                    'Total_Ventas': sum(i['Total_Ventas'] for i in inventario),
                    'Total_Devoluciones': sum(i['Total_Devoluciones'] for i in inventario),
                    'Total_Otros_Salidas': sum(i['Total_Otros_Salidas'] for i in inventario),
                    'Stock_Actual_Total': sum(i['Stock_Actual'] for i in inventario),
                }

                # Contar movimientos totales en el rango de fechas (rango sargable)
                cursor.execute("""
                    SELECT COUNT(*) AS Total_Movimientos
                    FROM movimientos_ruta_cabecera
                    WHERE ID_Asignacion = %s AND Estado = 'ACTIVO'
                      AND Fecha_Movimiento >= %s
                      AND Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                """, (id_asignacion, fecha_inicio, fecha_fin))
                total_mov = cursor.fetchone()
                total_movimientos = int(total_mov['Total_Movimientos'] or 0) if total_mov else 0

            return render_template('bodega/ruta/inventario_vendedor_detalle.html', 
                                 vendedor=vendedor, 
                                 inventario=inventario,
                                 movimientos_agrupados=movimientos_agrupados,
                                 resumen=resumen,
                                 total_movimientos=total_movimientos,
                                 fecha_inicio=fecha_inicio,
                                 fecha_fin=fecha_fin)
    except Exception as e:
        flash(f"Error al cargar inventario: {e}", "danger")
        return redirect(url_for('bodega.inventario_vendedores'))

@bodega_bp.route('/historial-vendedor/<int:id_usuario>')
@admin_or_bodega_required
def historial_vendedor(id_usuario):
    try:
        with get_db_cursor(commit=False) as cursor:
            # Obtener la asignación activa del vendedor
            cursor.execute("""
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario,
                    av.ID_Asignacion,
                    av.Estado AS Estado_Asignacion,
                    rut.Nombre_Ruta,
                    av.Fecha_Asignacion
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                LEFT JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario 
                    AND av.Estado IN ('Activa', 'Cargada')
                LEFT JOIN rutas rut ON av.ID_Ruta = rut.ID_Ruta
                WHERE u.ID_Usuario = %s AND u.ID_Empresa = %s
                ORDER BY CASE WHEN av.Estado = 'Activa' THEN 0 WHEN av.Estado = 'Cargada' THEN 1 ELSE 2 END, av.ID_Asignacion DESC
                LIMIT 1
            """, (id_usuario, session.get('id_empresa', 1)))
            vendedor_row = cursor.fetchone()
            
            if not vendedor_row:
                flash("Vendedor no encontrado", "warning")
                return redirect(url_for('bodega.inventario_vendedores'))
            
            vendedor = dict(vendedor_row)
            if vendedor.get('Fecha_Asignacion') and isinstance(vendedor['Fecha_Asignacion'], str):
                try:
                    vendedor['Fecha_Asignacion'] = datetime.strptime(vendedor['Fecha_Asignacion'][:10], '%Y-%m-%d').date()
                except ValueError:
                    pass
            elif isinstance(vendedor.get('Fecha_Asignacion'), datetime):
                vendedor['Fecha_Asignacion'] = vendedor['Fecha_Asignacion'].date()
            
            # Filtros de fecha
            fecha_inicio = request.args.get('fecha_inicio', '')
            fecha_fin = request.args.get('fecha_fin', '')
            
            if not fecha_inicio:
                fecha_inicio = date.today().isoformat()
            if not fecha_fin:
                fecha_fin = date.today().isoformat()
                
            # Historial de movimientos de la asignación usando un CTE con Total_Subtotal real
            cursor.execute("""
                WITH cte_movimientos AS (
                    SELECT 
                        mrc.ID_Movimiento,
                        mrc.Fecha_Movimiento,
                        mrc.Documento_Numero,
                        mrc.ID_Cliente,
                        COALESCE(mrc.Total_Subtotal, 0) AS Total_Venta,
                        mrc.Monto_Efectivo,
                        mrc.ID_Usuario_Registra,
                        mrc.ID_TipoMovimiento
                    FROM movimientos_ruta_cabecera mrc
                    WHERE mrc.ID_Asignacion = %s
                      AND mrc.Estado = 'ACTIVO'
                      AND mrc.Fecha_Movimiento >= %s
                      AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                    ORDER BY mrc.Fecha_Movimiento DESC, mrc.ID_Movimiento DESC
                    LIMIT 200
                )
                SELECT 
                    m.ID_Movimiento,
                    m.Fecha_Movimiento,
                    cm.Descripcion AS Tipo_Movimiento,
                    cm.Adicion AS Impacto,
                    cm.Letra AS Simbolo,
                    m.Documento_Numero,
                    c.Nombre as Nombre_Cliente,
                    p.COD_Producto,
                    p.Descripcion AS Producto,
                    mrd.Cantidad,
                    mrd.Precio_Unitario,
                    mrd.Subtotal,
                    um.Descripcion AS Unidad_Medida,
                    m.Total_Venta,
                    m.Monto_Efectivo,
                    u_reg.NombreUsuario AS Registrado_Por
                FROM cte_movimientos m
                INNER JOIN movimientos_ruta_detalle mrd ON m.ID_Movimiento = mrd.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON m.ID_TipoMovimiento = cm.ID_TipoMovimiento
                INNER JOIN productos p ON mrd.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN clientes c ON m.ID_Cliente = c.ID_Cliente
                LEFT JOIN usuarios u_reg ON m.ID_Usuario_Registra = u_reg.ID_Usuario
                ORDER BY m.Fecha_Movimiento DESC, m.ID_Movimiento DESC
            """, (vendedor['ID_Asignacion'], fecha_inicio, fecha_fin))
            movimientos = cursor.fetchall()
            
            # Resumen de movimientos usando clasificación normalizada del catálogo
            cursor.execute(f"""
                SELECT
                    COUNT(DISTINCT mrc.ID_Movimiento) AS Total_Movimientos,
                    COALESCE(SUM(CASE WHEN {sql_es_entrada('cm')} THEN mrd.Cantidad ELSE 0 END), 0) AS Total_Entradas,
                    COALESCE(SUM(CASE WHEN {sql_es_salida('cm')} THEN mrd.Cantidad ELSE 0 END), 0) AS Total_Salidas,
                    COALESCE(SUM(CASE WHEN {sql_es_entrada('cm')} THEN mrd.Subtotal ELSE 0 END), 0) AS Monto_Entradas,
                    COALESCE(SUM(CASE WHEN {sql_es_salida('cm')} THEN mrd.Subtotal ELSE 0 END), 0) AS Monto_Salidas
                FROM movimientos_ruta_cabecera mrc
                INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                INNER JOIN catalogo_movimientos cm ON mrc.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE mrc.ID_Asignacion = %s
                  AND mrc.Estado = 'ACTIVO'
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
            """, (vendedor['ID_Asignacion'], fecha_inicio, fecha_fin))
            resumen_mov = cursor.fetchone()
        
        return render_template('bodega/ruta/historial_vendedor.html',
                             vendedor=vendedor,
                             movimientos=movimientos,
                             resumen=resumen_mov,
                             fecha_inicio=fecha_inicio,
                             fecha_fin=fecha_fin)
    except Exception as e:
        flash(f"Error al cargar historial: {e}", "danger")
        return redirect(url_for('bodega.inventario_vendedores'))
    
@bodega_bp.route('/cargas-pendientes', methods=['GET'])
@login_required
@admin_or_bodega_required
def cargas_pendientes():
    """Vista para que bodega/admin vea las cargas pendientes de recibir"""
    id_empresa = session.get('id_empresa', 1)

    with get_db_cursor(commit=False) as cursor:
        # Obtener cargas pendientes con cálculo de días de espera y CTE para detalles agregados
        cursor.execute("""
            WITH cte_detalle_cargas AS (
                SELECT 
                    ID_Carga,
                    COUNT(ID_Detalle) AS total_productos,
                    SUM(Cantidad_Cargada) AS total_cantidad,
                    SUM(Cantidad_Cargada * Costo_Unitario) AS total_monto
                FROM cargas_pendientes_detalle
                GROUP BY ID_Carga
            )
            SELECT 
                cp.ID_Carga,
                cp.Num_Factura,
                cp.Fecha_Carga,
                cp.Estado,
                cp.Observaciones,
                p.ID_Proveedor,
                p.Nombre as proveedor_nombre,
                u.NombreUsuario as vendedor_nombre,
                COALESCE(d.total_productos, 0) AS total_productos,
                COALESCE(d.total_cantidad, 0) AS total_cantidad,
                COALESCE(d.total_monto, 0) AS total_monto,
                DATEDIFF(NOW(), cp.Fecha_Carga) as dias_espera
            FROM cargas_pendientes_recepcion cp
            LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
            LEFT JOIN cte_detalle_cargas d ON cp.ID_Carga = d.ID_Carga
            WHERE cp.Estado = 'PENDIENTE'
            AND p.ID_Empresa = %s
            ORDER BY cp.Fecha_Carga DESC
        """, (id_empresa,))
        
        cargas_pendientes = cursor.fetchall()
        
        # Obtener también cargas ya recibidas (historial) con CTE
        cursor.execute("""
            WITH cte_recibidas_detalles AS (
                SELECT 
                    ID_Carga,
                    SUM(Cantidad_Cargada) AS total_cantidad,
                    SUM(Cantidad_Recibida) AS total_recibida
                FROM cargas_pendientes_detalle
                GROUP BY ID_Carga
            )
            SELECT 
                cp.ID_Carga,
                cp.Num_Factura,
                cp.Fecha_Carga,
                cp.Fecha_Recepcion,
                cp.Estado,
                p.Nombre as proveedor_nombre,
                u.NombreUsuario as vendedor_nombre,
                u2.NombreUsuario as recibido_por,
                COALESCE(d.total_cantidad, 0) AS total_cantidad,
                COALESCE(d.total_recibida, 0) AS total_recibida
            FROM cargas_pendientes_recepcion cp
            LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
            LEFT JOIN usuarios u2 ON cp.ID_Usuario_Recepcion = u2.ID_Usuario
            LEFT JOIN cte_recibidas_detalles d ON cp.ID_Carga = d.ID_Carga
            WHERE cp.Estado IN ('RECIBIDA_TOTAL', 'RECIBIDA_PARCIAL', 'RECHAZADA')
            AND p.ID_Empresa = %s
            ORDER BY cp.Fecha_Recepcion DESC
            LIMIT 50
        """, (id_empresa,))
        
        cargas_recibidas = cursor.fetchall()
        
    return render_template('bodega/cargas/cargas_pendientes.html', 
                         cargas_pendientes=cargas_pendientes,
                         cargas_recibidas=cargas_recibidas,
                         now=datetime.now())

## CAMBIO DE RUTAS PARA INTEGRAR EL REGISTRO DE MOVIMIENTO DE INVENTARIOS
@bodega_bp.route('/recibir-carga/<int:id_carga>', methods=['GET', 'POST'])
@login_required
@admin_or_bodega_required
def recibir_carga(id_carga):
    """Bodeguero/Admin recibe y valida la carga física de forma atómica e idempotente"""
    id_empresa = session.get('id_empresa', 1)

    if request.method == 'GET':
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    cp.*,
                    p.Nombre as proveedor_nombre,
                    u.NombreUsuario as vendedor_nombre,
                    mi.ID_Bodega as bodega_destino_id,
                    b.Nombre as bodega_destino_nombre
                FROM cargas_pendientes_recepcion cp
                LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
                LEFT JOIN movimientos_inventario mi ON cp.ID_Movimiento = mi.ID_Movimiento
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                WHERE cp.ID_Carga = %s
                  AND (p.ID_Empresa = %s OR mi.ID_Empresa = %s)
            """, (id_carga, id_empresa, id_empresa))
            carga = cursor.fetchone()

            if not carga:
                flash('Carga no encontrada', 'error')
                return redirect(url_for('bodega.cargas_pendientes'))

            if carga.get('Estado') != 'PENDIENTE':
                flash(f'La carga #{id_carga} ya fue procesada (Estado: {carga.get("Estado")}).', 'warning')
                return redirect(url_for('bodega.carga_detalle', id_carga=id_carga))

            cursor.execute("""
                SELECT
                    cpd.*,
                    p.Descripcion as producto_nombre,
                    p.COD_Producto as codigo,
                    p.Unidad_Medida as unidad_medida_id,
                    IFNULL(um.Descripcion, '') as unidad_nombre,
                    IFNULL(um.Abreviatura, 'PZA') as unidad
                FROM cargas_pendientes_detalle cpd
                LEFT JOIN productos p ON cpd.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE cpd.ID_Carga = %s
                ORDER BY cpd.ID_Detalle ASC
            """, (id_carga,))
            detalles = cursor.fetchall()

        return render_template('bodega/cargas/recibir_carga.html',
                             carga=carga,
                             detalles=detalles,
                             now=datetime.now())

    # POST: Procesar recepción/rechazo dentro de transacción con bloqueo FOR UPDATE
    try:
        cantidades_recibidas = request.form.getlist('cantidad_recibida[]')
        observacion_recepcion = (request.form.get('observacion_recepcion') or '').strip()
        accion = (request.form.get('accion') or 'RECIBIR').strip().upper()

        with get_db_cursor(commit=True) as cursor:
            # Bloquear la carga para evitar doble recepción concurrente
            cursor.execute("""
                SELECT
                    cp.*,
                    p.Nombre as proveedor_nombre,
                    u.NombreUsuario as vendedor_nombre,
                    mi.ID_Bodega as bodega_destino_id
                FROM cargas_pendientes_recepcion cp
                LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
                LEFT JOIN movimientos_inventario mi ON cp.ID_Movimiento = mi.ID_Movimiento
                WHERE cp.ID_Carga = %s
                  AND (p.ID_Empresa = %s OR mi.ID_Empresa = %s)
                FOR UPDATE
            """, (id_carga, id_empresa, id_empresa))
            carga = cursor.fetchone()

            if not carga:
                flash('Carga no encontrada', 'error')
                return redirect(url_for('bodega.cargas_pendientes'))

            if carga.get('Estado') != 'PENDIENTE':
                flash(f'La carga #{id_carga} ya fue procesada anteriormente (Estado: {carga.get("Estado")}).', 'warning')
                return redirect(url_for('bodega.carga_detalle', id_carga=id_carga))

            # Resolver bodega destino real (desde el movimiento de compra; si no tiene, primera bodega activa de la empresa)
            id_bodega_destino = carga.get('bodega_destino_id')
            if id_bodega_destino:
                cursor.execute("""
                    SELECT ID_Bodega FROM bodegas
                    WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
                """, (id_bodega_destino, id_empresa))
                if not cursor.fetchone():
                    id_bodega_destino = None
            if not id_bodega_destino:
                cursor.execute("""
                    SELECT ID_Bodega FROM bodegas
                    WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                    ORDER BY ID_Bodega ASC LIMIT 1
                """, (id_empresa,))
                bod_row = cursor.fetchone()
                if not bod_row:
                    raise ValueError("No existe una bodega activa configurada para recibir la carga")
                id_bodega_destino = bod_row['ID_Bodega']

            if accion == 'RECHAZAR':
                cursor.execute("""
                    UPDATE cargas_pendientes_recepcion
                    SET Estado = 'RECHAZADA',
                        Fecha_Recepcion = CURDATE(),
                        ID_Usuario_Recepcion = %s,
                        Observaciones = CONCAT(IFNULL(Observaciones, ''), ' | RECHAZADA: ', %s)
                    WHERE ID_Carga = %s
                """, (current_user.id, observacion_recepcion, id_carga))

                cursor.execute("""
                    UPDATE movimientos_inventario
                    SET Estado = 'Cancelada',
                        Fecha_Modificacion = NOW(),
                        ID_Usuario_Modificacion = %s
                    WHERE ID_Movimiento = %s
                """, (current_user.id, carga['ID_Movimiento']))

                flash(f'Carga #{id_carga} - Factura {carga["Num_Factura"]} ha sido RECHAZADA', 'warning')
                return redirect(url_for('bodega.cargas_pendientes'))

            # Obtener detalles de la carga
            cursor.execute("""
                SELECT
                    cpd.*,
                    p.Descripcion as producto_nombre
                FROM cargas_pendientes_detalle cpd
                LEFT JOIN productos p ON cpd.ID_Producto = p.ID_Producto
                WHERE cpd.ID_Carga = %s
                ORDER BY cpd.ID_Detalle ASC
            """, (id_carga,))
            detalles = cursor.fetchall()

            # VALIDAR TODOS LOS ÍTEMS ANTES DE REALIZAR CUALQUIER ESCRITURA
            tolerancia_redondeo = Decimal('0.02')
            total_recibido = Decimal('0')
            total_esperado = Decimal('0')
            items_validados = []

            for i, detalle in enumerate(detalles):
                raw_val = cantidades_recibidas[i] if i < len(cantidades_recibidas) else '0'
                cantidad_recibida = _parse_decimal_seguro(raw_val, Decimal('0'))
                if cantidad_recibida is None or cantidad_recibida < 0:
                    flash(f'La cantidad recibida del producto {detalle["producto_nombre"]} no puede ser negativa ni inválida', 'error')
                    return redirect(url_for('bodega.recibir_carga', id_carga=id_carga))

                cantidad_esperada = Decimal(str(detalle['Cantidad_Cargada'] or 0))
                if cantidad_recibida > cantidad_esperada + tolerancia_redondeo:
                    flash(f'La cantidad recibida del producto {detalle["producto_nombre"]} ({cantidad_recibida:.2f}) no puede ser mayor a la cargada ({cantidad_esperada:.2f})', 'error')
                    return redirect(url_for('bodega.recibir_carga', id_carga=id_carga))

                # Ajustar pequeñas diferencias por redondeo de cajillas (ej. 1.33 vs 1.3333)
                if cantidad_recibida > cantidad_esperada:
                    cantidad_recibida = cantidad_esperada

                total_esperado += cantidad_esperada
                total_recibido += cantidad_recibida
                items_validados.append({
                    'id_detalle': detalle['ID_Detalle'],
                    'id_producto': detalle['ID_Producto'],
                    'cantidad_recibida': cantidad_recibida,
                    'costo': Decimal(str(detalle['Costo_Unitario'] or 0)),
                })

            # APLICAR TODAS LAS ESCRITURAS ATÓMICAMENTE
            for item in items_validados:
                cursor.execute("""
                    UPDATE cargas_pendientes_detalle
                    SET Cantidad_Recibida = %s
                    WHERE ID_Detalle = %s
                """, (item['cantidad_recibida'], item['id_detalle']))

            if total_recibido <= 0:
                estado = 'RECHAZADA'
                mensaje = 'Carga rechazada - No se recibió mercancía'
            elif total_recibido + tolerancia_redondeo >= total_esperado:
                estado = 'RECIBIDA_TOTAL'
                mensaje = 'Carga recibida totalmente'
            else:
                estado = 'RECIBIDA_PARCIAL'
                mensaje = f'Carga recibida parcialmente ({total_recibido:.2f}/{total_esperado:.2f})'

            cursor.execute("""
                UPDATE cargas_pendientes_recepcion
                SET Estado = %s,
                    Fecha_Recepcion = CURDATE(),
                    ID_Usuario_Recepcion = %s,
                    Observaciones = CONCAT(IFNULL(Observaciones, ''), ' | ', %s)
                WHERE ID_Carga = %s
            """, (estado, current_user.id, observacion_recepcion, id_carga))

            if total_recibido > 0:
                cursor.execute("""
                    UPDATE movimientos_inventario
                    SET Estado = 'Activa',
                        ID_Bodega = %s,
                        Fecha = CURDATE(),
                        Fecha_Modificacion = NOW(),
                        ID_Usuario_Modificacion = %s
                    WHERE ID_Movimiento = %s
                """, (id_bodega_destino, current_user.id, carga['ID_Movimiento']))

                for item in items_validados:
                    cant = item['cantidad_recibida']
                    pid = item['id_producto']
                    costo = item['costo']

                    if cant <= 0:
                        # Eliminar detalles huérfanos en 0 del movimiento de compra
                        cursor.execute("""
                            DELETE FROM detalle_movimientos_inventario
                            WHERE ID_Movimiento = %s AND ID_Producto = %s
                        """, (carga['ID_Movimiento'], pid))
                        continue

                    subtotal = cant * costo
                    cursor.execute("""
                        SELECT ID_Detalle_Movimiento
                        FROM detalle_movimientos_inventario
                        WHERE ID_Movimiento = %s AND ID_Producto = %s
                    """, (carga['ID_Movimiento'], pid))
                    detalle_existente = cursor.fetchone()

                    if detalle_existente:
                        cursor.execute("""
                            UPDATE detalle_movimientos_inventario
                            SET Cantidad = %s, Costo_Unitario = %s, Subtotal = %s
                            WHERE ID_Movimiento = %s AND ID_Producto = %s
                        """, (cant, costo, subtotal, carga['ID_Movimiento'], pid))
                    else:
                        cursor.execute("""
                            INSERT INTO detalle_movimientos_inventario
                            (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Subtotal, ID_Usuario_Creacion)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (carga['ID_Movimiento'], pid, cant, costo, subtotal, current_user.id))

                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                    """, (id_bodega_destino, pid, cant))

                flash(f'{mensaje}. Inventario actualizado correctamente.', 'success')
            else:
                cursor.execute("""
                    UPDATE movimientos_inventario
                    SET Estado = 'Cancelada',
                        Fecha_Modificacion = NOW(),
                        ID_Usuario_Modificacion = %s
                    WHERE ID_Movimiento = %s
                """, (current_user.id, carga['ID_Movimiento']))
                flash(f'{mensaje}. Movimiento cancelado.', 'warning')

            return redirect(url_for('bodega.cargas_pendientes'))

    except Exception as e:
        print(f"Error al recibir carga: {str(e)}")
        traceback.print_exc()
        flash(f'Error al procesar la recepción: {str(e)}', 'error')
        return redirect(url_for('bodega.recibir_carga', id_carga=id_carga))

@bodega_bp.route('/carga-detalle/<int:id_carga>', methods=['GET'])
@login_required
@admin_or_bodega_required
def carga_detalle(id_carga):
    """Ver detalle de una carga específica"""
    id_empresa = session.get('id_empresa', 1)

    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT
                cp.*,
                p.Nombre as proveedor_nombre,
                u.NombreUsuario as vendedor_nombre,
                u2.NombreUsuario as recibido_por_nombre,
                mi.Estado as movimiento_estado,
                mi.Fecha as movimiento_fecha,
                mi.Tipo_Compra,
                mi.Observacion as movimiento_observacion
            FROM cargas_pendientes_recepcion cp
            LEFT JOIN proveedores p ON cp.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN usuarios u ON cp.ID_Usuario_Carga = u.ID_Usuario
            LEFT JOIN usuarios u2 ON cp.ID_Usuario_Recepcion = u2.ID_Usuario
            LEFT JOIN movimientos_inventario mi ON cp.ID_Movimiento = mi.ID_Movimiento
            WHERE cp.ID_Carga = %s
              AND (p.ID_Empresa = %s OR mi.ID_Empresa = %s)
        """, (id_carga, id_empresa, id_empresa))

        carga = cursor.fetchone()
        if not carga:
            flash('Carga no encontrada', 'error')
            return redirect(url_for('bodega.cargas_pendientes'))

        # Corregido JOIN: dmi.ID_Movimiento = carga['ID_Movimiento'] (NO cpd.ID_Carga)
        cursor.execute("""
            SELECT
                cpd.*,
                p.Descripcion as producto_nombre,
                p.COD_Producto as codigo,
                IFNULL(um.Abreviatura, 'PZA') as unidad,
                (cpd.Cantidad_Cargada - IFNULL(cpd.Cantidad_Recibida, 0)) as pendiente,
                dmi.Cantidad as movimiento_cantidad,
                dmi.Costo_Unitario as movimiento_costo,
                dmi.Subtotal as movimiento_subtotal
            FROM cargas_pendientes_detalle cpd
            LEFT JOIN productos p ON cpd.ID_Producto = p.ID_Producto
            LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
            LEFT JOIN detalle_movimientos_inventario dmi
                ON dmi.ID_Movimiento = %s AND dmi.ID_Producto = cpd.ID_Producto
            WHERE cpd.ID_Carga = %s
        """, (carga['ID_Movimiento'], id_carga))

        detalles = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(DISTINCT dmi.ID_Producto) as productos_recibidos,
                SUM(dmi.Cantidad) as total_recibido,
                SUM(dmi.Subtotal) as total_valor
            FROM detalle_movimientos_inventario dmi
            WHERE dmi.ID_Movimiento = %s
        """, (carga['ID_Movimiento'],))

        resumen_movimiento = cursor.fetchone()

    return render_template('bodega/cargas/carga_detalle.html',
                         carga=carga,
                         detalles=detalles,
                         resumen_movimiento=resumen_movimiento,
                         now=datetime.now())


# 7. FORMULARIO CARGA DIRECTA A RUTA
@bodega_bp.route('/bodega/movimientos/carga-ruta/nueva')
@admin_or_bodega_required
def bodega_nueva_carga_ruta_form():
    """Mostrar formulario para carga directa a ruta (asignación existente o nueva en estado Cargada)"""
    try:
        with get_db_cursor(commit=False) as cursor:
            id_empresa = session.get('id_empresa', 1)
            # Obtener categorias de productos
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto
                WHERE Estado = 'Activo' OR Estado IS NULL
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()
            
            # Obtener asignaciones en estado Cargada o Activa (Vendedor - Ruta)
            cursor.execute("""
                SELECT 
                    av.ID_Asignacion,
                    av.Estado,
                    av.Fecha_Asignacion,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta,
                    v.Placa AS Vehiculo
                FROM asignacion_vendedores av
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                WHERE av.Estado IN ('Cargada', 'Activa') AND av.ID_Empresa = %s
                ORDER BY CASE WHEN av.Estado = 'Cargada' THEN 0 ELSE 1 END, u.NombreUsuario
            """, (id_empresa,))
            asignaciones = cursor.fetchall()

            # Vendedores activos disponibles para pre-cargar nueva ruta en estado 'Cargada'
            cursor.execute("""
                SELECT
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    (
                        SELECT av2.ID_Ruta
                        FROM asignacion_vendedores av2
                        WHERE av2.ID_Usuario = u.ID_Usuario AND av2.ID_Empresa = %s
                        ORDER BY av2.Fecha_Asignacion DESC, av2.ID_Asignacion DESC
                        LIMIT 1
                    ) AS Ultima_Ruta_ID,
                    (
                        SELECT av2.ID_Vehiculo
                        FROM asignacion_vendedores av2
                        WHERE av2.ID_Usuario = u.ID_Usuario AND av2.ID_Empresa = %s
                        ORDER BY av2.Fecha_Asignacion DESC, av2.ID_Asignacion DESC
                        LIMIT 1
                    ) AS Ultimo_Vehiculo_ID
                FROM usuarios u
                INNER JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s
                  AND UPPER(u.Estado) = 'ACTIVO'
                  AND LOWER(rol.Nombre_Rol) LIKE '%%vendedor%%'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM asignacion_vendedores av
                      WHERE av.ID_Usuario = u.ID_Usuario
                        AND av.Estado IN ('Activa', 'Cargada')
                        AND av.ID_Empresa = %s
                  )
                ORDER BY u.NombreUsuario
            """, (id_empresa, id_empresa, id_empresa, id_empresa))
            vendedores_disponibles = cursor.fetchall()

            # Todas las rutas de la empresa (con info de vendedor activo si tiene y cargas pendientes)
            cursor.execute("""
                SELECT
                    r.ID_Ruta,
                    r.Nombre_Ruta,
                    r.Estado,
                    (
                        SELECT GROUP_CONCAT(u.NombreUsuario SEPARATOR ', ')
                        FROM asignacion_vendedores av
                        INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                        WHERE av.ID_Ruta = r.ID_Ruta
                          AND av.ID_Empresa = r.ID_Empresa
                          AND av.Estado = 'Activa'
                    ) AS Vendedores_Activos
                FROM rutas r
                WHERE r.ID_Empresa = %s
                ORDER BY CASE WHEN r.Estado = 'Activa' THEN 0 ELSE 1 END, r.Nombre_Ruta
            """, (id_empresa,))
            rutas_activas = cursor.fetchall() or []

            cargas_pendientes_resumen = obtener_resumen_cargas_pendientes_empresa(cursor, id_empresa)
            pendientes_por_ruta = {row['ID_Ruta']: row for row in cargas_pendientes_resumen}
            for r in rutas_activas:
                pend = pendientes_por_ruta.get(r['ID_Ruta'])
                r['Cargas_Pendientes'] = int(pend['Cantidad_Cargas']) if pend else 0
                r['Unidades_Pendientes'] = float(pend['Total_Unidades']) if pend else 0.0

            # Vehículos disponibles de la empresa
            cursor.execute("""
                SELECT
                    v.ID_Vehiculo,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    CONCAT(v.Placa, ' - ', COALESCE(v.Marca, ''), ' ', COALESCE(v.Modelo, '')) AS Descripcion
                FROM vehiculos v
                WHERE v.ID_Empresa = %s
                  AND v.Estado = 'Disponible'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM asignacion_vendedores av
                      WHERE av.ID_Vehiculo = v.ID_Vehiculo
                        AND av.Estado = 'Activa'
                        AND av.ID_Empresa = %s
                  )
                ORDER BY v.Placa
            """, (id_empresa, id_empresa))
            vehiculos_disponibles = cursor.fetchall()
            
            fecha_actual = datetime.now().strftime('%Y-%m-%d')
            
            return render_template('bodega/movimientos/nueva_carga_ruta.html',
                                 categorias=categorias,
                                 asignaciones=asignaciones,
                                 vendedores_disponibles=vendedores_disponibles,
                                 rutas_activas=rutas_activas,
                                 vehiculos_disponibles=vehiculos_disponibles,
                                 cargas_pendientes_resumen=cargas_pendientes_resumen,
                                 fecha_actual=fecha_actual)
    except Exception as e:
        flash(f"Error al cargar formulario de carga a ruta: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_historial_movimientos'))


@bodega_bp.route('/bodega/movimientos/carga-ruta/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR-CARGA-RUTA")
def bodega_procesar_carga_ruta():
    """Procesa la carga directa a una ruta/vendedor desde bodega (existente o nueva en estado Cargada)"""
    try:
        fecha = request.form.get('fecha')
        modo_destino = (request.form.get('modo_destino') or 'asignacion').strip()
        id_asignacion_raw = request.form.get('id_asignacion')
        id_usuario_vendedor_raw = request.form.get('id_usuario_vendedor')
        id_ruta_raw = request.form.get('id_ruta') or request.form.get('id_ruta_pendiente')
        id_vehiculo_raw = request.form.get('id_vehiculo')
        observacion = request.form.get('observacion', '').strip()
        
        if not fecha:
            flash("La fecha de carga es requerida", 'error')
            return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

        if modo_destino not in ('ruta_pendiente', 'asignacion', 'nueva_cargada'):
            modo_destino = 'asignacion'

        id_asignacion = None
        id_usuario_vendedor = None
        id_ruta_nueva = None
        id_vehiculo_nuevo = None

        if modo_destino == 'ruta_pendiente':
            if not id_ruta_raw:
                flash("Debe seleccionar una ruta para guardar la carga en espera", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            try:
                id_ruta_nueva = int(id_ruta_raw)
            except ValueError:
                flash("Ruta seleccionada inválida", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
        elif modo_destino == 'nueva_cargada':
            if not all([id_usuario_vendedor_raw, id_ruta_raw]):
                flash("Debe seleccionar un vendedor y una ruta para crear la carga en espera", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            try:
                id_usuario_vendedor = int(id_usuario_vendedor_raw)
                id_ruta_nueva = int(id_ruta_raw)
                id_vehiculo_nuevo = int(id_vehiculo_raw) if id_vehiculo_raw and id_vehiculo_raw.strip() != '' else None
            except ValueError:
                flash("Datos inválidos de vendedor, ruta o vehículo", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
        else:
            if not id_asignacion_raw:
                flash("Debe seleccionar una asignación de ruta destino", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            try:
                id_asignacion = int(id_asignacion_raw)
            except ValueError:
                flash("Datos inválidos seleccionados", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            
        productos_json = request.form.get('productos')
        if not productos_json or productos_json == '[]':
            flash("Debe agregar al menos un producto para la carga", 'error')
            return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            
        productos = json.loads(productos_json)
        if not productos:
            flash("Debe agregar al menos un producto", 'error')
            return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            
        id_usuario = current_user.id
        id_empresa = session.get('id_empresa', 1)
        
        ID_TS = 12  # Traslado Salida
        ID_TIPO_ENTRADA_CARGA = 15  # Entrada por carga
        
        with get_db_cursor(commit=True) as cursor:
            asignacion = None
            vendedor_nuevo_row = None
            ruta_nueva_row = None

            if modo_destino == 'ruta_pendiente':
                # Validar que la ruta pertenezca a la empresa (permite pre-cargar incluso sin vendedor ni asignación activa)
                cursor.execute("""
                    SELECT ID_Ruta, Nombre_Ruta, Estado
                    FROM rutas
                    WHERE ID_Ruta = %s AND ID_Empresa = %s
                """, (id_ruta_nueva, id_empresa))
                ruta_nueva_row = cursor.fetchone()
                if not ruta_nueva_row:
                    flash("La ruta seleccionada no existe o no pertenece a su empresa", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            elif modo_destino == 'nueva_cargada':
                # Validar vendedor activo de la empresa
                cursor.execute("""
                    SELECT u.ID_Usuario, u.NombreUsuario
                    FROM usuarios u
                    INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                    WHERE u.ID_Usuario = %s
                      AND u.ID_Empresa = %s
                      AND UPPER(u.Estado) = 'ACTIVO'
                      AND LOWER(r.Nombre_Rol) LIKE '%%vendedor%%'
                """, (id_usuario_vendedor, id_empresa))
                vendedor_nuevo_row = cursor.fetchone()
                if not vendedor_nuevo_row:
                    flash("El vendedor seleccionado no es válido o no está activo", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

                # Evitar duplicar asignación si el vendedor ya tiene una Activa o Cargada
                cursor.execute("""
                    SELECT ID_Asignacion, Estado
                    FROM asignacion_vendedores
                    WHERE ID_Usuario = %s
                      AND Estado IN ('Activa', 'Cargada')
                      AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_usuario_vendedor, id_empresa))
                asig_existente = cursor.fetchone()
                if asig_existente:
                    flash(
                        f"El vendedor {vendedor_nuevo_row['NombreUsuario']} ya tiene una asignación #{asig_existente['ID_Asignacion']} "
                        f"en estado {asig_existente['Estado']}. Seleccione esa asignación existente para agregarle más productos.",
                        'warning'
                    )
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

                # Validar ruta activa de la empresa
                cursor.execute("""
                    SELECT ID_Ruta, Nombre_Ruta
                    FROM rutas
                    WHERE ID_Ruta = %s AND ID_Empresa = %s AND Estado = 'Activa'
                """, (id_ruta_nueva, id_empresa))
                ruta_nueva_row = cursor.fetchone()
                if not ruta_nueva_row:
                    flash("La ruta seleccionada no es válida o está inactiva", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

                # Validar vehículo si se proporcionó (no se marca En Ruta todavía hasta que el vendedor inicie)
                if id_vehiculo_nuevo is not None:
                    cursor.execute("""
                        SELECT ID_Vehiculo, Estado
                        FROM vehiculos
                        WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                    """, (id_vehiculo_nuevo, id_empresa))
                    veh_row = cursor.fetchone()
                    if not veh_row or veh_row['Estado'] != 'Disponible':
                        flash("El vehículo seleccionado no está disponible", 'error')
                        return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
            else:
                # Validar asignación existente del vendedor (Cargada o Activa)
                cursor.execute("""
                    SELECT av.ID_Asignacion, av.ID_Usuario, av.Estado, u.NombreUsuario, r.Nombre_Ruta
                    FROM asignacion_vendedores av
                    JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                    JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    WHERE av.ID_Asignacion = %s
                      AND av.Estado IN ('Activa', 'Cargada')
                      AND av.ID_Empresa = %s
                    FOR UPDATE
                """, (id_asignacion, id_empresa))
                asignacion = cursor.fetchone()
                if not asignacion:
                    flash("La asignación del vendedor no se encuentra disponible (Cargada/Activa) o no existe", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))
                
            # Consolidar cantidades por producto antes del AUTO-SPLIT (evita bypass por duplicados)
            totales_por_producto = {}
            orden_productos = []
            for prod in productos:
                if not isinstance(prod, dict) or not prod.get('id_producto'):
                    continue
                try:
                    producto_id = int(prod['id_producto'])
                except (TypeError, ValueError):
                    flash("Producto inválido en la carga a ruta", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

                cantidad_item = _parse_decimal_seguro(prod.get('cantidad'))
                if cantidad_item is None or cantidad_item <= 0:
                    flash(f"La cantidad para producto ID {producto_id} debe ser mayor a 0", 'error')
                    return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

                if producto_id not in totales_por_producto:
                    orden_productos.append(producto_id)
                    totales_por_producto[producto_id] = Decimal('0')
                totales_por_producto[producto_id] += cantidad_item

            if not orden_productos:
                flash("Debe agregar al menos un producto válido para la carga", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

            # Validar productos y bloquear stock de bodegas ACTIVAS DE LA EMPRESA (cierra robo multiempresa)
            prod_ids_ordenados = sorted(orden_productos)
            placeholders = ','.join(['%s'] * len(prod_ids_ordenados))
            cursor.execute(f"""
                SELECT ID_Producto, Descripcion, Precio_Ruta, COD_Producto
                FROM productos
                WHERE ID_Producto IN ({placeholders})
                  AND (Estado IS NULL OR LOWER(Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND ID_Empresa = %s
            """, tuple(prod_ids_ordenados) + (id_empresa,))
            prods_map = {row['ID_Producto']: row for row in cursor.fetchall()}

            cursor.execute(f"""
                SELECT ib.ID_Producto, ib.ID_Bodega, COALESCE(ib.Existencias, 0) AS Stock
                FROM inventario_bodega ib
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE ib.ID_Producto IN ({placeholders})
                  AND ib.Existencias > 0
                  AND b.ID_Empresa = %s
                  AND LOWER(b.Estado) = 'activa'
                ORDER BY ib.ID_Producto ASC, ib.ID_Bodega ASC
                FOR UPDATE
            """, tuple(prod_ids_ordenados) + (id_empresa,))
            stock_por_prod = {}
            for row in cursor.fetchall():
                stock_por_prod.setdefault(row['ID_Producto'], []).append(row)

            productos_insuficientes = []
            productos_validos_split = []
            for producto_id in orden_productos:
                cantidad_restante = totales_por_producto[producto_id]
                producto_existe = prods_map.get(producto_id)
                if not producto_existe:
                    productos_insuficientes.append({
                        'producto': f'ID {producto_id}',
                        'error': 'Producto inactivo o no pertenece a la empresa'
                    })
                    continue

                bodegas_con_stock = stock_por_prod.get(producto_id, [])
                stock_total_disp = sum((Decimal(str(b['Stock'])) for b in bodegas_con_stock), Decimal('0'))

                if stock_total_disp < cantidad_restante:
                    productos_insuficientes.append({
                        'producto': f"{producto_existe['COD_Producto'] or ''} {producto_existe['Descripcion']}",
                        'solicitado': float(cantidad_restante),
                        'disponible': float(stock_total_disp)
                    })
                    continue

                for bs in bodegas_con_stock:
                    if cantidad_restante <= 0:
                        break
                    stock_en_bodega = Decimal(str(bs['Stock']))
                    cantidad_a_tomar = min(cantidad_restante, stock_en_bodega)
                    productos_validos_split.append({
                        'id_producto': producto_id,
                        'id_bodega': bs['ID_Bodega'],
                        'cantidad': cantidad_a_tomar,
                        'descripcion': producto_existe['Descripcion'],
                        'codigo': producto_existe['COD_Producto'],
                        'precio_ruta': Decimal(str(producto_existe['Precio_Ruta'] or 0))
                    })
                    cantidad_restante -= cantidad_a_tomar

            if productos_insuficientes:
                mensaje_error = "<strong>Stock total insuficiente para procesar la carga:</strong><br><br>"
                for item in productos_insuficientes:
                    if 'error' in item:
                        mensaje_error += f"❌ <strong>{item['producto']}</strong>: {item['error']}<br>"
                    else:
                        mensaje_error += f"❌ <strong>{item['producto']}</strong>:<br>"
                        mensaje_error += f"&nbsp;&nbsp;Solicitado: {item['solicitado']:.2f}<br>"
                        mensaje_error += f"&nbsp;&nbsp;Disponible: {item['disponible']:.2f}<br>"
                flash(mensaje_error, 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

            if not productos_validos_split:
                flash("No hay productos válidos para transferir", 'error')
                return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

            # Si es modo nueva_cargada, crear ahora la asignación en estado 'Cargada' (ya con stock validado)
            if modo_destino == 'nueva_cargada':
                cursor.execute("""
                    INSERT INTO asignacion_vendedores
                    (ID_Usuario, ID_Ruta, ID_Vehiculo, Fecha_Asignacion,
                     Estado, ID_Empresa, ID_Usuario_Asigna, Hora_Inicio, Hora_Fin)
                    VALUES (%s, %s, %s, %s, 'Cargada', %s, %s, NULL, NULL)
                """, (
                    id_usuario_vendedor, id_ruta_nueva, id_vehiculo_nuevo,
                    fecha, id_empresa, id_usuario
                ))
                id_asignacion = cursor.lastrowid
                asignacion = {
                    'ID_Asignacion': id_asignacion,
                    'ID_Usuario': id_usuario_vendedor,
                    'Estado': 'Cargada',
                    'NombreUsuario': vendedor_nuevo_row['NombreUsuario'],
                    'Nombre_Ruta': ruta_nueva_row['Nombre_Ruta'],
                }

            # Precargar costos de última entrada en lote
            costos_map = _obtener_ultimos_costos_batch(cursor, prod_ids_ordenados, id_empresa)

            # Agrupar productos_validos_split por bodega para generar Movimientos TS
            items_por_bodega = {}
            for item in productos_validos_split:
                items_por_bodega.setdefault(item['id_bodega'], []).append(item)

            movimientos_salida_creados = []

            # Total_Productos = cantidad total (DECIMAL), Total_Items = número de líneas/productos distintos (INT)
            total_unidades_carga = sum((p['cantidad'] for p in productos_validos_split), Decimal('0'))
            total_items_count = len(orden_productos)
            total_subtotal_venta = sum((p['cantidad'] * p['precio_ruta'] for p in productos_validos_split), Decimal('0'))

            if modo_destino == 'ruta_pendiente':
                # MODO PRE-CARGA SOLO A RUTA (sin vendedor asignado aún):
                # Descuenta bodega (TS) y guarda en cargas_ruta_pendientes en estado PENDIENTE
                # para que cualquier vendedor que inicie asignación en esta ruta herede automáticamente el stock.
                cursor.execute("""
                    INSERT INTO cargas_ruta_pendientes
                    (ID_Ruta, ID_Empresa, Fecha_Carga, Observacion, ID_Usuario_Creacion,
                     Documentos_Salida, Total_Productos, Total_Items, Total_Subtotal, Estado)
                    VALUES (%s, %s, %s, %s, %s, 'CARGA-MULTIPLE', %s, %s, %s, 'PENDIENTE')
                """, (
                    id_ruta_nueva, id_empresa, fecha, observacion[:500] if observacion else None,
                    id_usuario, total_unidades_carga, total_items_count, total_subtotal_venta
                ))
                id_carga_pendiente = cursor.lastrowid

                for id_bodega_origen, items in items_por_bodega.items():
                    obs_salida = f"Traslado salida a ruta {ruta_nueva_row['Nombre_Ruta']} [PRE-CARGA PENDIENTE - En espera de vendedor]"
                    if observacion:
                        obs_salida += f" | Obs: {observacion}"

                    cursor.execute("""
                        INSERT INTO movimientos_inventario
                        (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino,
                         UbicacionEntrega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                        VALUES (%s, %s, %s, NULL, NULL, %s, %s, %s, 'Activa')
                    """, (ID_TS, fecha, id_bodega_origen, obs_salida[:500], id_empresa, id_usuario))
                    id_mov_salida = cursor.lastrowid
                    movimientos_salida_creados.append(str(id_mov_salida))

                    for prod in items:
                        producto_id = prod['id_producto']
                        cantidad = prod['cantidad']
                        precio_ruta = prod['precio_ruta']
                        subtotal_venta = cantidad * precio_ruta
                        costo_unitario = costos_map.get(producto_id, Decimal('0'))
                        subtotal_costo = cantidad * costo_unitario

                        cursor.execute("""
                            INSERT INTO detalle_movimientos_inventario
                            (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Subtotal, ID_Usuario_Creacion)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (id_mov_salida, producto_id, cantidad, costo_unitario, subtotal_costo, id_usuario))

                        cursor.execute("""
                            UPDATE inventario_bodega
                            SET Existencias = Existencias - %s
                            WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                        """, (cantidad, id_bodega_origen, producto_id, cantidad))
                        if cursor.rowcount == 0:
                            raise ValueError(f"Stock insuficiente en bodega #{id_bodega_origen} para {prod['descripcion']}")

                        cursor.execute("""
                            INSERT INTO cargas_ruta_pendientes_detalle
                            (ID_Carga_Ruta, ID_Producto, Cantidad, Precio_Unitario, Subtotal, ID_Movimiento_Origen)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (id_carga_pendiente, producto_id, cantidad, precio_ruta, subtotal_venta, id_mov_salida))

                doc_ref = f"TS-{','.join(movimientos_salida_creados)}"
                cursor.execute("""
                    UPDATE cargas_ruta_pendientes
                    SET Documentos_Salida = %s
                    WHERE ID_Carga_Ruta = %s
                """, (doc_ref[:120], id_carga_pendiente))

                flash(
                    f"✅ Pre-carga #{id_carga_pendiente} guardada en espera para {ruta_nueva_row['Nombre_Ruta']} "
                    f"(sin vendedor asignado aún). Cuando un vendedor inicie asignación en esta ruta, "
                    f"heredará automáticamente el inventario. Salidas: {doc_ref}",
                    'success'
                )
                return redirect(url_for('bodega.bodega_historial_movimientos'))

            # 1. CREAR MOVIMIENTO DE ENTRADA EN RUTA
            cursor.execute("""
                INSERT INTO movimientos_ruta_cabecera
                (ID_Asignacion, ID_TipoMovimiento, ID_Usuario_Registra,
                 Documento_Numero, Total_Productos, Total_Items, Total_Subtotal,
                 ID_Empresa, Estado, Fecha_Movimiento)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'ACTIVO', %s)
            """, (id_asignacion, ID_TIPO_ENTRADA_CARGA, id_usuario, "CARGA-MULTIPLE",
                  total_unidades_carga, total_items_count, total_subtotal_venta, id_empresa, datetime.now()))
            id_movimiento_ruta = cursor.lastrowid

            # 2. PROCESAR SALIDAS DE BODEGA E INSERCION DE DETALLES
            for id_bodega_origen, items in items_por_bodega.items():
                obs_salida = f"Traslado salida a ruta {asignacion['Nombre_Ruta']} (Vendedor: {asignacion['NombreUsuario']})"
                if asignacion.get('Estado') == 'Cargada':
                    obs_salida += " [CARGADA - En espera de inicio]"
                if observacion:
                    obs_salida += f" | Obs: {observacion}"

                cursor.execute("""
                    INSERT INTO movimientos_inventario
                    (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino,
                     UbicacionEntrega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                    VALUES (%s, %s, %s, NULL, NULL, %s, %s, %s, 'Activa')
                """, (ID_TS, fecha, id_bodega_origen, obs_salida[:500], id_empresa, id_usuario))
                id_mov_salida = cursor.lastrowid
                movimientos_salida_creados.append(str(id_mov_salida))

                for prod in items:
                    producto_id = prod['id_producto']
                    cantidad = prod['cantidad']
                    precio_ruta = prod['precio_ruta']
                    subtotal_venta = cantidad * precio_ruta
                    costo_unitario = costos_map.get(producto_id, Decimal('0'))
                    subtotal_costo = cantidad * costo_unitario

                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario
                        (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Subtotal, ID_Usuario_Creacion)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (id_mov_salida, producto_id, cantidad, costo_unitario, subtotal_costo, id_usuario))

                    cursor.execute("""
                        UPDATE inventario_bodega
                        SET Existencias = Existencias - %s
                        WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                    """, (cantidad, id_bodega_origen, producto_id, cantidad))
                    if cursor.rowcount == 0:
                        raise ValueError(f"Stock insuficiente en bodega #{id_bodega_origen} para {prod['descripcion']}")

                    cursor.execute("""
                        INSERT INTO movimientos_ruta_detalle
                        (ID_Movimiento, ID_Producto, Cantidad, Precio_Unitario, Subtotal, ID_Movimiento_Origen)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (id_movimiento_ruta, producto_id, cantidad, precio_ruta, subtotal_venta, id_mov_salida))

                    cursor.execute("""
                        INSERT INTO inventario_ruta (ID_Asignacion, ID_Producto, Cantidad)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Cantidad = Cantidad + VALUES(Cantidad)
                    """, (id_asignacion, producto_id, cantidad))

            doc_ref = f"TS-{','.join(movimientos_salida_creados)}"
            cursor.execute("""
                UPDATE movimientos_ruta_cabecera
                SET Documento_Numero = %s
                WHERE ID_Movimiento = %s
            """, (doc_ref[:50], id_movimiento_ruta))
            
            if asignacion.get('Estado') == 'Cargada':
                flash(
                    f"✅ Ruta {asignacion['Nombre_Ruta']} ({asignacion['NombreUsuario']}) guardada en estado CARGADA "
                    f"(en espera de que el vendedor inicie la ruta). Asignación #{id_asignacion} | "
                    f"Salidas: TS-{','.join(movimientos_salida_creados)} | Carga Ruta: #{id_movimiento_ruta}",
                    'success'
                )
            else:
                flash(
                    f"✅ Carga a Ruta registrada exitosamente. Salidas: TS-{','.join(movimientos_salida_creados)}. "
                    f"Carga Ruta: #{id_movimiento_ruta}",
                    'success'
                )
            return redirect(url_for('bodega.bodega_historial_movimientos'))
            
    except Exception as e:
        traceback.print_exc()
        flash(f"Error procesando la carga a ruta: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_nueva_carga_ruta_form'))

# ============================================
# AUDITORÍA Y CUADRE DIARIO DE INVENTARIO
# ============================================
@bodega_bp.route('/inventario/auditoria', methods=['GET'])
@admin_or_bodega_required
def bodega_auditoria_inventario():
    """Mostrar formulario interactivo de auditoría e inventario físico"""
    try:
        id_empresa = session.get('id_empresa', 1)
        id_bodega = request.args.get('id_bodega', type=int)
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener bodegas disponibles
            cursor.execute("""
                SELECT ID_Bodega, Nombre, Ubicacion 
                FROM bodegas 
                WHERE Estado = 'activa' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            bodegas = cursor.fetchall()
            
            if not bodegas:
                flash("No hay bodegas activas para auditar", "warning")
                return redirect(url_for('bodega.bodega_dashboard'))
                
            # Seleccionar bodega activa
            bodega_seleccionada = None
            if id_bodega:
                bodega_seleccionada = next((b for b in bodegas if b['ID_Bodega'] == id_bodega), None)
            if not bodega_seleccionada:
                bodega_seleccionada = bodegas[0]
                
            # Obtener productos con su stock actual en la bodega
            cursor.execute("""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    p.Unidad_Medida,
                    um.Descripcion AS Unidad_Nombre,
                    um.Abreviatura AS Unidad_Descripcion,
                    COALESCE(ib.Existencias, 0.00) AS Stock_Actual
                FROM productos p
                INNER JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                WHERE p.Estado = 'activo' AND p.ID_Empresa = %s AND ib.ID_Bodega = %s
                ORDER BY p.COD_Producto
            """, (id_empresa, bodega_seleccionada['ID_Bodega']))
            productos = cursor.fetchall()
            
            return render_template('bodega/movimientos/auditoria_inventario.html',
                                 bodegas=bodegas,
                                 bodega_seleccionada=bodega_seleccionada,
                                 productos=productos)
    except Exception as e:
        traceback.print_exc()
        flash(f"Error al cargar auditoría: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_dashboard'))


@bodega_bp.route('/inventario/auditoria/procesar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("AUDITORIA-AJUSTE-INVENTARIO")
def bodega_procesar_auditoria():
    """Comparar inventario físico con digital y registrar ajustes con IDs normalizados y bloqueo FOR UPDATE"""
    try:
        id_bodega_raw = request.form.get('id_bodega')
        try:
            id_bodega = int(id_bodega_raw) if id_bodega_raw else None
        except ValueError:
            id_bodega = None

        id_usuario = current_user.id
        id_empresa = session.get('id_empresa', 1)
        tipo_ajuste_salida = TIPO_AJUSTE_NEGATIVO   # 6: Ajuste Negativo (SALIDA / AN)
        tipo_ajuste_entrada = TIPO_AJUSTE_ENTRADA   # 8: Ajuste de Entrada (Auditoría)
        TOLERANCIA_AUDITORIA = Decimal('0.015')     # Evita ajustes fantasma de 0.00 en cajillas redondeadas

        if not id_bodega:
            flash("Debe seleccionar una bodega válida", "error")
            return redirect(url_for('bodega.bodega_dashboard'))

        with get_db_cursor(commit=True) as cursor:
            # Validar pertenencia de la bodega a la empresa (cierra IDOR)
            cursor.execute("""
                SELECT ID_Bodega, Nombre
                FROM bodegas
                WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
            """, (id_bodega, id_empresa))
            if not cursor.fetchone():
                flash("La bodega seleccionada no existe, está inactiva o no pertenece a su empresa", "error")
                return redirect(url_for('bodega.bodega_auditoria_inventario'))

            cursor.execute("""
                SELECT ID_Producto, Descripcion
                FROM productos
                WHERE (Estado IS NULL OR LOWER(Estado) NOT IN ('inactivo', 'eliminado', '0'))
                  AND ID_Empresa = %s
            """, (id_empresa,))
            productos_sistema = cursor.fetchall()

            # Filtrar productos enviados con valor numérico válido (ignorar campos vacíos sin crashear)
            conteos = []
            for prod in productos_sistema:
                prod_id = prod['ID_Producto']
                input_name = f"fisico_{prod_id}"
                if input_name not in request.form:
                    continue
                val_raw = (request.form.get(input_name) or '').strip()
                if val_raw == '':
                    continue
                stock_fisico = _parse_decimal_seguro(val_raw)
                if stock_fisico is None:
                    flash(f"Valor físico inválido para {prod['Descripcion']}", "error")
                    return redirect(url_for('bodega.bodega_auditoria_inventario', id_bodega=id_bodega))
                if stock_fisico < 0:
                    stock_fisico = Decimal('0')
                obs_ind = (request.form.get(f"obs_{prod_id}") or '').strip()
                conteos.append({
                    'id_producto': prod_id,
                    'descripcion': prod['Descripcion'],
                    'stock_fisico': stock_fisico,
                    'obs_individual': obs_ind,
                })

            if not conteos:
                flash("No se recibieron conteos físicos válidos para auditar.", "warning")
                return redirect(url_for('bodega.bodega_auditoria_inventario', id_bodega=id_bodega))

            # Precargar y bloquear stock actual en bodega con FOR UPDATE en lote (elimina N+1)
            prod_ids = sorted({c['id_producto'] for c in conteos})
            placeholders = ','.join(['%s'] * len(prod_ids))
            cursor.execute(f"""
                SELECT ID_Producto, COALESCE(Existencias, 0) AS Existencias
                FROM inventario_bodega
                WHERE ID_Bodega = %s AND ID_Producto IN ({placeholders})
                ORDER BY ID_Producto ASC
                FOR UPDATE
            """, (id_bodega,) + tuple(prod_ids))
            stock_map = {row['ID_Producto']: Decimal(str(row['Existencias'])) for row in cursor.fetchall()}

            # Detectar discrepancias reales (> tolerancia)
            discrepancias_entrada = []
            discrepancias_salida = []
            for c in conteos:
                stock_sistema = stock_map.get(c['id_producto'], Decimal('0'))
                diferencia = c['stock_fisico'] - stock_sistema
                if abs(diferencia) > TOLERANCIA_AUDITORIA:
                    c['diferencia'] = diferencia
                    if diferencia > 0:
                        discrepancias_entrada.append(c)
                    else:
                        discrepancias_salida.append(c)

            if not discrepancias_entrada and not discrepancias_salida:
                flash("✨ Auditoría completada. No se encontraron discrepancias físicas, por lo que no se requirieron ajustes.", "info")
                return redirect(url_for('bodega.bodega_dashboard'))

            ids_ajustados = [c['id_producto'] for c in discrepancias_entrada + discrepancias_salida]
            costos_map = _obtener_ultimos_costos_batch(cursor, ids_ajustados, id_empresa)

            movimiento_entrada_id = None
            movimiento_salida_id = None
            ajustes_realizados = 0

            def _construir_obs_auditoria(base_msg, items_disc):
                notas = [f"{it['descripcion']}: {it['obs_individual']}" for it in items_disc if it.get('obs_individual')]
                if not notas:
                    return base_msg
                return f"{base_msg} | Notas: {'; '.join(notas)}"[:500]

            if discrepancias_entrada:
                obs_ent = _construir_obs_auditoria(
                    "Ajuste POSITIVO generado automáticamente por proceso de Auditoría y Toma Física de Inventario.",
                    discrepancias_entrada
                )
                cursor.execute("""
                    INSERT INTO movimientos_inventario
                    (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                    VALUES (%s, CURDATE(), %s, %s, %s, %s, 'Activa')
                """, (tipo_ajuste_entrada, id_bodega, obs_ent, id_empresa, id_usuario))
                movimiento_entrada_id = cursor.lastrowid

                for item in discrepancias_entrada:
                    cant_abs = abs(item['diferencia'])
                    costo = costos_map.get(item['id_producto'], Decimal('0'))
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario
                        (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Subtotal, ID_Usuario_Creacion)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (movimiento_entrada_id, item['id_producto'], cant_abs, costo, cant_abs * costo, id_usuario))
                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = %s
                    """, (id_bodega, item['id_producto'], item['stock_fisico'], item['stock_fisico']))
                    ajustes_realizados += 1

            if discrepancias_salida:
                obs_sal = _construir_obs_auditoria(
                    "Ajuste NEGATIVO generado automáticamente por proceso de Auditoría y Toma Física de Inventario.",
                    discrepancias_salida
                )
                cursor.execute("""
                    INSERT INTO movimientos_inventario
                    (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                    VALUES (%s, CURDATE(), %s, %s, %s, %s, 'Activa')
                """, (tipo_ajuste_salida, id_bodega, obs_sal, id_empresa, id_usuario))
                movimiento_salida_id = cursor.lastrowid

                for item in discrepancias_salida:
                    cant_abs = abs(item['diferencia'])
                    costo = costos_map.get(item['id_producto'], Decimal('0'))
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario
                        (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Subtotal, ID_Usuario_Creacion)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (movimiento_salida_id, item['id_producto'], cant_abs, costo, cant_abs * costo, id_usuario))
                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = %s
                    """, (id_bodega, item['id_producto'], item['stock_fisico'], item['stock_fisico']))
                    ajustes_realizados += 1

            msg_partes = []
            if movimiento_entrada_id:
                msg_partes.append(f"#{movimiento_entrada_id} (Entrada)")
            if movimiento_salida_id:
                msg_partes.append(f"#{movimiento_salida_id} (Salida)")

            flash(f"✅ Auditoría procesada con éxito. Se generaron los movimientos de Ajuste {', '.join(msg_partes)} y se cuadraron {ajustes_realizados} productos.", "success")
            return redirect(url_for('bodega.bodega_dashboard'))

    except Exception as e:
        traceback.print_exc()
        flash(f"❌ Error al procesar auditoría: {str(e)}", 'error')
        return redirect(url_for('bodega.bodega_auditoria_inventario'))