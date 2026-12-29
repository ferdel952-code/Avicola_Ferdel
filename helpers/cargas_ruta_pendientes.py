# -*- coding: utf-8 -*-
"""
Gestión atómica de pre-cargas a ruta sin vendedor asignado (cargas_ruta_pendientes).

Flujo:
1. Bodega carga productos eligiendo únicamente la Ruta (aunque no haya ningún vendedor
   con asignación activa todavía). El stock se descuenta de bodega (TS) y queda
   reservado en `cargas_ruta_pendientes` con Estado = 'PENDIENTE'.
2. Cuando un vendedor inicia jornada/asignación en esa misma Ruta (desde Dashboard,
   Mis Rutas o desde Administración de Asignaciones), `aplicar_cargas_pendientes_a_asignacion`
   transfiere automáticamente todas las cargas PENDIENTE de esa ruta a
   `movimientos_ruta_cabecera`, `movimientos_ruta_detalle` e `inventario_ruta`
   dentro de la misma transacción, marcándolas como 'APLICADA'.
3. Si bodega anula un movimiento TS asociado a una pre-carga aún 'PENDIENTE',
   `anular_carga_pendiente_por_movimiento` cancela las líneas correspondientes para
   que el vendedor nunca herede mercadería anulada.
"""
from datetime import datetime
from decimal import Decimal

ID_TIPO_ENTRADA_CARGA_RUTA = 15  # Entrada por carga


def obtener_resumen_cargas_pendientes_empresa(cursor, id_empresa):
    """Lista resumen agrupado por ruta de las cargas pendientes en espera de vendedor."""
    try:
        cursor.execute("""
            SELECT
                crp.ID_Ruta,
                r.Nombre_Ruta,
                COUNT(DISTINCT crp.ID_Carga_Ruta) AS Cantidad_Cargas,
                COALESCE(SUM(crp.Total_Productos), 0) AS Total_Unidades,
                COALESCE(SUM(crp.Total_Items), 0) AS Total_Items,
                MIN(crp.Fecha_Carga) AS Primera_Fecha,
                MAX(crp.Fecha_Carga) AS Ultima_Fecha,
                GROUP_CONCAT(DISTINCT crp.Documentos_Salida ORDER BY crp.ID_Carga_Ruta SEPARATOR ', ') AS Documentos
            FROM cargas_ruta_pendientes crp
            INNER JOIN rutas r ON crp.ID_Ruta = r.ID_Ruta
            WHERE crp.ID_Empresa = %s
              AND crp.Estado = 'PENDIENTE'
            GROUP BY crp.ID_Ruta, r.Nombre_Ruta
            ORDER BY r.Nombre_Ruta ASC
        """, (id_empresa,))
        return cursor.fetchall() or []
    except Exception:
        return []


def obtener_detalle_cargas_pendientes_ruta(cursor, id_ruta, id_empresa):
    """Devuelve productos consolidados en espera para una ruta específica."""
    if not id_ruta:
        return []
    try:
        cursor.execute("""
            SELECT
                p.ID_Producto,
                p.COD_Producto,
                p.Descripcion,
                COALESCE(SUM(det.Cantidad), 0) AS Cantidad,
                COALESCE(um.Abreviatura, um.Descripcion, 'UND') AS Unidad_Abrev,
                COUNT(DISTINCT crp.ID_Carga_Ruta) AS Cantidad_Cargas
            FROM cargas_ruta_pendientes crp
            INNER JOIN cargas_ruta_pendientes_detalle det ON crp.ID_Carga_Ruta = det.ID_Carga_Ruta
            INNER JOIN productos p ON det.ID_Producto = p.ID_Producto
            LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
            WHERE crp.ID_Ruta = %s
              AND crp.ID_Empresa = %s
              AND crp.Estado = 'PENDIENTE'
            GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, um.Abreviatura, um.Descripcion
            HAVING SUM(det.Cantidad) > 0
            ORDER BY p.Descripcion ASC
        """, (id_ruta, id_empresa))
        return cursor.fetchall() or []
    except Exception:
        return []


def aplicar_cargas_pendientes_a_asignacion(cursor, id_asignacion, id_ruta, id_usuario_aplica, id_empresa):
    """
    Hereda automáticamente todas las cargas PENDIENTE de `id_ruta` hacia `id_asignacion`.
    Debe llamarse dentro de una transacción activa (`get_db_cursor(commit=True)`).
    """
    resultado = {
        'cargas_aplicadas': 0,
        'total_items': 0,
        'total_unidades': 0.0,
        'movimientos_ruta': [],
    }
    if not id_asignacion or not id_ruta:
        return resultado

    cursor.execute("""
        SELECT
            ID_Carga_Ruta,
            ID_Usuario_Creacion,
            Documentos_Salida,
            Total_Productos,
            Total_Items,
            Total_Subtotal
        FROM cargas_ruta_pendientes
        WHERE ID_Ruta = %s
          AND ID_Empresa = %s
          AND Estado = 'PENDIENTE'
        ORDER BY ID_Carga_Ruta ASC
        FOR UPDATE
    """, (id_ruta, id_empresa))
    cargas = cursor.fetchall() or []
    if not cargas:
        return resultado

    productos_distintos = set()
    total_unidades_dec = Decimal('0')

    for carga in cargas:
        id_carga_ruta = carga['ID_Carga_Ruta']
        cursor.execute("""
            SELECT
                ID_Producto,
                Cantidad,
                Precio_Unitario,
                Subtotal,
                ID_Movimiento_Origen
            FROM cargas_ruta_pendientes_detalle
            WHERE ID_Carga_Ruta = %s
            ORDER BY ID_Detalle ASC
        """, (id_carga_ruta,))
        detalles = cursor.fetchall() or []

        if not detalles:
            cursor.execute("""
                UPDATE cargas_ruta_pendientes
                SET Estado = 'APLICADA',
                    ID_Asignacion_Aplicada = %s,
                    ID_Usuario_Aplica = %s,
                    Fecha_Aplicacion = NOW()
                WHERE ID_Carga_Ruta = %s AND Estado = 'PENDIENTE'
            """, (id_asignacion, id_usuario_aplica, id_carga_ruta))
            continue

        unidades_carga = sum((Decimal(str(d['Cantidad'] or 0)) for d in detalles), Decimal('0'))
        subtotal_carga = sum((Decimal(str(d['Subtotal'] or 0)) for d in detalles), Decimal('0'))
        items_carga = len({d['ID_Producto'] for d in detalles})
        doc_ref = (carga.get('Documentos_Salida') or f'PRECARGA-{id_carga_ruta}')[:50]
        usuario_reg = carga.get('ID_Usuario_Creacion') or id_usuario_aplica

        cursor.execute("""
            INSERT INTO movimientos_ruta_cabecera
            (ID_Asignacion, ID_TipoMovimiento, ID_Usuario_Registra,
             Documento_Numero, Total_Productos, Total_Items, Total_Subtotal,
             ID_Empresa, Estado, Fecha_Movimiento)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'ACTIVO', %s)
        """, (
            id_asignacion,
            ID_TIPO_ENTRADA_CARGA_RUTA,
            usuario_reg,
            doc_ref,
            unidades_carga,
            items_carga,
            subtotal_carga,
            id_empresa,
            datetime.now(),
        ))
        id_mov_ruta = cursor.lastrowid
        resultado['movimientos_ruta'].append(id_mov_ruta)

        for det in detalles:
            pid = det['ID_Producto']
            cant = Decimal(str(det['Cantidad'] or 0))
            if cant <= 0:
                continue
            precio = Decimal(str(det['Precio_Unitario'] or 0))
            sub = Decimal(str(det['Subtotal'] or 0))
            mov_origen = det.get('ID_Movimiento_Origen')

            cursor.execute("""
                INSERT INTO movimientos_ruta_detalle
                (ID_Movimiento, ID_Producto, Cantidad, Precio_Unitario, Subtotal, ID_Movimiento_Origen)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (id_mov_ruta, pid, cant, precio, sub, mov_origen))

            cursor.execute("""
                INSERT INTO inventario_ruta (ID_Asignacion, ID_Producto, Cantidad)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE Cantidad = Cantidad + VALUES(Cantidad)
            """, (id_asignacion, pid, cant))

            productos_distintos.add(pid)
            total_unidades_dec += cant

        cursor.execute("""
            UPDATE cargas_ruta_pendientes
            SET Estado = 'APLICADA',
                ID_Asignacion_Aplicada = %s,
                ID_Usuario_Aplica = %s,
                Fecha_Aplicacion = NOW()
            WHERE ID_Carga_Ruta = %s AND Estado = 'PENDIENTE'
        """, (id_asignacion, id_usuario_aplica, id_carga_ruta))
        resultado['cargas_aplicadas'] += 1

    resultado['total_items'] = len(productos_distintos)
    resultado['total_unidades'] = float(total_unidades_dec)
    return resultado


def anular_carga_pendiente_por_movimiento(cursor, id_movimiento_bodega, id_empresa, motivo=''):
    """
    Si un movimiento TS de bodega pertenece a una pre-carga en estado PENDIENTE,
    elimina las líneas de ese TS y marca la pre-carga como ANULADA si queda vacía
    (o recalcula sus totales si era multi-bodega).
    """
    cursor.execute("""
        SELECT DISTINCT crp.ID_Carga_Ruta
        FROM cargas_ruta_pendientes crp
        INNER JOIN cargas_ruta_pendientes_detalle det ON crp.ID_Carga_Ruta = det.ID_Carga_Ruta
        WHERE det.ID_Movimiento_Origen = %s
          AND crp.ID_Empresa = %s
          AND crp.Estado = 'PENDIENTE'
        FOR UPDATE
    """, (id_movimiento_bodega, id_empresa))
    filas = cursor.fetchall() or []
    if not filas:
        return 0

    anuladas = 0
    for row in filas:
        id_crp = row['ID_Carga_Ruta']
        cursor.execute("""
            DELETE FROM cargas_ruta_pendientes_detalle
            WHERE ID_Carga_Ruta = %s AND ID_Movimiento_Origen = %s
        """, (id_crp, id_movimiento_bodega))

        cursor.execute("""
            SELECT
                COUNT(DISTINCT ID_Producto) AS items_restantes,
                COALESCE(SUM(Cantidad), 0) AS unidades_restantes,
                COALESCE(SUM(Subtotal), 0) AS subtotal_restante
            FROM cargas_ruta_pendientes_detalle
            WHERE ID_Carga_Ruta = %s
        """, (id_crp,))
        rem = cursor.fetchone() or {}
        unidades_rem = Decimal(str(rem.get('unidades_restantes') or 0))

        if unidades_rem <= 0:
            cursor.execute("""
                UPDATE cargas_ruta_pendientes
                SET Estado = 'ANULADA',
                    Total_Productos = 0,
                    Total_Items = 0,
                    Total_Subtotal = 0,
                    Observacion = LEFT(CONCAT(COALESCE(Observacion, ''), ' | ANULADA POR TS #', %s, ': ', %s), 500)
                WHERE ID_Carga_Ruta = %s
            """, (id_movimiento_bodega, motivo or 'Sin motivo', id_crp))
            anuladas += 1
        else:
            cursor.execute("""
                UPDATE cargas_ruta_pendientes
                SET Total_Productos = %s,
                    Total_Items = %s,
                    Total_Subtotal = %s
                WHERE ID_Carga_Ruta = %s
            """, (
                unidades_rem,
                int(rem.get('items_restantes') or 0),
                Decimal(str(rem.get('subtotal_restante') or 0)),
                id_crp,
            ))

    return anuladas
