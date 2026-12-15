# -*- coding: utf-8 -*-
"""
Helper centralizado para consultar pedidos pendientes de facturar
(individuales y consolidados) que aparecen en las notificaciones y dashboards,
y desaparecen automáticamente al ser facturados o cancelados.
No modifica ni requiere nuevas tablas en la base de datos.
"""
import logging
from config.database import get_db_cursor

logger = logging.getLogger(__name__)


def _resumir_productos(lista_str, max_items=3):
    if not lista_str:
        return ''
    items = [item.strip() for item in str(lista_str).split(',') if item.strip()]
    if len(items) <= max_items:
        return ', '.join(items)
    restantes = len(items) - max_items
    return f"{', '.join(items[:max_items])} y {restantes} más"


def _formatear_fecha_iso(valor):
    if valor is None:
        return ''
    if hasattr(valor, 'strftime'):
        return valor.strftime('%Y-%m-%d %H:%M') if hasattr(valor, 'hour') else valor.strftime('%Y-%m-%d')
    return str(valor)


def obtener_notificaciones_pedidos_pendientes(id_empresa, limit=20, cursor=None):
    """
    Devuelve todos los pedidos activos (Pendiente / Aprobado) de la empresa
    que aún NO han sido facturados (sin factura activa vinculada en facturacion).
    Incluye bandera e indicador si alguno de sus productos tiene precio personalizado.
    """
    sql = """
        SELECT
            p.ID_Pedido,
            p.Fecha,
            p.Fecha_Creacion,
            p.Estado,
            p.Prioridad,
            p.Tipo_Pedido,
            COALESCE(c.Nombre, r.Nombre_Ruta, 'Pedido sin asignar') AS Cliente_Nombre,
            COALESCE(c.perfil_cliente, 'Ruta') AS Perfil_Cliente,
            COALESCE(u.NombreUsuario, 'Usuario') AS Usuario_Creacion,
            CASE
                WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                    SELECT COUNT(*)
                    FROM pedidos_consolidados_productos pcp
                    WHERE pcp.ID_Pedido = p.ID_Pedido
                )
                ELSE COUNT(DISTINCT dp.ID_Detalle_Pedido)
            END AS Total_Productos,
            COUNT(DISTINCT CASE
                WHEN p.Tipo_Pedido = 'Individual'
                 AND ABS(
                     dp.Precio_Unitario - (
                         CASE COALESCE(c.perfil_cliente, 'Mercado')
                             WHEN 'Ruta' THEN COALESCE(pr.Precio_Ruta, 0)
                             WHEN 'Mayorista' THEN COALESCE(pr.Precio_Mayorista, 0)
                             ELSE COALESCE(pr.Precio_Mercado, 0)
                         END
                     )
                 ) >= 0.01
                THEN dp.ID_Detalle_Pedido
                ELSE NULL
            END) AS Productos_Modificados,
            GROUP_CONCAT(DISTINCT pr.Descripcion ORDER BY pr.Descripcion SEPARATOR ', ') AS Productos_Lista
        FROM pedidos p
        LEFT JOIN detalle_pedidos dp ON dp.ID_Pedido = p.ID_Pedido
        LEFT JOIN productos pr ON pr.ID_Producto = dp.ID_Producto
        LEFT JOIN clientes c ON c.ID_Cliente = p.ID_Cliente
        LEFT JOIN rutas r ON r.ID_Ruta = p.ID_Ruta
        LEFT JOIN usuarios u ON u.ID_Usuario = p.ID_Usuario_Creacion
        WHERE p.ID_Empresa = %s
          AND p.Estado IN ('Pendiente', 'Aprobado')
          AND NOT EXISTS (
              SELECT 1
              FROM facturacion f
              WHERE f.ID_Pedido = p.ID_Pedido
                AND f.ID_Empresa = p.ID_Empresa
                AND LOWER(f.Estado) = 'activa'
          )
        GROUP BY
            p.ID_Pedido, p.Fecha, p.Fecha_Creacion, p.Estado, p.Prioridad, p.Tipo_Pedido,
            c.Nombre, r.Nombre_Ruta, c.perfil_cliente, u.NombreUsuario
        ORDER BY p.Fecha_Creacion DESC, p.ID_Pedido DESC
        LIMIT %s
    """
    try:
        limit_int = max(1, min(int(limit), 50))
        if cursor is not None:
            cursor.execute(sql, (id_empresa, limit_int))
            rows = cursor.fetchall() or []
        else:
            with get_db_cursor(commit=False) as cur:
                cur.execute(sql, (id_empresa, limit_int))
                rows = cur.fetchall() or []

        resultado = []
        for row in rows:
            productos_mod = int(row.get('Productos_Modificados') or 0)
            total_prod = int(row.get('Total_Productos') or 0)
            resumen_prod = _resumir_productos(row.get('Productos_Lista'))
            resultado.append({
                'id_pedido': int(row['ID_Pedido']),
                'fecha': _formatear_fecha_iso(row.get('Fecha')),
                'fecha_creacion': _formatear_fecha_iso(row.get('Fecha_Creacion')),
                'estado': row.get('Estado') or 'Pendiente',
                'prioridad': row.get('Prioridad') or 'Normal',
                'tipo_pedido': row.get('Tipo_Pedido') or 'Individual',
                'cliente': row.get('Cliente_Nombre') or 'Cliente',
                'perfil_cliente': row.get('Perfil_Cliente') or 'Mercado',
                'usuario': row.get('Usuario_Creacion') or 'Usuario',
                'total_productos': total_prod,
                'productos_modificados': productos_mod,
                'tiene_precio_personalizado': productos_mod > 0,
                'productos_resumen': resumen_prod,
            })
        return resultado
    except Exception:
        logger.exception("Error al consultar pedidos pendientes de facturar para empresa %s", id_empresa)
        return []


def obtener_pedidos_precio_personalizado(id_empresa, limit=15, cursor=None):
    """Compatibilidad: devuelve únicamente los pedidos pendientes que tienen precios personalizados."""
    todos = obtener_notificaciones_pedidos_pendientes(id_empresa, limit=max(limit, 25), cursor=cursor)
    return [p for p in todos if p.get('tiene_precio_personalizado')][:limit]
