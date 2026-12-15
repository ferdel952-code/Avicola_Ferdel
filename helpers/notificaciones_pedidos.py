# -*- coding: utf-8 -*-
"""
Helper centralizado para detectar y formatear notificaciones de pedidos
individuales creados con precios personalizados (sin alterar tablas de BD).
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


def obtener_pedidos_precio_personalizado(id_empresa, limit=15, cursor=None):
    """
    Devuelve pedidos individuales activos (Pendiente / Aprobado) de la empresa
    que contienen al menos un producto cuyo Precio_Unitario difiere del precio
    de catálogo correspondiente al perfil del cliente.
    """
    sql = """
        SELECT
            p.ID_Pedido,
            p.Fecha,
            p.Fecha_Creacion,
            p.Estado,
            p.Prioridad,
            COALESCE(c.Nombre, 'Cliente') AS Cliente_Nombre,
            COALESCE(c.perfil_cliente, 'Mercado') AS Perfil_Cliente,
            COALESCE(u.NombreUsuario, 'Usuario') AS Usuario_Creacion,
            COUNT(DISTINCT dp.ID_Detalle_Pedido) AS Productos_Modificados,
            GROUP_CONCAT(DISTINCT pr.Descripcion ORDER BY pr.Descripcion SEPARATOR ', ') AS Productos_Lista
        FROM pedidos p
        INNER JOIN detalle_pedidos dp ON dp.ID_Pedido = p.ID_Pedido
        INNER JOIN productos pr ON pr.ID_Producto = dp.ID_Producto
        LEFT JOIN clientes c ON c.ID_Cliente = p.ID_Cliente
        LEFT JOIN usuarios u ON u.ID_Usuario = p.ID_Usuario_Creacion
        WHERE p.ID_Empresa = %s
          AND p.Tipo_Pedido = 'Individual'
          AND p.Estado IN ('Pendiente', 'Aprobado')
          AND ABS(
              dp.Precio_Unitario - (
                  CASE COALESCE(c.perfil_cliente, 'Mercado')
                      WHEN 'Ruta' THEN COALESCE(pr.Precio_Ruta, 0)
                      WHEN 'Mayorista' THEN COALESCE(pr.Precio_Mayorista, 0)
                      ELSE COALESCE(pr.Precio_Mercado, 0)
                  END
              )
          ) >= 0.01
        GROUP BY
            p.ID_Pedido, p.Fecha, p.Fecha_Creacion, p.Estado, p.Prioridad,
            c.Nombre, c.perfil_cliente, u.NombreUsuario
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
            resumen_prod = _resumir_productos(row.get('Productos_Lista'))
            resultado.append({
                'id_pedido': int(row['ID_Pedido']),
                'fecha': _formatear_fecha_iso(row.get('Fecha')),
                'fecha_creacion': _formatear_fecha_iso(row.get('Fecha_Creacion')),
                'estado': row.get('Estado') or 'Pendiente',
                'prioridad': row.get('Prioridad') or 'Normal',
                'cliente': row.get('Cliente_Nombre') or 'Cliente',
                'perfil_cliente': row.get('Perfil_Cliente') or 'Mercado',
                'usuario': row.get('Usuario_Creacion') or 'Usuario',
                'productos_modificados': productos_mod,
                'productos_resumen': resumen_prod,
            })
        return resultado
    except Exception:
        logger.exception("Error al consultar pedidos con precio personalizado para empresa %s", id_empresa)
        return []
