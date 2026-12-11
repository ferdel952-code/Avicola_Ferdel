# -*- coding: utf-8 -*-
import json
import logging
import unicodedata
from decimal import Decimal, InvalidOperation
import threading
from flask import render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user, login_required
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)

_DESCUENTO_ADMIN_LOCK = threading.Lock()
_COLUMNA_DESCUENTO_ADMIN_VERIFICADA = False


def _normalizar_metodo_pago(nombre):
    texto = (nombre or '').upper().strip()
    return ''.join(
        c for c in unicodedata.normalize('NFD', texto)
        if unicodedata.category(c) != 'Mn'
    )


def _es_metodo_efectivo(nombre):
    norm = _normalizar_metodo_pago(nombre)
    return (
        norm in ('EFECTIVO', 'EFECTIVO CORDOBAS', 'EFECTIVO DOLARES', 'CASH', 'CONTADO')
        or 'EFECTIVO' in norm
        or 'CASH' in norm
    )


def _es_metodo_saldo_favor(nombre):
    norm = _normalizar_metodo_pago(nombre)
    return 'SALDO A FAVOR' in norm


def _asegurar_columna_descuento_facturacion(cursor):
    """Verifica (con caché en memoria y solo lectura) si existe la columna Descuento en facturacion."""
    global _COLUMNA_DESCUENTO_ADMIN_VERIFICADA
    if _COLUMNA_DESCUENTO_ADMIN_VERIFICADA:
        return True

    with _DESCUENTO_ADMIN_LOCK:
        if _COLUMNA_DESCUENTO_ADMIN_VERIFICADA:
            return True
        try:
            cursor.execute("SHOW COLUMNS FROM facturacion LIKE 'Descuento'")
            if cursor.fetchone():
                _COLUMNA_DESCUENTO_ADMIN_VERIFICADA = True
                return True
            return False
        except Exception as e:
            logger.warning("No se pudo verificar columna Descuento en facturacion: %s", e)
            return False


@admin_bp.route('/api/ultimo_precio_cliente', methods=['GET'])
@admin_or_bodega_required
def admin_ultimo_precio_cliente():
    """
    Obtener el último precio de un producto específico vendido a un cliente (desde Admin o Vendedor)
    """
    id_cliente = request.args.get('id_cliente', type=int)
    id_producto = request.args.get('id_producto', type=int)
    
    if not id_cliente or not id_producto:
        return jsonify({'success': False, 'message': 'Parámetros faltantes'}), 400
        
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # Consultar en ambos tipos de facturas (Admin y Ruta) el último precio de este cliente
            cursor.execute("""
                SELECT Precio FROM (
                    SELECT df.Costo AS Precio, f.Fecha_Creacion
                    FROM detalle_facturacion df
                    INNER JOIN facturacion f ON df.ID_Factura = f.ID_Factura
                    WHERE f.IDCliente = %s
                      AND df.ID_Producto = %s
                      AND f.Estado = 'Activa'
                      AND f.ID_Empresa = %s
                    
                    UNION ALL
                    
                    SELECT dfr.Precio, fr.Fecha_Creacion
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                    WHERE fr.ID_Cliente = %s
                      AND dfr.ID_Producto = %s
                      AND fr.Estado = 'Activa'
                      AND fr.ID_Empresa = %s
                ) AS combinado
                ORDER BY Fecha_Creacion DESC
                LIMIT 1
            """, (id_cliente, id_producto, id_empresa, id_cliente, id_producto, id_empresa))
            row = cursor.fetchone()
            
            if row:
                return jsonify({
                    'success': True,
                    'ultimo_precio': float(row['Precio'])
                })
            else:
                return jsonify({
                    'success': True,
                    'ultimo_precio': None
                })
    except Exception:
        logger.exception("Error al obtener último precio del cliente %s producto %s", id_cliente, id_producto)
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500


def _parse_fecha_ymd(valor):
    """Convierte una cadena YYYY-MM-DD a date, devolviendo None si está vacía o es inválida."""
    if not valor:
        return None
    try:
        return datetime.strptime(valor.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


@admin_bp.route('/ventas/ventas-salidas', methods=['GET'])
@admin_or_bodega_required
@bitacora_decorator("VENTAS-SALIDAS")
def admin_ventas_salidas():
    fecha_str = (request.args.get('fecha') or '').strip()
    periodo_filtro = (request.args.get('periodo') or '').strip().lower()
    fecha_inicio_str = (request.args.get('fecha_inicio') or '').strip()
    fecha_fin_str = (request.args.get('fecha_fin') or '').strip()
    estado_filtro = (request.args.get('estado') or '').strip().upper()
    tipo_filtro = (request.args.get('tipo') or '').strip().upper()
    search_filtro = (request.args.get('search') or '').strip()

    try:
        hoy = datetime.now().date()

        # Compatibilidad con parámetro legado ?fecha=today|yesterday|week|month|YYYY-MM-DD
        if not periodo_filtro and fecha_str.lower() in ('today', 'yesterday', 'week', 'month', 'custom', 'rango'):
            periodo_filtro = fecha_str.lower()
            fecha_str = ''

        fecha_exacta = _parse_fecha_ymd(fecha_str)
        fecha_inicio = _parse_fecha_ymd(fecha_inicio_str)
        fecha_fin = _parse_fecha_ymd(fecha_fin_str)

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
        elif fecha_exacta:
            periodo_filtro = 'custom'
            fecha_desde = fecha_exacta
            fecha_hasta = fecha_exacta

        # Si las fechas vienen invertidas, normalizar orden
        if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
            fecha_desde, fecha_hasta = fecha_hasta, fecha_desde

        fecha_inicio_valor = fecha_desde.strftime('%Y-%m-%d') if fecha_desde else ''
        fecha_fin_valor = fecha_hasta.strftime('%Y-%m-%d') if fecha_hasta else ''
        hay_filtro_fecha = bool(fecha_desde or fecha_hasta)

        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # Construir condiciones WHERE dinámicamente (siempre filtrado por empresa)
            where_conditions = ["f.ID_Empresa = %s"]
            params = [id_empresa]

            # Condiciones de fecha usando rango indexable [fecha_desde, fecha_hasta + 1 día)
            fecha_conditions = []
            fecha_params = []
            if fecha_desde:
                fecha_conditions.append("f.Fecha >= %s")
                fecha_params.append(fecha_desde)
            if fecha_hasta:
                fecha_conditions.append("f.Fecha < %s")
                fecha_params.append(fecha_hasta + timedelta(days=1))

            where_conditions.extend(fecha_conditions)
            params.extend(fecha_params)

            # Filtro por estado
            if estado_filtro in ('ACTIVA', 'ACTIVAS'):
                estado_filtro = 'ACTIVA'
                where_conditions.append("f.Estado = 'Activa'")
            elif estado_filtro in ('ANULADA', 'ANULADAS'):
                estado_filtro = 'ANULADA'
                where_conditions.append("f.Estado = 'Anulada'")
            else:
                estado_filtro = ''

            # Filtro por tipo de venta (Contado/Crédito/Reparto)
            if tipo_filtro == 'CONTADO':
                where_conditions.append("f.Credito_Contado = 0")
            elif tipo_filtro in ('CREDITO', 'CRÉDITO'):
                tipo_filtro = 'CREDITO'
                where_conditions.append("f.Credito_Contado = 1")
            elif tipo_filtro == 'REPARTO':
                where_conditions.append("f.Credito_Contado = 2")
            else:
                tipo_filtro = ''

            # Filtro por texto de búsqueda en backend si se envía por GET
            if search_filtro:
                search_like = f"%{search_filtro}%"
                where_conditions.append("""(
                    CAST(f.ID_Factura AS CHAR) LIKE %s 
                    OR c.Nombre LIKE %s 
                    OR c.RUC_CEDULA LIKE %s 
                    OR b.Nombre LIKE %s 
                    OR u.NombreUsuario LIKE %s
                )""")
                params.extend([search_like, search_like, search_like, search_like, search_like])

            where_clause = ("WHERE " + " AND ".join(where_conditions)) if where_conditions else ""

            # Con filtro de fecha mostrar todas las ventas del rango; sin filtro limitar a las 300 más recientes
            limit_clause = "" if hay_filtro_fecha else "LIMIT 300"

            # Usar subconsulta para obtener solo el movimiento más reciente de cada venta
            cursor.execute(f"""
                SELECT 
                    f.ID_Factura,
                    f.Fecha,
                    f.Observacion,
                    f.ID_Usuario_Creacion,
                    f.Credito_Contado,
                    f.Estado as Estado_Factura, 
                    c.ID_Cliente,
                    c.Nombre as Cliente,
                    c.RUC_CEDULA as RUC_Cliente,
                    u.NombreUsuario as Usuario_Creacion,
                    mi.ID_Movimiento,
                    mi.Tipo_Compra,
                    mi.Estado as Estado_Movimiento,
                    b.Nombre as Bodega,
                    cm.Descripcion as Tipo_Movimiento,
                    (SELECT COUNT(*) FROM detalle_facturacion df 
                     WHERE df.ID_Factura = f.ID_Factura) as Total_Productos,
                    GREATEST(0, COALESCE((SELECT SUM(Total) FROM detalle_facturacion df 
                     WHERE df.ID_Factura = f.ID_Factura), 0) - COALESCE(f.Descuento, 0)) as Total_Venta,
                    CASE 
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
                        WHEN f.Credito_Contado = 2 THEN 'REPARTO'
                        WHEN f.Credito_Contado = 0 THEN 'CONTADO'
                        ELSE 'CONTADO'
                    END as Tipo_Venta_Formateado,
                    CASE 
                        WHEN f.Estado = 'Activa' THEN 'ACTIVA'
                        WHEN f.Estado = 'Anulada' THEN 'ANULADA'
                        ELSE UPPER(f.Estado)
                    END as Estado_Formateado,
                    CASE 
                        WHEN f.Estado = 'Activa' THEN 'badge-success'
                        WHEN f.Estado = 'Anulada' THEN 'badge-danger'
                        ELSE 'badge-secondary'
                    END as Estado_Clase,
                    -- Usar la estructura correcta de cuentas_por_cobrar
                    (SELECT COUNT(*) FROM cuentas_por_cobrar cpc 
                     WHERE cpc.ID_Factura = f.ID_Factura 
                     AND cpc.Estado IN ('Pendiente', 'Vencida')) as Tiene_Credito_Pendiente
                FROM facturacion f
                LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN (
                    SELECT mi1.*
                    FROM movimientos_inventario mi1
                    INNER JOIN (
                        SELECT ID_Factura_Venta, MAX(ID_Movimiento) as Ultimo_Movimiento
                        FROM movimientos_inventario 
                        WHERE ID_Factura_Venta IS NOT NULL
                        GROUP BY ID_Factura_Venta
                    ) mi2 ON mi1.ID_Movimiento = mi2.Ultimo_Movimiento
                ) mi ON f.ID_Factura = mi.ID_Factura_Venta
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                {where_clause}
                ORDER BY f.Fecha DESC, f.ID_Factura DESC
                {limit_clause} 
            """, tuple(params))
            ventas = cursor.fetchall()

            # Condición de fecha reutilizable para KPIs y estadísticas
            fecha_sql_and = (" AND " + " AND ".join(fecha_conditions)) if fecha_conditions else ""

            # ========== CONSULTAS DE RESUMEN FINANCIERO OPTIMIZADAS (NETO DE DESCUENTOS) ==========
            cursor.execute(f"""
                SELECT 
                    COALESCE(SUM(sub.Neto), 0) as Ventas_Totales,
                    COALESCE(SUM(CASE WHEN sub.Credito_Contado = 0 THEN sub.Neto ELSE 0 END), 0) as Ventas_Contado,
                    COALESCE(SUM(CASE WHEN sub.Credito_Contado IN (1, 2) THEN sub.Neto ELSE 0 END), 0) as Ventas_Credito
                FROM (
                    SELECT
                        f.ID_Factura,
                        f.Credito_Contado,
                        GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                    FROM facturacion f
                    INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.Estado = 'Activa'
                      AND f.ID_Empresa = %s
                        {fecha_sql_and}
                    GROUP BY f.ID_Factura, f.Credito_Contado, f.Descuento
                ) sub
            """, tuple([id_empresa] + fecha_params))
            res_ventas = cursor.fetchone() or {}
            ventas_totales = float(res_ventas.get('Ventas_Totales') or 0.0)
            ventas_contado_total = float(res_ventas.get('Ventas_Contado') or 0.0)
            ventas_credito_total = float(res_ventas.get('Ventas_Credito') or 0.0)

            cursor.execute(f"""
                SELECT 
                    COALESCE(SUM(CASE WHEN cpc.Estado IN ('Pendiente', 'Vencida') THEN cpc.Saldo_Pendiente ELSE 0 END), 0) as Creditos_Pendientes,
                    COALESCE(SUM(CASE WHEN cpc.Estado = 'Pagada' THEN cpc.Monto_Movimiento - cpc.Saldo_Pendiente ELSE 0 END), 0) as Creditos_Cobrados,
                    COALESCE(SUM(CASE WHEN cpc.Saldo_Pendiente = 0 THEN cpc.Monto_Movimiento - cpc.Saldo_Pendiente ELSE 0 END), 0) as Total_Cobrado
                FROM cuentas_por_cobrar cpc
                INNER JOIN facturacion f ON cpc.ID_Factura = f.ID_Factura
                WHERE f.Estado = 'Activa'
                  AND f.ID_Empresa = %s
                    {fecha_sql_and}
            """, tuple([id_empresa] + fecha_params))
            res_creditos = cursor.fetchone() or {}
            creditos_pendientes = float(res_creditos.get('Creditos_Pendientes') or 0.0)
            creditos_cobrados = float(res_creditos.get('Creditos_Cobrados') or 0.0)
            total_cobrado = float(res_creditos.get('Total_Cobrado') or 0.0)

            suma_contado_credito = ventas_contado_total + ventas_credito_total
            if abs(ventas_totales - suma_contado_credito) > 0.01:
                ventas_totales = suma_contado_credito

            # ========== ESTADÍSTICAS PARA LAS VENTAS MOSTRADAS ==========
            cursor.execute(f"""
                SELECT 
                    sub.Estado,
                    COUNT(*) as cantidad,
                    COALESCE(SUM(sub.Neto), 0) as total_monto
                FROM (
                    SELECT
                        f.ID_Factura,
                        f.Estado,
                        GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                    FROM facturacion f
                    LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.ID_Empresa = %s
                        {fecha_sql_and}
                    GROUP BY f.ID_Factura, f.Estado, f.Descuento
                ) sub
                GROUP BY sub.Estado
            """, tuple([id_empresa] + fecha_params))
            estadisticas_estado = cursor.fetchall()

            # Calcular estadísticas para las ventas mostradas en la tabla
            total_ventas_mostradas = len(ventas)
            monto_total_mostradas = 0.0
            ventas_contado_mostradas = 0
            ventas_credito_mostradas = 0
            ventas_activas_mostradas = 0
            ventas_anuladas_mostradas = 0

            for venta in ventas:
                total_venta = venta.get('Total_Venta')
                if total_venta is not None:
                    try:
                        monto_total_mostradas += float(total_venta)
                    except (TypeError, ValueError):
                        pass

                if venta.get('Credito_Contado') == 0:
                    ventas_contado_mostradas += 1
                elif venta.get('Credito_Contado') in (1, 2):
                    ventas_credito_mostradas += 1

                if venta.get('Estado_Factura') == 'Activa':
                    ventas_activas_mostradas += 1
                elif venta.get('Estado_Factura') == 'Anulada':
                    ventas_anuladas_mostradas += 1

            return render_template('admin/ventas/ventas_salidas.html', 
                                 # Datos de la tabla
                                 ventas=ventas,

                                 # Estadísticas de las ventas MOSTRADAS
                                 total_ventas=total_ventas_mostradas,
                                 ventas_contado=ventas_contado_mostradas,
                                 ventas_credito=ventas_credito_mostradas,
                                 ventas_activas=ventas_activas_mostradas,
                                 ventas_anuladas=ventas_anuladas_mostradas,
                                 monto_total=monto_total_mostradas,

                                 # Resumen financiero (del rango filtrado o total general)
                                 ventas_totales=ventas_totales,
                                 ventas_contado_total=ventas_contado_total,
                                 ventas_credito_total=ventas_credito_total,
                                 creditos_pendientes=creditos_pendientes,
                                 creditos_cobrados=creditos_cobrados,
                                 total_cobrado=total_cobrado,

                                 # Filtros (para mantenerlos en el frontend)
                                 estado_filtro=estado_filtro,
                                 tipo_filtro=tipo_filtro,
                                 fecha_filtro=periodo_filtro,
                                 periodo_filtro=periodo_filtro,
                                 fecha_inicio_filtro=fecha_inicio_valor,
                                 fecha_fin_filtro=fecha_fin_valor,
                                 search_filtro=search_filtro,

                                 estadisticas_estado=estadisticas_estado)
    except Exception:
        logger.exception("Error al cargar ventas y salidas")
        flash('Error interno al cargar ventas', 'danger')
        if current_user.is_authenticated and getattr(current_user, 'rol', '') == 'Bodega':
            return redirect(url_for('bodega.bodega_dashboard'))
        return redirect(url_for('admin.admin_dashboard'))


def _cargar_datos_formulario_venta(id_empresa):
    """Carga los catálogos necesarios para renderizar el formulario GET de nueva venta."""
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT ID_TipoMovimiento, Descripcion, Letra 
            FROM catalogo_movimientos 
            WHERE Descripcion LIKE '%Venta%' OR Letra = 'S' 
            LIMIT 1
        """)
        tipo_movimiento = cursor.fetchone()
        if not tipo_movimiento:
            return None, 'Error: No se encontró el tipo de movimiento para ventas en el catálogo'

        cursor.execute("""
            SELECT 
                c.ID_Cliente, 
                c.Nombre, 
                c.RUC_CEDULA, 
                c.tipo_cliente,
                c.perfil_cliente,
                c.Saldo_Pendiente_Total,
                c.Saldo_Anticipos,
                r.Nombre_Ruta
            FROM clientes c
            LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
            WHERE c.Estado = 'ACTIVO' AND c.ID_Empresa = %s
            ORDER BY c.perfil_cliente, c.Nombre
        """, (id_empresa,))
        clientes = cursor.fetchall()

        cursor.execute("""
            SELECT ID_Bodega, Nombre
            FROM bodegas
            WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
            ORDER BY ID_Bodega
            LIMIT 1
        """, (id_empresa,))
        bodega_principal = cursor.fetchone()
        if not bodega_principal:
            return None, 'Error: No hay bodegas activas en el sistema'

        cursor.execute("""
            SELECT ID_Bodega, Nombre
            FROM bodegas
            WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
            ORDER BY Nombre
        """, (id_empresa,))
        todas_bodegas = cursor.fetchall()

        cursor.execute("""
            SELECT ID_Categoria, Descripcion 
            FROM categorias_producto 
            ORDER BY Descripcion
        """)
        categorias = cursor.fetchall()

        cursor.execute("""
            SELECT 
                p.ID_Producto, 
                p.COD_Producto, 
                p.Descripcion, 
                COALESCE(ib.Existencias, 0) as Existencias,
                p.Precio_Mercado,
                p.Precio_Mayorista,
                p.Precio_Ruta,
                p.ID_Categoria,
                c.Descripcion as Categoria,
                b.ID_Bodega,
                b.Nombre as BodegaNombre
            FROM productos p
            LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
            INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE p.Estado = 'activo'
              AND p.ID_Empresa = %s
              AND b.ID_Empresa = %s
              AND LOWER(b.Estado) = 'activa'
              AND COALESCE(ib.Existencias, 0) > 0
            ORDER BY c.Descripcion, p.Descripcion, b.Nombre
        """, (id_empresa, id_empresa))
        productos = cursor.fetchall()

        cursor.execute(
            "SELECT Nombre_Empresa, RUC, Direccion, Telefono FROM empresa WHERE ID_Empresa = %s",
            (id_empresa,)
        )
        empresa_data = cursor.fetchone()

        cursor.execute("""
            SELECT ID_MetodoPago, Nombre 
            FROM metodos_pago 
            ORDER BY ID_MetodoPago
        """)
        metodos_pago = cursor.fetchall()

    return {
        'id_tipo_movimiento': tipo_movimiento['ID_TipoMovimiento'],
        'clientes': clientes,
        'bodega_principal': bodega_principal,
        'todas_bodegas': todas_bodegas,
        'categorias': categorias,
        'productos': productos,
        'empresa': empresa_data,
        'metodos_pago': metodos_pago,
    }, None


@admin_bp.route('/ventas/crear', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("CREAR_VENTA")
def admin_crear_venta():
    id_empresa = get_empresa_id()
    id_usuario = current_user.id

    if not id_empresa:
        flash('No se pudo determinar la empresa', 'danger')
        return redirect(url_for('admin.admin_ventas_salidas'))

    if not id_usuario:
        flash('Usuario no autenticado', 'danger')
        return redirect(url_for('admin.admin_ventas_salidas'))

    # GET: cargar catálogos únicamente para renderizar el formulario
    if request.method == 'GET':
        try:
            datos_form, err = _cargar_datos_formulario_venta(id_empresa)
            if err:
                flash(err, 'danger')
                return redirect(url_for('admin.admin_ventas_salidas'))
            return render_template('admin/ventas/crear_venta.html', **datos_form)
        except Exception:
            logger.exception("Error cargando formulario de nueva venta")
            flash('Error interno al cargar el formulario de venta', 'danger')
            return redirect(url_for('admin.admin_ventas_salidas'))

    # POST: procesar venta sin ejecutar consultas innecesarias de renderizado GET
    es_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    try:
        id_cliente = (request.form.get('id_cliente') or '').strip()
        tipo_venta = request.form.get('tipo_venta')
        observacion = request.form.get('observacion', '')
        fecha_vencimiento = request.form.get('fecha_vencimiento', '')

        try:
            descuento = max(0.0, float(request.form.get('descuento', '0') or 0))
        except (ValueError, TypeError):
            descuento = 0.0

        metodos_pago_ids = request.form.getlist('metodo_pago_id[]')
        montos_pago = request.form.getlist('monto_pago[]')
        referencias_pago = request.form.getlist('referencia_pago[]')

        productos_ids = request.form.getlist('producto_id[]')
        bodegas_ids = request.form.getlist('bodega_id[]')
        cantidades = request.form.getlist('cantidad[]')
        precios = request.form.getlist('precio[]')
        es_extra_list = request.form.getlist('es_extra[]')
        es_bonificacion_list = request.form.getlist('es_bonificacion[]')
        cantidad_sueltos_list = request.form.getlist('cantidad_sueltos[]')

        if not id_cliente or not tipo_venta:
            raise ValueError('Cliente y tipo de venta son obligatorios')

        if not productos_ids:
            raise ValueError('Debe agregar al menos un producto a la venta')

        with get_db_cursor(commit=True) as cursor:
            # Tipo de movimiento de venta
            cursor.execute("""
                SELECT ID_TipoMovimiento
                FROM catalogo_movimientos
                WHERE Descripcion LIKE '%Venta%' OR Letra = 'S'
                LIMIT 1
            """)
            tipo_mov_row = cursor.fetchone()
            if not tipo_mov_row:
                raise ValueError('No se encontró el tipo de movimiento para ventas en el catálogo')
            id_tipo_movimiento = tipo_mov_row['ID_TipoMovimiento']

            # Bodegas activas de la empresa (para validar pertenencia y bodega principal)
            cursor.execute("""
                SELECT ID_Bodega, Nombre
                FROM bodegas
                WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                ORDER BY ID_Bodega
            """, (id_empresa,))
            bodegas_empresa = cursor.fetchall()
            if not bodegas_empresa:
                raise ValueError('No hay bodegas activas configuradas para su empresa')
            bodegas_empresa_ids = {int(b['ID_Bodega']) for b in bodegas_empresa}
            id_bodega_principal = int(bodegas_empresa[0]['ID_Bodega'])

            # Métodos de pago reales desde BD (nunca confiar en nombres enviados por el cliente)
            cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago")
            metodos_db = {int(m['ID_MetodoPago']): m['Nombre'] for m in cursor.fetchall()}

            # Bloquear cliente y validar pertenencia a la empresa
            cursor.execute("""
                SELECT tipo_cliente, perfil_cliente, Nombre, Saldo_Pendiente_Total, Saldo_Anticipos
                FROM clientes
                WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
                FOR UPDATE
            """, (id_cliente, id_empresa))
            cliente_data = cursor.fetchone()
            if not cliente_data:
                raise ValueError("Cliente no encontrado o no pertenece a su empresa")

            tipo_cliente = cliente_data['tipo_cliente']
            perfil_cliente = cliente_data['perfil_cliente']
            nombre_cliente = cliente_data['Nombre']
            saldo_actual_cliente = float(cliente_data['Saldo_Pendiente_Total'] or 0)
            saldo_anticipos_cliente = float(cliente_data['Saldo_Anticipos'] or 0)

            # Verificar facturas pendientes del cliente (local y ruta)
            cursor.execute("""
                SELECT 
                    COUNT(*) as facturas_pendientes,
                    COALESCE(SUM(Saldo_Pendiente), 0) as total_pendiente
                FROM cuentas_por_cobrar
                WHERE ID_Cliente = %s
                  AND ID_Empresa = %s
                  AND Estado IN ('Pendiente', 'Vencida')
                  AND Saldo_Pendiente > 0
            """, (id_cliente, id_empresa))
            estado_cuenta = cursor.fetchone() or {}
            facturas_pendientes = estado_cuenta.get('facturas_pendientes') or 0
            total_pendiente = float(estado_cuenta.get('total_pendiente') or 0)
            saldo_anterior_registrado = max(saldo_actual_cliente, total_pendiente)

            if facturas_pendientes > 0:
                observacion = f"{observacion} | Cliente tiene {facturas_pendientes} factura(s) pendiente(s) por C${total_pendiente:,.2f}"

            ID_CATEGORIA_HUEVOS = 1

            # Validar pertenencia a empresa y visibilidad de cada producto + calcular totales
            productos_invalidos = []
            total_venta = 0.0
            items_venta = []
            productos_cache = {}

            for i, producto_id_raw in enumerate(productos_ids):
                try:
                    id_producto = int(producto_id_raw)
                except (ValueError, TypeError):
                    raise ValueError('ID de producto inválido')

                is_extra = int(es_extra_list[i]) if i < len(es_extra_list) and es_extra_list[i] else 0
                is_bonif = int(es_bonificacion_list[i]) if i < len(es_bonificacion_list) and es_bonificacion_list[i] else 0
                sueltos = float(cantidad_sueltos_list[i]) if i < len(cantidad_sueltos_list) and cantidad_sueltos_list[i] else 0.0

                if id_producto not in productos_cache:
                    cursor.execute("""
                        SELECT ID_Producto, ID_Categoria, Descripcion, Unidad_Medida
                        FROM productos
                        WHERE ID_Producto = %s AND ID_Empresa = %s AND Estado = 'activo'
                    """, (id_producto, id_empresa))
                    prod_row = cursor.fetchone()
                    if not prod_row:
                        raise ValueError(f"Producto ID {id_producto} no encontrado o no pertenece a su empresa")
                    productos_cache[id_producto] = prod_row
                prod_info = productos_cache[id_producto]

                id_categoria = prod_info['ID_Categoria']
                es_caja = prod_info.get('Unidad_Medida') == 1

                raw_cajillas_qty = float(cantidades[i]) if i < len(cantidades) and cantidades[i] else 0.0
                if es_caja and raw_cajillas_qty % 1 != 0:
                    cajillas = int(raw_cajillas_qty)
                    unidades = int(round((raw_cajillas_qty - cajillas) * 100))
                    cajillas_qty = cajillas + (unidades / 30.0)
                else:
                    cajillas_qty = raw_cajillas_qty

                cantidad_total = (cajillas_qty + (sueltos / 30.0)) if id_categoria == ID_CATEGORIA_HUEVOS else cajillas_qty
                if cantidad_total <= 0:
                    continue

                # Validar visibilidad de categorías para líneas normales
                if is_extra != 1 and is_bonif != 1:
                    cursor.execute("""
                        SELECT 
                            COUNT(*) as valido,
                            c.Descripcion as categoria_nombre
                        FROM productos p
                        INNER JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                        INNER JOIN config_visibilidad_categorias cfg ON c.ID_Categoria = cfg.ID_Categoria
                        INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                        INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                        INNER JOIN config_visibilidad_bodegas cfgbod ON ib.ID_Bodega = cfgbod.ID_Bodega
                        WHERE p.ID_Producto = %s
                          AND p.ID_Empresa = %s
                          AND b.ID_Empresa = %s
                          AND LOWER(b.Estado) = 'activa'
                          AND cfg.tipo_cliente = %s
                          AND cfg.visible = 1
                          AND cfgbod.tipo_cliente = %s
                          AND cfgbod.visible = 1
                          AND p.Estado = 'activo'
                    """, (id_producto, id_empresa, id_empresa, tipo_cliente, tipo_cliente))
                    resultado = cursor.fetchone()
                    if not resultado or resultado['valido'] == 0:
                        productos_invalidos.append({
                            'id': id_producto,
                            'nombre': prod_info['Descripcion'],
                            'categoria': resultado['categoria_nombre'] if resultado and resultado.get('categoria_nombre') else 'Desconocida o Bodega Inaccesible'
                        })

                if i < len(bodegas_ids) and bodegas_ids[i]:
                    try:
                        id_bodega_item = int(bodegas_ids[i])
                    except (ValueError, TypeError):
                        raise ValueError('ID de bodega inválido')
                    if id_bodega_item not in bodegas_empresa_ids:
                        raise ValueError(f"La bodega ID {id_bodega_item} no está activa o no pertenece a su empresa")
                else:
                    id_bodega_item = id_bodega_principal

                if is_bonif == 1:
                    precio = 0.0
                    total_linea = 0.0
                else:
                    precio = float(precios[i]) if i < len(precios) and precios[i] else 0.0
                    if precio < 0:
                        raise ValueError('El precio de un producto no puede ser negativo')
                    total_linea = cantidad_total * precio
                    total_venta += total_linea

                items_venta.append({
                    'id_producto': id_producto,
                    'id_bodega': id_bodega_item,
                    'cantidad': cantidad_total,
                    'precio': precio,
                    'total_linea': total_linea
                })

            if productos_invalidos:
                productos_error = ", ".join([f"{p['nombre']} ({p['categoria']})" for p in productos_invalidos])
                raise ValueError(f"Los siguientes productos no están disponibles para este cliente ({tipo_cliente}): {productos_error}")

            if not items_venta:
                raise ValueError('Debe agregar al menos un producto con cantidad mayor a cero')

            # --- AUTO-SPLIT DE INVENTARIO CON BLOQUEO FOR UPDATE ---
            items_venta_split = []
            stock_disponible_memoria = {}

            for item in items_venta:
                cantidad_restante = item['cantidad']
                id_bodega_preferida = item['id_bodega']
                id_producto = item['id_producto']
                precio = item['precio']

                cursor.execute("""
                    SELECT ib.ID_Bodega, COALESCE(ib.Existencias, 0) as Stock
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE ib.ID_Producto = %s
                      AND b.ID_Empresa = %s
                      AND LOWER(b.Estado) = 'activa'
                      AND ib.Existencias > 0
                    ORDER BY
                        CASE WHEN ib.ID_Bodega = %s THEN 0 ELSE 1 END,
                        ib.ID_Bodega ASC
                    FOR UPDATE
                """, (id_producto, id_empresa, id_bodega_preferida))

                bodegas_con_stock = cursor.fetchall()

                for bs in bodegas_con_stock:
                    if cantidad_restante <= 0:
                        break

                    b_id = int(bs['ID_Bodega'])
                    key = (id_producto, b_id)

                    if key not in stock_disponible_memoria:
                        stock_disponible_memoria[key] = float(bs['Stock'])

                    stock_disp = stock_disponible_memoria[key]
                    if stock_disp <= 0:
                        continue

                    cantidad_a_tomar = min(cantidad_restante, stock_disp)

                    items_venta_split.append({
                        'id_producto': id_producto,
                        'id_bodega': b_id,
                        'cantidad': cantidad_a_tomar,
                        'precio': precio,
                        'total_linea': cantidad_a_tomar * precio
                    })

                    cantidad_restante -= cantidad_a_tomar
                    stock_disponible_memoria[key] -= cantidad_a_tomar

                if cantidad_restante > 0.001:
                    producto_nombre = productos_cache[id_producto]['Descripcion']
                    raise ValueError(
                        f"Stock insuficiente para: {producto_nombre}. Faltan {cantidad_restante:,.2f} unidades en total sumando todas las bodegas."
                    )

            # Para la factura (cliente), agrupamos los items por producto y precio
            items_facturacion_dict = {}
            for item in items_venta:
                key = (item['id_producto'], item['precio'])
                if key not in items_facturacion_dict:
                    items_facturacion_dict[key] = {
                        'id_producto': item['id_producto'],
                        'cantidad': 0.0,
                        'precio': item['precio'],
                        'total_linea': 0.0
                    }
                items_facturacion_dict[key]['cantidad'] += item['cantidad']
                items_facturacion_dict[key]['total_linea'] += item['total_linea']

            items_facturacion = list(items_facturacion_dict.values())

            # 🔥 PROCESAR PAGOS resolviendo nombres reales desde BD metodos_pago
            metodos_pago_list = []
            total_pagado = 0.0
            monto_efectivo = 0.0
            monto_usado_saldo_favor = 0.0

            for i in range(len(metodos_pago_ids)):
                if i < len(montos_pago) and montos_pago[i]:
                    monto = float(montos_pago[i])
                    if monto > 0:
                        try:
                            id_metodo = int(metodos_pago_ids[i])
                        except (ValueError, TypeError):
                            raise ValueError('ID de método de pago inválido')
                        if id_metodo not in metodos_db:
                            raise ValueError(f'Método de pago no válido (ID: {id_metodo})')
                        nombre_metodo = metodos_db[id_metodo]

                        metodo_pago = {
                            'id_metodo': id_metodo,
                            'nombre': nombre_metodo,
                            'monto': monto,
                            'referencia': referencias_pago[i] if i < len(referencias_pago) else ''
                        }
                        metodos_pago_list.append(metodo_pago)
                        total_pagado += monto

                        # Solo tratar como Saldo a Favor cuando el nombre real en BD lo indica explícitamente
                        if _es_metodo_saldo_favor(nombre_metodo):
                            monto_usado_saldo_favor += monto

                        if _es_metodo_efectivo(nombre_metodo):
                            monto_efectivo += monto

            if monto_usado_saldo_favor > saldo_anticipos_cliente:
                raise ValueError(
                    f'El monto pagado con Saldo a Favor (C${monto_usado_saldo_favor:,.2f}) excede el saldo disponible del cliente (C${saldo_anticipos_cliente:,.2f})'
                )

            subtotal_productos = total_venta
            if descuento > subtotal_productos:
                descuento = subtotal_productos
            total_venta = max(0.0, subtotal_productos - descuento)

            exceso_pago = 0.0
            if total_pagado > total_venta + 0.005:
                exceso_pago = round(total_pagado - total_venta, 2)

            if tipo_venta == 'reparto':
                saldo_pendiente = 0.0
                total_pagado = 0.0
                monto_efectivo = 0.0
                metodos_pago_list = []
                observacion = f"{observacion} | EN REPARTO / POR CONFIRMAR"
                fecha_vencimiento = None
                exceso_pago = 0.0
                monto_usado_saldo_favor = 0.0
            else:
                total_pago_imputable = min(total_pagado, total_venta)
                saldo_pendiente = round(max(0.0, total_venta - total_pago_imputable), 2)
                if saldo_pendiente <= 0.005:
                    saldo_pendiente = 0.0

                if saldo_pendiente > 0:
                    if not fecha_vencimiento:
                        fecha_vencimiento = (date.today() + timedelta(days=30)).isoformat()
                    observacion = f"{observacion} | PAGO PARCIAL: Pagó C${total_pagado:,.2f}, Saldo pendiente C${saldo_pendiente:,.2f} (Vence: {fecha_vencimiento})"
                else:
                    if exceso_pago > 0:
                        observacion = f"{observacion} | PAGO CON ABONO A SALDO: Pagó C${total_pagado:,.2f}, Total Venta C${total_venta:,.2f} (Excedente C${exceso_pago:,.2f} aplicado a saldo/favor)"
                    else:
                        observacion = f"{observacion} | PAGO COMPLETO: Canceló el 100% de la factura"

            # 1. Crear factura
            metodos_pago_json = json.dumps(metodos_pago_list, ensure_ascii=False) if metodos_pago_list else None
            if tipo_venta == 'reparto':
                es_credito = 2
            else:
                es_credito = 1 if saldo_pendiente > 0 else 0

            tiene_columna_descuento = _asegurar_columna_descuento_facturacion(cursor)
            if tiene_columna_descuento:
                cursor.execute("""
                    INSERT INTO facturacion (
                        Fecha, IDCliente, Credito_Contado, Observacion, 
                        metodos_pago, ID_Empresa, ID_Usuario_Creacion, Saldo_Anterior_Cliente, Descuento
                    )
                    VALUES (CURDATE(), %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_cliente,
                    es_credito,
                    observacion,
                    metodos_pago_json,
                    id_empresa,
                    id_usuario,
                    saldo_anterior_registrado,
                    descuento
                ))
            else:
                cursor.execute("""
                    INSERT INTO facturacion (
                        Fecha, IDCliente, Credito_Contado, Observacion, 
                        metodos_pago, ID_Empresa, ID_Usuario_Creacion, Saldo_Anterior_Cliente
                    )
                    VALUES (CURDATE(), %s, %s, %s, %s, %s, %s, %s)
                """, (
                    id_cliente,
                    es_credito,
                    observacion,
                    metodos_pago_json,
                    id_empresa,
                    id_usuario,
                    saldo_anterior_registrado
                ))

            id_factura = cursor.lastrowid
            total_cajillas_huevos = 0

            # 2.A Procesar Detalle de Facturación
            for item in items_facturacion:
                cursor.execute("""
                    INSERT INTO detalle_facturacion (
                        ID_Factura, ID_Producto, Cantidad, Costo, Total
                    )
                    VALUES (%s, %s, %s, %s, %s)
                """, (id_factura, item['id_producto'], item['cantidad'], item['precio'], item['total_linea']))

                if productos_cache[item['id_producto']]['ID_Categoria'] == ID_CATEGORIA_HUEVOS:
                    total_cajillas_huevos += item['cantidad']

            # 2.B Descontar inventario atómicamente con validación de stock bajo bloqueo FOR UPDATE
            for item in items_venta_split:
                cursor.execute("""
                    UPDATE inventario_bodega
                    SET Existencias = Existencias - %s
                    WHERE ID_Bodega = %s
                      AND ID_Producto = %s
                      AND Existencias >= %s
                """, (item['cantidad'], item['id_bodega'], item['id_producto'], item['cantidad']))
                if cursor.rowcount == 0:
                    producto_nombre = productos_cache[item['id_producto']]['Descripcion']
                    raise ValueError(
                        f"Stock insuficiente para: {producto_nombre} en Bodega ID {item['id_bodega']}."
                    )

            separadores_totales = 0

            # 4. Registrar movimiento de inventario por cada bodega involucrada
            tipo_movimiento_str = 'CREDITO' if es_credito == 2 else ('CREDITO' if saldo_pendiente > 0 else 'CONTADO')

            items_por_bodega = {}
            for item in items_venta_split:
                items_por_bodega.setdefault(item['id_bodega'], []).append(item)

            for b_id, items_bodega in items_por_bodega.items():
                cursor.execute("""
                    INSERT INTO movimientos_inventario (
                        ID_TipoMovimiento, ID_Bodega, Fecha, Tipo_Compra,
                        Observacion, ID_Empresa, ID_Usuario_Creacion, Estado,
                        ID_Factura_Venta
                    )
                    VALUES (%s, %s, CURDATE(), %s, %s, %s, %s, 'Activa', %s)
                """, (
                    id_tipo_movimiento,
                    b_id,
                    tipo_movimiento_str,
                    f"{observacion} | Perfil cliente: {perfil_cliente} | Items de esta bodega",
                    id_empresa,
                    id_usuario,
                    id_factura
                ))

                id_movimiento = cursor.lastrowid

                for item in items_bodega:
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario (
                            ID_Movimiento, ID_Producto, Cantidad, 
                            Costo_Unitario, Precio_Unitario, Subtotal,
                            ID_Usuario_Creacion
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_movimiento,
                        item['id_producto'],
                        item['cantidad'],
                        item['precio'],
                        item['precio'],
                        item['total_linea'],
                        id_usuario
                    ))

            # 6. Separar métodos de pago entre la factura actual y el excedente para CxC / anticipos
            pagos_para_venta = []
            pagos_excedente = []
            restante_venta = total_venta

            for mp in metodos_pago_list:
                monto_mp = float(mp['monto'])
                if restante_venta > 0.005:
                    para_venta = min(monto_mp, restante_venta)
                    pagos_para_venta.append({
                        'id_metodo': mp['id_metodo'],
                        'nombre': mp['nombre'],
                        'monto': round(para_venta, 2),
                        'referencia': mp.get('referencia', '')
                    })
                    restante_venta = max(0.0, restante_venta - para_venta)
                    sobrante_mp = round(monto_mp - para_venta, 2)
                    if sobrante_mp > 0.005:
                        pagos_excedente.append({
                            'id_metodo': mp['id_metodo'],
                            'nombre': mp['nombre'],
                            'monto': sobrante_mp,
                            'referencia': mp.get('referencia', '')
                        })
                else:
                    if monto_mp > 0.005:
                        pagos_excedente.append({
                            'id_metodo': mp['id_metodo'],
                            'nombre': mp['nombre'],
                            'monto': round(monto_mp, 2),
                            'referencia': mp.get('referencia', '')
                        })

            monto_efectivo_venta = round(
                sum(p['monto'] for p in pagos_para_venta if _es_metodo_efectivo(p['nombre'])), 2
            )
            monto_efectivo_cxc = 0.0
            monto_efectivo_anticipo = 0.0
            monto_aplicado_deuda_anterior = 0.0
            docs_abonados = []
            exceso_anticipo = 0.0

            # 7. Si hubo exceso de pago, amortizar CxC pendientes anteriores del cliente (local y ruta)
            hoy = date.today()
            if exceso_pago > 0.005:
                cursor.execute("""
                    SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente, Fecha_Vencimiento
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Vencida')
                      AND Saldo_Pendiente > 0
                    ORDER BY
                        CASE WHEN Fecha_Vencimiento < CURDATE() THEN 1 ELSE 2 END,
                        Fecha_Vencimiento ASC,
                        ID_Movimiento ASC
                    FOR UPDATE
                """, (id_cliente, id_empresa))
                cxc_pendientes_anteriores = cursor.fetchall()

                saldo_cxc_inicial = sum(float(c['Saldo_Pendiente'] or 0) for c in cxc_pendientes_anteriores)
                saldo_sin_cxc_inicial = max(0.0, round(saldo_actual_cliente - saldo_cxc_inicial, 2))

                slices_exc = [dict(s) for s in pagos_excedente]
                slice_idx = 0

                for cxc in cxc_pendientes_anteriores:
                    while slice_idx < len(slices_exc) and slices_exc[slice_idx]['monto'] <= 0.005:
                        slice_idx += 1
                    if slice_idx >= len(slices_exc):
                        break

                    saldo_doc = float(cxc['Saldo_Pendiente'] or 0)
                    saldo_doc_restante = saldo_doc
                    monto_aplicado_doc = 0.0

                    while saldo_doc_restante > 0.005 and slice_idx < len(slices_exc):
                        cur_slice = slices_exc[slice_idx]
                        if cur_slice['monto'] <= 0.005:
                            slice_idx += 1
                            continue

                        monto_aplicar_slice = round(min(saldo_doc_restante, cur_slice['monto']), 2)
                        if monto_aplicar_slice <= 0:
                            slice_idx += 1
                            continue

                        cursor.execute("""
                            INSERT INTO pagos_cuentascobrar 
                            (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, Detalles_Metodo, ID_Usuario_Creacion)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (
                            cxc['ID_Movimiento'],
                            monto_aplicar_slice,
                            cur_slice['id_metodo'],
                            f"Abono excedente desde Factura #{id_factura}",
                            cur_slice.get('referencia') or None,
                            id_usuario
                        ))

                        if _es_metodo_efectivo(cur_slice['nombre']):
                            monto_efectivo_cxc = round(monto_efectivo_cxc + monto_aplicar_slice, 2)

                        saldo_doc_restante = round(max(0.0, saldo_doc_restante - monto_aplicar_slice), 2)
                        cur_slice['monto'] = round(max(0.0, cur_slice['monto'] - monto_aplicar_slice), 2)
                        monto_aplicado_doc = round(monto_aplicado_doc + monto_aplicar_slice, 2)
                        monto_aplicado_deuda_anterior = round(monto_aplicado_deuda_anterior + monto_aplicar_slice, 2)

                        if cur_slice['monto'] <= 0.005:
                            slice_idx += 1

                    if monto_aplicado_doc > 0:
                        nuevo_saldo_doc = saldo_doc_restante
                        fecha_v = cxc.get('Fecha_Vencimiento')
                        if isinstance(fecha_v, datetime):
                            fecha_v = fecha_v.date()
                        if nuevo_saldo_doc <= 0.01:
                            nuevo_saldo_doc = 0.0
                            nuevo_estado_doc = 'Pagada'
                        elif fecha_v and fecha_v < hoy:
                            nuevo_estado_doc = 'Vencida'
                        else:
                            nuevo_estado_doc = 'Pendiente'

                        cursor.execute("""
                            UPDATE cuentas_por_cobrar
                            SET Saldo_Pendiente = %s,
                                Estado = %s
                            WHERE ID_Movimiento = %s AND ID_Empresa = %s
                        """, (nuevo_saldo_doc, nuevo_estado_doc, cxc['ID_Movimiento'], id_empresa))

                        if cxc.get('Num_Documento'):
                            docs_abonados.append(str(cxc['Num_Documento']))

                # Si quedaba deuda heredada sin documento en CxC, amortizarla antes de generar saldo a favor
                saldo_sin_cxc_restante = saldo_sin_cxc_inicial
                while saldo_sin_cxc_restante > 0.005 and slice_idx < len(slices_exc):
                    cur_slice = slices_exc[slice_idx]
                    if cur_slice['monto'] <= 0.005:
                        slice_idx += 1
                        continue
                    aplicar_sin_cxc = round(min(saldo_sin_cxc_restante, cur_slice['monto']), 2)
                    if _es_metodo_efectivo(cur_slice['nombre']):
                        monto_efectivo_cxc = round(monto_efectivo_cxc + aplicar_sin_cxc, 2)
                    saldo_sin_cxc_restante = round(max(0.0, saldo_sin_cxc_restante - aplicar_sin_cxc), 2)
                    cur_slice['monto'] = round(max(0.0, cur_slice['monto'] - aplicar_sin_cxc), 2)
                    monto_aplicado_deuda_anterior = round(monto_aplicado_deuda_anterior + aplicar_sin_cxc, 2)
                    if cur_slice['monto'] <= 0.005:
                        slice_idx += 1

                # Cualquier remanente adicional queda como saldo a favor (anticipo)
                for rem_slice in slices_exc[slice_idx:]:
                    if rem_slice['monto'] > 0.005:
                        exceso_anticipo = round(exceso_anticipo + rem_slice['monto'], 2)
                        if _es_metodo_efectivo(rem_slice['nombre']):
                            monto_efectivo_anticipo = round(monto_efectivo_anticipo + rem_slice['monto'], 2)

                # Recalcular saldo real del cliente directamente desde cuentas_por_cobrar
                cursor.execute("""
                    SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS saldo_real
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Vencida')
                """, (id_cliente, id_empresa))
                saldo_real_row = cursor.fetchone()
                saldo_cxc_restante = float(saldo_real_row['saldo_real'] if saldo_real_row else 0)
                saldo_actual_cliente = round(saldo_cxc_restante + saldo_sin_cxc_restante, 2)

            # 8. Registrar entradas en caja (ÚNICAMENTE si hubo pago en efectivo)
            if monto_efectivo_venta > 0.005:
                descripcion_pago = f"Venta {perfil_cliente} - Factura #{id_factura} - Cliente: {nombre_cliente}"
                if saldo_pendiente > 0:
                    descripcion_pago = f"Abono inicial - {descripcion_pago}"

                if len(metodos_pago_list) > 1:
                    otros_metodos = [
                        f'{p["nombre"]}: C${p["monto"]:,.2f}'
                        for p in metodos_pago_list
                        if not _es_metodo_efectivo(p['nombre'])
                    ]
                    if otros_metodos:
                        descripcion_pago += f" (Efectivo únicamente - Otros métodos: {', '.join(otros_metodos)})"

                cursor.execute("""
                    INSERT INTO caja_movimientos (
                        Fecha, Tipo_Movimiento, Descripcion, Monto, 
                        ID_Factura, ID_Usuario, Estado, Referencia_Documento
                    )
                    VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO', %s)
                """, (
                    descripcion_pago,
                    monto_efectivo_venta,
                    id_factura,
                    id_usuario,
                    f'FAC-{id_factura:05d}'
                ))

            if monto_efectivo_cxc > 0.005:
                docs_str = f" (Docs: {', '.join(docs_abonados)})" if docs_abonados else ""
                descripcion_abono_caja = (
                    f"Abono a saldo anterior desde Factura #{id_factura} - Cliente: {nombre_cliente}{docs_str}"
                )
                cursor.execute("""
                    INSERT INTO caja_movimientos (
                        Fecha, Tipo_Movimiento, Descripcion, Monto, 
                        ID_Factura, ID_Usuario, Estado, Referencia_Documento
                    )
                    VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO', %s)
                """, (
                    descripcion_abono_caja,
                    monto_efectivo_cxc,
                    id_factura,
                    id_usuario,
                    f'FAC-{id_factura:05d}'
                ))

            if monto_efectivo_anticipo > 0.005:
                descripcion_anticipo_caja = (
                    f"Excedente a Saldo a Favor - Factura #{id_factura} - Cliente: {nombre_cliente}"
                )
                cursor.execute("""
                    INSERT INTO caja_movimientos (
                        Fecha, Tipo_Movimiento, Descripcion, Monto, 
                        ID_Factura, ID_Usuario, Estado, Referencia_Documento
                    )
                    VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO', %s)
                """, (
                    descripcion_anticipo_caja,
                    monto_efectivo_anticipo,
                    id_factura,
                    id_usuario,
                    f'FAC-{id_factura:05d}'
                ))

            nuevo_saldo_anticipos = round(max(0.0, saldo_anticipos_cliente - monto_usado_saldo_favor + exceso_anticipo), 2)

            if saldo_pendiente > 0:
                nuevo_saldo = round(saldo_actual_cliente + saldo_pendiente, 2)

                if total_pagado > 0:
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            Fecha_Ultimo_Pago = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (nuevo_saldo, nuevo_saldo_anticipos, id_factura, id_cliente, id_empresa))
                else:
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (nuevo_saldo, nuevo_saldo_anticipos, id_factura, id_cliente, id_empresa))

                cursor.execute("""
                    INSERT INTO cuentas_por_cobrar (
                        Fecha, ID_Cliente, Num_Documento, Observacion,
                        Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                        ID_Empresa, Saldo_Pendiente, ID_Factura, ID_Usuario_Creacion
                    )
                    VALUES (CURDATE(), %s, %s, %s, %s, 
                            1, %s, %s, %s, %s, %s)
                """, (
                    id_cliente,
                    f'FAC-{id_factura:05d}',
                    f"Saldo pendiente de venta {perfil_cliente} - {observacion}",
                    fecha_vencimiento,
                    saldo_pendiente,
                    id_empresa,
                    saldo_pendiente,
                    id_factura,
                    id_usuario
                ))

                try:
                    from helpers.cruce_cuentas import procesar_compensacion_vinculada
                    res_cruce = procesar_compensacion_vinculada(
                        cursor,
                        id_cliente=id_cliente,
                        id_empresa=id_empresa,
                        id_usuario=id_usuario,
                        observacion=f"Compensación automática por Factura #{id_factura}"
                    )
                    if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                        flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                except Exception:
                    logger.exception("Error en auto-compensación cruce para factura #%s", id_factura)
            else:
                # Persistir Saldo_Pendiente_Total actualizado (clave cuando el exceso amortizó CxC previas)
                if monto_aplicado_deuda_anterior > 0 or total_pagado > 0:
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            Fecha_Ultimo_Pago = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (saldo_actual_cliente, nuevo_saldo_anticipos, id_factura, id_cliente, id_empresa))
                else:
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (saldo_actual_cliente, nuevo_saldo_anticipos, id_factura, id_cliente, id_empresa))

            if es_credito == 2:
                success_msg = f'✅ Venta {perfil_cliente} creada para reparto! Factura #{id_factura} - Total: C${total_venta:,.2f}'
            elif saldo_pendiente > 0:
                success_msg = f'✅ Venta {perfil_cliente} creada! Factura #{id_factura} - Total: C${total_venta:,.2f} - Pagado: C${total_pagado:,.2f} - Saldo pendiente (crédito): C${saldo_pendiente:,.2f} - Vence: {fecha_vencimiento}'
            elif monto_aplicado_deuda_anterior > 0:
                success_msg = (
                    f'✅ Venta {perfil_cliente} completada! Factura #{id_factura} - Total: C${total_venta:,.2f} '
                    f'- Pagado: C${total_pagado:,.2f} (Abono a deuda anterior: C${monto_aplicado_deuda_anterior:,.2f})'
                )
            else:
                success_msg = f'✅ Venta {perfil_cliente} completada! Factura #{id_factura} - Total: C${total_venta:,.2f} - Pagado: C${total_pagado:,.2f}'

            flash(success_msg, 'success')

            return jsonify({
                'success': True,
                'message': success_msg,
                'id_factura': id_factura,
                'total_venta': total_venta,
                'total_pagado': total_pagado,
                'monto_efectivo': monto_efectivo,
                'abono_deuda_anterior': monto_aplicado_deuda_anterior,
                'saldo_pendiente': saldo_pendiente,
                'nuevo_saldo_cliente': nuevo_saldo if saldo_pendiente > 0 else saldo_actual_cliente,
                'nuevo_saldo_anticipos': nuevo_saldo_anticipos,
                'metodos_pago': metodos_pago_list,
                'perfil_cliente': perfil_cliente,
                'cajillas_huevos': total_cajillas_huevos,
                'separadores': separadores_totales,
                'facturas_pendientes': facturas_pendientes,
                'total_pendiente': total_pendiente,
                'fecha_vencimiento': fecha_vencimiento if saldo_pendiente > 0 else None,
                'redirect_url': url_for('admin.admin_generar_ticket', id_factura=id_factura)
            })

    except ValueError as ve:
        error_msg = str(ve)
        if es_ajax:
            return jsonify({'success': False, 'error': error_msg}), 400
        flash(error_msg, 'danger')
        return redirect(url_for('admin.admin_crear_venta'))
    except Exception:
        logger.exception("Error interno al procesar nueva venta")
        if es_ajax:
            return jsonify({'success': False, 'error': 'Error interno al procesar la venta'}), 500
        flash('Error interno al procesar la venta', 'danger')
        return redirect(url_for('admin.admin_crear_venta'))


@admin_bp.route('/admin/ventas/ticket/<int:id_factura>')
@admin_or_bodega_required
def admin_generar_ticket(id_factura):
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener datos de la factura filtrada por empresa
            tiene_columna_descuento = _asegurar_columna_descuento_facturacion(cursor)
            campo_descuento = "COALESCE(f.Descuento, 0) as Descuento," if tiene_columna_descuento else "0 as Descuento,"
            cursor.execute(f"""
                SELECT 
                    f.ID_Factura,
                    f.Fecha,
                    f.Observacion,
                    f.Credito_Contado,
                    f.ID_Usuario_Creacion,
                    f.metodos_pago,
                    f.Saldo_Anterior_Cliente,
                    {campo_descuento}
                    c.ID_Cliente,
                    c.Nombre as Cliente,
                    c.RUC_CEDULA as RUC_Cliente,
                    c.Telefono as Telefono_Cliente,
                    c.Direccion as Direccion_Cliente,
                    c.perfil_cliente,
                    c.Saldo_Pendiente_Total,
                    r.Nombre_Ruta,
                    u.NombreUsuario as Usuario,
                    e.ID_Empresa,
                    COALESCE(e.Nombre_Empresa, 'MI EMPRESA') as Nombre_Empresa,
                    COALESCE(e.RUC, 'RUC NO CONFIGURADO') as RUC_Empresa,
                    COALESCE(e.Direccion, '') as Direccion_Empresa,
                    COALESCE(e.Telefono, '') as Telefono_Empresa,
                    CASE 
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
                        WHEN f.Credito_Contado = 2 THEN 'REPARTO'
                        ELSE 'CONTADO'
                    END as Tipo_Venta_Formateado
                FROM facturacion f
                LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN empresa e ON f.ID_Empresa = e.ID_Empresa
                WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
            """, (id_factura, id_empresa))
            factura = cursor.fetchone()
            
            if not factura:
                flash('Factura no encontrada', 'danger')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            # Obtener detalles de la factura
            cursor.execute("""
                SELECT 
                    df.ID_Detalle,
                    df.Cantidad,
                    df.Costo as Precio,
                    df.Total as Subtotal,
                    p.ID_Producto,
                    COALESCE(p.COD_Producto, 'N/A') as COD_Producto,
                    COALESCE(p.Descripcion, 'PRODUCTO ELIMINADO') as Producto,
                    cat.Descripcion as Categoria
                FROM detalle_facturacion df
                LEFT JOIN productos p ON df.ID_Producto = p.ID_Producto
                LEFT JOIN categorias_producto cat ON p.ID_Categoria = cat.ID_Categoria
                WHERE df.ID_Factura = %s
                ORDER BY df.ID_Detalle
            """, (id_factura,))
            detalles = cursor.fetchall()
            
            if not detalles:
                flash('La factura no tiene detalles de productos', 'danger')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            subtotal_productos = sum(float(detalle['Subtotal'] or 0) for detalle in detalles)
            descuento = float(factura.get('Descuento') or 0)
            if descuento > subtotal_productos:
                descuento = subtotal_productos
            total_venta_actual = max(0.0, subtotal_productos - descuento)
            
            for detalle in detalles:
                detalle['Es_Bonificacion'] = float(detalle.get('Precio') or 0) <= 0
            
            abono_cliente = 0.0
            concepto_abono = ''
            fecha_abono = ''
            
            if factura['Credito_Contado'] == 0:  # CONTADO
                if factura['metodos_pago']:
                    try:
                        metodos_pago_tmp = json.loads(factura['metodos_pago'])
                        abono_cliente = sum(float(p.get('monto', 0)) for p in metodos_pago_tmp)
                        concepto_abono = "Pago realizado en efectivo/transferencia"
                        fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                    except Exception:
                        abono_cliente = total_venta_actual
                        concepto_abono = "Pago en efectivo"
                        fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                else:
                    abono_cliente = total_venta_actual
                    concepto_abono = "Pago en efectivo"
                    fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
            elif factura['Credito_Contado'] == 2:  # REPARTO
                abono_cliente = 0.0
                concepto_abono = "En reparto - pendiente de confirmación de entrega"
                fecha_abono = ''
            else:  # CRÉDITO
                if factura['metodos_pago']:
                    try:
                        metodos_pago_tmp = json.loads(factura['metodos_pago'])
                        abono_cliente = sum(float(p.get('monto', 0)) for p in metodos_pago_tmp)
                        if abono_cliente > 0:
                            nombres_mp = ', '.join(
                                sorted({str(p.get('nombre') or 'Pago') for p in metodos_pago_tmp if float(p.get('monto', 0)) > 0})
                            )
                            concepto_abono = f"Abono registrado ({nombres_mp})"
                            fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                    except Exception:
                        abono_cliente = 0.0

                if abono_cliente <= 0:
                    cursor.execute("""
                        SELECT COALESCE(SUM(Monto), 0) as Total_Abonado
                        FROM caja_movimientos
                        WHERE ID_Factura = %s 
                        AND Tipo_Movimiento = 'ENTRADA'
                        AND Estado = 'ACTIVO'
                    """, (id_factura,))
                    abono_result = cursor.fetchone()
                    abono_cliente = float(abono_result['Total_Abonado'] if abono_result else 0)
                    if abono_cliente > 0:
                        concepto_abono = "Abono registrado en caja"
                        fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                    else:
                        concepto_abono = "Venta a crédito - pendiente de pago"
                        fecha_abono = ''
            
            saldo_anterior = float(factura['Saldo_Anterior_Cliente'] or 0)
            if factura['Credito_Contado'] == 2:
                # En reparto aún no se ha liquidado como crédito ni cobrado
                nuevo_saldo_cliente = saldo_anterior
                saldo_total = saldo_anterior + total_venta_actual
            else:
                nuevo_saldo_cliente = max(0.0, round(saldo_anterior + total_venta_actual - abono_cliente, 2))
                saldo_total = saldo_anterior + total_venta_actual
            
            cursor.execute("""
                SELECT 
                    cxc.Num_Documento,
                    cxc.Saldo_Pendiente,
                    cxc.Monto_Movimiento as Monto_Original,
                    cxc.Fecha_Vencimiento,
                    cxc.Estado,
                    DATE_FORMAT(cxc.Fecha_Vencimiento, '%d/%m/%Y') as Fecha_Vencimiento_Formateada
                FROM cuentas_por_cobrar cxc
                WHERE cxc.ID_Cliente = %s
                AND cxc.ID_Empresa = %s
                AND cxc.Estado IN ('Pendiente', 'Vencida')
                AND cxc.Saldo_Pendiente > 0
                ORDER BY 
                    CASE WHEN cxc.Fecha_Vencimiento < CURDATE() THEN 0 ELSE 1 END,
                    cxc.Fecha_Vencimiento ASC
            """, (factura['ID_Cliente'], id_empresa))
            facturas_pendientes = cursor.fetchall()
            
            venta_realizada_formateada = f"C$ {total_venta_actual:,.2f}"
            saldo_anterior_formateado = f"C$ {saldo_anterior:,.2f}"
            abono_cliente_formateado = f"C$ {abono_cliente:,.2f}" if abono_cliente > 0 else ""
            nuevo_saldo_pendiente_formateado = f"C$ {nuevo_saldo_cliente:,.2f}"
            
            metodos_pago = []
            total_pagado = 0.0
            
            if factura['metodos_pago']:
                try:
                    metodos_pago = json.loads(factura['metodos_pago'])
                    total_pagado = sum(float(p.get('monto', 0)) for p in metodos_pago)
                except Exception:
                    metodos_pago = []
                    total_pagado = 0.0
            
            if factura['Credito_Contado'] == 0 and not metodos_pago:
                metodos_pago = [{
                    'nombre': 'Efectivo',
                    'monto': total_venta_actual,
                    'referencia': ''
                }]
                total_pagado = total_venta_actual
            
            for detalle in detalles:
                cantidad = float(detalle['Cantidad'])
                if cantidad.is_integer():
                    detalle['Cantidad_Formateada'] = f"{int(cantidad)}"
                else:
                    detalle['Cantidad_Formateada'] = f"{cantidad:,.2f}"
                detalle['Precio_Formateado'] = f"C$ {float(detalle['Precio']):,.2f}"
                detalle['Subtotal_Formateado'] = f"C$ {float(detalle['Subtotal']):,.2f}"
            
            hora_emision = datetime.now()
            
            cuenta_cobrar = None
            if factura['Credito_Contado'] == 1:
                cursor.execute("""
                    SELECT 
                        Saldo_Pendiente,
                        Fecha_Vencimiento,
                        Num_Documento
                    FROM cuentas_por_cobrar
                    WHERE ID_Factura = %s
                    AND ID_Empresa = %s
                    AND Estado IN ('Pendiente', 'Vencida')
                    LIMIT 1
                """, (id_factura, id_empresa))
                cuenta_cobrar = cursor.fetchone()
            
            ticket_data = {
                'id_factura': factura['ID_Factura'],
                'fecha': factura['Fecha'],
                'hora_emision': hora_emision,
                'cliente': factura['Cliente'] or 'Consumidor Final',
                'ruc_cliente': factura['RUC_Cliente'] or 'Consumidor Final',
                'ruta': factura['Nombre_Ruta'] or 'N/A',
                'cliente_detalles': {
                    'telefono': factura['Telefono_Cliente'],
                    'direccion': factura['Direccion_Cliente']
                },
                'perfil_cliente': factura.get('perfil_cliente', 'No definido'),
                'tipo_venta': factura['Tipo_Venta_Formateado'],
                'observacion': factura['Observacion'],
                'usuario': factura['Usuario'] or 'Usuario No Especificado',
                'detalles': detalles,
                'subtotal_sin_descuento': subtotal_productos,
                'subtotal_formateado': f"C$ {subtotal_productos:,.2f}",
                'descuento': descuento,
                'descuento_formateado': f"C$ {descuento:,.2f}",
                'total': total_venta_actual,
                'total_formateado': f"C$ {total_venta_actual:,.2f}",
                'total_pagado': total_pagado,
                'saldo_pendiente': nuevo_saldo_cliente,
                'metodos_pago': metodos_pago,
                'empresa': {
                    'nombre': factura['Nombre_Empresa'],
                    'ruc': factura['RUC_Empresa'],
                    'direccion': factura['Direccion_Empresa'],
                    'telefono': factura['Telefono_Empresa']
                },
                'es_credito': factura['Credito_Contado'] == 1,
                'es_reparto': factura['Credito_Contado'] == 2,
                'credito_contado': factura['Credito_Contado'],
                'cuenta_cobrar': cuenta_cobrar,
                'facturas_pendientes': facturas_pendientes
            }
            
            cursor.execute("SELECT valor FROM config_sistema WHERE llave = 'ticket_reparto_firma' LIMIT 1")
            row_reparto_cfg = cursor.fetchone()
            mostrar_firma_reparto = (row_reparto_cfg['valor'] == '1') if row_reparto_cfg else True

            return render_template('admin/ventas/ticket_venta.html', 
                                 ticket=ticket_data,
                                 venta_realizada_formateada=venta_realizada_formateada,
                                 saldo_anterior=saldo_anterior,
                                 saldo_anterior_formateado=saldo_anterior_formateado,
                                 saldo_total=saldo_total,
                                 abono_cliente=abono_cliente,
                                 abono_cliente_formateado=abono_cliente_formateado,
                                 nuevo_saldo_pendiente=nuevo_saldo_cliente,
                                 nuevo_saldo_pendiente_formateado=nuevo_saldo_pendiente_formateado,
                                 concepto_abono=concepto_abono,
                                 fecha_abono=fecha_abono,
                                 facturas_pendientes=facturas_pendientes,
                                 mostrar_firma_reparto=mostrar_firma_reparto)
                             
    except Exception:
        logger.exception("Error al generar ticket para factura %s", id_factura)
        flash('Error interno al generar ticket', 'danger')
        return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/admin/ventas/detalles/<int:id_factura>', methods=['GET'])
@admin_or_bodega_required
@bitacora_decorator("DETALLES_VENTA")
def admin_detalles_venta(id_factura):
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            # 1. Obtener información general de la factura - INCLUYENDO MÉTODOS DE PAGO Y DESCUENTO
            tiene_columna_descuento = _asegurar_columna_descuento_facturacion(cursor)
            campo_descuento = "COALESCE(f.Descuento, 0) as Descuento," if tiene_columna_descuento else "0 as Descuento,"
            cursor.execute(f"""
                SELECT 
                    f.ID_Factura,
                    DATE_FORMAT(f.Fecha, '%d/%m/%Y') as Fecha_Formateada, 
                    f.Fecha as Fecha_Original,
                    f.Observacion,
                    f.ID_Usuario_Creacion,
                    f.Credito_Contado,
                    f.Estado as Estado_Factura,
                    f.ID_Empresa,
                    f.metodos_pago,
                    {campo_descuento}
                    c.ID_Cliente,
                    c.Nombre as Cliente,
                    c.RUC_CEDULA as RUC_Cliente,
                    c.Direccion as Direccion_Cliente,
                    c.Telefono as Telefono_Cliente,
                    u.NombreUsuario as Usuario_Creacion,
                    mi.ID_Movimiento,
                    mi.Estado as Estado_Movimiento,
                    mi.ID_Bodega,
                    COALESCE(b.Nombre, 'BODEGA PRINCIPAL') as Bodega,
                    e.Nombre_Empresa,
                    e.RUC as RUC_Empresa,
                    e.Direccion as Direccion_Empresa,
                    e.Telefono as Telefono_Empresa,
                    -- Formatear tipo de venta
                    CASE 
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
                        WHEN f.Credito_Contado = 2 THEN 'REPARTO'
                        ELSE 'CONTADO'
                    END as Tipo_Venta_Formateado,
                    f.Credito_Contado as Tipo_Venta_Numerico,
                    f.Estado as Estado_Factura,
                    UPPER(f.Estado) as Estado_Factura_Formateado,
                    CASE 
                        WHEN f.Estado = 'Activa' THEN 1
                        ELSE 0
                    END as Estado_Factura_Numerico,
                    COALESCE(mi.Estado, 'NO APLICA') as Estado_Movimiento_Formateado,
                    CASE 
                        WHEN mi.Estado = 'Activa' THEN 'ACTIVO'
                        WHEN mi.Estado = 'Anulada' THEN 'ANULADO'
                        ELSE 'NO APLICA'
                    END as Estado_Movimiento_Mayusculas,
                    CASE 
                        WHEN mi.Estado = 'Activa' THEN 1
                        WHEN mi.Estado = 'Anulada' THEN 0
                        ELSE -1
                    END as Estado_Movimiento_Numerico,
                    -- Calcular total de la factura
                    COALESCE((SELECT SUM(Total) FROM detalle_facturacion WHERE ID_Factura = f.ID_Factura), 0) as Total_Factura,
                    -- Obtener tipo de movimiento si existe
                    cm.Descripcion as Tipo_Movimiento
                FROM facturacion f
                LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN empresa e ON f.ID_Empresa = e.ID_Empresa
                LEFT JOIN movimientos_inventario mi ON mi.ID_Factura_Venta = f.ID_Factura
                LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE f.ID_Factura = %s 
                  AND f.ID_Empresa = %s
                LIMIT 1
            """, (id_factura, id_empresa))
            
            factura = cursor.fetchone()
            
            if not factura:
                flash('Factura no encontrada o no pertenece a su empresa', 'danger')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            # 2. PROCESAR MÉTODOS DE PAGO
            metodos_pago = []
            total_pagado = 0
            
            if factura['metodos_pago']:
                try:
                    metodos_pago = json.loads(factura['metodos_pago'])
                    total_pagado = sum(float(p['monto']) for p in metodos_pago)
                except (json.JSONDecodeError, KeyError, ValueError) as e:
                    logger.warning("Error al decodificar métodos de pago en factura %s: %s", id_factura, e)
                    metodos_pago = []
                    total_pagado = 0
            
            subtotal_productos = float(factura['Total_Factura'] or 0)
            descuento = float(factura.get('Descuento') or 0)
            if descuento > subtotal_productos:
                descuento = subtotal_productos
            total_venta = max(0.0, subtotal_productos - descuento)

            # Si es contado pero no hay métodos registrados, mostrar como efectivo completo
            if factura['Credito_Contado'] == 0 and not metodos_pago:
                metodos_pago = [{
                    'nombre': 'Efectivo',
                    'monto': total_venta,
                    'referencia': ''
                }]
                total_pagado = total_venta

            # Calcular saldo pendiente
            saldo_pendiente = total_venta - total_pagado if factura['Credito_Contado'] == 1 else 0
            
            # 3. Obtener detalles de los productos vendidos
            cursor.execute("""
            SELECT 
                df.ID_Detalle,
                df.ID_Producto,
                p.COD_Producto,
                p.Descripcion as Producto,
                df.Cantidad,
                df.Costo as Precio_Unitario,
                df.Total as Subtotal,
                cat.Descripcion as Categoria,
                COALESCE(
                    (SELECT Descripcion 
                     FROM unidades_medida um 
                     WHERE um.ID_Unidad = p.Unidad_Medida
                     LIMIT 1),
                    'UNIDAD'
                ) as Unidad_Medida,
                COALESCE(
                    (SELECT Existencias 
                     FROM inventario_bodega ib
                     WHERE ib.ID_Producto = p.ID_Producto 
                       AND ib.ID_Bodega = COALESCE(%s, 1)
                     LIMIT 1),
                    0
                ) as Existencia_Actual,
                COALESCE(
                    (SELECT dmi.Cantidad 
                     FROM detalle_movimientos_inventario dmi
                     WHERE dmi.ID_Producto = p.ID_Producto
                       AND dmi.ID_Movimiento = %s
                     LIMIT 1),
                    df.Cantidad
                ) as Cantidad_Movimiento
            FROM detalle_facturacion df
            INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
            LEFT JOIN categorias_producto cat ON p.ID_Categoria = cat.ID_Categoria
            WHERE df.ID_Factura = %s
            ORDER BY df.ID_Detalle
            """, (factura.get('ID_Bodega', 1), factura.get('ID_Movimiento', 0), id_factura))
            
            detalles = cursor.fetchall()
            
            # 4. Calcular totales
            total_productos = len(detalles)
            
            # 5. Verificar si tiene crédito pendiente
            cursor.execute("""
                SELECT 
                    COUNT(*) as Tiene_Credito_Pendiente,
                    COALESCE(SUM(Saldo_Pendiente), 0) as Saldo_Pendiente_Total,
                    GROUP_CONCAT(Num_Documento SEPARATOR ', ') as Documentos_Credito,
                    MAX(Fecha_Vencimiento) as Fecha_Vencimiento_Max
                FROM cuentas_por_cobrar 
                WHERE ID_Factura = %s
                  AND ID_Empresa = %s
                  AND Saldo_Pendiente > 0
                  AND Estado IN ('Pendiente', 'Vencida')
            """, (id_factura, id_empresa))
            
            credito_info = cursor.fetchone()
            tiene_credito_pendiente = credito_info['Tiene_Credito_Pendiente'] > 0
            
            # 6. Obtener historial de pagos si es crédito (CORREGIDO)
            pagos = []
            if tiene_credito_pendiente:
                try:
                    cursor.execute("""
                        SELECT 
                            DATE_FORMAT(pc.Fecha, '%d/%m/%Y %H:%i') as Fecha_Pago_Formateada,
                            pc.Fecha as Fecha_Original,
                            pc.Monto as Monto_Pago,
                            pc.Comentarios as Observacion,
                            COALESCE(mp.Nombre, CONCAT('Método ', pc.ID_MetodoPago)) as Forma_Pago,
                            pc.Detalles_Metodo as Numero_Comprobante,
                            pc.ID_MetodoPago
                        FROM pagos_cuentascobrar pc
                        LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
                        WHERE pc.ID_Movimiento IN (
                            SELECT ID_Movimiento 
                            FROM cuentas_por_cobrar 
                            WHERE ID_Factura = %s
                              AND ID_Empresa = %s
                              AND Estado IN ('Pendiente', 'Vencida')
                        )
                        ORDER BY pc.Fecha DESC
                    """, (id_factura, id_empresa))
                    pagos = cursor.fetchall()
                except Exception:
                    logger.exception("Error al obtener pagos de factura %s", id_factura)
                    pagos = []
            
            # 7. Obtener datos del movimiento de inventario (si existe)
            movimiento_info = None
            if factura.get('ID_Movimiento'):
                cursor.execute("""
                    SELECT 
                        mi.ID_Movimiento,
                        DATE_FORMAT(mi.Fecha, '%d/%m/%Y') as Fecha_Formateada,
                        mi.Fecha,
                        mi.Observacion,
                        mi.ID_Usuario_Creacion,
                        mi.Estado,
                        mi.ID_Bodega,
                        DATE_FORMAT(mi.Fecha, '%d/%m/%Y %H:%i') as Fecha_Completa,
                        cm.Descripcion as Tipo_Movimiento,
                        b.Nombre as Nombre_Bodega,
                        u.NombreUsuario as Usuario_Creacion
                    FROM movimientos_inventario mi
                    LEFT JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                    LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                    LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                    WHERE mi.ID_Movimiento = %s
                """, (factura['ID_Movimiento'],))
                movimiento_info = cursor.fetchone()
            
            # DEBUG: Imprimir información para verificar
            
            return render_template('admin/ventas/detalle_venta.html',
                                 factura=factura,
                                 detalles=detalles,
                                 movimiento_info=movimiento_info,
                                 total_productos=total_productos,
                                 subtotal_productos=subtotal_productos,
                                 descuento=descuento,
                                 total_venta=total_venta,
                                 total_pagado=total_pagado,
                                 saldo_pendiente=saldo_pendiente,
                                 metodos_pago=metodos_pago,
                                 tiene_credito_pendiente=tiene_credito_pendiente,
                                 credito_info=credito_info,
                                 pagos=pagos,
                                 hoy=datetime.now())
                                 
    except Exception:
        logger.exception("Error al cargar detalles de la venta %s", id_factura)
        flash('Error interno al cargar detalles de la venta', 'danger')
        return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/ventas/anular/<int:id_factura>', methods=['POST'])
@admin_required
@bitacora_decorator("ANULAR_VENTA")
def admin_anular_venta(id_factura):
    """Wrapper POST que delega la anulación de factura local a la lógica unificada."""
    data = request.get_json(silent=True) or request.form or {}
    motivo = (data.get('motivo') or data.get('motivo_anulacion') or 'Anulación desde detalle de venta').strip()
    if len(motivo) < 10:
        motivo = f"{motivo} - Anulación registrada por administrador"
    return _ejecutar_anulacion_factura(id_factura=id_factura, tipo='local', motivo=motivo)


@admin_bp.route('/admin/facturas/ventas', methods=['GET'])
@admin_required
@bitacora_decorator("FACTURAS_VENTAS")
def admin_facturas_ventas():
    try:
        empresa_id = get_empresa_id()
        # Obtener parámetros de filtro
        vista = request.args.get('vista', 'general')  # general, vendedores, detalle_vendedor, detalle_factura
        filtro_default = 'hoy' if vista == 'vendedores' else 'mes'
        filtro = request.args.get('filtro', filtro_default)
        filtro_asignacion = request.args.get('filtro_asignacion', 'dia' if vista == 'vendedores' else 'todas')  # 'dia', 'activas', 'todas'
        id_ruta_filtro = request.args.get('id_ruta', '')
        id_vendedor_filtro = request.args.get('id_vendedor_filtro', '')
        fecha_inicio = request.args.get('fecha_inicio', '')
        fecha_fin = request.args.get('fecha_fin', '')
        id_vendedor = request.args.get('id_vendedor', '')
        estado_factura = request.args.get('estado', 'todas')  # todas, activas, anuladas
        
        with get_db_cursor(commit=False) as cursor:
            # Rutas y vendedores activos de la empresa para los filtros
            cursor.execute(
                "SELECT ID_Ruta, Nombre_Ruta FROM rutas WHERE Estado = 'Activa' AND ID_Empresa = %s ORDER BY Nombre_Ruta",
                (empresa_id,)
            )
            rutas_disponibles = cursor.fetchall()
            
            cursor.execute("""
                SELECT ID_Usuario, NombreUsuario 
                FROM usuarios 
                WHERE ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1) 
                  AND Estado = 'Activo'
                  AND ID_Empresa = %s
                ORDER BY NombreUsuario
            """, (empresa_id,))
            lista_vendedores = cursor.fetchall()

            # Construir condición WHERE según el filtro de fechas
            where_condition_ruta = ""
            where_condition_local = ""
            params = []
            
            if filtro == 'hoy':
                where_condition_ruta = "AND fr.Fecha = CURDATE()"
                where_condition_local = "AND f.Fecha = CURDATE()"
            elif filtro == 'ayer':
                where_condition_ruta = "AND fr.Fecha = DATE_SUB(CURDATE(), INTERVAL 1 DAY)"
                where_condition_local = "AND f.Fecha = DATE_SUB(CURDATE(), INTERVAL 1 DAY)"
            elif filtro == 'semana':
                where_condition_ruta = "AND fr.Fecha >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)"
                where_condition_local = "AND f.Fecha >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)"
            elif filtro == 'mes':
                where_condition_ruta = "AND fr.Fecha BETWEEN DATE_FORMAT(CURDATE(), '%Y-%m-01') AND LAST_DAY(CURDATE())"
                where_condition_local = "AND f.Fecha BETWEEN DATE_FORMAT(CURDATE(), '%Y-%m-01') AND LAST_DAY(CURDATE())"
            elif filtro == 'todas':
                where_condition_ruta = ""
                where_condition_local = ""
            elif filtro == 'rango' and fecha_inicio and fecha_fin:
                where_condition_ruta = "AND fr.Fecha BETWEEN %s AND %s"
                where_condition_local = "AND f.Fecha BETWEEN %s AND %s"
                params = [fecha_inicio, fecha_fin]
            
            # ============ VISTA GENERAL ============
            if vista == 'general':
                # 1. Consulta para ventas de RUTA (netas de descuento por factura)
                query_rutas = f"""
                    SELECT 
                        'RUTA' AS tipo,
                        r.Nombre_Ruta AS entidad,
                        r.ID_Ruta,
                        COALESCE(
                            (SELECT u.NombreUsuario 
                             FROM asignacion_vendedores av2 
                             INNER JOIN usuarios u ON av2.ID_Usuario = u.ID_Usuario
                             WHERE av2.ID_Ruta = r.ID_Ruta AND av2.ID_Empresa = %s
                             ORDER BY av2.Fecha_Asignacion DESC 
                             LIMIT 1),
                            'Sin asignar'
                        ) AS vendedor,
                        COALESCE(
                            (SELECT u.ID_Usuario 
                             FROM asignacion_vendedores av2 
                             INNER JOIN usuarios u ON av2.ID_Usuario = u.ID_Usuario
                             WHERE av2.ID_Ruta = r.ID_Ruta AND av2.ID_Empresa = %s
                             ORDER BY av2.Fecha_Asignacion DESC 
                             LIMIT 1),
                            NULL
                        ) AS id_vendedor,
                        r.Estado AS estado_ruta,
                        COUNT(fr_agg.ID_FacturaRuta) AS total_facturas,
                        COALESCE(SUM(CASE WHEN fr_agg.Estado = 'Activa' THEN fr_agg.Neto ELSE 0 END), 0) AS total_vendido,
                        COALESCE(SUM(CASE WHEN fr_agg.Estado = 'Anulada' THEN 1 ELSE 0 END), 0) AS facturas_anuladas,
                        MAX(fr_agg.Fecha) AS ultima_fecha
                    FROM rutas r
                    LEFT JOIN (
                        SELECT
                            av.ID_Ruta,
                            fr.ID_FacturaRuta,
                            fr.Estado,
                            fr.Fecha,
                            GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                        FROM asignacion_vendedores av
                        INNER JOIN facturacion_ruta fr ON av.ID_Asignacion = fr.ID_Asignacion
                        LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                        WHERE fr.ID_Empresa = %s
                          {where_condition_ruta}
                        GROUP BY av.ID_Ruta, fr.ID_FacturaRuta, fr.Estado, fr.Fecha, fr.Descuento
                    ) fr_agg ON r.ID_Ruta = fr_agg.ID_Ruta
                    WHERE r.ID_Empresa = %s
                    GROUP BY r.ID_Ruta, r.Nombre_Ruta, r.Estado
                    ORDER BY total_vendido DESC
                """
                
                # 2. Consulta para ventas de LOCAL (netas de descuento por factura)
                query_local = f"""
                    SELECT 
                        'LOCAL' AS tipo,
                        'Local General' AS entidad,
                        NULL AS ID_Ruta,
                        f_agg.vendedor,
                        f_agg.id_vendedor,
                        'Activo' AS estado_ruta,
                        COUNT(f_agg.ID_Factura) AS total_facturas,
                        COALESCE(SUM(f_agg.Neto), 0) AS total_vendido,
                        COALESCE(SUM(CASE WHEN f_agg.Estado = 'Anulada' THEN 1 ELSE 0 END), 0) AS facturas_anuladas,
                        MAX(f_agg.Fecha) AS ultima_fecha
                    FROM (
                        SELECT
                            f.ID_Factura,
                            f.Estado,
                            f.Fecha,
                            u.NombreUsuario AS vendedor,
                            u.ID_Usuario AS id_vendedor,
                            GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                        FROM facturacion f
                        INNER JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                        LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                        WHERE f.Estado = 'Activa'
                          AND f.ID_Empresa = %s
                          {where_condition_local}
                        GROUP BY f.ID_Factura, f.Estado, f.Fecha, f.Descuento, u.NombreUsuario, u.ID_Usuario
                    ) f_agg
                    GROUP BY f_agg.id_vendedor, f_agg.vendedor
                    ORDER BY total_vendido DESC
                """
                
                # 3. Consulta para evolución de ventas (por día, neto de descuento)
                query_evolucion_ruta = f"""
                    SELECT sub.Fecha, COALESCE(SUM(sub.Neto), 0) AS total_dia
                    FROM (
                        SELECT
                            fr.ID_FacturaRuta,
                            fr.Fecha,
                            GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                        FROM facturacion_ruta fr
                        INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                        WHERE fr.Estado = 'Activa'
                          AND fr.ID_Empresa = %s
                          {where_condition_ruta}
                        GROUP BY fr.ID_FacturaRuta, fr.Fecha, fr.Descuento
                    ) sub
                    GROUP BY sub.Fecha
                    ORDER BY sub.Fecha
                """
                
                query_evolucion_local = f"""
                    SELECT sub.Fecha, COALESCE(SUM(sub.Neto), 0) AS total_dia
                    FROM (
                        SELECT
                            f.ID_Factura,
                            f.Fecha,
                            GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                        FROM facturacion f
                        INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                        WHERE f.Estado = 'Activa'
                          AND f.ID_Empresa = %s
                          {where_condition_local}
                        GROUP BY f.ID_Factura, f.Fecha, f.Descuento
                    ) sub
                    GROUP BY sub.Fecha
                    ORDER BY sub.Fecha
                """
                
                # 4. Top 5 vendedores (neto de descuento)
                query_top_vendedores = f"""
                    (SELECT 
                        sub_r.vendedor,
                        sub_r.id_vendedor,
                        COALESCE(SUM(sub_r.Neto), 0) AS total_vendido,
                        'RUTA' AS origen
                    FROM (
                        SELECT
                            fr.ID_FacturaRuta,
                            u.NombreUsuario AS vendedor,
                            u.ID_Usuario AS id_vendedor,
                            GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                        FROM facturacion_ruta fr
                        INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                        INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                        INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                        WHERE fr.Estado = 'Activa'
                          AND fr.ID_Empresa = %s
                          {where_condition_ruta}
                        GROUP BY fr.ID_FacturaRuta, fr.Descuento, u.ID_Usuario, u.NombreUsuario
                    ) sub_r
                    GROUP BY sub_r.id_vendedor, sub_r.vendedor)
                    
                    UNION ALL
                    
                    (SELECT 
                        sub_l.vendedor,
                        sub_l.id_vendedor,
                        COALESCE(SUM(sub_l.Neto), 0) AS total_vendido,
                        'LOCAL' AS origen
                    FROM (
                        SELECT
                            f.ID_Factura,
                            u.NombreUsuario AS vendedor,
                            u.ID_Usuario AS id_vendedor,
                            GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                        FROM facturacion f
                        INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                        INNER JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                        WHERE f.Estado = 'Activa'
                          AND f.ID_Empresa = %s
                          {where_condition_local}
                        GROUP BY f.ID_Factura, f.Descuento, u.ID_Usuario, u.NombreUsuario
                    ) sub_l
                    GROUP BY sub_l.id_vendedor, sub_l.vendedor)
                    
                    ORDER BY total_vendido DESC
                    LIMIT 5
                """
                
                # Ejecutar consultas con parámetros alineados exactamente al orden de %s
                cursor.execute(query_rutas, [empresa_id, empresa_id, empresa_id] + params + [empresa_id])
                ventas_rutas = cursor.fetchall()
                
                cursor.execute(query_local, [empresa_id] + params)
                ventas_local = cursor.fetchall()
                
                cursor.execute(query_evolucion_ruta, [empresa_id] + params)
                evolucion_ruta = cursor.fetchall()
                
                cursor.execute(query_evolucion_local, [empresa_id] + params)
                evolucion_local = cursor.fetchall()
                
                cursor.execute(query_top_vendedores, [empresa_id] + params + [empresa_id] + params)
                top_vendedores = cursor.fetchall()
                
                ventas = list(ventas_rutas) + list(ventas_local)
                
                total_facturas = float(sum(v.get('total_facturas') or 0 for v in ventas) or 0)
                total_vendido = float(sum(v.get('total_vendido') or 0 for v in ventas) or 0)
                total_rutas = float(sum(v.get('total_vendido') or 0 for v in ventas if v.get('tipo') == 'RUTA') or 0)
                total_local = float(sum(v.get('total_vendido') or 0 for v in ventas if v.get('tipo') == 'LOCAL') or 0)
                total_anuladas = float(sum(v.get('facturas_anuladas') or 0 for v in ventas) or 0)

                fechas = sorted(set([e['Fecha'] for e in evolucion_ruta] + [e['Fecha'] for e in evolucion_local]))
                datos_ruta = []
                datos_local = []

                for fecha in fechas:
                    ruta_valor = next((e['total_dia'] if e['total_dia'] is not None else 0 for e in evolucion_ruta if e['Fecha'] == fecha), 0)
                    local_valor = next((e['total_dia'] if e['total_dia'] is not None else 0 for e in evolucion_local if e['Fecha'] == fecha), 0)
                    datos_ruta.append(float(ruta_valor or 0))
                    datos_local.append(float(local_valor or 0))

                torta_data = [float(total_rutas or 0), float(total_local or 0)]

                return render_template(
                    'admin/ventas/facturas_ventas.html',
                    vista_actual='general',
                    ventas=ventas,
                    ventas_local=ventas_local,
                    total_facturas=total_facturas,
                    total_vendido=total_vendido,
                    total_rutas=total_rutas,
                    total_local=total_local,
                    total_anuladas=total_anuladas,
                    filtro_actual=filtro,
                    filtro_asignacion=filtro_asignacion,
                    id_ruta_filtro=id_ruta_filtro,
                    id_vendedor_filtro=id_vendedor_filtro,
                    rutas_disponibles=rutas_disponibles,
                    lista_vendedores=lista_vendedores,
                    fecha_inicio=fecha_inicio,
                    fecha_fin=fecha_fin,
                    fechas_grafico=[f.strftime('%Y-%m-%d') if hasattr(f, 'strftime') else str(f) for f in fechas],
                    datos_ruta_grafico=datos_ruta,
                    datos_local_grafico=datos_local,
                    torta_data=torta_data,
                    top_vendedores=top_vendedores
                )
            
            # ============ VISTA VENDEDORES ASIGNADOS ============
            elif vista == 'vendedores':
                asignacion_cond = ""
                asignacion_params = []
                
                if filtro_asignacion == 'dia':
                    asignacion_cond += " AND (av.Fecha_Asignacion = CURDATE() OR (av.Fecha_Asignacion <= CURDATE() AND (av.Fecha_Finalizacion >= CURDATE() OR av.Fecha_Finalizacion IS NULL) AND av.Estado = 'Activa'))"
                elif filtro_asignacion == 'activas':
                    asignacion_cond += " AND av.Estado = 'Activa'"
                
                if id_ruta_filtro:
                    asignacion_cond += " AND av.ID_Ruta = %s"
                    asignacion_params.append(id_ruta_filtro)
                
                if id_vendedor_filtro:
                    asignacion_cond += " AND av.ID_Usuario = %s"
                    asignacion_params.append(id_vendedor_filtro)

                where_condition_ruta_formatted = where_condition_ruta + " " if where_condition_ruta else ""
                where_condition_local_formatted = where_condition_local + " " if where_condition_local else ""
                
                # 1. Vendedores de RUTA con sus asignaciones (neto de descuentos y orden exacto de params)
                query_vendedores_ruta = f"""
                    SELECT 
                        'RUTA' AS tipo_vendedor,
                        u.ID_Usuario,
                        u.NombreUsuario AS vendedor,
                        r.Nombre_Ruta AS ruta_asignada,
                        av.ID_Asignacion,
                        av.Fecha_Asignacion,
                        av.Fecha_Finalizacion,
                        av.Estado AS estado_asignacion,
                        (CASE 
                            WHEN av.Fecha_Asignacion = CURDATE() THEN 1 
                            WHEN (av.Fecha_Asignacion <= CURDATE() AND (av.Fecha_Finalizacion >= CURDATE() OR av.Fecha_Finalizacion IS NULL) AND av.Estado = 'Activa') THEN 1 
                            ELSE 0 
                        END) AS es_hoy,
                        av.Hora_Inicio,
                        av.Hora_Fin,
                        v.Placa AS vehiculo_placa,
                        v.Marca AS vehiculo_marca,
                        COUNT(fr_agg.ID_FacturaRuta) AS total_facturas,
                        COALESCE(SUM(CASE WHEN fr_agg.Estado = 'Activa' THEN fr_agg.Neto ELSE 0 END), 0) AS total_vendido,
                        COALESCE(SUM(CASE WHEN fr_agg.Estado = 'Activa' THEN 1 ELSE 0 END), 0) AS facturas_activas,
                        COALESCE(SUM(CASE WHEN fr_agg.Estado = 'Anulada' THEN 1 ELSE 0 END), 0) AS facturas_anuladas,
                        MAX(fr_agg.Fecha) AS ultima_venta
                    FROM usuarios u
                    INNER JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario {asignacion_cond}
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                    LEFT JOIN (
                        SELECT
                            fr.ID_FacturaRuta,
                            fr.ID_Asignacion,
                            fr.Estado,
                            fr.Fecha,
                            GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                        FROM facturacion_ruta fr
                        LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                        WHERE fr.ID_Empresa = %s
                          {where_condition_ruta_formatted}
                        GROUP BY fr.ID_FacturaRuta, fr.ID_Asignacion, fr.Estado, fr.Fecha, fr.Descuento
                    ) fr_agg ON av.ID_Asignacion = fr_agg.ID_Asignacion
                    WHERE u.ID_Empresa = %s
                        AND u.ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1)
                    GROUP BY u.ID_Usuario, av.ID_Asignacion, r.ID_Ruta, v.ID_Vehiculo
                    ORDER BY es_hoy DESC, av.Fecha_Asignacion DESC, (CASE WHEN av.Estado = 'Activa' THEN 1 ELSE 2 END) ASC, total_vendido DESC, u.NombreUsuario
                """
                
                # 2. Vendedores de LOCAL (neto de descuentos)
                cond_vendedor_local = ""
                params_local = [empresa_id] + params + [empresa_id]
                if id_vendedor_filtro:
                    cond_vendedor_local = " AND u.ID_Usuario = %s"
                    params_local.append(id_vendedor_filtro)
                
                query_vendedores_local = f"""
                    SELECT 
                        'LOCAL' AS tipo_vendedor,
                        u.ID_Usuario,
                        u.NombreUsuario AS vendedor,
                        'Local General' AS ruta_asignada,
                        NULL AS ID_Asignacion,
                        NULL AS Fecha_Asignacion,
                        NULL AS Fecha_Finalizacion,
                        'Activa' AS estado_asignacion,
                        1 AS es_hoy,
                        NULL AS Hora_Inicio,
                        NULL AS Hora_Fin,
                        NULL AS vehiculo_placa,
                        NULL AS vehiculo_marca,
                        COUNT(f_agg.ID_Factura) AS total_facturas,
                        COALESCE(SUM(CASE WHEN f_agg.Estado = 'Activa' THEN f_agg.Neto ELSE 0 END), 0) AS total_vendido,
                        COALESCE(SUM(CASE WHEN f_agg.Estado = 'Activa' THEN 1 ELSE 0 END), 0) AS facturas_activas,
                        COALESCE(SUM(CASE WHEN f_agg.Estado = 'Anulada' THEN 1 ELSE 0 END), 0) AS facturas_anuladas,
                        MAX(f_agg.Fecha) AS ultima_venta
                    FROM usuarios u
                    INNER JOIN (
                        SELECT
                            f.ID_Factura,
                            f.ID_Usuario_Creacion,
                            f.Estado,
                            f.Fecha,
                            GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS Neto
                        FROM facturacion f
                        LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                        WHERE f.ID_Empresa = %s
                          {where_condition_local_formatted}
                        GROUP BY f.ID_Factura, f.ID_Usuario_Creacion, f.Estado, f.Fecha, f.Descuento
                    ) f_agg ON u.ID_Usuario = f_agg.ID_Usuario_Creacion
                    WHERE u.ID_Empresa = %s
                        AND u.ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1)
                        {cond_vendedor_local}
                    GROUP BY u.ID_Usuario
                    ORDER BY total_vendido DESC, u.NombreUsuario
                """
                
                # Orden exacto de %s: asignacion_params -> fr.ID_Empresa -> params (rango fechas) -> u.ID_Empresa
                params_ruta = asignacion_params + [empresa_id] + params + [empresa_id]
                
                cursor.execute(query_vendedores_ruta, params_ruta)
                vendedores_ruta = cursor.fetchall()
                
                cursor.execute(query_vendedores_local, params_local)
                vendedores_local = cursor.fetchall()
                
                total_vendedores_ruta = len(vendedores_ruta)
                total_vendedores_local = len(vendedores_local)
                total_vendido_ruta = sum(v.get('total_vendido') or 0 for v in vendedores_ruta)
                total_vendido_local = sum(v.get('total_vendido') or 0 for v in vendedores_local)
                total_anuladas = sum(v.get('facturas_anuladas') or 0 for v in vendedores_ruta + vendedores_local)
                
                return render_template(
                    'admin/ventas/facturas_ventas.html',
                    vista_actual='vendedores',
                    vendedores_ruta=vendedores_ruta,
                    vendedores_local=vendedores_local,
                    total_vendedores_ruta=total_vendedores_ruta,
                    total_vendedores_local=total_vendedores_local,
                    total_vendido_ruta=total_vendido_ruta,
                    total_vendido_local=total_vendido_local,
                    total_anuladas=total_anuladas,
                    filtro_actual=filtro,
                    filtro_asignacion=filtro_asignacion,
                    id_ruta_filtro=id_ruta_filtro,
                    id_vendedor_filtro=id_vendedor_filtro,
                    rutas_disponibles=rutas_disponibles,
                    lista_vendedores=lista_vendedores,
                    fecha_inicio=fecha_inicio,
                    fecha_fin=fecha_fin
                )
            
            # ============ VISTA DETALLE DE VENDEDOR ============
            elif vista == 'detalle_vendedor' and id_vendedor:
                cursor.execute("""
                    SELECT u.ID_Usuario, u.NombreUsuario, u.Estado,
                           r.Nombre_Rol
                    FROM usuarios u
                    INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                    WHERE u.ID_Usuario = %s AND u.ID_Empresa = %s
                """, (id_vendedor, empresa_id))
                
                vendedor = cursor.fetchone()
                if not vendedor:
                    flash("Vendedor no encontrado", "danger")
                    return redirect(url_for('admin.admin_facturas_ventas', vista='vendedores'))
                
                estado_ruta = ""
                estado_local = ""
                if estado_factura == 'activas':
                    estado_ruta = "AND fr.Estado = 'Activa'"
                    estado_local = "AND f.Estado = 'Activa'"
                elif estado_factura == 'anuladas':
                    estado_ruta = "AND fr.Estado = 'Anulada'"
                    estado_local = "AND f.Estado = 'Anulada'"
                
                params_ruta_vendedor = [id_vendedor, empresa_id] + params
                params_local_vendedor = [id_vendedor, empresa_id] + params
                
                query_ventas_ruta = f"""
                    SELECT 
                        'RUTA' AS tipo_venta,
                        fr.ID_FacturaRuta AS id_factura,
                        COALESCE(fr.Fecha, fr.Fecha_Creacion, '1900-01-01') AS Fecha,
                        fr.Estado,
                        fr.Credito_Contado,
                        fr.Observacion,
                        fr.Fecha_Creacion,
                        fr.ID_Pedido,
                        COALESCE(c.Nombre, 'Cliente sin nombre') as Nombre_Cliente,
                        c.ID_Cliente,
                        r.Nombre_Ruta,
                        COUNT(dfr.ID_DetalleRuta) AS cantidad_productos,
                        GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS total_factura
                    FROM facturacion_ruta fr
                    INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE av.ID_Usuario = %s 
                        AND fr.ID_Empresa = %s
                        {where_condition_ruta}
                        {estado_ruta}
                    GROUP BY fr.ID_FacturaRuta, fr.Descuento
                    ORDER BY COALESCE(fr.Fecha, fr.Fecha_Creacion, '1900-01-01') DESC, fr.Fecha_Creacion DESC
                """
                
                query_ventas_local = f"""
                    SELECT 
                        'LOCAL' AS tipo_venta,
                        f.ID_Factura AS id_factura,
                        COALESCE(f.Fecha, f.Fecha_Creacion, '1900-01-01') AS Fecha,
                        f.Estado,
                        f.Credito_Contado,
                        f.Observacion,
                        f.Fecha_Creacion,
                        f.ID_Pedido,
                        COALESCE(c.Nombre, 'Cliente sin nombre') as Nombre_Cliente,
                        c.ID_Cliente,
                        'Local General' AS Nombre_Ruta,
                        COUNT(df.ID_Detalle) AS cantidad_productos,
                        GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(f.Descuento, 0)) AS total_factura
                    FROM facturacion f
                    LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.ID_Usuario_Creacion = %s 
                        AND f.ID_Empresa = %s
                        {where_condition_local}
                        {estado_local}
                    GROUP BY f.ID_Factura, f.Descuento
                    ORDER BY COALESCE(f.Fecha, f.Fecha_Creacion, '1900-01-01') DESC, f.Fecha_Creacion DESC
                """
                
                cursor.execute(query_ventas_ruta, params_ruta_vendedor)
                ventas_ruta_vendedor = cursor.fetchall()
                
                cursor.execute(query_ventas_local, params_local_vendedor)
                ventas_local_vendedor = cursor.fetchall()
                
                todas_ventas = list(ventas_ruta_vendedor) + list(ventas_local_vendedor)
                
                total_ventas = len(todas_ventas)
                total_ventas_activas = sum(1 for v in todas_ventas if v['Estado'] == 'Activa')
                total_ventas_anuladas = sum(1 for v in todas_ventas if v['Estado'] == 'Anulada')
                total_monto = sum(v['total_factura'] or 0 for v in todas_ventas)
                total_monto_activo = sum(v['total_factura'] or 0 for v in todas_ventas if v['Estado'] == 'Activa')
                
                return render_template(
                    'admin/ventas/facturas_ventas.html',
                    vista_actual='detalle_vendedor',
                    vendedor=vendedor,
                    ventas_vendedor=todas_ventas,
                    total_ventas=total_ventas,
                    total_ventas_activas=total_ventas_activas,
                    total_ventas_anuladas=total_ventas_anuladas,
                    total_monto=total_monto,
                    total_monto_activo=total_monto_activo,
                    filtro_actual=filtro,
                    estado_actual=estado_factura,
                    fecha_inicio=fecha_inicio,
                    fecha_fin=fecha_fin
                )
            
            # ============ VISTA DETALLE DE FACTURA ============
            elif vista == 'detalle_factura':
                id_factura = request.args.get('id_factura', '')
                tipo_factura = request.args.get('tipo', 'ruta')
                id_vendedor_retorno = request.args.get('id_vendedor', '')
                
                if not id_factura:
                    flash("ID de factura requerido", "danger")
                    return redirect(url_for('admin.admin_facturas_ventas'))
                
                if tipo_factura == 'ruta':
                    cursor.execute("""
                        SELECT 
                            fr.*,
                            u.NombreUsuario as vendedor,
                            u.ID_Usuario as id_vendedor,
                            c.Nombre as Nombre_Cliente,
                            c.Direccion as direccion_cliente,
                            c.Telefono as telefono_cliente,
                            r.Nombre_Ruta,
                            av.Fecha_Asignacion,
                            v.Placa as vehiculo
                        FROM facturacion_ruta fr
                        INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                        INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                        INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                        INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                        LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                        WHERE fr.ID_FacturaRuta = %s AND fr.ID_Empresa = %s
                    """, (id_factura, empresa_id))
                    factura_detalle = cursor.fetchone()
                    
                    cursor.execute("""
                        SELECT 
                            dfr.*,
                            p.Descripcion AS Nombre_Producto,
                            p.COD_Producto as Codigo_Producto,
                            p.Unidad_Medida
                        FROM detalle_facturacion_ruta dfr
                        INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                        WHERE dfr.ID_FacturaRuta = %s
                    """, (id_factura,))
                    detalles_factura = cursor.fetchall()
                    
                else:  # local
                    cursor.execute("""
                        SELECT 
                            f.*,
                            u.NombreUsuario as vendedor,
                            u.ID_Usuario as id_vendedor,
                            c.Nombre as Nombre_Cliente,
                            c.Direccion as direccion_cliente,
                            c.Telefono as telefono_cliente
                        FROM facturacion f
                        INNER JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                        LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                        WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                    """, (id_factura, empresa_id))
                    factura_detalle = cursor.fetchone()
                    
                    cursor.execute("""
                        SELECT 
                            df.*,
                            p.Descripcion AS Nombre_Producto,
                            p.COD_Producto as Codigo_Producto,
                            p.Unidad_Medida
                        FROM detalle_facturacion df
                        INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                        WHERE df.ID_Factura = %s
                    """, (id_factura,))
                    detalles_factura = cursor.fetchall()
                
                if not factura_detalle:
                    flash("Factura no encontrada", "danger")
                    return redirect(url_for('admin.admin_facturas_ventas'))
                
                anulacion_info = None
                if factura_detalle['Estado'] == 'Anulada':
                    cursor.execute("""
                        SELECT la.*, u.NombreUsuario as nombre_usuario_anula
                        FROM log_anulaciones la
                        INNER JOIN usuarios u ON la.ID_Usuario_Anula = u.ID_Usuario
                        WHERE la.ID_Factura = %s AND la.Tipo = %s
                        ORDER BY la.Fecha_Anulacion DESC
                        LIMIT 1
                    """, (id_factura, tipo_factura))
                    anulacion_info = cursor.fetchone()
                
                subtotal_factura = sum(float(d['Total'] or 0) for d in detalles_factura)
                descuento_factura = float(factura_detalle.get('Descuento') or 0)
                total_factura = max(0.0, subtotal_factura - min(descuento_factura, subtotal_factura))
                
                return render_template(
                    'admin/ventas/facturas_ventas.html',
                    vista_actual='detalle_factura',
                    factura_detalle=factura_detalle,
                    detalles_factura=detalles_factura,
                    tipo_factura=tipo_factura,
                    total_factura=total_factura,
                    anulacion_info=anulacion_info,
                    id_vendedor=id_vendedor_retorno,
                    filtro_actual=filtro,
                    estado_actual=estado_factura
                )
            
            return redirect(url_for('admin.admin_facturas_ventas', vista='general'))
            
    except Exception:
        logger.exception("Error al cargar facturas de ventas")
        flash("Error interno al cargar ventas", "danger")
        if current_user.is_authenticated and getattr(current_user, 'rol', '') == 'Bodega':
            return redirect(url_for('bodega.bodega_dashboard'))
        return redirect(url_for('admin.admin_dashboard'))


def _ejecutar_anulacion_factura(id_factura, tipo, motivo, id_vendedor=''):
    """Lógica transaccional única para anular una factura (ruta o local) sin duplicación."""
    try:
        if not id_factura:
            return jsonify({'success': False, 'message': 'ID de factura requerido', 'error': 'ID de factura requerido'}), 400
        if not motivo:
            return jsonify({'success': False, 'message': 'Debe proporcionar un motivo de anulación', 'error': 'Debe proporcionar un motivo de anulación'}), 400
        if len(motivo) < 10:
            return jsonify({'success': False, 'message': 'El motivo debe tener al menos 10 caracteres', 'error': 'El motivo debe tener al menos 10 caracteres'}), 400
        
        try:
            id_factura = int(id_factura)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'message': 'ID de factura inválido', 'error': 'ID de factura inválido'}), 400

        user_id = current_user.id
        empresa_id = get_empresa_id()
        if not user_id or not empresa_id:
            return jsonify({'success': False, 'message': 'Sesión inválida', 'error': 'Sesión inválida'}), 401

        with get_db_cursor(commit=True) as cursor:
            # ============ 1. BLOQUEAR Y OBTENER DATOS DE LA FACTURA ============
            if tipo == 'ruta':
                cursor.execute("""
                    SELECT 
                        fr.ID_FacturaRuta,
                        fr.Estado,
                        fr.ID_Cliente,
                        fr.ID_Asignacion,
                        fr.ID_Movimiento,
                        fr.ID_Pedido,
                        av.ID_Vehiculo,
                        av.ID_Ruta
                    FROM facturacion_ruta fr
                    INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    WHERE fr.ID_FacturaRuta = %s AND fr.ID_Empresa = %s
                    FOR UPDATE
                """, (id_factura, empresa_id))
                factura = cursor.fetchone()
                
                if not factura:
                    msg = f'Factura de ruta #{id_factura} no encontrada'
                    return jsonify({'success': False, 'message': msg, 'error': msg}), 404
                
                cursor.execute("""
                    SELECT 
                        dfr.ID_Producto,
                        dfr.Cantidad,
                        dfr.Costo,
                        dfr.Precio,
                        dfr.Total,
                        p.Descripcion as Nombre_Producto,
                        p.COD_Producto as Codigo_Producto
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                    WHERE dfr.ID_FacturaRuta = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            else:
                cursor.execute("""
                    SELECT 
                        f.ID_Factura,
                        f.Estado,
                        f.IDCliente,
                        f.ID_Pedido
                    FROM facturacion f
                    WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                    FOR UPDATE
                """, (id_factura, empresa_id))
                factura = cursor.fetchone()
                
                if not factura:
                    msg = f'Factura de local #{id_factura} no encontrada'
                    return jsonify({'success': False, 'message': msg, 'error': msg}), 404
                
                cursor.execute("""
                    SELECT 
                        df.ID_Producto,
                        df.Cantidad,
                        df.Costo,
                        df.Total,
                        p.Descripcion as Nombre_Producto,
                        p.COD_Producto as Codigo_Producto
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            
            if factura['Estado'] == 'Anulada':
                msg = 'Esta factura ya está anulada'
                return jsonify({'success': False, 'message': msg, 'error': msg}), 400
            
            if not detalles:
                msg = 'La factura no tiene productos registrados'
                return jsonify({'success': False, 'message': msg, 'error': msg}), 400

            clientes_a_recalcular = set()
            id_cli_factura = factura.get('ID_Cliente') if tipo == 'ruta' else factura.get('IDCliente')
            if id_cli_factura:
                clientes_a_recalcular.add(int(id_cli_factura))

            motivo_completo = f'[ANULADA {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] {motivo}'
            
            # ============ 2. MARCAR FACTURA COMO ANULADA ============
            if tipo == 'ruta':
                cursor.execute("""
                    UPDATE facturacion_ruta 
                    SET Estado = 'Anulada', 
                        Observacion = CONCAT(IFNULL(Observacion, ''), '\n', %s)
                    WHERE ID_FacturaRuta = %s AND ID_Empresa = %s
                """, (motivo_completo, id_factura, empresa_id))
            else:
                cursor.execute("""
                    UPDATE facturacion 
                    SET Estado = 'Anulada', 
                        Observacion = CONCAT(IFNULL(Observacion, ''), '\n', %s)
                    WHERE ID_Factura = %s AND ID_Empresa = %s
                """, (motivo_completo, id_factura, empresa_id))
            
            # ============ 3. PROCESAR MOVIMIENTO E INVENTARIO ============
            movimientos_originales = []
            if tipo == 'ruta':
                if factura.get('ID_Movimiento'):
                    cursor.execute("""
                        UPDATE movimientos_ruta_cabecera 
                        SET Estado = 'ANULADO', 
                            Motivo_Anulacion = %s, 
                            Fecha_Anulacion = NOW(), 
                            ID_Usuario_Anula = %s
                        WHERE ID_Movimiento = %s AND Estado = 'ACTIVO'
                    """, (motivo, user_id, factura['ID_Movimiento']))
                
                # Devolver stock ÚNICAMENTE a inventario_ruta (nunca duplicar devolución en inventario_bodega)
                for detalle in detalles:
                    id_producto = detalle['ID_Producto']
                    cantidad = float(detalle['Cantidad'])
                    
                    cursor.execute("""
                        SELECT Cantidad FROM inventario_ruta 
                        WHERE ID_Asignacion = %s AND ID_Producto = %s
                        FOR UPDATE
                    """, (factura['ID_Asignacion'], id_producto))
                    inv = cursor.fetchone()
                    
                    if inv:
                        cursor.execute("""
                            UPDATE inventario_ruta 
                            SET Cantidad = Cantidad + %s, Fecha_Actualizacion = NOW()
                            WHERE ID_Asignacion = %s AND ID_Producto = %s
                        """, (cantidad, factura['ID_Asignacion'], id_producto))
                    else:
                        cursor.execute("""
                            INSERT INTO inventario_ruta 
                            (ID_Asignacion, ID_Producto, Cantidad, Fecha_Actualizacion)
                            VALUES (%s, %s, %s, NOW())
                        """, (factura['ID_Asignacion'], id_producto, cantidad))
            else:
                cursor.execute("""
                    SELECT ID_Movimiento, ID_Bodega, Estado, ID_TipoMovimiento
                    FROM movimientos_inventario 
                    WHERE ID_Factura_Venta = %s AND ID_Empresa = %s 
                    AND LOWER(Estado) = 'activa'
                    FOR UPDATE
                """, (id_factura, empresa_id))
                movimientos_originales = cursor.fetchall()
                
                if not movimientos_originales:
                    raise ValueError(f"No se encontró el movimiento de inventario original para la factura #{id_factura}")
                
                observacion_anulacion = f'ANULADA - Factura #{id_factura} - Motivo: {motivo}'
                
                for movimiento_original in movimientos_originales:
                    id_mov = movimiento_original['ID_Movimiento']
                    id_bodega = movimiento_original['ID_Bodega']
                    
                    cursor.execute("""
                        UPDATE movimientos_inventario 
                        SET ID_TipoMovimiento = 11,
                            Estado = 'Anulada',
                            Observacion = CONCAT(IFNULL(Observacion, ''), ' | ', %s),
                            Fecha_Modificacion = NOW(),
                            ID_Usuario_Modificacion = %s
                        WHERE ID_Movimiento = %s
                    """, (observacion_anulacion, user_id, id_mov))
                    
                    cursor.execute("""
                        SELECT ID_Producto, Cantidad 
                        FROM detalle_movimientos_inventario 
                        WHERE ID_Movimiento = %s
                    """, (id_mov,))
                    detalles_mov = cursor.fetchall()
                    
                    for d_mov in detalles_mov:
                        id_producto = d_mov['ID_Producto']
                        cantidad = float(d_mov['Cantidad'])
                        cursor.execute("""
                            INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                            VALUES (%s, %s, %s)
                            ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                        """, (id_bodega, id_producto, cantidad))
            
            # ============ 4. ANULAR MOVIMIENTOS DE CAJA (EFECTIVO) Y ABONOS ============
            monto_caja_anulado = 0.0
            hoy = date.today()
            if tipo == 'ruta':
                cursor.execute("""
                    SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                    FROM cuentas_por_cobrar 
                    WHERE (ID_FacturaRuta = %s OR Num_Documento = %s)
                      AND ID_Empresa = %s
                      AND Estado != 'Anulada'
                    FOR UPDATE
                """, (id_factura, f"FAC-R{id_factura}", empresa_id))
                cxc_ruta_rows = cursor.fetchall()
                ids_cxc_ruta = set(c['ID_Movimiento'] for c in cxc_ruta_rows)

                cursor.execute("""
                    SELECT ID_Movimiento, Monto, Tipo, ID_Cliente 
                    FROM movimientos_caja_ruta 
                    WHERE ID_FacturaRuta = %s AND Estado = 'ACTIVO'
                    FOR UPDATE
                """, (id_factura,))
                movs_caja_ruta = cursor.fetchall()
                movs_caja_ruta_ids = [m['ID_Movimiento'] for m in movs_caja_ruta]
                
                for mcr in movs_caja_ruta:
                    monto_caja_anulado += float(mcr['Monto'] or 0)
                
                if movs_caja_ruta:
                    cursor.execute("""
                        UPDATE movimientos_caja_ruta 
                        SET Estado = 'ANULADO'
                        WHERE ID_FacturaRuta = %s AND Estado = 'ACTIVO'
                    """, (id_factura,))
                
                abonos_relacionados = []
                if movs_caja_ruta_ids:
                    format_ids = ','.join(['%s'] * len(movs_caja_ruta_ids))
                    cursor.execute(f"""
                        SELECT ID_Detalle, ID_Cliente, Monto_Aplicado, ID_CuentaCobrar
                        FROM abonos_detalle
                        WHERE ID_Movimiento_Caja IN ({format_ids})
                    """, tuple(movs_caja_ruta_ids))
                    abonos_relacionados = cursor.fetchall()

                abonos_cxc = []
                if ids_cxc_ruta:
                    format_cxc = ','.join(['%s'] * len(ids_cxc_ruta))
                    cursor.execute(f"""
                        SELECT ID_Detalle, ID_Cliente, Monto_Aplicado, ID_CuentaCobrar
                        FROM abonos_detalle
                        WHERE ID_CuentaCobrar IN ({format_cxc})
                    """, tuple(ids_cxc_ruta))
                    abonos_cxc = cursor.fetchall()

                for ab in abonos_relacionados:
                    id_cxc_abono = ab.get('ID_CuentaCobrar')
                    monto_abono = float(ab.get('Monto_Aplicado') or 0)
                    id_cli_abono = ab.get('ID_Cliente')
                    if id_cli_abono:
                        clientes_a_recalcular.add(int(id_cli_abono))
                    
                    if monto_abono > 0 and id_cxc_abono and id_cxc_abono not in ids_cxc_ruta:
                        cursor.execute("""
                            SELECT Fecha_Vencimiento
                            FROM cuentas_por_cobrar
                            WHERE ID_Movimiento = %s AND ID_Empresa = %s
                            FOR UPDATE
                        """, (id_cxc_abono, empresa_id))
                        cxc_prev = cursor.fetchone()
                        fecha_v = cxc_prev.get('Fecha_Vencimiento') if cxc_prev else None
                        if isinstance(fecha_v, datetime):
                            fecha_v = fecha_v.date()
                        estado_rest = 'Vencida' if (fecha_v and fecha_v < hoy) else 'Pendiente'
                        cursor.execute("""
                            UPDATE cuentas_por_cobrar
                            SET Saldo_Pendiente = Saldo_Pendiente + %s,
                                Estado = %s
                            WHERE ID_Movimiento = %s AND ID_Empresa = %s
                        """, (monto_abono, estado_rest, id_cxc_abono, empresa_id))

                todos_abonos = {ab['ID_Detalle']: ab for ab in (abonos_relacionados + abonos_cxc)}
                if todos_abonos:
                    detalles_eliminar = list(todos_abonos.keys())
                    format_abonos = ','.join(['%s'] * len(detalles_eliminar))
                    cursor.execute(f"""
                        DELETE FROM abonos_detalle
                        WHERE ID_Detalle IN ({format_abonos})
                    """, tuple(detalles_eliminar))
                
                cursor.execute("""
                    SELECT ID_Movimiento, Monto 
                    FROM caja_movimientos 
                    WHERE (Referencia_Documento = %s OR Referencia_Documento = %s)
                    AND Estado = 'ACTIVO'
                """, (f'RUT-{id_factura:05d}', f'RUT-{id_factura}'))
                movs_caja = cursor.fetchall()
                for mc in movs_caja:
                    monto_caja_anulado += float(mc['Monto'] or 0)
                
                if movs_caja:
                    cursor.execute("""
                        UPDATE caja_movimientos 
                        SET Estado = 'ANULADO',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Comentario_Ajuste = CONCAT(
                                COALESCE(Comentario_Ajuste, ''), 
                                CASE WHEN Comentario_Ajuste IS NOT NULL AND Comentario_Ajuste != '' THEN ' | ' ELSE '' END,
                                %s
                            )
                        WHERE (Referencia_Documento = %s OR Referencia_Documento = %s)
                        AND Estado = 'ACTIVO'
                    """, (user_id, f'ANULADO POR ANULACIÓN DE FACTURA RUTA #{id_factura}: {motivo}', f'RUT-{id_factura:05d}', f'RUT-{id_factura}'))
            else:
                # Factura local: anular movimientos de caja asociados a la factura
                cursor.execute("""
                    SELECT ID_Movimiento, Monto 
                    FROM caja_movimientos 
                    WHERE (ID_Factura = %s OR Referencia_Documento = %s)
                    AND Estado = 'ACTIVO'
                """, (id_factura, f'FAC-{id_factura:05d}'))
                movs_caja = cursor.fetchall()
                for mc in movs_caja:
                    monto_caja_anulado += float(mc['Monto'] or 0)
                
                if movs_caja:
                    cursor.execute("""
                        UPDATE caja_movimientos 
                        SET Estado = 'ANULADO',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Comentario_Ajuste = CONCAT(
                                COALESCE(Comentario_Ajuste, ''), 
                                CASE WHEN Comentario_Ajuste IS NOT NULL AND Comentario_Ajuste != '' THEN ' | ' ELSE '' END,
                                %s
                            )
                        WHERE (ID_Factura = %s OR Referencia_Documento = %s)
                        AND Estado = 'ACTIVO'
                    """, (user_id, f'ANULADO POR ANULACIÓN DE FACTURA #{id_factura}: {motivo}', id_factura, f'FAC-{id_factura:05d}'))

                # Revertir pagos excedentes que esta factura haya aplicado a CxC previas del cliente
                cursor.execute("""
                    SELECT pc.ID_Pago, pc.ID_Movimiento, pc.Monto, cxc.ID_Cliente, cxc.Fecha_Vencimiento
                    FROM pagos_cuentascobrar pc
                    INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                    WHERE pc.Comentarios = %s
                      AND cxc.ID_Empresa = %s
                      AND cxc.Estado != 'Anulada'
                    FOR UPDATE
                """, (f"Abono excedente desde Factura #{id_factura}", empresa_id))
                pagos_excedente = cursor.fetchall()
                for pe in pagos_excedente:
                    monto_pe = float(pe['Monto'] or 0)
                    fecha_v = pe.get('Fecha_Vencimiento')
                    if isinstance(fecha_v, datetime):
                        fecha_v = fecha_v.date()
                    estado_rest = 'Vencida' if (fecha_v and fecha_v < hoy) else 'Pendiente'
                    cursor.execute("""
                        UPDATE cuentas_por_cobrar
                        SET Saldo_Pendiente = Saldo_Pendiente + %s,
                            Estado = %s
                        WHERE ID_Movimiento = %s AND ID_Empresa = %s
                    """, (monto_pe, estado_rest, pe['ID_Movimiento'], empresa_id))
                    cursor.execute("DELETE FROM pagos_cuentascobrar WHERE ID_Pago = %s", (pe['ID_Pago'],))
                    if pe.get('ID_Cliente'):
                        clientes_a_recalcular.add(int(pe['ID_Cliente']))

            # ============ 5. ANULAR CUENTAS POR COBRAR ASOCIADAS Y REVERTIR SUS PAGOS ============
            if tipo == 'ruta':
                cursor.execute("""
                    SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                    FROM cuentas_por_cobrar 
                    WHERE (ID_FacturaRuta = %s OR Num_Documento = %s)
                      AND ID_Empresa = %s
                      AND Estado != 'Anulada'
                    FOR UPDATE
                """, (id_factura, f"FAC-R{id_factura}", empresa_id))
            else:
                cursor.execute("""
                    SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                    FROM cuentas_por_cobrar 
                    WHERE ID_Factura = %s
                      AND ID_Empresa = %s
                      AND Estado != 'Anulada'
                    FOR UPDATE
                """, (id_factura, empresa_id))
            cxc_list = cursor.fetchall()

            for cxc in cxc_list:
                id_cxc = cxc['ID_Movimiento']
                id_cliente_cxc = cxc['ID_Cliente']
                if id_cliente_cxc:
                    clientes_a_recalcular.add(int(id_cliente_cxc))
                
                cursor.execute("""
                    UPDATE cuentas_por_cobrar 
                    SET Estado = 'Anulada',
                        Saldo_Pendiente = 0,
                        Observacion = CONCAT(
                            COALESCE(Observacion, ''), 
                            ' | [ANULADA POR ANULACION DE FACTURA #', %s, ': ', %s, ']'
                        )
                    WHERE ID_Movimiento = %s AND ID_Empresa = %s
                """, (id_factura, motivo, id_cxc, empresa_id))
                
                # Anular movimientos en caja generados por pagos de esta CxC
                cursor.execute("""
                    SELECT ID_Movimiento, Monto
                    FROM caja_movimientos
                    WHERE ID_Pagos_cxc IN (SELECT ID_Pago FROM pagos_cuentascobrar WHERE ID_Movimiento = %s)
                      AND Estado = 'ACTIVO'
                """, (id_cxc,))
                movs_cxc_caja = cursor.fetchall()
                for mc in movs_cxc_caja:
                    monto_caja_anulado += float(mc['Monto'] or 0)

                cursor.execute("""
                    UPDATE caja_movimientos 
                    SET Estado = 'ANULADO',
                        Fecha_Anulacion = NOW(),
                        ID_Usuario_Anula = %s,
                        Comentario_Ajuste = CONCAT(
                            COALESCE(Comentario_Ajuste, ''), 
                            ' | ANULADO POR ANULACIÓN DE CXC #', %s, ' (FACTURA #', %s, ')'
                        )
                    WHERE ID_Pagos_cxc IN (SELECT ID_Pago FROM pagos_cuentascobrar WHERE ID_Movimiento = %s)
                    AND Estado = 'ACTIVO'
                """, (user_id, id_cxc, id_factura, id_cxc))

                # Revertir pagos registrados directamente contra esta CxC anulada
                cursor.execute("DELETE FROM pagos_cuentascobrar WHERE ID_Movimiento = %s", (id_cxc,))

                # Revertir abonos_general aplicados a esta CxC anulada
                cursor.execute("DELETE FROM abonos_general WHERE ID_CuentaCobrar = %s", (id_cxc,))

            # Recalcular Saldo_Pendiente_Total exacto para todos los clientes afectados
            for id_cli in clientes_a_recalcular:
                cursor.execute("""
                    SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS saldo_real
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Vencida')
                """, (id_cli, empresa_id))
                saldo_row = cursor.fetchone()
                saldo_real = float(saldo_row['saldo_real'] if saldo_row else 0)
                cursor.execute("""
                    UPDATE clientes
                    SET Saldo_Pendiente_Total = %s,
                        Fecha_Ultimo_Movimiento = NOW()
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (saldo_real, id_cli, empresa_id))

            # ============ 6. CANCELAR PEDIDO SI EXISTE ============
            if factura.get('ID_Pedido'):
                cursor.execute("""
                    UPDATE pedidos 
                    SET Estado = 'Cancelado',
                        Observacion = CONCAT(IFNULL(Observacion, ''), 
                            '\n[CANCELADO POR ANULACION DE FACTURA #', %s, ']')
                    WHERE ID_Pedido = %s
                """, (id_factura, factura['ID_Pedido']))
            
            # ============ 7. REGISTRAR EN LOG ============
            cursor.execute("""
                INSERT INTO log_anulaciones 
                (ID_Factura, Tipo, Motivo, ID_Usuario_Anula, Fecha_Anulacion, ID_Empresa)
                VALUES (%s, %s, %s, %s, NOW(), %s)
            """, (id_factura, tipo, motivo, user_id, empresa_id))

        # Transacción confirmada automáticamente por get_db_cursor(commit=True)
        total_cantidad = sum(float(d['Cantidad']) for d in detalles)
        total_monto = sum(float(d['Total']) for d in detalles if d['Total'])
        
        from helpers.bitacora import registrar_bitacora
        registrar_bitacora(
            id_usuario=user_id,
            modulo="FACTURA_ANULAR",
            accion=f"ANULACIÓN FACTURA ({tipo.upper()}) #{id_factura} | Monto: C${total_monto:,.2f} | Unids: {total_cantidad} | Motivo: {motivo}"
        )
        
        caja_msg = f' y C${monto_caja_anulado:,.2f} anulados de caja' if monto_caja_anulado > 0 else ''
        
        if tipo == 'ruta':
            mensaje = f'Factura de ruta #{id_factura} anulada. {total_cantidad} unidades devueltas al inventario de ruta{caja_msg}.'
        else:
            movimientos_ids = ', '.join([str(m['ID_Movimiento']) for m in movimientos_originales])
            mensaje = f'Factura de local #{id_factura} anulada. Movimientos [{movimientos_ids}] modificados. {total_cantidad} unidades devueltas. Monto: C${total_monto:,.2f}{caja_msg}.'
        
        if id_vendedor:
            redirect_url = url_for('admin.admin_facturas_ventas', vista='detalle_vendedor',
                                  id_vendedor=id_vendedor, filtro=request.args.get('filtro', 'mes'))
        else:
            redirect_url = url_for('admin.admin_facturas_ventas', vista='general',
                                  filtro=request.args.get('filtro', 'mes'))
        
        return jsonify({'success': True, 'message': mensaje, 'redirect': redirect_url})

    except ValueError as ve:
        msg = str(ve)
        return jsonify({'success': False, 'message': msg, 'error': msg}), 400
    except Exception:
        logger.exception("Error interno al anular factura %s (tipo=%s)", id_factura, tipo)
        return jsonify({'success': False, 'message': 'Error interno al anular la factura', 'error': 'Error interno al anular la factura'}), 500


@admin_bp.route('/admin/factura/anular', methods=['POST'])
@admin_required
@bitacora_decorator("FACTURA_ANULAR")
def admin_anular_factura():
    """Anular una factura y devolver productos al inventario."""
    if request.is_json:
        data = request.get_json(silent=True)
    else:
        data = request.form

    if not data:
        return jsonify({'success': False, 'message': 'No se recibieron datos'}), 400

    id_factura = data.get('id_factura')
    tipo = data.get('tipo', 'ruta')
    motivo = (data.get('motivo') or '').strip()
    id_vendedor = data.get('id_vendedor', '')
    return _ejecutar_anulacion_factura(id_factura=id_factura, tipo=tipo, motivo=motivo, id_vendedor=id_vendedor)


@admin_bp.route('/admin/ventas/buscar-clientes')
@admin_or_bodega_required
def buscar_clientes():
    """
    API para buscar clientes (autocompletado)
    Retorna clientes activos de la empresa que coincidan con nombre, documento o teléfono
    """
    try:
        id_empresa = get_empresa_id()
        termino = request.args.get('q', '')
        
        if not termino or len(termino) < 2:
            return jsonify([])
        
        with get_db_cursor(commit=False) as cursor:
            sql = """
            SELECT 
                ID_Cliente,
                Nombre,
                RUC_CEDULA as Documento,
                Telefono,
                Direccion,
                tipo_cliente as Tipo,
                perfil_cliente as Perfil,
                ID_Ruta
            FROM clientes 
            WHERE Estado = 'ACTIVO'
              AND ID_Empresa = %s
              AND (Nombre LIKE %s OR RUC_CEDULA LIKE %s OR Telefono LIKE %s)
            ORDER BY Nombre
            LIMIT 20
            """
            
            termino_busqueda = f"%{termino}%"
            cursor.execute(sql, (id_empresa, termino_busqueda, termino_busqueda, termino_busqueda))
            clientes = cursor.fetchall()
            
            resultados = []
            for cliente in clientes:
                tipo_precio = {
                    'Ruta': 'Precio de Ruta',
                    'Mayorista': 'Precio Mayorista',
                    'Mercado': 'Precio de Mercado',
                    'Especial': 'Precio Especial (Mercado)'
                }.get(cliente['Perfil'], 'Precio de Mercado')
                
                resultados.append({
                    'id': cliente['ID_Cliente'],
                    'text': f"{cliente['Nombre']} - {cliente['Documento'] or 'Sin documento'} ({cliente['Perfil']})",
                    'nombre': cliente['Nombre'],
                    'documento': cliente['Documento'],
                    'telefono': cliente['Telefono'],
                    'direccion': cliente['Direccion'],
                    'tipo': cliente['Tipo'],
                    'perfil': cliente['Perfil'],
                    'id_ruta': cliente['ID_Ruta'],
                    'tipo_precio': tipo_precio
                })
            
            return jsonify(resultados)
            
    except Exception:
        logger.exception("Error en buscar_clientes")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/buscar-productos')
@admin_or_bodega_required
def buscar_productos():
    """
    API para buscar productos (autocompletado) de la empresa actual con todos los precios
    """
    try:
        id_empresa = get_empresa_id()
        termino = request.args.get('q', '')
        tipo_cliente = request.args.get('tipo_cliente', '')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')
        
        if not termino or len(termino) < 2:
            return jsonify([])
        
        with get_db_cursor(commit=False) as cursor:
            termino_busqueda = f"%{termino}%"
            if tipo_cliente:
                sql = """
                SELECT 
                    p.ID_Producto,
                    p.Descripcion as Nombre_Producto,
                    p.COD_Producto,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    p.Unidad_Medida,
                    u.Descripcion as Unidad_Descripcion,
                    u.Abreviatura as Unidad_Abreviatura,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(SUM(ib.Existencias), 0) as Stock_Total
                FROM productos p
                LEFT JOIN unidades_medida u ON p.Unidad_Medida = u.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                INNER JOIN config_visibilidad_categorias cv ON p.ID_Categoria = cv.ID_Categoria
                WHERE (p.Descripcion LIKE %s OR p.COD_Producto LIKE %s)
                  AND p.Estado = 'activo'
                  AND p.ID_Empresa = %s
                  AND b.ID_Empresa = %s
                  AND LOWER(b.Estado) = 'activa'
                  AND cv.tipo_cliente = %s
                  AND cv.visible = 1
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                         p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                         p.Unidad_Medida, u.Descripcion, u.Abreviatura, cp.Descripcion
                HAVING Stock_Total > 0
                ORDER BY p.Descripcion
                LIMIT 20
                """
                cursor.execute(sql, (termino_busqueda, termino_busqueda, id_empresa, id_empresa, tipo_cliente))
            else:
                sql = """
                SELECT 
                    p.ID_Producto,
                    p.Descripcion as Nombre_Producto,
                    p.COD_Producto,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    p.Unidad_Medida,
                    u.Descripcion as Unidad_Descripcion,
                    u.Abreviatura as Unidad_Abreviatura,
                    cp.Descripcion as Categoria_Descripcion,
                    COALESCE(SUM(ib.Existencias), 0) as Stock_Total
                FROM productos p
                LEFT JOIN unidades_medida u ON p.Unidad_Medida = u.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE (p.Descripcion LIKE %s OR p.COD_Producto LIKE %s)
                  AND p.Estado = 'activo'
                  AND p.ID_Empresa = %s
                  AND b.ID_Empresa = %s
                  AND LOWER(b.Estado) = 'activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                         p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                         p.Unidad_Medida, u.Descripcion, u.Abreviatura, cp.Descripcion
                HAVING Stock_Total > 0
                ORDER BY p.Descripcion
                LIMIT 20
                """
                cursor.execute(sql, (termino_busqueda, termino_busqueda, id_empresa, id_empresa))
            
            productos = cursor.fetchall()
            
            resultados = []
            for producto in productos:
                if perfil_cliente == 'Ruta':
                    precio_segun_perfil = float(producto['Precio_Ruta'] or 0)
                elif perfil_cliente == 'Mayorista':
                    precio_segun_perfil = float(producto['Precio_Mayorista'] or 0)
                else:
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                
                resultados.append({
                    'id': producto['ID_Producto'],
                    'nombre': producto['Nombre_Producto'],
                    'codigo': producto['COD_Producto'],
                    'precio_mercado': float(producto['Precio_Mercado'] or 0),
                    'precio_mayorista': float(producto['Precio_Mayorista'] or 0),
                    'precio_ruta': float(producto['Precio_Ruta'] or 0),
                    'precio': precio_segun_perfil,
                    'perfil_aplicado': perfil_cliente,
                    'stock': float(producto['Stock_Total']) if producto['Stock_Total'] else 0,
                    'unidad_medida': producto['Unidad_Medida'],
                    'unidad_descripcion': producto['Unidad_Descripcion'] or 'Unidad',
                    'unidad_abreviatura': producto['Unidad_Abreviatura'] or '',
                    'categoria': producto['Categoria_Descripcion'] or ''
                })
            
            return jsonify(resultados)
            
    except Exception:
        logger.exception("Error en buscar_productos")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/obtener-categorias-visibles')
@admin_or_bodega_required
def obtener_categorias_visibles():
    """
    API para obtener categorías visibles según tipo de cliente
    """
    try:
        tipo_cliente = request.args.get('tipo_cliente')
        
        if not tipo_cliente:
            return jsonify({'error': 'Tipo de cliente no especificado'}), 400
        
        with get_db_cursor(commit=False) as cursor:
            sql_categorias = """
            SELECT 
                cp.ID_Categoria,
                cp.Descripcion as Nombre_Categoria
            FROM categorias_producto cp
            INNER JOIN config_visibilidad_categorias cv ON cp.ID_Categoria = cv.ID_Categoria
            WHERE cv.tipo_cliente = %s 
            AND cv.visible = 1
            ORDER BY cp.Descripcion
            """
            
            cursor.execute(sql_categorias, (tipo_cliente,))
            categorias = cursor.fetchall()
            
            categorias_lista = [
                {'id': categoria['ID_Categoria'], 'nombre': categoria['Nombre_Categoria']}
                for categoria in categorias
            ]
            
            return jsonify({'categorias': categorias_lista})
            
    except Exception:
        logger.exception("Error en obtener_categorias_visibles")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/obtener-productos-categoria')
@admin_or_bodega_required
def obtener_productos_categoria():
    """
    API para obtener productos de una categoría específica de la empresa actual
    """
    try:
        id_empresa = get_empresa_id()
        categoria_id = request.args.get('categoria_id')
        tipo_cliente = request.args.get('tipo_cliente')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')
        
        if not categoria_id or not tipo_cliente:
            return jsonify({'error': 'Parámetros incompletos'}), 400
        
        with get_db_cursor(commit=False) as cursor:
            sql_visibilidad = """
            SELECT visible FROM config_visibilidad_categorias 
            WHERE ID_Categoria = %s AND tipo_cliente = %s
            """
            cursor.execute(sql_visibilidad, (categoria_id, tipo_cliente))
            config = cursor.fetchone()
            
            if not config or not config['visible']:
                return jsonify({'productos': []})
            
            sql_productos = """
            SELECT 
                p.ID_Producto,
                p.Descripcion as Nombre_Producto,
                p.COD_Producto,
                p.Precio_Mercado,
                p.Precio_Mayorista,
                p.Precio_Ruta,
                p.ID_Categoria,
                p.Unidad_Medida,
                u.Descripcion as Unidad_Descripcion,
                u.Abreviatura as Unidad_Abreviatura,
                c.Descripcion as Categoria_Descripcion,
                COALESCE(SUM(ib.Existencias), 0) as Stock_Total
            FROM productos p
            LEFT JOIN unidades_medida u ON p.Unidad_Medida = u.ID_Unidad
            LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
            INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE p.ID_Categoria = %s
              AND p.Estado = 'activo'
              AND p.ID_Empresa = %s
              AND b.ID_Empresa = %s
              AND LOWER(b.Estado) = 'activa'
            GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                     p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                     p.ID_Categoria, p.Unidad_Medida, u.Descripcion, u.Abreviatura, 
                     c.Descripcion
            HAVING Stock_Total > 0
            ORDER BY p.Descripcion
            """
            
            cursor.execute(sql_productos, (categoria_id, id_empresa, id_empresa))
            productos = cursor.fetchall()
            
            productos_lista = []
            for producto in productos:
                if perfil_cliente == 'Ruta':
                    precio_segun_perfil = float(producto['Precio_Ruta'] or 0)
                elif perfil_cliente == 'Mayorista':
                    precio_segun_perfil = float(producto['Precio_Mayorista'] or 0)
                else:
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                
                productos_lista.append({
                    'id': producto['ID_Producto'],
                    'nombre': producto['Nombre_Producto'],
                    'codigo': producto['COD_Producto'],
                    'precio_mercado': float(producto['Precio_Mercado'] or 0),
                    'precio_mayorista': float(producto['Precio_Mayorista'] or 0),
                    'precio_ruta': float(producto['Precio_Ruta'] or 0),
                    'precio': precio_segun_perfil,
                    'perfil_aplicado': perfil_cliente,
                    'stock': float(producto['Stock_Total']) if producto['Stock_Total'] else 0,
                    'categoria_id': producto['ID_Categoria'],
                    'unidad_medida': producto['Unidad_Medida'],
                    'unidad_descripcion': producto['Unidad_Descripcion'] or 'Unidad',
                    'unidad_abreviatura': producto['Unidad_Abreviatura'] or '',
                    'categoria_descripcion': producto['Categoria_Descripcion'] or ''
                })
            
            return jsonify({'productos': productos_lista})
            
    except Exception:
        logger.exception("Error en obtener_productos_categoria")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/obtener-stock-producto/<int:producto_id>')
@admin_or_bodega_required
def obtener_stock_producto(producto_id):
    """
    API para obtener stock detallado de un producto por bodega de la empresa actual
    """
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            sql_producto = """
            SELECT 
                Descripcion, 
                COD_Producto,
                Precio_Mercado,
                Precio_Mayorista,
                Precio_Ruta,
                Unidad_Medida,
                Stock_Minimo
            FROM productos 
            WHERE ID_Producto = %s AND ID_Empresa = %s
            """
            cursor.execute(sql_producto, (producto_id, id_empresa))
            producto_info = cursor.fetchone()
            if not producto_info:
                return jsonify({'error': 'Producto no encontrado'}), 404

            sql_stock = """
            SELECT 
                ib.ID_Bodega,
                b.Nombre,
                b.Nombre as Nombre_Bodega,
                ib.Existencias
            FROM inventario_bodega ib
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE ib.ID_Producto = %s
              AND b.ID_Empresa = %s
              AND LOWER(b.Estado) = 'activa'
              AND ib.Existencias > 0
            ORDER BY b.Nombre
            """
            cursor.execute(sql_stock, (producto_id, id_empresa))
            stock_bodegas = cursor.fetchall()
            
            stock_total = sum(float(b['Existencias'] or 0) for b in stock_bodegas)
            
            return jsonify({
                'producto': producto_info['Descripcion'],
                'codigo': producto_info['COD_Producto'] or '',
                'precios': {
                    'mercado': float(producto_info['Precio_Mercado'] or 0),
                    'mayorista': float(producto_info['Precio_Mayorista'] or 0),
                    'ruta': float(producto_info['Precio_Ruta'] or 0)
                },
                'unidad_medida': producto_info['Unidad_Medida'],
                'stock_minimo': float(producto_info['Stock_Minimo'] or 5),
                'stock_total': float(stock_total),
                'bodegas': stock_bodegas
            })
            
    except Exception:
        logger.exception("Error en obtener_stock_producto para producto %s", producto_id)
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/obtener-bodegas-empresa/<int:empresa_id>')
@admin_or_bodega_required
def obtener_bodegas_empresa(empresa_id):
    """
    API para obtener bodegas activas de la empresa del usuario autenticado
    """
    try:
        id_empresa_actual = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            sql = """
            SELECT ID_Bodega, Nombre, Nombre as Nombre_Bodega
            FROM bodegas 
            WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
            ORDER BY Nombre
            """
            cursor.execute(sql, (id_empresa_actual,))
            bodegas = cursor.fetchall()
            
            return jsonify({'bodegas': bodegas})
            
    except Exception:
        logger.exception("Error en obtener_bodegas_empresa")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/obtener-precio-segun-perfil')
@admin_or_bodega_required
def obtener_precio_segun_perfil():
    """
    API para obtener el precio de un producto según el perfil del cliente
    """
    try:
        id_empresa = get_empresa_id()
        producto_id = request.args.get('producto_id')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')
        
        if not producto_id:
            return jsonify({'error': 'ID de producto requerido'}), 400
        
        with get_db_cursor(commit=False) as cursor:
            sql = """
            SELECT 
                Precio_Mercado,
                Precio_Mayorista,
                Precio_Ruta
            FROM productos 
            WHERE ID_Producto = %s
              AND ID_Empresa = %s
              AND Estado = 'activo'
            """
            
            cursor.execute(sql, (producto_id, id_empresa))
            producto = cursor.fetchone()
            
            if not producto:
                return jsonify({'error': 'Producto no encontrado'}), 404
            
            if perfil_cliente == 'Ruta':
                precio = float(producto['Precio_Ruta'] or 0)
                tipo_precio = 'Precio Ruta'
            elif perfil_cliente == 'Mayorista':
                precio = float(producto['Precio_Mayorista'] or 0)
                tipo_precio = 'Precio Mayorista'
            else:
                precio = float(producto['Precio_Mercado'] or 0)
                tipo_precio = 'Precio Mercado'
            
            return jsonify({
                'success': True,
                'producto_id': producto_id,
                'perfil': perfil_cliente,
                'precio': precio,
                'tipo_precio': tipo_precio,
                'todos_los_precios': {
                    'mercado': float(producto['Precio_Mercado'] or 0),
                    'mayorista': float(producto['Precio_Mayorista'] or 0),
                    'ruta': float(producto['Precio_Ruta'] or 0)
                }
            })
            
    except Exception:
        logger.exception("Error en obtener_precio_segun_perfil")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/productos-por-categoria/<int:id_categoria>')
@admin_or_bodega_required
def obtener_productos_por_categoria_venta(id_categoria):
    """
    Endpoint para obtener productos filtrados por categoría (con los 3 precios)
    """
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Bodega
                FROM bodegas
                WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                ORDER BY ID_Bodega
                LIMIT 1
            """, (id_empresa,))
            bodega_result = cursor.fetchone()
            id_bodega = bodega_result['ID_Bodega'] if bodega_result else 1

            if id_categoria == 0:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto, 
                        p.COD_Producto, 
                        p.Descripcion, 
                        COALESCE(ib.Existencias, 0) as Existencias,
                        p.Precio_Mercado,
                        p.Precio_Mayorista,
                        p.Precio_Ruta,
                        p.ID_Categoria,
                        c.Descripcion as Categoria
                    FROM productos p
                    LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                    WHERE p.Estado = 'activo'
                      AND p.ID_Empresa = %s
                      AND COALESCE(ib.Existencias, 0) > 0
                    ORDER BY c.Descripcion, p.Descripcion
                """, (id_bodega, id_empresa))
            else:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto, 
                        p.COD_Producto, 
                        p.Descripcion, 
                        COALESCE(ib.Existencias, 0) as Existencias,
                        p.Precio_Mercado,
                        p.Precio_Mayorista,
                        p.Precio_Ruta,
                        p.ID_Categoria,
                        c.Descripcion as Categoria
                    FROM productos p
                    LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                    WHERE p.Estado = 'activo'
                      AND p.ID_Categoria = %s
                      AND p.ID_Empresa = %s
                      AND COALESCE(ib.Existencias, 0) > 0
                    ORDER BY p.Descripcion
                """, (id_bodega, id_categoria, id_empresa))
            
            productos = cursor.fetchall()
            
            productos_list = [
                {
                    'ID_Producto': producto['ID_Producto'],
                    'COD_Producto': producto['COD_Producto'],
                    'Descripcion': producto['Descripcion'],
                    'Existencias': float(producto['Existencias']),
                    'Precio_Mercado': float(producto['Precio_Mercado'] or 0),
                    'Precio_Mayorista': float(producto['Precio_Mayorista'] or 0),
                    'Precio_Ruta': float(producto['Precio_Ruta'] or 0),
                    'ID_Categoria': producto['ID_Categoria'],
                    'Categoria': producto['Categoria']
                }
                for producto in productos
            ]
            
            return jsonify(productos_list)
            
    except Exception:
        logger.exception("Error al obtener productos por categoría %s", id_categoria)
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/todos-productos')
@admin_or_bodega_required
def obtener_todos_productos_venta():
    """
    Endpoint para obtener TODOS los productos activos con stock (con los 3 precios)
    """
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto, 
                    p.Descripcion, 
                    COALESCE(ib.Existencias, 0) as Existencias,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    p.ID_Categoria,
                    c.Descripcion as Categoria,
                    b.ID_Bodega,
                    b.Nombre as BodegaNombre
                FROM productos p
                LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.Estado = 'activo'
                  AND p.ID_Empresa = %s
                  AND b.ID_Empresa = %s
                  AND LOWER(b.Estado) = 'activa'
                  AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY c.Descripcion, p.Descripcion, b.Nombre
            """, (id_empresa, id_empresa))
            
            productos = cursor.fetchall()
            
            productos_list = [
                {
                    'ID_Producto': producto['ID_Producto'],
                    'COD_Producto': producto['COD_Producto'],
                    'Descripcion': producto['Descripcion'],
                    'Existencias': float(producto['Existencias']),
                    'Precio_Mercado': float(producto['Precio_Mercado'] or 0),
                    'Precio_Mayorista': float(producto['Precio_Mayorista'] or 0),
                    'Precio_Ruta': float(producto['Precio_Ruta'] or 0),
                    'ID_Categoria': producto['ID_Categoria'],
                    'Categoria': producto['Categoria'],
                    'ID_Bodega': producto['ID_Bodega'],
                    'BodegaNombre': producto['BodegaNombre']
                }
                for producto in productos
            ]
            
            return jsonify(productos_list)
            
    except Exception:
        logger.exception("Error al obtener todos los productos de venta")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/bodega-principal')
@admin_or_bodega_required
def obtener_bodega_principal():
    """
    Endpoint para obtener la bodega principal de la empresa actual
    """
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Bodega, Nombre 
                FROM bodegas 
                WHERE LOWER(Estado) = 'activa'
                  AND ID_Empresa = %s
                ORDER BY ID_Bodega 
                LIMIT 1
            """, (id_empresa,))
            
            bodega = cursor.fetchone()
            
            if bodega:
                return jsonify({
                    'id_bodega': bodega['ID_Bodega'],
                    'nombre': bodega['Nombre']
                })
            else:
                return jsonify({'error': 'No hay bodegas activas'}), 404
                
    except Exception:
        logger.exception("Error al obtener bodega principal")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/verificar-stock/<int:id_producto>')
@admin_or_bodega_required
def verificar_stock_producto(id_producto):
    """
    Endpoint para verificar stock en tiempo real y obtener precios del producto
    """
    try:
        id_empresa = get_empresa_id()
        bodega_id_param = request.args.get('bodega_id')
        
        with get_db_cursor(commit=False) as cursor:
            if bodega_id_param and bodega_id_param.isdigit():
                id_bodega = int(bodega_id_param)
                cursor.execute("""
                    SELECT ID_Bodega FROM bodegas
                    WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
                """, (id_bodega, id_empresa))
                if not cursor.fetchone():
                    return jsonify({'success': False, 'error': 'Bodega no válida'}), 404
            else:
                cursor.execute("""
                    SELECT ID_Bodega FROM bodegas
                    WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                    ORDER BY ID_Bodega LIMIT 1
                """, (id_empresa,))
                bodega_result = cursor.fetchone()
                id_bodega = bodega_result['ID_Bodega'] if bodega_result else 1
            
            cursor.execute("""
                SELECT 
                    p.ID_Producto,
                    p.Descripcion,
                    p.COD_Producto,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    COALESCE(ib.Existencias, 0) as Existencias,
                    b.Nombre as Bodega,
                    (SELECT COALESCE(SUM(ib2.Existencias), 0)
                     FROM inventario_bodega ib2
                     INNER JOIN bodegas b2 ON ib2.ID_Bodega = b2.ID_Bodega
                     WHERE ib2.ID_Producto = p.ID_Producto
                       AND b2.ID_Empresa = %s
                       AND LOWER(b2.Estado) = 'activa') as Existencias_Totales
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.ID_Producto = %s 
                  AND p.ID_Empresa = %s
                  AND p.Estado = 'activo'
            """, (id_empresa, id_bodega, id_producto, id_empresa))
            
            producto = cursor.fetchone()
            
            if producto:
                return jsonify({
                    'success': True,
                    'id_producto': producto['ID_Producto'],
                    'codigo': producto['COD_Producto'],
                    'descripcion': producto['Descripcion'],
                    'existencias': float(producto['Existencias']),
                    'existencias_totales': float(producto['Existencias_Totales']),
                    'bodega': producto['Bodega'],
                    'precios': {
                        'mercado': float(producto['Precio_Mercado'] or 0),
                        'mayorista': float(producto['Precio_Mayorista'] or 0),
                        'ruta': float(producto['Precio_Ruta'] or 0)
                    }
                })
            else:
                return jsonify({'success': False, 'error': 'Producto no encontrado'}), 404
                
    except Exception:
        logger.exception("Error al verificar stock para producto %s", id_producto)
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/categorias-productos')
@admin_or_bodega_required
def obtener_categorias_productos_venta():
    """
    Endpoint para obtener todas las categorías
    """
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto 
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()
            
            categorias_list = [
                {'id': categoria['ID_Categoria'], 'descripcion': categoria['Descripcion']}
                for categoria in categorias
            ]
            
            return jsonify(categorias_list)
            
    except Exception:
        logger.exception("Error al obtener categorías de productos")
        return jsonify({'error': 'Error interno del servidor'}), 500


@admin_bp.route('/ventas/confirmar-entrega/<int:id_factura>', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("CONFIRMAR_ENTREGA")
def admin_confirmar_entrega(id_factura):
    id_empresa = get_empresa_id()
    id_usuario = current_user.id

    ID_SEPARADOR = 11
    ID_CATEGORIA_HUEVOS = 1
    ID_BODEGA_EMPAQUE = 1

    # GET request: solo lectura
    if request.method == 'GET':
        try:
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT f.*, c.Nombre as Cliente, c.RUC_CEDULA as RUC_Cliente,
                           c.tipo_cliente, c.perfil_cliente, c.Saldo_Pendiente_Total
                    FROM facturacion f
                    LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                """, (id_factura, id_empresa))
                factura = cursor.fetchone()

                if not factura:
                    flash('Factura no encontrada', 'danger')
                    return redirect(url_for('admin.admin_ventas_salidas'))

                if factura['Estado'] != 'Activa':
                    flash('La factura no está activa', 'danger')
                    return redirect(url_for('admin.admin_ventas_salidas'))

                if factura['Credito_Contado'] != 2:
                    flash('Esta factura ya ha sido liquidada / no está en reparto', 'danger')
                    return redirect(url_for('admin.admin_ventas_salidas'))

                cursor.execute("""
                    SELECT df.*, p.Descripcion, p.COD_Producto, p.ID_Categoria
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                    ORDER BY df.ID_Detalle ASC
                """, (id_factura,))
                detalles = cursor.fetchall()

                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY ID_MetodoPago")
                metodos_pago = cursor.fetchall()

            return render_template(
                'admin/ventas/confirmar_entrega.html',
                factura=factura,
                detalles=detalles,
                metodos_pago=metodos_pago,
                total_productos=len(detalles),
                total_cajillas_huevos=sum(float(d['Cantidad']) for d in detalles if d['ID_Categoria'] == ID_CATEGORIA_HUEVOS)
            )
        except Exception:
            logger.exception("Error al cargar pantalla de confirmación para factura %s", id_factura)
            flash('Error interno al cargar pantalla de confirmación', 'danger')
            return redirect(url_for('admin.admin_ventas_salidas'))

    # POST: lectura + escritura en una sola transacción atómica con bloqueos FOR UPDATE
    try:
        tipo_venta = request.form.get('tipo_venta')  # 'contado' o 'credito'
        fecha_vencimiento = request.form.get('fecha_vencimiento')
        observacion_adicional = request.form.get('observacion_adicional', '')

        metodos_pago_ids = request.form.getlist('metodo_pago_id[]')
        montos_pago = request.form.getlist('monto_pago[]')
        referencias_pago = request.form.getlist('referencia_pago[]')

        if tipo_venta not in ('contado', 'credito'):
            return jsonify({'success': False, 'error': 'Debe seleccionar el tipo de venta (Contado o Crédito)'}), 400

        with get_db_cursor(commit=True) as cursor:
            # 1. Bloquear factura de la empresa
            cursor.execute("""
                SELECT f.*, c.Nombre as Cliente, c.RUC_CEDULA as RUC_Cliente,
                       c.tipo_cliente, c.perfil_cliente
                FROM facturacion f
                LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                FOR UPDATE
            """, (id_factura, id_empresa))
            factura = cursor.fetchone()

            if not factura:
                return jsonify({'success': False, 'error': 'Factura no encontrada'}), 404
            if factura['Estado'] != 'Activa':
                return jsonify({'success': False, 'error': 'La factura no está activa'}), 400
            if factura['Credito_Contado'] != 2:
                return jsonify({'success': False, 'error': 'Esta factura ya ha sido liquidada / no está en reparto'}), 400

            # Bloquear cliente
            if factura.get('IDCliente'):
                cursor.execute("""
                    SELECT ID_Cliente, Saldo_Pendiente_Total
                    FROM clientes
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (factura['IDCliente'], id_empresa))
                cursor.fetchone()

            # Obtener detalles ordenados por ID_Detalle
            cursor.execute("""
                SELECT df.*, p.Descripcion, p.COD_Producto, p.ID_Categoria
                FROM detalle_facturacion df
                INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                WHERE df.ID_Factura = %s
                ORDER BY df.ID_Detalle ASC
            """, (id_factura,))
            detalles = cursor.fetchall()

            # Métodos de pago reales desde BD
            cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago")
            metodos_db = {int(m['ID_MetodoPago']): m['Nombre'] for m in cursor.fetchall()}

            # Obtener bodega principal de la factura desde el movimiento original activo
            cursor.execute("""
                SELECT ID_Bodega FROM movimientos_inventario 
                WHERE ID_Factura_Venta = %s
                  AND ID_Empresa = %s
                  AND LOWER(Estado) = 'activa'
                LIMIT 1
            """, (id_factura, id_empresa))
            bodega_info = cursor.fetchone()
            id_bodega_principal = bodega_info['ID_Bodega'] if bodega_info else 1

            # Obtener tipo de movimiento de devolución
            cursor.execute("""
                SELECT ID_TipoMovimiento FROM catalogo_movimientos 
                WHERE Descripcion LIKE '%Devolución Venta%' 
                LIMIT 1
            """)
            tipo_dev_info = cursor.fetchone()
            id_tipo_devolucion = tipo_dev_info['ID_TipoMovimiento'] if tipo_dev_info else 11

            # Contar ocurrencias por ID_Producto para mapear de forma segura cuando haya líneas duplicadas/bonificación
            conteo_por_producto = {}
            for det in detalles:
                pid = det['ID_Producto']
                conteo_por_producto[pid] = conteo_por_producto.get(pid, 0) + 1
            indice_por_producto = {}

            subtotal_venta_final = Decimal('0.00')
            total_cajillas_huevos_final = 0.0
            devoluciones_a_realizar = []

            for det in detalles:
                id_detalle = det['ID_Detalle']
                id_producto = det['ID_Producto']
                if id_producto == ID_SEPARADOR:
                    continue

                cant_original = Decimal(str(det['Cantidad']))
                precio = Decimal(str(det['Costo']))

                # Priorizar campo por ID_Detalle; fallback seguro por ID_Producto (indexado si hay duplicados)
                campo_detalle = f'cantidad_detalle_{id_detalle}'
                if campo_detalle in request.form:
                    cant_entregada_str = request.form.get(campo_detalle, str(cant_original))
                else:
                    lista_prod = request.form.getlist(f'cantidad_{id_producto}')
                    occ_idx = indice_por_producto.get(id_producto, 0)
                    indice_por_producto[id_producto] = occ_idx + 1
                    if len(lista_prod) > occ_idx:
                        cant_entregada_str = lista_prod[occ_idx]
                    elif len(lista_prod) == 1 and conteo_por_producto.get(id_producto, 1) == 1:
                        cant_entregada_str = lista_prod[0]
                    else:
                        cant_entregada_str = str(cant_original)

                try:
                    cant_entregada = Decimal(str(cant_entregada_str))
                except (InvalidOperation, ValueError):
                    raise ValueError(f"Cantidad entregada inválida para {det['Descripcion']}")

                if cant_entregada < 0:
                    raise ValueError("La cantidad entregada no puede ser negativa")
                if cant_entregada > cant_original:
                    raise ValueError(
                        f"La cantidad entregada ({cant_entregada}) no puede ser mayor a la cantidad original ({cant_original})"
                    )

                cant_devuelta = cant_original - cant_entregada
                total_linea = cant_entregada * precio
                subtotal_venta_final += total_linea

                # Actualizar estrictamente por ID_Detalle para evitar colisiones entre líneas del mismo producto
                cursor.execute("""
                    UPDATE detalle_facturacion 
                    SET Cantidad = %s, Total = %s
                    WHERE ID_Detalle = %s AND ID_Factura = %s
                """, (float(cant_entregada), float(total_linea), id_detalle, id_factura))

                if cant_devuelta > 0:
                    devoluciones_a_realizar.append({
                        'id_producto': id_producto,
                        'cantidad': cant_devuelta,
                        'precio': precio,
                        'subtotal': cant_devuelta * precio
                    })
                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                    """, (id_bodega_principal, id_producto, float(cant_devuelta)))

                if det['ID_Categoria'] == ID_CATEGORIA_HUEVOS:
                    total_cajillas_huevos_final += float(cant_entregada)

            # Aplicar descuento de la factura al total final
            descuento_factura = Decimal(str(factura.get('Descuento') or 0))
            if descuento_factura < Decimal('0'):
                descuento_factura = Decimal('0')
            if descuento_factura > subtotal_venta_final:
                descuento_factura = subtotal_venta_final
            total_venta_final = max(Decimal('0.00'), subtotal_venta_final - descuento_factura)

            # Procesar separadores si corresponde
            separadores_detalle = next((d for d in detalles if d['ID_Producto'] == ID_SEPARADOR), None)
            if separadores_detalle:
                cant_separadores_original = Decimal(str(separadores_detalle['Cantidad']))
                separadores_entre_cajillas = total_cajillas_huevos_final
                separadores_base_extra = (total_cajillas_huevos_final // 10) * 2
                new_separadores_qty = Decimal(str(separadores_entre_cajillas + separadores_base_extra))

                if new_separadores_qty < cant_separadores_original:
                    separadores_devueltos = cant_separadores_original - new_separadores_qty

                    cursor.execute("""
                        UPDATE detalle_facturacion 
                        SET Cantidad = %s, Total = 0
                        WHERE ID_Detalle = %s AND ID_Factura = %s
                    """, (float(new_separadores_qty), separadores_detalle['ID_Detalle'], id_factura))

                    cursor.execute("""
                        INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
                    """, (ID_BODEGA_EMPAQUE, ID_SEPARADOR, float(separadores_devueltos)))

                    devoluciones_a_realizar.append({
                        'id_producto': ID_SEPARADOR,
                        'cantidad': separadores_devueltos,
                        'precio': Decimal('0.00'),
                        'subtotal': Decimal('0.00')
                    })

            # Registrar movimiento de inventario por devolución si hubo cambios (Estado = 'Activa')
            if devoluciones_a_realizar:
                observacion_dev = f"Devolución parcial por ajuste en entrega - Factura #{id_factura}"
                cursor.execute("""
                    INSERT INTO movimientos_inventario (
                        ID_TipoMovimiento, ID_Bodega, Fecha, Tipo_Compra,
                        Observacion, ID_Empresa, ID_Usuario_Creacion, Estado,
                        ID_Factura_Venta
                    )
                    VALUES (%s, %s, CURDATE(), NULL, %s, %s, %s, 'Activa', %s)
                """, (id_tipo_devolucion, id_bodega_principal, observacion_dev, id_empresa, id_usuario, id_factura))

                id_mov_dev = cursor.lastrowid

                for dev in devoluciones_a_realizar:
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario (
                            ID_Movimiento, ID_Producto, Cantidad, 
                            Costo_Unitario, Precio_Unitario, Subtotal,
                            ID_Usuario_Creacion
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (
                        id_mov_dev, dev['id_producto'], float(dev['cantidad']),
                        float(dev['precio']), float(dev['precio']), float(dev['subtotal']), id_usuario
                    ))

            # Actualizar el movimiento de inventario original (VENTA)
            cursor.execute("""
                SELECT ID_Movimiento FROM movimientos_inventario 
                WHERE ID_Factura_Venta = %s
                  AND ID_Empresa = %s
                  AND ID_TipoMovimiento != %s
                  AND LOWER(Estado) = 'activa'
                LIMIT 1
            """, (id_factura, id_empresa, id_tipo_devolucion))
            mov_venta = cursor.fetchone()
            if mov_venta:
                id_mov_venta = mov_venta['ID_Movimiento']
                tipo_compra_final = 'CREDITO' if tipo_venta == 'credito' else 'CONTADO'
                cursor.execute("""
                    UPDATE movimientos_inventario 
                    SET Tipo_Compra = %s
                    WHERE ID_Movimiento = %s
                """, (tipo_compra_final, id_mov_venta))

                cursor.execute("DELETE FROM detalle_movimientos_inventario WHERE ID_Movimiento = %s", (id_mov_venta,))
                cursor.execute("SELECT ID_Producto, Cantidad, Costo, Total FROM detalle_facturacion WHERE ID_Factura = %s", (id_factura,))
                detalles_nuevos = cursor.fetchall()
                for dn in detalles_nuevos:
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario (
                            ID_Movimiento, ID_Producto, Cantidad, 
                            Costo_Unitario, Precio_Unitario, Subtotal,
                            ID_Usuario_Creacion
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (id_mov_venta, dn['ID_Producto'], dn['Cantidad'], dn['Costo'], dn['Costo'], dn['Total'], id_usuario))

            # Actualizar observaciones de la factura
            nueva_obs = factura['Observacion'] or ''
            if 'EN REPARTO / POR CONFIRMAR' in nueva_obs:
                nueva_obs = nueva_obs.replace('EN REPARTO / POR CONFIRMAR', f'ENTREGA CONFIRMADA ({tipo_venta.upper()})')
            else:
                nueva_obs += f" | ENTREGA CONFIRMADA ({tipo_venta.upper()})"
            if observacion_adicional:
                nueva_obs += f" | {observacion_adicional}"

            # PROCESAR PAGOS/CXC según tipo de venta final
            metodos_pago_list = []
            total_pagado = Decimal('0.00')
            monto_efectivo = Decimal('0.00')

            if tipo_venta == 'contado':
                for i in range(len(metodos_pago_ids)):
                    if i < len(montos_pago) and montos_pago[i]:
                        try:
                            monto = Decimal(str(montos_pago[i]))
                        except (InvalidOperation, ValueError):
                            raise ValueError("Monto de pago inválido")
                        if monto > 0:
                            try:
                                id_mp = int(metodos_pago_ids[i])
                            except (ValueError, TypeError):
                                raise ValueError("ID de método de pago inválido")
                            if id_mp not in metodos_db:
                                raise ValueError(f"Método de pago no válido (ID: {id_mp})")
                            nombre_metodo = metodos_db[id_mp]
                            metodos_pago_list.append({
                                'id_metodo': id_mp,
                                'nombre': nombre_metodo,
                                'monto': float(monto),
                                'referencia': referencias_pago[i] if i < len(referencias_pago) else ''
                            })
                            total_pagado += monto
                            if _es_metodo_efectivo(nombre_metodo):
                                monto_efectivo += monto

                # Si no se ingresaron pagos detallados, asumir efectivo completo
                if not metodos_pago_list:
                    total_pagado = total_venta_final
                    monto_efectivo = total_venta_final
                    metodos_pago_list.append({
                        'id_metodo': 1,
                        'nombre': metodos_db.get(1, 'Efectivo'),
                        'monto': float(total_venta_final),
                        'referencia': ''
                    })

                if total_pagado < total_venta_final - Decimal('0.01'):
                    raise ValueError(
                        f"El total pagado (C${float(total_pagado):,.2f}) es menor al total final de la venta (C${float(total_venta_final):,.2f}). Para ventas de contado debe cancelar el monto completo."
                    )
                if total_pagado > total_venta_final + Decimal('0.01'):
                    raise ValueError(
                        f"El total pagado (C${float(total_pagado):,.2f}) excede el monto final de la venta (C${float(total_venta_final):,.2f})."
                    )

                if monto_efectivo > 0:
                    desc_pago = f"Pago entrega - Factura #{id_factura} - Cliente: {factura['Cliente']}"
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto, 
                            ID_Factura, ID_Usuario, Estado, Referencia_Documento
                        )
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO', %s)
                    """, (desc_pago, float(monto_efectivo), id_factura, id_usuario, f'FAC-{id_factura:05d}'))

                cursor.execute("""
                    UPDATE clientes 
                    SET Fecha_Ultimo_Movimiento = NOW(),
                        ID_Ultima_Factura = %s
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (id_factura, factura['IDCliente'], id_empresa))

            elif tipo_venta == 'credito':
                saldo_pendiente = total_venta_final
                if not fecha_vencimiento:
                    fecha_vencimiento = (date.today() + timedelta(days=30)).isoformat()

                cursor.execute("""
                    INSERT INTO cuentas_por_cobrar (
                        Fecha, ID_Cliente, Num_Documento, Observacion,
                        Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                        ID_Empresa, Saldo_Pendiente, ID_Factura, ID_Usuario_Creacion
                    )
                    VALUES (CURDATE(), %s, %s, %s, %s, 1, %s, %s, %s, %s, %s)
                """, (
                    factura['IDCliente'], f'FAC-{id_factura:05d}', f"Saldo de entrega factura #{id_factura}",
                    fecha_vencimiento, float(saldo_pendiente), id_empresa, float(saldo_pendiente), id_factura, id_usuario
                ))

                # Actualización atómica del saldo del cliente bajo bloqueo FOR UPDATE
                cursor.execute("""
                    UPDATE clientes 
                    SET Saldo_Pendiente_Total = COALESCE(Saldo_Pendiente_Total, 0) + %s,
                        Fecha_Ultimo_Movimiento = NOW(),
                        ID_Ultima_Factura = %s
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (float(saldo_pendiente), id_factura, factura['IDCliente'], id_empresa))

                try:
                    from helpers.cruce_cuentas import procesar_compensacion_vinculada
                    res_cruce = procesar_compensacion_vinculada(
                        cursor,
                        id_cliente=factura['IDCliente'],
                        id_empresa=id_empresa,
                        id_usuario=id_usuario,
                        observacion=f"Compensación automática por Entrega Factura #{id_factura}"
                    )
                    if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                        flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                except Exception:
                    logger.exception("Error en auto-compensación cruce al confirmar entrega factura #%s", id_factura)

            metodos_pago_json = json.dumps(metodos_pago_list, ensure_ascii=False) if metodos_pago_list else None
            es_credito_final = 1 if tipo_venta == 'credito' else 0

            cursor.execute("""
                UPDATE facturacion 
                SET Credito_Contado = %s,
                    Observacion = %s,
                    metodos_pago = %s
                WHERE ID_Factura = %s AND ID_Empresa = %s
            """, (es_credito_final, nueva_obs, metodos_pago_json, id_factura, id_empresa))

        flash(f'✅ Entrega de Factura #{id_factura} confirmada exitosamente como {tipo_venta.upper()}!', 'success')
        return jsonify({
            'success': True,
            'redirect_url': url_for('admin.admin_generar_ticket', id_factura=id_factura)
        })

    except ValueError as ve:
        flash(str(ve), 'danger')
        return jsonify({'success': False, 'error': str(ve)}), 400
    except Exception:
        logger.exception("Error al confirmar entrega de factura %s", id_factura)
        return jsonify({'success': False, 'error': 'Error interno al confirmar la entrega'}), 500


@admin_bp.route('/ventas/cliente/crear_rapido', methods=['POST'])
@admin_or_bodega_required
def admin_cliente_crear_rapido():
    try:
        data = request.get_json(silent=True) or {}
        nombre = (data.get('nombre') or '').strip()
        if not nombre:
            return jsonify({'success': False, 'error': 'El nombre es obligatorio'}), 400
        
        id_empresa = get_empresa_id()
        id_usuario = int(current_user.id)
        
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                INSERT INTO clientes (Nombre, ID_Empresa, Estado, tipo_cliente, perfil_cliente, ID_Usuario_Creacion)
                VALUES (%s, %s, 'ACTIVO', 'Comun', 'Mercado', %s)
            """, (nombre, id_empresa, id_usuario))
            
            new_id = cursor.lastrowid
            
            return jsonify({
                'success': True,
                'cliente': {
                    'id': new_id,
                    'nombre': nombre,
                    'ruc': '',
                    'telefono': '',
                    'direccion': '',
                    'perfil': 'Mercado',
                    'tipo': 'Comun',
                    'saldo': 0.00
                }
            })
    except Exception:
        logger.exception("Error en admin_cliente_crear_rapido")
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500
