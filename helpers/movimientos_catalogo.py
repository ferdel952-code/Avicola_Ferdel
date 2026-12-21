# -*- coding: utf-8 -*-
"""
Fuente única de verdad para el catálogo `catalogo_movimientos`.
Estandariza constantes de ID_TipoMovimiento, valores permitidos de Adicion
('ENTRADA', 'SALIDA', 'NEUTRO') y predicados SQL/Python consistentes
para Bodega, Admin y Vendedor.
"""

ADICIONES_VALIDAS = ('ENTRADA', 'SALIDA', 'NEUTRO')

LETRAS_ENTRADA = ('E', 'AP', 'EC', 'TE', 'C', 'RE')
LETRAS_SALIDA = ('S', 'AN', 'TS', 'SA', 'ME', 'V', 'RS')
LETRAS_NEUTRO = ('TB', 'CR')

ADICIONES_ENTRADA = ('ENTRADA', 'SUMA', '+')
ADICIONES_SALIDA = ('SALIDA', 'RESTA', '-')
ADICIONES_NEUTRO = ('NEUTRO', 'NO', 'AJUSTE')


class TipoMovimientoCatalogo:
    """IDs estandarizados de `catalogo_movimientos` en producción."""
    COMPRA = 1
    VENTA = 2
    CARGA_RUTA = 3
    DEVOLUCION_RUTA_LEGACY = 4
    AJUSTE_POSITIVO = 5
    AJUSTE_NEGATIVO = 6
    TRANSFERENCIA_BODEGAS = 7
    AJUSTE_ENTRADA_AUDITORIA = 8
    ENTRADA_DEVOLUCION = 11
    TRANSFERENCIA_SALIDA = 12
    TRANSFERENCIA_ENTRADA = 13
    PRODUCCION_GRANJA = 14
    ENTRADA_CARGA = 15
    REGALIAS = 16
    CAMBIO = 17
    SALIDA_ANTICIPO = 18
    MERMA = 19
    RECLASIFICACION_SALIDA = 20
    RECLASIFICACION_ENTRADA = 21

    # Grupos semánticos frecuentes
    IDS_CARGA_RUTA_ENTRADA = (13, 15, 1)
    IDS_AJUSTE_INVENTARIO = (5, 6, 8)
    IDS_TRANSFERENCIA_BODEGA = (7, 12, 13)
    IDS_RECLASIFICACION = (20, 21)


def sql_es_entrada(alias='cm'):
    """Predicado SQL defensivo para identificar movimientos de ENTRADA."""
    return (
        f"(UPPER(COALESCE({alias}.Adicion, '')) IN ('ENTRADA', 'SUMA', '+') "
        f"OR UPPER(COALESCE({alias}.Letra, '')) IN ('E', 'AP', 'EC', 'TE', 'RE'))"
    )


def sql_es_salida(alias='cm'):
    """Predicado SQL defensivo para identificar movimientos de SALIDA."""
    return (
        f"(UPPER(COALESCE({alias}.Adicion, '')) IN ('SALIDA', 'RESTA', '-') "
        f"OR UPPER(COALESCE({alias}.Letra, '')) IN ('S', 'AN', 'TS', 'SA', 'ME', 'RS'))"
    )


def sql_es_neutro(alias='cm'):
    """Predicado SQL para movimientos compuestos o neutros (TB, CR)."""
    return (
        f"(UPPER(COALESCE({alias}.Adicion, '')) IN ('NEUTRO', 'NO') "
        f"OR UPPER(COALESCE({alias}.Letra, '')) IN ('TB', 'CR'))"
    )


def sql_es_venta_real(mi_alias='mi', cm_alias='cm'):
    """Identifica salidas por venta reales excluyendo regalías, cambios y anticipos."""
    return (
        f"({mi_alias}.ID_TipoMovimiento = {TipoMovimientoCatalogo.VENTA} "
        f"OR ({mi_alias}.ID_Factura_Venta IS NOT NULL AND {sql_es_salida(cm_alias)}))"
    )


def es_tipo_entrada(adicion=None, letra=None):
    ad = (adicion or '').strip().upper()
    lt = (letra or '').strip().upper()
    if ad in ADICIONES_ENTRADA:
        return True
    if ad in ADICIONES_SALIDA or ad in ADICIONES_NEUTRO:
        return False
    return lt in LETRAS_ENTRADA


def es_tipo_salida(adicion=None, letra=None):
    ad = (adicion or '').strip().upper()
    lt = (letra or '').strip().upper()
    if ad in ADICIONES_SALIDA:
        return True
    if ad in ADICIONES_ENTRADA or ad in ADICIONES_NEUTRO:
        return False
    return lt in LETRAS_SALIDA


def normalizar_adicion(adicion):
    """Normaliza cualquier valor heredado de Adicion a ENTRADA, SALIDA o NEUTRO."""
    ad = (adicion or '').strip().upper()
    if ad in ADICIONES_ENTRADA:
        return 'ENTRADA'
    if ad in ADICIONES_SALIDA:
        return 'SALIDA'
    if ad in ADICIONES_NEUTRO:
        return 'NEUTRO'
    return None


def obtener_id_tipo_merma(cursor):
    """Resuelve el ID_TipoMovimiento de 'Merma' en catalogo_movimientos (default 19)."""
    try:
        cursor.execute("""
            SELECT ID_TipoMovimiento
            FROM catalogo_movimientos
            WHERE UPPER(Descripcion) LIKE '%MERMA%' OR UPPER(COALESCE(Letra, '')) = 'ME'
            ORDER BY ID_TipoMovimiento ASC
            LIMIT 1
        """)
        row = cursor.fetchone()
        if row:
            return int(row['ID_TipoMovimiento'])
    except Exception:
        pass
    return TipoMovimientoCatalogo.MERMA
