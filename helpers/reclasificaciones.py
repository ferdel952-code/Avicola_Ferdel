# -*- coding: utf-8 -*-
"""
Servicio central de Reclasificación / Conversión de Productos (Rutas y Bodega Central).

Garantiza atomicidad, trazabilidad doble (RS Salida + RE Entrada), validación de
misma categoría y unidad de medida, precisión base-30 en DECIMAL(12,2) y reversión
segura con validación de stock destino.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from helpers.formatters import format_cantidad
from helpers.movimientos_catalogo import TipoMovimientoCatalogo, sql_es_entrada


class ReclasificacionError(ValueError):
    """Error controlado de validación o regla de negocio en reclasificaciones."""


_ESQUEMA_VERIFICADO = False
_TIPOS_CACHE = {}


def reset_cache_reclasificaciones():
    """Utilidad para tests: limpia cachés en memoria de esquema y catálogo."""
    global _ESQUEMA_VERIFICADO
    _ESQUEMA_VERIFICADO = False
    _TIPOS_CACHE.clear()


def asegurar_esquema_reclasificaciones(cursor):
    """Crea la tabla reclasificaciones_producto si no existe (una vez por proceso)."""
    global _ESQUEMA_VERIFICADO
    if _ESQUEMA_VERIFICADO:
        return
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS `reclasificaciones_producto` (
          `ID_Reclasificacion` INT NOT NULL AUTO_INCREMENT,
          `Codigo` VARCHAR(40) NOT NULL,
          `Ambito` ENUM('RUTA', 'BODEGA') NOT NULL,
          `ID_Empresa` INT NOT NULL,
          `ID_Asignacion` INT DEFAULT NULL,
          `ID_Bodega` INT DEFAULT NULL,
          `ID_Producto_Origen` INT NOT NULL,
          `ID_Producto_Destino` INT NOT NULL,
          `Cantidad` DECIMAL(12,2) NOT NULL,
          `Precio_Origen` DECIMAL(12,2) NOT NULL DEFAULT 0.00,
          `Precio_Destino` DECIMAL(12,2) NOT NULL DEFAULT 0.00,
          `Diferencia_Valor` DECIMAL(12,2) NOT NULL DEFAULT 0.00,
          `ID_Movimiento_Salida` INT NOT NULL,
          `ID_Movimiento_Entrada` INT NOT NULL,
          `Observacion` VARCHAR(255) DEFAULT NULL,
          `ID_Usuario_Registra` INT NOT NULL,
          `Fecha_Registro` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
          `Estado` ENUM('ACTIVA', 'ANULADA') NOT NULL DEFAULT 'ACTIVA',
          `ID_Usuario_Anula` INT DEFAULT NULL,
          `Fecha_Anulacion` DATETIME DEFAULT NULL,
          `Motivo_Anulacion` VARCHAR(255) DEFAULT NULL,
          PRIMARY KEY (`ID_Reclasificacion`),
          UNIQUE KEY `uk_recl_codigo` (`Codigo`),
          KEY `idx_recl_empresa_ambito` (`ID_Empresa`, `Ambito`, `Estado`),
          KEY `idx_recl_asignacion` (`ID_Asignacion`),
          KEY `idx_recl_bodega` (`ID_Bodega`),
          KEY `idx_recl_movs` (`Ambito`, `ID_Movimiento_Salida`, `ID_Movimiento_Entrada`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """)
    _ESQUEMA_VERIFICADO = True


def obtener_o_crear_tipos_reclasificacion(cursor):
    """
    Resuelve (id_salida_rs, id_entrada_re) en catalogo_movimientos.
    Inserta automáticamente los tipos si no existen y los cachea.
    """
    if 'RS' in _TIPOS_CACHE and 'RE' in _TIPOS_CACHE:
        return _TIPOS_CACHE['RS'], _TIPOS_CACHE['RE']

    cursor.execute("""
        SELECT ID_TipoMovimiento, UPPER(COALESCE(Letra, '')) AS Letra,
               UPPER(COALESCE(Descripcion, '')) AS Descripcion
        FROM catalogo_movimientos
        WHERE UPPER(COALESCE(Letra, '')) IN ('RS', 'RE')
           OR UPPER(COALESCE(Descripcion, '')) LIKE '%RECLASIFICACI%'
        ORDER BY ID_TipoMovimiento ASC
    """)
    filas = cursor.fetchall() or []

    id_rs = None
    id_re = None
    for f in filas:
        letra = f.get('Letra') or ''
        desc = f.get('Descripcion') or ''
        if letra == 'RS' or ('RECLASIFICACI' in desc and 'SALIDA' in desc):
            if id_rs is None:
                id_rs = int(f['ID_TipoMovimiento'])
        elif letra == 'RE' or ('RECLASIFICACI' in desc and 'ENTRADA' in desc):
            if id_re is None:
                id_re = int(f['ID_TipoMovimiento'])

    if id_rs is None:
        cursor.execute(
            "INSERT INTO catalogo_movimientos (Descripcion, Adicion, Letra) "
            "VALUES ('Reclasificación Salida', 'SALIDA', 'RS')"
        )
        id_rs = int(cursor.lastrowid) if cursor.lastrowid else TipoMovimientoCatalogo.RECLASIFICACION_SALIDA

    if id_re is None:
        cursor.execute(
            "INSERT INTO catalogo_movimientos (Descripcion, Adicion, Letra) "
            "VALUES ('Reclasificación Entrada', 'ENTRADA', 'RE')"
        )
        id_re = int(cursor.lastrowid) if cursor.lastrowid else TipoMovimientoCatalogo.RECLASIFICACION_ENTRADA

    _TIPOS_CACHE['RS'] = id_rs
    _TIPOS_CACHE['RE'] = id_re
    return id_rs, id_re


def es_producto_caja(unidad_medida, unidad_texto=None):
    """Determina si el producto usa formato base-30 (Cajillas/Unidades)."""
    try:
        if unidad_medida is not None and int(unidad_medida) == 1:
            return True
    except (TypeError, ValueError):
        pass
    txt = str(unidad_texto or '').upper()
    return 'CAJA' in txt or 'CJA' in txt


def calcular_cantidad_reclasificacion(es_caja, cajillas=None, unidades=None, cantidad_decimal=None):
    """
    Convierte la entrada del usuario a Decimal(12,2) listo para inventario_ruta / inventario_bodega.
    - Para Caja (base 30): acepta cajillas (entero >= 0) y unidades (entero 0..29), o bien
      cantidad_decimal en formato cajillas.unidades (con parte decimal 00..29).
    - Para otras unidades: acepta cantidad_decimal > 0.
    """
    def _to_dec(val, field_name):
        if val is None or str(val).strip() == '':
            return Decimal('0')
        try:
            return Decimal(str(val).strip())
        except (InvalidOperation, ValueError, TypeError):
            raise ReclasificacionError(f"El valor de {field_name} no es válido.")

    if es_caja:
        tiene_caj_o_und = (
            (cajillas is not None and str(cajillas).strip() != '')
            or (unidades is not None and str(unidades).strip() != '')
        )
        if tiene_caj_o_und:
            caj_dec = _to_dec(cajillas, "cajillas")
            und_dec = _to_dec(unidades, "unidades")
            if caj_dec < 0 or und_dec < 0:
                raise ReclasificacionError("Las cajillas y unidades no pueden ser negativas.")
            if caj_dec % 1 != 0 or und_dec % 1 != 0:
                raise ReclasificacionError("Para productos en cajas, ingrese cajillas y unidades enteras.")
            caj_int = int(caj_dec)
            und_int = int(und_dec)
            if und_int >= 30:
                raise ReclasificacionError("Las unidades sueltas deben estar entre 0 y 29 (30 unidades equivalen a 1 cajilla).")
            total = (Decimal(caj_int) + (Decimal(und_int) / Decimal('30'))).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
        else:
            raw_dec = _to_dec(cantidad_decimal, "cantidad")
            if raw_dec <= 0:
                raise ReclasificacionError("La cantidad debe ser mayor a 0.")
            caj_int = int(raw_dec)
            und_int = int(((raw_dec - Decimal(caj_int)) * Decimal('100')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            if und_int >= 30:
                raise ReclasificacionError("Para productos en cajas, las unidades decimales deben estar entre 00 y 29.")
            total = (Decimal(caj_int) + (Decimal(und_int) / Decimal('30'))).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
    else:
        raw_val = cantidad_decimal if (cantidad_decimal is not None and str(cantidad_decimal).strip() != '') else unidades
        total = _to_dec(raw_val, "cantidad").quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    if total <= Decimal('0.00'):
        raise ReclasificacionError("La cantidad a reclasificar debe ser mayor a 0.")

    return total


def formatear_cantidad_legible(cantidad, es_caja, unidad_abrev='UND'):
    """Devuelve texto legible para UI/reportes (ej. '2 cajillas y 15 und' o '5 QQ')."""
    d = Decimal(str(cantidad or 0))
    if es_caja:
        caj = int(d)
        und = int(((d - Decimal(caj)) * Decimal('30')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        if und >= 30:
            caj += 1
            und = 0
        partes = []
        if caj > 0:
            partes.append(f"{caj} {'cajilla' if caj == 1 else 'cajillas'}")
        if und > 0:
            partes.append(f"{und} {'unidad' if und == 1 else 'unidades'}")
        return " y ".join(partes) if partes else "0 unidades"
    fmt = format_cantidad(d, unidad_abrev or 'UND')
    abrev = (unidad_abrev or '').strip()
    return f"{fmt} {abrev}".strip()


def _generar_codigo(prefijo):
    stamp = datetime.now().strftime('%Y%m%d%H%M%S')
    sufijo = uuid4().hex[:4].upper()
    return f"RECL-{prefijo}-{stamp}-{sufijo}"


def validar_productos_reclasificacion(cursor, id_origen, id_destino, id_empresa):
    """
    Valida que origen y destino sean distintos, activos, de la misma empresa,
    misma categoría y misma unidad de medida.
    """
    try:
        id_origen = int(id_origen)
        id_destino = int(id_destino)
    except (TypeError, ValueError):
        raise ReclasificacionError("Debe seleccionar un producto de origen y uno de destino válidos.")

    if id_origen == id_destino:
        raise ReclasificacionError("El producto de origen y el producto de destino no pueden ser el mismo.")

    cursor.execute("""
        SELECT p.ID_Producto, p.COD_Producto, p.Descripcion, p.Unidad_Medida,
               p.ID_Categoria, p.Estado,
               COALESCE(p.Precio_Ruta, 0) AS Precio_Ruta,
               COALESCE(p.Precio_Mercado, 0) AS Precio_Mercado,
               COALESCE(um.Descripcion, 'Unidad') AS Nombre_Unidad,
               COALESCE(um.Abreviatura, 'UND') AS Abreviatura,
               COALESCE(cp.Descripcion, '') AS Nombre_Categoria
        FROM productos p
        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
        LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
        WHERE p.ID_Producto IN (%s, %s)
          AND p.ID_Empresa = %s
    """, (id_origen, id_destino, id_empresa))
    rows = {int(r['ID_Producto']): r for r in (cursor.fetchall() or [])}

    prod_origen = rows.get(id_origen)
    prod_destino = rows.get(id_destino)

    if not prod_origen:
        raise ReclasificacionError("El producto de origen no existe o no pertenece a su empresa.")
    if not prod_destino:
        raise ReclasificacionError("El producto de destino no existe o no pertenece a su empresa.")

    if str(prod_origen.get('Estado') or '').strip().lower() != 'activo':
        raise ReclasificacionError(f"El producto de origen '{prod_origen['Descripcion']}' no está activo.")
    if str(prod_destino.get('Estado') or '').strip().lower() != 'activo':
        raise ReclasificacionError(f"El producto de destino '{prod_destino['Descripcion']}' no está activo.")

    if prod_origen.get('ID_Categoria') is None or prod_origen.get('ID_Categoria') != prod_destino.get('ID_Categoria'):
        raise ReclasificacionError(
            "Solo se permite reclasificar entre productos de la misma categoría."
        )

    if prod_origen.get('Unidad_Medida') is None or prod_origen.get('Unidad_Medida') != prod_destino.get('Unidad_Medida'):
        raise ReclasificacionError(
            "Solo se permite reclasificar entre productos con la misma unidad de medida."
        )

    return prod_origen, prod_destino


def _obtener_ultimo_costo_producto(cursor, id_producto, id_empresa):
    """Obtiene el último costo unitario de entrada activo del producto en la empresa."""
    cursor.execute(f"""
        SELECT dmi.Costo_Unitario
        FROM detalle_movimientos_inventario dmi
        INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
        INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
        WHERE dmi.ID_Producto = %s
          AND mi.ID_Empresa = %s
          AND mi.Estado = 'Activa'
          AND {sql_es_entrada('cm')}
          AND dmi.Costo_Unitario IS NOT NULL
          AND dmi.Costo_Unitario > 0
        ORDER BY mi.Fecha DESC, dmi.ID_Detalle_Movimiento DESC
        LIMIT 1
    """, (id_producto, id_empresa))
    row = cursor.fetchone()
    if row and row.get('Costo_Unitario') is not None:
        return Decimal(str(row['Costo_Unitario'])).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return Decimal('0.00')


# ============================================================================
# RECLASIFICACIÓN EN RUTA
# ============================================================================

def ejecutar_reclasificacion_ruta(
    cursor,
    id_asignacion,
    id_producto_origen,
    id_producto_destino,
    id_usuario,
    id_empresa,
    cajillas=None,
    unidades=None,
    cantidad_decimal=None,
    observacion='',
):
    """
    Ejecuta atómicamente una reclasificación dentro del inventario de una ruta activa:
    - Descuenta stock del producto origen en inventario_ruta (FOR UPDATE)
    - Suma stock al producto destino en inventario_ruta
    - Registra movimientos enlazados RS (salida) y RE (entrada) en movimientos_ruta_*
    - Registra cabecera auditora en reclasificaciones_producto
    """
    asegurar_esquema_reclasificaciones(cursor)
    id_tipo_rs, id_tipo_re = obtener_o_crear_tipos_reclasificacion(cursor)

    try:
        id_asignacion = int(id_asignacion)
    except (TypeError, ValueError):
        raise ReclasificacionError("Asignación de ruta inválida.")

    cursor.execute("""
        SELECT av.ID_Asignacion, av.Estado, COALESCE(av.ID_Empresa, r.ID_Empresa, 1) AS ID_Empresa
        FROM asignacion_vendedores av
        LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
        WHERE av.ID_Asignacion = %s
        FOR UPDATE
    """, (id_asignacion,))
    asig = cursor.fetchone()
    if not asig or int(asig['ID_Empresa']) != int(id_empresa):
        raise ReclasificacionError("La asignación de ruta no existe o no pertenece a su empresa.")
    if str(asig.get('Estado') or '').strip().lower() != 'activa':
        raise ReclasificacionError("Solo se pueden registrar reclasificaciones en rutas activas.")

    prod_origen, prod_destino = validar_productos_reclasificacion(
        cursor, id_producto_origen, id_producto_destino, id_empresa
    )
    es_caja = es_producto_caja(prod_origen['Unidad_Medida'], prod_origen['Nombre_Unidad'])
    cantidad = calcular_cantidad_reclasificacion(
        es_caja=es_caja,
        cajillas=cajillas,
        unidades=unidades,
        cantidad_decimal=cantidad_decimal,
    )

    cursor.execute("""
        SELECT Cantidad
        FROM inventario_ruta
        WHERE ID_Asignacion = %s AND ID_Producto = %s
        FOR UPDATE
    """, (id_asignacion, prod_origen['ID_Producto']))
    inv_row = cursor.fetchone()
    stock_actual = Decimal(str(inv_row['Cantidad'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if inv_row else Decimal('0.00')

    if stock_actual < cantidad:
        disp_fmt = formatear_cantidad_legible(stock_actual, es_caja, prod_origen['Abreviatura'])
        raise ReclasificacionError(
            f"Stock insuficiente de '{prod_origen['Descripcion']}' en ruta. Disponible: {disp_fmt}."
        )

    cursor.execute("""
        UPDATE inventario_ruta
        SET Cantidad = Cantidad - %s, Fecha_Actualizacion = NOW()
        WHERE ID_Asignacion = %s AND ID_Producto = %s AND Cantidad >= %s
    """, (cantidad, id_asignacion, prod_origen['ID_Producto'], cantidad))
    if cursor.rowcount == 0:
        raise ReclasificacionError("Stock insuficiente en ruta (actualizado concurrentemente).")

    cursor.execute("""
        INSERT INTO inventario_ruta (ID_Asignacion, ID_Producto, Cantidad, Fecha_Actualizacion)
        VALUES (%s, %s, %s, NOW())
        ON DUPLICATE KEY UPDATE
            Cantidad = Cantidad + VALUES(Cantidad),
            Fecha_Actualizacion = NOW()
    """, (id_asignacion, prod_destino['ID_Producto'], cantidad))

    precio_origen = Decimal(str(prod_origen['Precio_Ruta'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    precio_destino = Decimal(str(prod_destino['Precio_Ruta'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    subtotal_origen = (cantidad * precio_origen).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    subtotal_destino = (cantidad * precio_destino).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    diferencia_valor = (subtotal_destino - subtotal_origen).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    codigo = _generar_codigo('R')
    obs_limpia = (observacion or '').strip()[:255]
    fecha_mov = datetime.now()
    doc_salida = f"{codigo} -> {prod_destino['Descripcion']}"[:50]
    doc_entrada = f"{codigo} <- {prod_origen['Descripcion']}"[:50]

    # Movimiento Salida (RS)
    cursor.execute("""
        INSERT INTO movimientos_ruta_cabecera
        (ID_Asignacion, ID_TipoMovimiento, Fecha_Movimiento, ID_Usuario_Registra,
         Documento_Numero, Total_Productos, Total_Items, Total_Subtotal,
         ID_Empresa, Estado)
        VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, 'ACTIVO')
    """, (id_asignacion, id_tipo_rs, fecha_mov, id_usuario, doc_salida, cantidad, subtotal_origen, id_empresa))
    id_mov_salida = int(cursor.lastrowid)

    cursor.execute("""
        INSERT INTO movimientos_ruta_detalle
        (ID_Movimiento, ID_Producto, Cantidad, Precio_Unitario, Subtotal)
        VALUES (%s, %s, %s, %s, %s)
    """, (id_mov_salida, prod_origen['ID_Producto'], cantidad, precio_origen, subtotal_origen))

    # Movimiento Entrada (RE)
    cursor.execute("""
        INSERT INTO movimientos_ruta_cabecera
        (ID_Asignacion, ID_TipoMovimiento, Fecha_Movimiento, ID_Usuario_Registra,
         Documento_Numero, Total_Productos, Total_Items, Total_Subtotal,
         ID_Empresa, Estado)
        VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, 'ACTIVO')
    """, (id_asignacion, id_tipo_re, fecha_mov, id_usuario, doc_entrada, cantidad, subtotal_destino, id_empresa))
    id_mov_entrada = int(cursor.lastrowid)

    cursor.execute("""
        INSERT INTO movimientos_ruta_detalle
        (ID_Movimiento, ID_Producto, Cantidad, Precio_Unitario, Subtotal, ID_Movimiento_Origen)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (id_mov_entrada, prod_destino['ID_Producto'], cantidad, precio_destino, subtotal_destino, id_mov_salida))

    # Registro maestro enlazado
    cursor.execute("""
        INSERT INTO reclasificaciones_producto
        (Codigo, Ambito, ID_Empresa, ID_Asignacion, ID_Bodega,
         ID_Producto_Origen, ID_Producto_Destino, Cantidad,
         Precio_Origen, Precio_Destino, Diferencia_Valor,
         ID_Movimiento_Salida, ID_Movimiento_Entrada,
         Observacion, ID_Usuario_Registra, Fecha_Registro, Estado)
        VALUES (%s, 'RUTA', %s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ACTIVA')
    """, (
        codigo, id_empresa, id_asignacion,
        prod_origen['ID_Producto'], prod_destino['ID_Producto'], cantidad,
        precio_origen, precio_destino, diferencia_valor,
        id_mov_salida, id_mov_entrada,
        obs_limpia or None, id_usuario, fecha_mov,
    ))
    id_reclasificacion = int(cursor.lastrowid)

    return {
        'id_reclasificacion': id_reclasificacion,
        'codigo': codigo,
        'cantidad': cantidad,
        'cantidad_texto': formatear_cantidad_legible(cantidad, es_caja, prod_origen['Abreviatura']),
        'origen': prod_origen['Descripcion'],
        'destino': prod_destino['Descripcion'],
        'diferencia_valor': diferencia_valor,
        'id_movimiento_salida': id_mov_salida,
        'id_movimiento_entrada': id_mov_entrada,
    }


def anular_reclasificacion_ruta(
    cursor,
    id_reclasificacion,
    id_usuario,
    id_empresa,
    motivo='',
    id_asignacion_esperada=None,
):
    """
    Revierte atómicamente una reclasificación de ruta:
    - Valida que la reclasificación esté ACTIVA y pertenezca a la empresa (y asignación si aplica)
    - Valida que la ruta siga Activa
    - Valida que el producto destino aún tenga stock suficiente en inventario_ruta
    - Resta del destino, devuelve al origen y marca ambos movimientos + cabecera como ANULADO(A)
    """
    asegurar_esquema_reclasificaciones(cursor)

    cursor.execute("""
        SELECT r.*, p_o.Descripcion AS Origen_Nombre, p_d.Descripcion AS Destino_Nombre,
               p_o.Unidad_Medida, COALESCE(um.Abreviatura, 'UND') AS Abreviatura
        FROM reclasificaciones_producto r
        INNER JOIN productos p_o ON r.ID_Producto_Origen = p_o.ID_Producto
        INNER JOIN productos p_d ON r.ID_Producto_Destino = p_d.ID_Producto
        LEFT JOIN unidades_medida um ON p_o.Unidad_Medida = um.ID_Unidad
        WHERE r.ID_Reclasificacion = %s
          AND r.Ambito = 'RUTA'
          AND r.ID_Empresa = %s
        FOR UPDATE
    """, (id_reclasificacion, id_empresa))
    recl = cursor.fetchone()
    if not recl:
        raise ReclasificacionError("Reclasificación no encontrada o no pertenece a su empresa.")
    if recl['Estado'] != 'ACTIVA':
        raise ReclasificacionError("Esta reclasificación ya fue anulada previamente.")
    if id_asignacion_esperada is not None and int(recl['ID_Asignacion']) != int(id_asignacion_esperada):
        raise ReclasificacionError("No tienes permiso para anular una reclasificación de otra ruta.")

    id_asignacion = int(recl['ID_Asignacion'])
    cursor.execute("""
        SELECT Estado
        FROM asignacion_vendedores
        WHERE ID_Asignacion = %s
        FOR UPDATE
    """, (id_asignacion,))
    asig = cursor.fetchone()
    if not asig or str(asig.get('Estado') or '').strip().lower() != 'activa':
        raise ReclasificacionError("No se puede revertir porque la jornada/ruta ya fue finalizada.")

    cantidad = Decimal(str(recl['Cantidad'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    es_caja = es_producto_caja(recl.get('Unidad_Medida'), recl.get('Abreviatura'))

    cursor.execute("""
        SELECT Cantidad
        FROM inventario_ruta
        WHERE ID_Asignacion = %s AND ID_Producto = %s
        FOR UPDATE
    """, (id_asignacion, recl['ID_Producto_Destino']))
    inv_dest = cursor.fetchone()
    stock_dest = Decimal(str(inv_dest['Cantidad'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if inv_dest else Decimal('0.00')

    if stock_dest < cantidad:
        disp_fmt = formatear_cantidad_legible(stock_dest, es_caja, recl['Abreviatura'])
        req_fmt = formatear_cantidad_legible(cantidad, es_caja, recl['Abreviatura'])
        raise ReclasificacionError(
            f"No se puede revertir: stock insuficiente en '{recl['Destino_Nombre']}' "
            f"(disponible: {disp_fmt}, requerido: {req_fmt}). Parte del producto ya fue vendido o movido."
        )

    cursor.execute("""
        UPDATE inventario_ruta
        SET Cantidad = Cantidad - %s, Fecha_Actualizacion = NOW()
        WHERE ID_Asignacion = %s AND ID_Producto = %s AND Cantidad >= %s
    """, (cantidad, id_asignacion, recl['ID_Producto_Destino'], cantidad))
    if cursor.rowcount == 0:
        raise ReclasificacionError("Stock insuficiente en el producto destino para revertir.")

    cursor.execute("""
        INSERT INTO inventario_ruta (ID_Asignacion, ID_Producto, Cantidad, Fecha_Actualizacion)
        VALUES (%s, %s, %s, NOW())
        ON DUPLICATE KEY UPDATE
            Cantidad = Cantidad + VALUES(Cantidad),
            Fecha_Actualizacion = NOW()
    """, (id_asignacion, recl['ID_Producto_Origen'], cantidad))

    motivo_limpio = (motivo or 'Reversión de reclasificación').strip()[:255]

    cursor.execute("""
        UPDATE movimientos_ruta_cabecera
        SET Estado = 'ANULADO',
            Fecha_Anulacion = NOW(),
            ID_Usuario_Anula = %s,
            Motivo_Anulacion = %s
        WHERE ID_Movimiento IN (%s, %s)
          AND ID_Asignacion = %s
    """, (id_usuario, motivo_limpio, recl['ID_Movimiento_Salida'], recl['ID_Movimiento_Entrada'], id_asignacion))

    cursor.execute("""
        UPDATE reclasificaciones_producto
        SET Estado = 'ANULADA',
            ID_Usuario_Anula = %s,
            Fecha_Anulacion = NOW(),
            Motivo_Anulacion = %s
        WHERE ID_Reclasificacion = %s
    """, (id_usuario, motivo_limpio, id_reclasificacion))

    return {
        'id_reclasificacion': int(id_reclasificacion),
        'codigo': recl['Codigo'],
        'origen': recl['Origen_Nombre'],
        'destino': recl['Destino_Nombre'],
        'cantidad_texto': formatear_cantidad_legible(cantidad, es_caja, recl['Abreviatura']),
    }


# ============================================================================
# RECLASIFICACIÓN EN BODEGA CENTRAL
# ============================================================================

def ejecutar_reclasificacion_bodega(
    cursor,
    id_bodega,
    id_producto_origen,
    id_producto_destino,
    id_usuario,
    id_empresa,
    cajillas=None,
    unidades=None,
    cantidad_decimal=None,
    observacion='',
    fecha=None,
):
    """
    Ejecuta atómicamente una reclasificación dentro de una bodega central activa:
    - Descuenta stock del producto origen en inventario_bodega (FOR UPDATE)
    - Suma stock al producto destino en inventario_bodega
    - Conserva último Costo_Unitario del origen en ambos detalles
    - Registra movimientos RS y RE en movimientos_inventario + detalle_movimientos_inventario
    - Registra cabecera auditora en reclasificaciones_producto
    """
    asegurar_esquema_reclasificaciones(cursor)
    id_tipo_rs, id_tipo_re = obtener_o_crear_tipos_reclasificacion(cursor)

    try:
        id_bodega = int(id_bodega)
    except (TypeError, ValueError):
        raise ReclasificacionError("Debe seleccionar una bodega válida.")

    cursor.execute("""
        SELECT ID_Bodega, Nombre
        FROM bodegas
        WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
    """, (id_bodega, id_empresa))
    bodega = cursor.fetchone()
    if not bodega:
        raise ReclasificacionError("La bodega seleccionada no es válida o está inactiva.")

    prod_origen, prod_destino = validar_productos_reclasificacion(
        cursor, id_producto_origen, id_producto_destino, id_empresa
    )
    es_caja = es_producto_caja(prod_origen['Unidad_Medida'], prod_origen['Nombre_Unidad'])
    cantidad = calcular_cantidad_reclasificacion(
        es_caja=es_caja,
        cajillas=cajillas,
        unidades=unidades,
        cantidad_decimal=cantidad_decimal,
    )

    cursor.execute("""
        SELECT Existencias
        FROM inventario_bodega
        WHERE ID_Bodega = %s AND ID_Producto = %s
        FOR UPDATE
    """, (id_bodega, prod_origen['ID_Producto']))
    inv_row = cursor.fetchone()
    stock_actual = Decimal(str(inv_row['Existencias'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if inv_row else Decimal('0.00')

    if stock_actual < cantidad:
        disp_fmt = formatear_cantidad_legible(stock_actual, es_caja, prod_origen['Abreviatura'])
        raise ReclasificacionError(
            f"Stock insuficiente de '{prod_origen['Descripcion']}' en {bodega['Nombre']}. Disponible: {disp_fmt}."
        )

    cursor.execute("""
        UPDATE inventario_bodega
        SET Existencias = Existencias - %s
        WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
    """, (cantidad, id_bodega, prod_origen['ID_Producto'], cantidad))
    if cursor.rowcount == 0:
        raise ReclasificacionError("Stock insuficiente en bodega (actualizado concurrentemente).")

    cursor.execute("""
        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
    """, (id_bodega, prod_destino['ID_Producto'], cantidad))

    costo_unitario = _obtener_ultimo_costo_producto(cursor, prod_origen['ID_Producto'], id_empresa)
    subtotal_costo = (cantidad * costo_unitario).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    precio_origen = Decimal(str(prod_origen['Precio_Mercado'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    precio_destino = Decimal(str(prod_destino['Precio_Mercado'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    diferencia_valor = ((precio_destino - precio_origen) * cantidad).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    if isinstance(fecha, str) and fecha.strip():
        try:
            fecha_mov = datetime.strptime(fecha.strip(), '%Y-%m-%d').date()
        except ValueError:
            fecha_mov = date.today()
    elif isinstance(fecha, datetime):
        fecha_mov = fecha.date()
    elif isinstance(fecha, date):
        fecha_mov = fecha
    else:
        fecha_mov = date.today()

    codigo = _generar_codigo('B')
    obs_limpia = (observacion or '').strip()[:255]
    sufijo_obs = f" - {obs_limpia}" if obs_limpia else ""
    obs_salida = f"[{codigo}] Reclasificación a {prod_destino['Descripcion']}{sufijo_obs}"
    obs_entrada = f"[{codigo}] Reclasificación desde {prod_origen['Descripcion']}{sufijo_obs}"

    # Movimiento Salida (RS)
    cursor.execute("""
        INSERT INTO movimientos_inventario
        (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
        VALUES (%s, %s, %s, %s, %s, %s, 'Activa')
    """, (id_tipo_rs, fecha_mov, id_bodega, obs_salida, id_empresa, id_usuario))
    id_mov_salida = int(cursor.lastrowid)

    cursor.execute("""
        INSERT INTO detalle_movimientos_inventario
        (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (id_mov_salida, prod_origen['ID_Producto'], cantidad, costo_unitario, precio_origen, subtotal_costo, id_usuario))

    # Movimiento Entrada (RE)
    cursor.execute("""
        INSERT INTO movimientos_inventario
        (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
        VALUES (%s, %s, %s, %s, %s, %s, 'Activa')
    """, (id_tipo_re, fecha_mov, id_bodega, obs_entrada, id_empresa, id_usuario))
    id_mov_entrada = int(cursor.lastrowid)

    cursor.execute("""
        INSERT INTO detalle_movimientos_inventario
        (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (id_mov_entrada, prod_destino['ID_Producto'], cantidad, costo_unitario, precio_destino, subtotal_costo, id_usuario))

    cursor.execute("""
        INSERT INTO reclasificaciones_producto
        (Codigo, Ambito, ID_Empresa, ID_Asignacion, ID_Bodega,
         ID_Producto_Origen, ID_Producto_Destino, Cantidad,
         Precio_Origen, Precio_Destino, Diferencia_Valor,
         ID_Movimiento_Salida, ID_Movimiento_Entrada,
         Observacion, ID_Usuario_Registra, Fecha_Registro, Estado)
        VALUES (%s, 'BODEGA', %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), 'ACTIVA')
    """, (
        codigo, id_empresa, id_bodega,
        prod_origen['ID_Producto'], prod_destino['ID_Producto'], cantidad,
        precio_origen, precio_destino, diferencia_valor,
        id_mov_salida, id_mov_entrada,
        obs_limpia or None, id_usuario,
    ))
    id_reclasificacion = int(cursor.lastrowid)

    return {
        'id_reclasificacion': id_reclasificacion,
        'codigo': codigo,
        'bodega': bodega['Nombre'],
        'cantidad': cantidad,
        'cantidad_texto': formatear_cantidad_legible(cantidad, es_caja, prod_origen['Abreviatura']),
        'origen': prod_origen['Descripcion'],
        'destino': prod_destino['Descripcion'],
        'diferencia_valor': diferencia_valor,
        'id_movimiento_salida': id_mov_salida,
        'id_movimiento_entrada': id_mov_entrada,
    }


def buscar_reclasificacion_bodega_por_movimiento(cursor, id_movimiento, id_empresa):
    """Busca si un movimiento de bodega pertenece a una reclasificación activa."""
    asegurar_esquema_reclasificaciones(cursor)
    cursor.execute("""
        SELECT ID_Reclasificacion
        FROM reclasificaciones_producto
        WHERE Ambito = 'BODEGA'
          AND ID_Empresa = %s
          AND Estado = 'ACTIVA'
          AND (ID_Movimiento_Salida = %s OR ID_Movimiento_Entrada = %s)
        LIMIT 1
    """, (id_empresa, id_movimiento, id_movimiento))
    row = cursor.fetchone()
    return int(row['ID_Reclasificacion']) if row else None


def anular_reclasificacion_bodega(cursor, id_reclasificacion, id_usuario, id_empresa, motivo=''):
    """
    Revierte atómicamente una reclasificación de bodega central:
    - Valida estado ACTIVA y pertenencia a empresa
    - Valida que el producto destino aún tenga stock suficiente en la bodega
    - Resta del destino, devuelve al origen y anula ambos movimientos en movimientos_inventario
    """
    asegurar_esquema_reclasificaciones(cursor)

    cursor.execute("""
        SELECT r.*, p_o.Descripcion AS Origen_Nombre, p_d.Descripcion AS Destino_Nombre,
               p_o.Unidad_Medida, COALESCE(um.Abreviatura, 'UND') AS Abreviatura,
               b.Nombre AS Nombre_Bodega
        FROM reclasificaciones_producto r
        INNER JOIN productos p_o ON r.ID_Producto_Origen = p_o.ID_Producto
        INNER JOIN productos p_d ON r.ID_Producto_Destino = p_d.ID_Producto
        LEFT JOIN unidades_medida um ON p_o.Unidad_Medida = um.ID_Unidad
        LEFT JOIN bodegas b ON r.ID_Bodega = b.ID_Bodega
        WHERE r.ID_Reclasificacion = %s
          AND r.Ambito = 'BODEGA'
          AND r.ID_Empresa = %s
        FOR UPDATE
    """, (id_reclasificacion, id_empresa))
    recl = cursor.fetchone()
    if not recl:
        raise ReclasificacionError("Reclasificación de bodega no encontrada o no pertenece a su empresa.")
    if recl['Estado'] != 'ACTIVA':
        raise ReclasificacionError("Esta reclasificación ya fue anulada previamente.")

    id_bodega = int(recl['ID_Bodega'])
    cantidad = Decimal(str(recl['Cantidad'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    es_caja = es_producto_caja(recl.get('Unidad_Medida'), recl.get('Abreviatura'))

    cursor.execute("""
        SELECT Existencias
        FROM inventario_bodega
        WHERE ID_Bodega = %s AND ID_Producto = %s
        FOR UPDATE
    """, (id_bodega, recl['ID_Producto_Destino']))
    inv_dest = cursor.fetchone()
    stock_dest = Decimal(str(inv_dest['Existencias'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if inv_dest else Decimal('0.00')

    if stock_dest < cantidad:
        disp_fmt = formatear_cantidad_legible(stock_dest, es_caja, recl['Abreviatura'])
        req_fmt = formatear_cantidad_legible(cantidad, es_caja, recl['Abreviatura'])
        raise ReclasificacionError(
            f"No se puede revertir en {recl.get('Nombre_Bodega') or 'bodega'}: "
            f"stock insuficiente de '{recl['Destino_Nombre']}' (disponible: {disp_fmt}, requerido: {req_fmt})."
        )

    cursor.execute("""
        UPDATE inventario_bodega
        SET Existencias = Existencias - %s
        WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
    """, (cantidad, id_bodega, recl['ID_Producto_Destino'], cantidad))
    if cursor.rowcount == 0:
        raise ReclasificacionError("Stock insuficiente en bodega para revertir.")

    cursor.execute("""
        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
    """, (id_bodega, recl['ID_Producto_Origen'], cantidad))

    motivo_limpio = (motivo or 'Reversión de reclasificación').strip()[:255]

    cursor.execute("""
        UPDATE movimientos_inventario
        SET Estado = 'Anulada',
            Fecha_Modificacion = NOW(),
            ID_Usuario_Modificacion = %s,
            Observacion = CONCAT(COALESCE(Observacion, ''), ' | ANULADO: ', %s)
        WHERE ID_Movimiento IN (%s, %s)
          AND ID_Empresa = %s
    """, (id_usuario, motivo_limpio, recl['ID_Movimiento_Salida'], recl['ID_Movimiento_Entrada'], id_empresa))

    cursor.execute("""
        UPDATE reclasificaciones_producto
        SET Estado = 'ANULADA',
            ID_Usuario_Anula = %s,
            Fecha_Anulacion = NOW(),
            Motivo_Anulacion = %s
        WHERE ID_Reclasificacion = %s
    """, (id_usuario, motivo_limpio, id_reclasificacion))

    return {
        'id_reclasificacion': int(id_reclasificacion),
        'codigo': recl['Codigo'],
        'bodega': recl.get('Nombre_Bodega') or '',
        'origen': recl['Origen_Nombre'],
        'destino': recl['Destino_Nombre'],
        'cantidad_texto': formatear_cantidad_legible(cantidad, es_caja, recl['Abreviatura']),
        'id_movimiento_salida': int(recl['ID_Movimiento_Salida']),
        'id_movimiento_entrada': int(recl['ID_Movimiento_Entrada']),
    }


# ============================================================================
# CONSULTAS PARA HISTORIALES, MONITOREO Y CIERRES
# ============================================================================

def _enriquecer_filas_reclasificacion(filas):
    resultado = []
    for f in (filas or []):
        item = dict(f)
        es_caja = es_producto_caja(item.get('Unidad_Medida'), item.get('Abreviatura'))
        cant = Decimal(str(item.get('Cantidad') or 0))
        item['Cantidad_Float'] = float(cant)
        item['Cantidad_Fmt'] = format_cantidad(cant, item.get('Nombre_Unidad') or item.get('Abreviatura') or 'UND')
        item['Cantidad_Texto'] = formatear_cantidad_legible(cant, es_caja, item.get('Abreviatura') or 'UND')
        item['Precio_Origen'] = float(item.get('Precio_Origen') or 0)
        item['Precio_Destino'] = float(item.get('Precio_Destino') or 0)
        item['Diferencia_Valor'] = float(item.get('Diferencia_Valor') or 0)
        fecha_reg = item.get('Fecha_Registro')
        if hasattr(fecha_reg, 'strftime'):
            item['Fecha_Registro_Str'] = fecha_reg.strftime('%d/%m/%Y %H:%M')
            item['Hora_Registro_Str'] = fecha_reg.strftime('%H:%M')
        else:
            item['Fecha_Registro_Str'] = str(fecha_reg or '')
            item['Hora_Registro_Str'] = ''
        resultado.append(item)
    return resultado


def listar_reclasificaciones_ruta(cursor, id_asignacion, id_empresa=None, incluir_anuladas=True):
    """Lista las reclasificaciones registradas para una asignación de ruta."""
    asegurar_esquema_reclasificaciones(cursor)
    where = ["r.Ambito = 'RUTA'", "r.ID_Asignacion = %s"]
    params = [id_asignacion]
    if id_empresa is not None:
        where.append("r.ID_Empresa = %s")
        params.append(id_empresa)
    if not incluir_anuladas:
        where.append("r.Estado = 'ACTIVA'")

    cursor.execute(f"""
        SELECT r.ID_Reclasificacion, r.Codigo, r.ID_Asignacion,
               r.ID_Producto_Origen, p_o.COD_Producto AS Origen_Codigo, p_o.Descripcion AS Producto_Origen,
               r.ID_Producto_Destino, p_d.COD_Producto AS Destino_Codigo, p_d.Descripcion AS Producto_Destino,
               p_o.Unidad_Medida,
               COALESCE(um.Descripcion, 'Unidad') AS Nombre_Unidad,
               COALESCE(um.Abreviatura, 'UND') AS Abreviatura,
               COALESCE(cp.Descripcion, '') AS Categoria,
               r.Cantidad, r.Precio_Origen, r.Precio_Destino, r.Diferencia_Valor,
               r.ID_Movimiento_Salida, r.ID_Movimiento_Entrada,
               r.Observacion, r.Fecha_Registro, r.Estado,
               u.NombreUsuario AS Usuario_Registra,
               ua.NombreUsuario AS Usuario_Anula,
               r.Fecha_Anulacion, r.Motivo_Anulacion
        FROM reclasificaciones_producto r
        INNER JOIN productos p_o ON r.ID_Producto_Origen = p_o.ID_Producto
        INNER JOIN productos p_d ON r.ID_Producto_Destino = p_d.ID_Producto
        LEFT JOIN unidades_medida um ON p_o.Unidad_Medida = um.ID_Unidad
        LEFT JOIN categorias_producto cp ON p_o.ID_Categoria = cp.ID_Categoria
        LEFT JOIN usuarios u ON r.ID_Usuario_Registra = u.ID_Usuario
        LEFT JOIN usuarios ua ON r.ID_Usuario_Anula = ua.ID_Usuario
        WHERE {' AND '.join(where)}
        ORDER BY r.Fecha_Registro DESC, r.ID_Reclasificacion DESC
    """, tuple(params))
    return _enriquecer_filas_reclasificacion(cursor.fetchall())


def listar_reclasificaciones_bodega(cursor, id_empresa, id_bodega=None, limit=50):
    """Lista las reclasificaciones recientes en bodegas de la empresa."""
    asegurar_esquema_reclasificaciones(cursor)
    where = ["r.Ambito = 'BODEGA'", "r.ID_Empresa = %s"]
    params = [id_empresa]
    if id_bodega:
        where.append("r.ID_Bodega = %s")
        params.append(id_bodega)
    params.append(int(limit))

    cursor.execute(f"""
        SELECT r.ID_Reclasificacion, r.Codigo, r.ID_Bodega, b.Nombre AS Nombre_Bodega,
               r.ID_Producto_Origen, p_o.COD_Producto AS Origen_Codigo, p_o.Descripcion AS Producto_Origen,
               r.ID_Producto_Destino, p_d.COD_Producto AS Destino_Codigo, p_d.Descripcion AS Producto_Destino,
               p_o.Unidad_Medida,
               COALESCE(um.Descripcion, 'Unidad') AS Nombre_Unidad,
               COALESCE(um.Abreviatura, 'UND') AS Abreviatura,
               COALESCE(cp.Descripcion, '') AS Categoria,
               r.Cantidad, r.Precio_Origen, r.Precio_Destino, r.Diferencia_Valor,
               r.ID_Movimiento_Salida, r.ID_Movimiento_Entrada,
               r.Observacion, r.Fecha_Registro, r.Estado,
               u.NombreUsuario AS Usuario_Registra,
               ua.NombreUsuario AS Usuario_Anula,
               r.Fecha_Anulacion, r.Motivo_Anulacion
        FROM reclasificaciones_producto r
        INNER JOIN productos p_o ON r.ID_Producto_Origen = p_o.ID_Producto
        INNER JOIN productos p_d ON r.ID_Producto_Destino = p_d.ID_Producto
        LEFT JOIN bodegas b ON r.ID_Bodega = b.ID_Bodega
        LEFT JOIN unidades_medida um ON p_o.Unidad_Medida = um.ID_Unidad
        LEFT JOIN categorias_producto cp ON p_o.ID_Categoria = cp.ID_Categoria
        LEFT JOIN usuarios u ON r.ID_Usuario_Registra = u.ID_Usuario
        LEFT JOIN usuarios ua ON r.ID_Usuario_Anula = ua.ID_Usuario
        WHERE {' AND '.join(where)}
        ORDER BY r.Fecha_Registro DESC, r.ID_Reclasificacion DESC
        LIMIT %s
    """, tuple(params))
    return _enriquecer_filas_reclasificacion(cursor.fetchall())
