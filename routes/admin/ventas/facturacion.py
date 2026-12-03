# -*- coding: utf-8 -*-
import logging
from decimal import Decimal
import threading
import time as time_module
import traceback
from flask import render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user, login_required
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp

_DESCUENTO_ADMIN_LOCK = threading.Lock()
_COLUMNA_DESCUENTO_ADMIN_VERIFICADA = False

def _asegurar_columna_descuento_facturacion(cursor):
    """Asegura que la columna Descuento exista en facturacion sin bloqueos de concurrencia."""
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

            try:
                with get_db_cursor(True) as ddl_cursor:
                    ddl_cursor.execute("SHOW COLUMNS FROM facturacion LIKE 'Descuento'")
                    if not ddl_cursor.fetchone():
                        ddl_cursor.execute(
                            "ALTER TABLE facturacion ADD COLUMN Descuento DECIMAL(10,2) NOT NULL DEFAULT 0.00"
                        )
                _COLUMNA_DESCUENTO_ADMIN_VERIFICADA = True
                return True
            except Exception as ddl_err:
                time_module.sleep(0.2)
                cursor.execute("SHOW COLUMNS FROM facturacion LIKE 'Descuento'")
                if cursor.fetchone():
                    _COLUMNA_DESCUENTO_ADMIN_VERIFICADA = True
                    return True
                print(f"⚠️ No se pudo verificar/crear columna Descuento en facturacion: {ddl_err}")
                return False
        except Exception as e:
            print(f"⚠️ No se pudo verificar/crear columna Descuento en facturacion: {e}")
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
        with get_db_cursor(True) as cursor:
            # Consultar en ambos tipos de facturas (Admin y Ruta) el último precio de este cliente
            cursor.execute("""
                SELECT Precio FROM (
                    SELECT df.Costo AS Precio, f.Fecha_Creacion
                    FROM detalle_facturacion df
                    INNER JOIN facturacion f ON df.ID_Factura = f.ID_Factura
                    WHERE f.IDCliente = %s AND df.ID_Producto = %s AND f.Estado = 'Activa'
                    
                    UNION ALL
                    
                    SELECT dfr.Precio, fr.Fecha_Creacion
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                    WHERE fr.ID_Cliente = %s AND dfr.ID_Producto = %s AND fr.Estado = 'Activa'
                ) AS combinado
                ORDER BY Fecha_Creacion DESC
                LIMIT 1
            """, (id_cliente, id_producto, id_cliente, id_producto))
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
    except Exception as e:
        print(f"Error al obtener último precio del cliente (admin): {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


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

        with get_db_cursor(commit=False) as cursor:
            # Construir condiciones WHERE dinámicamente
            where_conditions = []
            params = []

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
                    COALESCE((SELECT SUM(Total) FROM detalle_facturacion df 
                     WHERE df.ID_Factura = f.ID_Factura), 0) as Total_Venta,
                    CASE 
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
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
            fecha_sql_where = ("WHERE " + " AND ".join(fecha_conditions)) if fecha_conditions else ""

            # ========== CONSULTAS DE RESUMEN FINANCIERO OPTIMIZADAS ==========
            cursor.execute(f"""
                SELECT 
                    COALESCE(SUM(df.Total), 0) as Ventas_Totales,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado = 0 THEN df.Total ELSE 0 END), 0) as Ventas_Contado,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado IN (1, 2) THEN df.Total ELSE 0 END), 0) as Ventas_Credito
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.Estado = 'Activa'
                    {fecha_sql_and}
            """, tuple(fecha_params))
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
                    {fecha_sql_and}
            """, tuple(fecha_params))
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
                    f.Estado,
                    COUNT(DISTINCT f.ID_Factura) as cantidad,
                    COALESCE(SUM(df.Total), 0) as total_monto
                FROM facturacion f
                LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                {fecha_sql_where}
                GROUP BY f.Estado
            """, tuple(fecha_params))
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
    except Exception as e:
        flash(f'Error al cargar ventas: {str(e)}', 'error')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/ventas/crear', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("CREAR_VENTA")
def admin_crear_venta():

    try:
        # Obtener ID de empresa y usuario desde la sesión
        id_empresa = session.get('id_empresa', 1)
        id_usuario = current_user.id
        
        if not id_empresa:
            flash('No se pudo determinar la empresa', 'error')
            return redirect(url_for('admin.admin_ventas_salidas'))
        
        if not id_usuario:
            flash('Usuario no autenticado', 'error')
            return redirect(url_for('admin.admin_ventas_salidas'))

        with get_db_cursor(True) as cursor:
            # Obtener el ID_TipoMovimiento para VENTAS
            cursor.execute("""
                SELECT ID_TipoMovimiento, Descripcion, Letra 
                FROM catalogo_movimientos 
                WHERE Descripcion LIKE '%Venta%' OR Letra = 'S' 
                LIMIT 1
            """)
            tipo_movimiento = cursor.fetchone()
            
            if not tipo_movimiento:
                flash('Error: No se encontró el tipo de movimiento para ventas en el catálogo', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            id_tipo_movimiento = tipo_movimiento['ID_TipoMovimiento']
            
            # Obtener clientes con su perfil y saldo pendiente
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
                WHERE c.Estado = 'ACTIVO' AND (c.ID_Empresa = %s OR c.ID_Empresa IS NULL)
                ORDER BY c.perfil_cliente, c.Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()
            
            # Obtener bodega principal
            cursor.execute("SELECT ID_Bodega, Nombre FROM bodegas WHERE Estado = 1 ORDER BY ID_Bodega LIMIT 1")
            bodega_principal = cursor.fetchone()
            if not bodega_principal:
                flash('Error: No hay bodegas activas en el sistema', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            id_bodega_principal = bodega_principal['ID_Bodega']
            
            # Obtener todas las bodegas para el filtro
            cursor.execute("SELECT ID_Bodega, Nombre FROM bodegas WHERE Estado = 1 ORDER BY Nombre")
            todas_bodegas = cursor.fetchall()
            
            # Obtener categorías de productos
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto 
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()
            
            # Obtener productos con los 3 tipos de precio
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
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.Estado = 'activo' 
                AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY c.Descripcion, p.Descripcion, b.Nombre
            """, (id_empresa,))
            productos = cursor.fetchall()
            
            # Obtener datos de la empresa
            cursor.execute("SELECT Nombre_Empresa, RUC, Direccion, Telefono FROM empresa WHERE ID_Empresa = %s", (id_empresa,))
            empresa_data = cursor.fetchone()
            
            # Obtener métodos de pago disponibles
            cursor.execute("""
                SELECT ID_MetodoPago, Nombre 
                FROM metodos_pago 
                ORDER BY ID_MetodoPago
            """)
            metodos_pago = cursor.fetchall()

        # Si es POST, procesar el formulario
        if request.method == 'POST':
            
            # Obtener datos del formulario
            id_cliente = request.form.get('id_cliente','').strip()
            tipo_venta = request.form.get('tipo_venta')
            observacion = request.form.get('observacion', '')
            fecha_vencimiento = request.form.get('fecha_vencimiento', '')

            # Obtener descuento si aplica
            try:
                descuento = max(0.0, float(request.form.get('descuento', '0') or 0))
            except (ValueError, TypeError):
                descuento = 0.0
            
            # Obtener métodos de pago del formulario
            metodos_pago_ids = request.form.getlist('metodo_pago_id[]')
            metodos_pago_nombres = request.form.getlist('metodo_pago_nombre[]')
            montos_pago = request.form.getlist('monto_pago[]')
            referencias_pago = request.form.getlist('referencia_pago[]')
            
            # Obtener productos del formulario
            productos_ids = request.form.getlist('producto_id[]')
            bodegas_ids = request.form.getlist('bodega_id[]')
            cantidades = request.form.getlist('cantidad[]')
            precios = request.form.getlist('precio[]')
            es_extra_list = request.form.getlist('es_extra[]')
            es_bonificacion_list = request.form.getlist('es_bonificacion[]')
            cantidad_sueltos_list = request.form.getlist('cantidad_sueltos[]')
            
            
            # Validaciones básicas
            if not id_cliente or not tipo_venta:
                error_msg = 'Cliente y tipo de venta son obligatorios'
                flash(error_msg, 'error')
                return render_template('admin/ventas/crear_venta.html',
                                    clientes=clientes,
                                    bodega_principal=bodega_principal,
                                    todas_bodegas=todas_bodegas,
                                    productos=productos,
                                    categorias=categorias,
                                    empresa=empresa_data,
                                    metodos_pago=metodos_pago,
                                    id_tipo_movimiento=id_tipo_movimiento)
            
            if not productos_ids or len(productos_ids) == 0:
                error_msg = 'Debe agregar al menos un producto a la venta'
                flash(error_msg, 'error')
                return render_template('admin/ventas/crear_venta.html',
                                    clientes=clientes,
                                    bodega_principal=bodega_principal,
                                    todas_bodegas=todas_bodegas,
                                    productos=productos,
                                    categorias=categorias,
                                    empresa=empresa_data,
                                    metodos_pago=metodos_pago,
                                    id_tipo_movimiento=id_tipo_movimiento)
            
            # Usar otro contexto para la transacción de la venta
            with get_db_cursor(True) as cursor:
                # Obtener perfil del cliente y saldo actual
                cursor.execute("""
                    SELECT tipo_cliente, perfil_cliente, Nombre, Saldo_Pendiente_Total, Saldo_Anticipos
                    FROM clientes 
                    WHERE ID_Cliente = %s
                """, (id_cliente,))
                
                cliente_data = cursor.fetchone()
                if not cliente_data:
                    raise Exception("Cliente no encontrado")
                
                tipo_cliente = cliente_data['tipo_cliente']
                perfil_cliente = cliente_data['perfil_cliente']
                nombre_cliente = cliente_data['Nombre']
                saldo_actual_cliente = float(cliente_data['Saldo_Pendiente_Total'] or 0)
                saldo_anticipos_cliente = float(cliente_data['Saldo_Anticipos'] or 0)
                
                
                # Verificar facturas pendientes (solo para información)
                cursor.execute("""
                    SELECT 
                        COUNT(*) as facturas_pendientes,
                        COALESCE(SUM(Saldo_Pendiente), 0) as total_pendiente
                    FROM cuentas_por_cobrar 
                    WHERE ID_Cliente = %s 
                    AND Estado IN ('Pendiente', 'Vencida')
                    AND Saldo_Pendiente > 0
                    AND ID_Factura IS NOT NULL
                """, (id_cliente,))
                
                # Definir CONSTANTES locales para validación
                ID_CATEGORIA_HUEVOS = 1
                
                estado_cuenta = cursor.fetchone()
                facturas_pendientes = estado_cuenta['facturas_pendientes'] or 0
                total_pendiente = float(estado_cuenta['total_pendiente'] or 0)
                
                if facturas_pendientes > 0:
                    observacion = f"{observacion} | Cliente tiene {facturas_pendientes} factura(s) pendiente(s) por C${total_pendiente:,.2f}"
                
                # Validar visibilidad de productos
                productos_invalidos = []
                for i, producto_id in enumerate(productos_ids):
                    is_extra = int(es_extra_list[i]) if i < len(es_extra_list) and es_extra_list[i] else 0
                    is_bonif = int(es_bonificacion_list[i]) if i < len(es_bonificacion_list) and es_bonificacion_list[i] else 0
                    sueltos = float(cantidad_sueltos_list[i]) if i < len(cantidad_sueltos_list) and cantidad_sueltos_list[i] else 0
                    
                    cursor.execute("SELECT ID_Categoria, Descripcion, Unidad_Medida FROM productos WHERE ID_Producto = %s", (producto_id,))
                    prod_info = cursor.fetchone()
                    if not prod_info:
                        continue
                    
                    id_categoria = prod_info['ID_Categoria']
                    es_caja = prod_info.get('Unidad_Medida') == 1
                    
                    raw_cajillas_qty = float(cantidades[i]) if cantidades[i] else 0
                    if es_caja and raw_cajillas_qty % 1 != 0:
                        cajillas = int(raw_cajillas_qty)
                        unidades = int(round((raw_cajillas_qty - cajillas) * 100))
                        cajillas_qty = cajillas + (unidades / 30.0)
                    else:
                        cajillas_qty = raw_cajillas_qty
                    
                    if id_categoria == ID_CATEGORIA_HUEVOS:
                        qty_total = cajillas_qty + (sueltos / 30.0)
                    else:
                        qty_total = cajillas_qty
                        
                    if qty_total <= 0:
                        continue
                        
                    # Omitir validación de visibilidad de categorías para extras/bonificaciones
                    if is_extra == 1 or is_bonif == 1:
                        continue
                    
                    cursor.execute("""
                        SELECT 
                            COUNT(*) as valido,
                            p.Descripcion,
                            c.Descripcion as categoria_nombre
                        FROM productos p
                        INNER JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                        INNER JOIN config_visibilidad_categorias cfg ON c.ID_Categoria = cfg.ID_Categoria
                        LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                        INNER JOIN config_visibilidad_bodegas cfgbod ON ib.ID_Bodega = cfgbod.ID_Bodega
                        WHERE p.ID_Producto = %s
                          AND cfg.tipo_cliente = %s
                          AND cfg.visible = 1
                          AND cfgbod.tipo_cliente = %s
                          AND cfgbod.visible = 1
                          AND p.Estado = 'activo'
                    """, (producto_id, tipo_cliente, tipo_cliente))
                    
                    resultado = cursor.fetchone()
                    if not resultado or resultado['valido'] == 0:
                        productos_invalidos.append({
                            'id': producto_id,
                            'nombre': prod_info['Descripcion'],
                            'categoria': resultado['categoria_nombre'] if resultado and resultado.get('categoria_nombre') else 'Desconocida o Bodega Inaccesible'
                        })
                
                if productos_invalidos:
                    productos_error = ", ".join([f"{p['nombre']} ({p['categoria']})" for p in productos_invalidos])
                    error_msg = f"Los siguientes productos no están disponibles para este cliente ({tipo_cliente}): {productos_error}"
                    
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                        return jsonify({'success': False, 'error': error_msg}), 400
                    else:
                        flash(error_msg, 'error')
                        return render_template('admin/ventas/crear_venta.html',
                                            clientes=clientes,
                                            bodega_principal=bodega_principal,
                                            todas_bodegas=todas_bodegas,
                                            productos=productos,
                                            categorias=categorias,
                                            empresa=empresa_data,
                                            metodos_pago=metodos_pago,
                                            id_tipo_movimiento=id_tipo_movimiento)
                
                
                # Calcular total de la venta
                total_venta = 0
                items_venta = []
                
                for i in range(len(productos_ids)):
                    id_producto = int(productos_ids[i])
                    is_extra = int(es_extra_list[i]) if i < len(es_extra_list) and es_extra_list[i] else 0
                    is_bonif = int(es_bonificacion_list[i]) if i < len(es_bonificacion_list) and es_bonificacion_list[i] else 0
                    sueltos = float(cantidad_sueltos_list[i]) if i < len(cantidad_sueltos_list) and cantidad_sueltos_list[i] else 0
                    
                    cursor.execute("SELECT ID_Categoria, Unidad_Medida FROM productos WHERE ID_Producto = %s", (id_producto,))
                    prod_info = cursor.fetchone()
                    if not prod_info:
                        continue
                        
                    id_categoria = prod_info['ID_Categoria']
                    es_caja = prod_info.get('Unidad_Medida') == 1
                    
                    raw_cajillas_qty = float(cantidades[i]) if cantidades[i] else 0
                    if es_caja and raw_cajillas_qty % 1 != 0:
                        cajillas = int(raw_cajillas_qty)
                        unidades = int(round((raw_cajillas_qty - cajillas) * 100))
                        cajillas_qty = cajillas + (unidades / 30.0)
                    else:
                        cajillas_qty = raw_cajillas_qty
                    
                    if id_categoria == ID_CATEGORIA_HUEVOS:
                        cantidad_total = cajillas_qty + (sueltos / 30.0)
                    else:
                        cantidad_total = cajillas_qty
                        
                    if cantidad_total <= 0:
                        continue
                        
                    if is_bonif == 1:
                        precio = 0.0
                        total_linea = 0.0
                    else:
                        precio = float(precios[i]) if precios[i] else 0.0
                        total_linea = cantidad_total * precio
                        total_venta += total_linea
                    
                    id_bodega_item = int(bodegas_ids[i]) if i < len(bodegas_ids) and bodegas_ids[i] else id_bodega_principal
                    
                    items_venta.append({
                        'id_producto': id_producto,
                        'id_bodega': id_bodega_item,
                        'cantidad': cantidad_total,
                        'precio': precio,
                        'total_linea': total_linea
                    })
                
                # --- AUTO-SPLIT DE INVENTARIO ---
                # Si una bodega no tiene suficiente stock, dividir automáticamente
                # y tomar de otras bodegas que sí tengan stock.
                items_venta_split = []
                stock_disponible_memoria = {}
                
                for item in items_venta:
                    cantidad_restante = item['cantidad']
                    id_bodega_preferida = item['id_bodega']
                    id_producto = item['id_producto']
                    precio = item['precio']
                    
                    # Consultar bodegas con stock para este producto, 
                    # dando prioridad a la bodega seleccionada.
                    cursor.execute("""
                        SELECT ID_Bodega, COALESCE(Existencias, 0) as Stock 
                        FROM inventario_bodega 
                        WHERE ID_Producto = %s AND Existencias > 0
                        ORDER BY 
                            CASE WHEN ID_Bodega = %s THEN 0 ELSE 1 END, 
                            ID_Bodega ASC
                    """, (id_producto, id_bodega_preferida))
                    
                    bodegas_con_stock = cursor.fetchall()
                    
                    for bs in bodegas_con_stock:
                        if cantidad_restante <= 0:
                            break
                            
                        b_id = bs['ID_Bodega']
                        key = (id_producto, b_id)
                        
                        # Cargar stock en memoria la primera vez
                        if key not in stock_disponible_memoria:
                            stock_disponible_memoria[key] = float(bs['Stock'])
                            
                        stock_disp = stock_disponible_memoria[key]
                        if stock_disp <= 0:
                            continue
                            
                        # Tomar lo que se pueda de esta bodega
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
                        
                    if cantidad_restante > 0.001:  # Margen de error para floats
                        cursor.execute("SELECT Descripcion FROM productos WHERE ID_Producto = %s", (id_producto,))
                        prod_row = cursor.fetchone()
                        producto_nombre = prod_row['Descripcion'] if prod_row else f"ID:{id_producto}"
                        raise Exception(f"Stock insuficiente para: {producto_nombre}. Faltan {cantidad_restante:,.2f} unidades en total sumando todas las bodegas.")
                        
                # Para la factura (cliente), agrupamos los items por producto y precio
                items_facturacion_dict = {}
                for item in items_venta:
                    key = (item['id_producto'], item['precio'])
                    if key not in items_facturacion_dict:
                        items_facturacion_dict[key] = {
                            'id_producto': item['id_producto'],
                            'cantidad': 0,
                            'precio': item['precio'],
                            'total_linea': 0
                        }
                    items_facturacion_dict[key]['cantidad'] += item['cantidad']
                    items_facturacion_dict[key]['total_linea'] += item['total_linea']
                    
                items_facturacion = list(items_facturacion_dict.values())
                # ---------------------------------
                
                # 🔥 PROCESAR PAGOS - Calcular cuánto pagó el cliente
                metodos_pago_list = []
                total_pagado = 0
                monto_efectivo = 0
                monto_usado_saldo_favor = 0
                
                for i in range(len(metodos_pago_ids)):
                    if i < len(montos_pago) and montos_pago[i]:
                        monto = float(montos_pago[i])
                        if monto > 0:
                            id_metodo = int(metodos_pago_ids[i])
                            nombre_metodo = metodos_pago_nombres[i] if i < len(metodos_pago_nombres) else ''
                            
                            metodo_pago = {
                                'id_metodo': id_metodo,
                                'nombre': nombre_metodo,
                                'monto': monto,
                                'referencia': referencias_pago[i] if i < len(referencias_pago) else ''
                            }
                            metodos_pago_list.append(metodo_pago)
                            total_pagado += monto
                            
                            if id_metodo == 5 or 'SALDO A FAVOR' in nombre_metodo.upper():
                                monto_usado_saldo_favor += monto
                            
                            if nombre_metodo.upper() in ['EFECTIVO', 'EFECTIVO CORDODAS', 'EFECTIVO DOLARES', 'CASH']:
                                monto_efectivo += monto
                
                # Validar que si usó "Saldo a Favor", el cliente tenga suficiente
                if monto_usado_saldo_favor > saldo_anticipos_cliente:
                    raise Exception(f'El monto pagado con Saldo a Favor (C${monto_usado_saldo_favor:,.2f}) excede el saldo disponible del cliente (C${saldo_anticipos_cliente:,.2f})')
                
                
                subtotal_productos = total_venta
                if descuento > subtotal_productos:
                    descuento = subtotal_productos
                total_venta = max(0.0, subtotal_productos - descuento)

                exceso_pago = 0
                if total_pagado > total_venta:
                    exceso_pago = total_pagado - total_venta
                
                # 🔥 LÓGICA PRINCIPAL: Determinar el saldo a crédito
                if tipo_venta == 'reparto':
                    saldo_pendiente = 0
                    total_pagado = 0
                    monto_efectivo = 0
                    metodos_pago_list = []
                    metodos_pago_json = None
                    observacion = f"{observacion} | EN REPARTO / POR CONFIRMAR"
                    fecha_vencimiento = None
                    exceso_pago = 0
                    monto_usado_saldo_favor = 0
                else:
                    total_pago_imputable = min(total_pagado, total_venta)
                    saldo_pendiente = total_venta - total_pago_imputable
                    
                    # Si hay saldo pendiente, necesitamos una fecha de vencimiento
                    if saldo_pendiente > 0:
                        if not fecha_vencimiento:
                            from datetime import date, timedelta
                            fecha_vencimiento = (date.today() + timedelta(days=30)).isoformat()
                        
                        # Agregar a la observación
                        observacion = f"{observacion} | PAGO PARCIAL: Pagó C${total_pagado:,.2f}, Saldo pendiente C${saldo_pendiente:,.2f} (Vence: {fecha_vencimiento})"
                    else:
                        if exceso_pago > 0:
                            observacion = f"{observacion} | PAGO EN EXCESO: Pagó C${total_pagado:,.2f}, Total Venta C${total_venta:,.2f} (Exceso C${exceso_pago:,.2f} acumulado a Saldo a Favor)"
                        else:
                            observacion = f"{observacion} | PAGO COMPLETO: Canceló el 100% de la factura"
                
                
                # 1. Crear factura
                import json
                
                # Guardar métodos de pago en JSON
                metodos_pago_json = json.dumps(metodos_pago_list, ensure_ascii=False) if metodos_pago_list else None
                
                # Credito_Contado: 1 si hay saldo pendiente, 0 si pagó todo, 2 si es reparto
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
                        saldo_actual_cliente,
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
                        saldo_actual_cliente
                    ))
                
                # Obtener el ID de la factura
                cursor.execute("SELECT LAST_INSERT_ID() as id_factura")
                id_factura = cursor.fetchone()['id_factura']
                
                total_cajillas_huevos = 0
                
                # CONSTANTES
                ID_CATEGORIA_HUEVOS = 1
                ID_BODEGA_EMPAQUE = 1
                
                # 2.A Procesar Detalle de Facturación (Agrupado para no mostrar duplicados al cliente)
                for item in items_facturacion:
                    # Insertar detalle de facturación
                    cursor.execute("""
                        INSERT INTO detalle_facturacion (
                            ID_Factura, ID_Producto, Cantidad, Costo, Total
                        )
                        VALUES (%s, %s, %s, %s, %s)
                    """, (id_factura, item['id_producto'], item['cantidad'], item['precio'], item['total_linea']))
                    
                    # Detectar productos de huevos para separadores
                    cursor.execute("SELECT ID_Categoria FROM productos WHERE ID_Producto = %s", (item['id_producto'],))
                    producto_cat = cursor.fetchone()
                    if producto_cat and producto_cat['ID_Categoria'] == ID_CATEGORIA_HUEVOS:
                        total_cajillas_huevos += item['cantidad']

                # 2.B Actualizar Inventarios y Validar Stock Físico (Desglosado por bodega)
                for item in items_venta_split:
                    # Verificar stock
                    cursor.execute("""
                        SELECT COALESCE(Existencias, 0) as Stock 
                        FROM inventario_bodega 
                        WHERE ID_Bodega = %s AND ID_Producto = %s
                    """, (item['id_bodega'], item['id_producto']))
                    
                    stock = cursor.fetchone()
                    stock_actual = stock['Stock'] if stock else 0
                    
                    if stock_actual < item['cantidad']:
                        cursor.execute("SELECT Descripcion FROM productos WHERE ID_Producto = %s", (item['id_producto'],))
                        producto_nombre = cursor.fetchone()['Descripcion']
                        raise Exception(f"Stock insuficiente para: {producto_nombre}. Bodega ID: {item['id_bodega']}. Stock actual: {stock_actual}")
                    
                    # Actualizar inventario
                    cursor.execute("""
                        UPDATE inventario_bodega 
                        SET Existencias = Existencias - %s
                        WHERE ID_Bodega = %s AND ID_Producto = %s
                    """, (item['cantidad'], item['id_bodega'], item['id_producto']))
                
                
                # 3. Procesar separadores (Control estricto deshabilitado a petición del usuario)
                separadores_totales = 0
                

                # 4. Registrar movimiento de inventario por cada bodega involucrada
                tipo_movimiento_str = 'CREDITO' if es_credito == 2 else ('CREDITO' if saldo_pendiente > 0 else 'CONTADO')
                
                # Agrupar items por bodega
                items_por_bodega = {}
                for item in items_venta_split:
                    b_id = item['id_bodega']
                    if b_id not in items_por_bodega:
                        items_por_bodega[b_id] = []
                    items_por_bodega[b_id].append(item)
                
                # Crear movimientos separados por cada bodega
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
                    
                    cursor.execute("SELECT LAST_INSERT_ID() as id_movimiento")
                    id_movimiento = cursor.fetchone()['id_movimiento']
                    
                    # 5. Insertar detalles del movimiento para esta bodega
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
                
                # (Registro de movimiento de separadores eliminado)
                
                # 6. Registrar pago en caja (si hay efectivo)
                if monto_efectivo > 0:
                    descripcion_pago = f"Venta {perfil_cliente} - Factura #{id_factura} - Cliente: {nombre_cliente}"
                    if saldo_pendiente > 0:
                        descripcion_pago = f"Abono inicial - {descripcion_pago}"
                    
                    if len(metodos_pago_list) > 1:
                        otros_metodos = [f'{p["nombre"]}: C${p["monto"]:,.2f}' 
                                        for p in metodos_pago_list 
                                        if p['nombre'].upper() not in ['EFECTIVO', 'EFECTIVO CORDODAS', 'EFECTIVO DOLARES', 'CASH']]
                        if otros_metodos:
                            descripcion_pago += f" (Efectivo únicamente - Otros métodos: {', '.join(otros_metodos)})"
                    
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto, 
                            ID_Factura, ID_Usuario, Referencia_Documento
                        )
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, %s)
                    """, (
                        descripcion_pago,
                        monto_efectivo,
                        id_factura,
                        id_usuario,
                        f'FAC-{id_factura:05d}'
                    ))
                else:
                    pass
                
                # 7. Crear cuenta por cobrar si hay saldo pendiente
                # Si el pago excedió el total de la venta actual (exceso_pago > 0), amortizar facturas pendientes anteriores del cliente
                if exceso_pago > 0 and saldo_actual_cliente > 0:
                    cursor.execute("""
                        SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente, Fecha_Vencimiento
                        FROM cuentas_por_cobrar
                        WHERE ID_Cliente = %s
                          AND Estado IN ('Pendiente', 'Vencida')
                          AND Saldo_Pendiente > 0
                        ORDER BY Fecha_Vencimiento ASC, ID_Movimiento ASC
                    """, (id_cliente,))
                    cxc_pendientes_anteriores = cursor.fetchall()

                    monto_a_distribuir = exceso_pago
                    for cxc in cxc_pendientes_anteriores:
                        if monto_a_distribuir <= 0:
                            break
                        saldo_doc = float(cxc['Saldo_Pendiente'])
                        monto_aplicar_cxc = min(monto_a_distribuir, saldo_doc)
                        nuevo_saldo_doc = saldo_doc - monto_aplicar_cxc
                        nuevo_estado_doc = 'Pagada' if nuevo_saldo_doc <= 0 else 'Pendiente'

                        cursor.execute("""
                            UPDATE cuentas_por_cobrar
                            SET Saldo_Pendiente = %s,
                                Estado = %s
                            WHERE ID_Movimiento = %s
                        """, (nuevo_saldo_doc, nuevo_estado_doc, cxc['ID_Movimiento']))

                        # Registrar en pagos_cuentascobrar para trazabilidad
                        id_mp_principal = metodos_pago_list[0]['id_metodo'] if metodos_pago_list else 1
                        cursor.execute("""
                            INSERT INTO pagos_cuentascobrar 
                            (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, ID_Usuario_Creacion)
                            VALUES (%s, %s, %s, %s, %s)
                        """, (
                            cxc['ID_Movimiento'],
                            monto_aplicar_cxc,
                            id_mp_principal,
                            f"Abono excedente desde Factura #{id_factura}",
                            id_usuario
                        ))

                        monto_a_distribuir -= monto_aplicar_cxc
                        saldo_actual_cliente = max(0.0, saldo_actual_cliente - monto_aplicar_cxc)

                    exceso_pago = monto_a_distribuir

                nuevo_saldo_anticipos = max(0.0, saldo_anticipos_cliente - monto_usado_saldo_favor + exceso_pago)
                
                if saldo_pendiente > 0:
                    
                    # 🔥 ACTUALIZAR SALDO PENDIENTE CONSOLIDADO DEL CLIENTE
                    nuevo_saldo = saldo_actual_cliente + saldo_pendiente
                    
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s
                    """, (nuevo_saldo, nuevo_saldo_anticipos, id_factura, id_cliente))
                    
                    
                    # Insertar registro en cuentas por cobrar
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
                    except Exception as e_cruce:
                        logging.error(f"Error en auto-compensación cruce: {e_cruce}")
                else:
                    # No hay crédito, solo actualizar última factura y saldo a favor
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Anticipos = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s
                    """, (nuevo_saldo_anticipos, id_factura, id_cliente))
                
                # Construir mensaje de éxito
                if es_credito == 2:
                    success_msg = f'✅ Venta {perfil_cliente} creada para reparto! Factura #{id_factura} - Total: C${total_venta:,.2f}'
                elif saldo_pendiente > 0:
                    success_msg = f'✅ Venta {perfil_cliente} creada! Factura #{id_factura} - Total: C${total_venta:,.2f} - Pagado: C${total_pagado:,.2f} - Saldo pendiente (crédito): C${saldo_pendiente:,.2f} - Vence: {fecha_vencimiento}'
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
        
        # Si es GET, mostrar el formulario
        return render_template('admin/ventas/crear_venta.html',
                            clientes=clientes,
                            bodega_principal=bodega_principal,
                            todas_bodegas=todas_bodegas,
                            productos=productos,
                            categorias=categorias,
                            empresa=empresa_data,
                            metodos_pago=metodos_pago,
                            id_tipo_movimiento=id_tipo_movimiento)
            
    except Exception as e:
        error_msg = f' Error al procesar venta: {str(e)}'
        print(f"{error_msg}")
        print(f"Traceback: {traceback.format_exc()}")
        
        if request.method == 'POST' and request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({
                'success': False,
                'error': error_msg
            }), 500
        
        flash(error_msg, 'error')
        return render_template('admin/ventas/crear_venta.html',
                            clientes=clientes if 'clientes' in locals() else [],
                            bodega_principal=bodega_principal if 'bodega_principal' in locals() else None,
                            todas_bodegas=todas_bodegas if 'todas_bodegas' in locals() else [],
                            productos=productos if 'productos' in locals() else [],
                            categorias=categorias if 'categorias' in locals() else [],
                            empresa=empresa_data if 'empresa_data' in locals() else None,
                            metodos_pago=metodos_pago if 'metodos_pago' in locals() else [],
                            id_tipo_movimiento=id_tipo_movimiento if 'id_tipo_movimiento' in locals() else None)


@admin_bp.route('/admin/ventas/ticket/<int:id_factura>')
@admin_or_bodega_required
def admin_generar_ticket(id_factura):
    try:
        from datetime import datetime
        
        with get_db_cursor(True) as cursor:
            # Obtener datos de la factura (usando SOLO facturacion)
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
                WHERE f.ID_Factura = %s
            """, (id_factura,))
            factura = cursor.fetchone()
            
            if not factura:
                flash('Factura no encontrada', 'error')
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
                flash('La factura no tiene detalles de productos', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            # Calcular total de la venta actual
            subtotal_productos = sum(float(detalle['Subtotal'] or 0) for detalle in detalles)
            descuento = float(factura.get('Descuento') or 0)
            if descuento > subtotal_productos:
                descuento = subtotal_productos
            total_venta_actual = max(0.0, subtotal_productos - descuento)
            
            # Marcar productos con precio 0 como Bonificación / Regalía para que el ticket refleje todo el inventario despachado
            for detalle in detalles:
                detalle['Es_Bonificacion'] = float(detalle.get('Precio') or 0) <= 0
            
            # (El saldo pendiente se calculará después de obtener el abono)
            
            # Obtener abono/cliente (si es contado, el pago es el total de la venta; si es crédito, se suma lo registrado en caja)
            abono_cliente = 0
            concepto_abono = ''
            fecha_abono = ''
            
            if factura['Credito_Contado'] == 0:  # CONTADO
                import json
                if factura['metodos_pago']:
                    try:
                        metodos_pago = json.loads(factura['metodos_pago'])
                        abono_cliente = sum(float(p.get('monto', 0)) for p in metodos_pago)
                        concepto_abono = "Pago realizado en efectivo/transferencia"
                        fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                    except:
                        abono_cliente = total_venta_actual
                        concepto_abono = "Pago en efectivo"
                        fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
                else:
                    abono_cliente = total_venta_actual
                    concepto_abono = "Pago en efectivo"
                    fecha_abono = datetime.now().strftime('%d/%m/%Y %H:%M')
            else:  # CRÉDITO
                # Buscar si hubo algún abono registrado para esta factura en caja_movimientos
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
            
            # El saldo anterior guardado históricamente en la factura
            saldo_anterior = float(factura['Saldo_Anterior_Cliente'] or 0)
            
            # El nuevo saldo pendiente se calcula matemáticamente para ser histórico de esta venta
            nuevo_saldo_cliente = saldo_anterior + total_venta_actual - abono_cliente
                
            # Calcular saldo total acumulado antes del pago/abono
            saldo_total = saldo_anterior + total_venta_actual
            
            # Obtener facturas pendientes del cliente (para mostrar en el ticket)
            cursor.execute("""
                SELECT 
                    cxc.Num_Documento,
                    cxc.Saldo_Pendiente,
                    cxc.Monto_Movimiento as Monto_Original,
                    cxc.Fecha_Vencimiento,
                    cxc.Estado,
                    DATE_FORMAT(cxc.Fecha_Vencimiento, '%%d/%%m/%%Y') as Fecha_Vencimiento_Formateada
                FROM cuentas_por_cobrar cxc
                WHERE cxc.ID_Cliente = %s 
                AND cxc.Estado IN ('Pendiente', 'Vencida')
                AND cxc.Saldo_Pendiente > 0
                ORDER BY 
                    CASE WHEN cxc.Fecha_Vencimiento < CURDATE() THEN 0 ELSE 1 END,
                    cxc.Fecha_Vencimiento ASC
            """, (factura['ID_Cliente'],))
            facturas_pendientes = cursor.fetchall()
            
            # Formatear valores para mostrar
            venta_realizada_formateada = f"C$ {total_venta_actual:,.2f}"
            saldo_anterior_formateado = f"C$ {saldo_anterior:,.2f}"
            abono_cliente_formateado = f"C$ {abono_cliente:,.2f}" if abono_cliente > 0 else ""
            nuevo_saldo_pendiente_formateado = f"C$ {nuevo_saldo_cliente:,.2f}"
            
            # Procesar métodos de pago para el ticket
            metodos_pago = []
            total_pagado = 0
            
            if factura['metodos_pago']:
                import json
                try:
                    metodos_pago = json.loads(factura['metodos_pago'])
                    total_pagado = sum(float(p.get('monto', 0)) for p in metodos_pago)
                except:
                    pass
            
            if factura['Credito_Contado'] == 0 and not metodos_pago:
                metodos_pago = [{
                    'nombre': 'Efectivo',
                    'monto': total_venta_actual,
                    'referencia': ''
                }]
                total_pagado = total_venta_actual
            
            # Formatear detalles
            for detalle in detalles:
                cantidad = float(detalle['Cantidad'])
                if cantidad.is_integer():
                    detalle['Cantidad_Formateada'] = f"{int(cantidad)}"
                else:
                    detalle['Cantidad_Formateada'] = f"{cantidad:,.2f}"
                detalle['Precio_Formateado'] = f"C$ {float(detalle['Precio']):,.2f}"
                detalle['Subtotal_Formateado'] = f"C$ {float(detalle['Subtotal']):,.2f}"
            
            hora_emision = datetime.now()
            
            # Obtener información de cuenta por cobrar para crédito
            cuenta_cobrar = None
            if factura['Credito_Contado'] == 1:
                cursor.execute("""
                    SELECT 
                        Saldo_Pendiente,
                        Fecha_Vencimiento,
                        Num_Documento
                    FROM cuentas_por_cobrar
                    WHERE ID_Factura = %s
                    AND Estado IN ('Pendiente', 'Vencida')
                    LIMIT 1
                """, (id_factura,))
                cuenta_cobrar = cursor.fetchone()
            
            # Preparar datos para el template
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
                             
    except Exception as e:
        flash(f'Error al generar ticket: {str(e)}', 'error')
        print(f"Error detallado: {traceback.format_exc()}")
        return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/admin/ventas/detalles/<int:id_factura>', methods=['GET'])
@bitacora_decorator("DETALLES_VENTA")
def admin_detalles_venta(id_factura):
    try:
        # Obtener ID de empresa desde la sesión
        id_empresa = session.get('id_empresa', 1)
        
        with get_db_cursor(True) as cursor:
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
                flash('Factura no encontrada o no pertenece a su empresa', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
            
            # 2. PROCESAR MÉTODOS DE PAGO
            import json
            metodos_pago = []
            total_pagado = 0
            
            if factura['metodos_pago']:
                try:
                    metodos_pago = json.loads(factura['metodos_pago'])
                    total_pagado = sum(float(p['monto']) for p in metodos_pago)
                except (json.JSONDecodeError, KeyError, ValueError) as e:
                    print(f"Error al decodificar métodos de pago: {e}")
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
                  AND Saldo_Pendiente > 0
                  AND Estado = 1
            """, (id_factura,))
            
            credito_info = cursor.fetchone()
            tiene_credito_pendiente = credito_info['Tiene_Credito_Pendiente'] > 0
            
            # 6. Obtener historial de pagos si es crédito (CORREGIDO)
            pagos = []
            if tiene_credito_pendiente:
                try:
                    cursor.execute("""
                        SELECT 
                            DATE_FORMAT(pc.Fecha, '%%d/%%m/%%Y %%H:%%i') as Fecha_Pago_Formateada,
                            pc.Fecha as Fecha_Original,
                            pc.Monto as Monto_Pago,
                            pc.Comentarios as Observacion,
                            COALESCE(mp.Nombre_Metodo, 
                                CASE 
                                    WHEN pc.ID_MetodoPago = 1 THEN 'Efectivo'
                                    WHEN pc.ID_MetodoPago = 2 THEN 'Transferencia'
                                    WHEN pc.ID_MetodoPago = 3 THEN 'Depósito Bancario'
                                    WHEN pc.ID_MetodoPago = 4 THEN 'Tarjeta Débito'
                                    WHEN pc.ID_MetodoPago = 5 THEN 'Tarjeta Crédito'
                                    WHEN pc.ID_MetodoPago = 6 THEN 'Cheque'
                                    ELSE CONCAT('Método ', pc.ID_MetodoPago)
                                END
                            ) as Forma_Pago,
                            pc.Detalles_Metodo as Numero_Comprobante,
                            pc.ID_MetodoPago
                        FROM pagos_cuentascobrar pc
                        LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
                        WHERE pc.ID_Movimiento IN (
                            SELECT ID_Movimiento 
                            FROM cuentas_por_cobrar 
                            WHERE ID_Factura = %s 
                              AND Estado = 1
                        )
                        ORDER BY pc.Fecha DESC
                    """, (id_factura,))
                    pagos = cursor.fetchall()
                except Exception as e:
                    print(f"Error al obtener pagos: {e}")
                    pagos = []
            
            # 7. Obtener datos del movimiento de inventario (si existe)
            movimiento_info = None
            if factura.get('ID_Movimiento'):
                cursor.execute("""
                    SELECT 
                        mi.ID_Movimiento,
                        DATE_FORMAT(mi.Fecha, '%%d/%%m/%%Y') as Fecha_Formateada,
                        mi.Fecha,
                        mi.Observacion,
                        mi.ID_Usuario_Creacion,
                        mi.Estado,
                        mi.ID_Bodega,
                        DATE_FORMAT(mi.Fecha, '%%d/%%m/%%Y %%H:%%i') as Fecha_Completa,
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
                                 
    except Exception as e:
        flash(f'Error al cargar detalles de la venta: {str(e)}', 'error')
        print(f"Error detallado: {traceback.format_exc()}")
        return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/ventas/anular/<int:id_factura>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("ANULAR_VENTA")
def admin_anular_venta(id_factura):
    """Anular una venta/factura existente - GET para mostrar datos, POST para procesar"""
    
    # Obtener datos de sesión
    id_empresa = session.get('id_empresa', 1)
    id_usuario = current_user.id
    
    if not id_empresa:
        return jsonify({'success': False, 'error': 'No se pudo determinar la empresa'}), 400
    
    if request.method == 'GET':
        # ============ OBTENER DATOS PARA MOSTRAR EN MODAL ============
        try:
            with get_db_cursor(True) as cursor:
                # 1. OBTENER DATOS PRINCIPALES DE LA FACTURA
                cursor.execute("""
                    SELECT 
                        f.ID_Factura,
                        f.Fecha,
                        f.Fecha_Creacion,
                        f.Estado,
                        f.Credito_Contado,
                        f.Observacion,
                        f.IDCliente,
                        c.Nombre as cliente_nombre,
                        c.RUC_CEDULA as cliente_ruc,
                        b.Nombre as bodega_nombre,
                        u.NombreUsuario as vendedor,
                        cpc.ID_Movimiento as id_cuenta_cobrar,
                        cpc.Estado as estado_cuenta,
                        cpc.Saldo_Pendiente,
                        DATE_FORMAT(f.Fecha_Creacion, '%d/%m/%Y') as fecha_corta,
                        DATE_FORMAT(f.Fecha_Creacion, '%d/%m/%Y') as fecha_creacion_corta,
                        DATE_FORMAT(f.Fecha_Creacion, '%d/%m/%Y %H:%i') as fecha_completa,
                        DATE_FORMAT(f.Fecha_Creacion, '%H:%i') as hora,
                        (SELECT SUM(Total) FROM detalle_facturacion WHERE ID_Factura = f.ID_Factura) as total_factura,
                        DATEDIFF(CURDATE(), DATE(f.Fecha_Creacion)) as dias_pasados
                    FROM facturacion f
                    LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                    LEFT JOIN cuentas_por_cobrar cpc ON f.ID_Factura = cpc.ID_Factura
                    LEFT JOIN movimientos_inventario mi ON f.ID_Factura = mi.ID_Factura_Venta AND mi.Estado = 'Activa'
                    LEFT JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
                    WHERE f.ID_Factura = %s 
                    AND f.ID_Empresa = %s
                    LIMIT 1
                """, (id_factura, id_empresa))
                
                venta = cursor.fetchone()
                
                if not venta:
                    return jsonify({'success': False, 'error': 'Venta/Factura no encontrada'}), 404
                
                if venta['Estado'] != 'Activa':
                    return jsonify({
                        'success': False, 
                        'error': f'Esta venta ya está {venta["Estado"].lower()}'
                    }), 400
                
                # 2. OBTENER PRODUCTOS DE LA VENTA
                cursor.execute("""
                    SELECT 
                        df.ID_Producto,
                        df.Cantidad,
                        df.Costo as precio_unitario,
                        df.Total as subtotal,
                        p.COD_Producto as codigo,
                        p.Descripcion,
                        p.Unidad_Medida
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                    ORDER BY df.ID_Detalle
                """, (id_factura,))
                
                productos = cursor.fetchall()
                
                # 3. OBTENER MOVIMIENTOS DE CAJA RELACIONADOS
                cursor.execute("""
                    SELECT 
                        cm.ID_Movimiento,
                        cm.Tipo_Movimiento,
                        cm.Descripcion,
                        cm.Monto,
                        DATE_FORMAT(cm.Fecha, '%d/%m/%Y %H:%i') as fecha_movimiento,
                        cm.Referencia_Documento,
                        cm.Estado as estado_caja,
                        cm.Es_Ajuste,
                        cm.Movimiento_Origen,
                        cm.Comentario_Ajuste,
                        DATE_FORMAT(cm.Fecha_Anulacion, '%d/%m/%Y %H:%i') as fecha_anulacion_caja,
                        ua.NombreUsuario as usuario_anula
                    FROM caja_movimientos cm
                    LEFT JOIN usuarios ua ON cm.ID_Usuario_Anula = ua.ID_Usuario
                    WHERE cm.ID_Factura = %s
                    ORDER BY 
                        CASE WHEN cm.Estado = 'ACTIVO' THEN 0 ELSE 1 END,
                        cm.Fecha DESC
                    LIMIT 10
                """, (id_factura,))
                
                movimientos_caja = cursor.fetchall()
                
                # 4. OBTENER PAGOS DE CUENTAS POR COBRAR (si es crédito)
                pagos_cxc = []
                if venta['Credito_Contado'] == 1:
                    cursor.execute("""
                        SELECT 
                            pxc.ID_Pago,
                            pxc.Monto,
                            pxc.Fecha_Pago,
                            pxc.Metodo_Pago,
                            DATE_FORMAT(pxc.Fecha_Pago, '%d/%m/%Y') as fecha_pago_formateada
                        FROM pagos_cxc pxc
                        WHERE pxc.ID_Factura = %s
                        ORDER BY pxc.Fecha_Pago DESC
                    """, (id_factura,))
                    pagos_cxc = cursor.fetchall()
                
                # 5. CALCULAR TOTALES
                total_productos = len(productos)
                total_cantidad = sum(float(p['Cantidad']) for p in productos)
                total_venta = sum(float(p['subtotal']) for p in productos) if productos else 0
                
                # 6. FORMATEAR DATOS PARA EL FRONTEND
                datos_venta = {
                    'id_factura': venta['ID_Factura'],
                    'fecha': venta['fecha_completa'],
                    'fecha_corta': venta['fecha_corta'],
                    'hora': venta['hora'],
                    'fecha_raw': venta['Fecha'].isoformat() if venta['Fecha'] else None,
                    'fecha_creacion_raw': venta['Fecha_Creacion'].isoformat() if venta['Fecha_Creacion'] else None,
                    'estado': venta['Estado'],
                    'tipo_venta': 'CONTADO' if venta['Credito_Contado'] == 0 else 'CRÉDITO',
                    'tipo_venta_raw': venta['Credito_Contado'],
                    'cliente': venta['cliente_nombre'] or 'Consumidor Final',
                    'cliente_ruc': venta['cliente_ruc'] or 'N/A',
                    'bodega': venta['bodega_nombre'] or 'No especificada',
                    'vendedor': venta['vendedor'] or 'Sistema',
                    'observacion': venta['Observacion'] or '',
                    'total_venta': total_venta,
                    'total_venta_formateado': f"C${total_venta:,.2f}",
                    'total_productos': total_productos,
                    'total_cantidad': total_cantidad,
                    'es_factura_pasada': venta['dias_pasados'] > 0,
                    'dias_pasados': venta['dias_pasados'],
                    'tiene_cuenta_cobrar': venta['id_cuenta_cobrar'] is not None,
                    'estado_cuenta': venta['estado_cuenta'],
                    'saldo_pendiente': float(venta['Saldo_Pendiente']) if venta['Saldo_Pendiente'] else 0,
                    'movimientos_caja': [
                        {
                            'id': m['ID_Movimiento'],
                            'tipo': m['Tipo_Movimiento'],
                            'descripcion': m['Descripcion'],
                            'monto': float(m['Monto']),
                            'fecha': m['fecha_movimiento'],
                            'referencia': m['Referencia_Documento'],
                            'estado': m['estado_caja'],
                            'es_ajuste': bool(m['Es_Ajuste']),
                            'movimiento_origen': m['Movimiento_Origen'],
                            'fecha_anulacion': m['fecha_anulacion_caja'],
                            'usuario_anula': m['usuario_anula']
                        }
                        for m in movimientos_caja
                    ],
                    'tiene_movimientos_caja': len(movimientos_caja) > 0,
                    'pagos_cxc': [
                        {
                            'id': p['ID_Pago'],
                            'monto': float(p['Monto']),
                            'fecha_pago': p['fecha_pago_formateada'],
                            'metodo_pago': p['Metodo_Pago']
                        }
                        for p in pagos_cxc
                    ],
                    'tiene_pagos_cxc': len(pagos_cxc) > 0,
                    'productos': [
                        {
                            'id': p['ID_Producto'],
                            'codigo': p['codigo'],
                            'descripcion': p['Descripcion'],
                            'cantidad': float(p['Cantidad']),
                            'precio_unitario': float(p['precio_unitario']),
                            'subtotal': float(p['subtotal']),
                            'unidad_medida': p['Unidad_Medida']
                        }
                        for p in productos
                    ]
                }
                
                return jsonify({
                    'success': True,
                    'venta': datos_venta,
                    'usuario_actual': {
                        'id': id_usuario,
                        'nombre': current_user.NombreUsuario if hasattr(current_user, 'NombreUsuario') else 'Usuario'
                    }
                })
                
        except Exception as e:
            print(f" Error obteniendo datos de venta #{id_factura}: {str(e)}")
            traceback.print_exc()
            
            return jsonify({
                'success': False,
                'error': f'Error interno al obtener datos: {str(e)}'
            }), 500
    
    elif request.method == 'POST':
        # ============ PROCESAR ANULACIÓN ============
        try:
            
            # Verificar usuario
            if not id_usuario:
                flash('Usuario no autenticado', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))

            # Obtener datos del formulario
            motivo_anulacion = request.form.get('motivo_anulacion', 'Anulación por usuario').strip()
            metodo_pago_original = request.form.get('metodo_pago_original', 'efectivo')
            hay_que_revertir_efectivo = request.form.get('revertir_efectivo', '0') == '1'
            comentario_reversion = request.form.get('comentario_reversion', '').strip()
            
            if not motivo_anulacion:
                motivo_anulacion = 'Anulación sin especificar motivo'
            
            with get_db_cursor(True) as cursor:
                # 1. VERIFICAR LA FACTURA/VENTA Y OBTENER DATOS COMPLETOS
                # IMPORTANTE: Buscar el movimiento con Estado = 'Activa' (con tilde)
                cursor.execute("""
                    SELECT 
                        f.ID_Factura,
                        f.Fecha,
                        f.Fecha_Creacion,
                        f.Estado,
                        f.Credito_Contado,
                        f.Observacion,
                        f.IDCliente,
                        c.Nombre as cliente_nombre,
                        c.RUC_CEDULA as cliente_ruc,
                        cpc.ID_Movimiento as id_cuenta_cobrar,
                        cpc.Estado as estado_cuenta,
                        cpc.Saldo_Pendiente,
                        mi.ID_Movimiento as id_movimiento_original,
                        mi.ID_Bodega as id_bodega_original,
                        (SELECT SUM(Total) FROM detalle_facturacion WHERE ID_Factura = f.ID_Factura) as total_factura,
                        (SELECT COUNT(*) FROM caja_movimientos WHERE ID_Factura = f.ID_Factura AND Estado = 'ACTIVO') as movimientos_caja_activos,
                        DATEDIFF(CURDATE(), DATE(f.Fecha_Creacion)) as dias_pasados
                    FROM facturacion f
                    LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN cuentas_por_cobrar cpc ON f.ID_Factura = cpc.ID_Factura
                    LEFT JOIN movimientos_inventario mi ON f.ID_Factura = mi.ID_Factura_Venta 
                        AND (mi.Estado = 'Activa' OR mi.Estado = 'ACTIVA')
                    WHERE f.ID_Factura = %s 
                    AND f.ID_Empresa = %s
                    ORDER BY mi.ID_Movimiento DESC
                    LIMIT 1
                """, (id_factura, id_empresa))
                
                venta = cursor.fetchone()
                
                if not venta:
                    flash('Venta/Factura no encontrada', 'error')
                    return redirect(url_for('admin.admin_ventas_salidas'))
                
                if venta['Estado'] != 'Activa':
                    flash(f'Esta venta ya está {venta["Estado"].lower()}', 'warning')
                    return redirect(url_for('admin.admin_ventas_salidas'))
                
                
                # Forzar reversión de efectivo si hay movimientos de caja activos
                if venta['movimientos_caja_activos'] > 0:
                    hay_que_revertir_efectivo = True
                
                # Validar cuenta por cobrar si es crédito
                if venta['Credito_Contado'] == 1 and venta['id_cuenta_cobrar']:
                    if venta['estado_cuenta'] == 'Pagada':
                        hay_que_revertir_efectivo = True
                    elif venta['estado_cuenta'] == 'Anulada':
                        flash('La cuenta por cobrar ya está anulada', 'warning')
                        return redirect(url_for('admin.admin_ventas_salidas'))
                
                # 2. OBTENER LOS PRODUCTOS VENDIDOS
                cursor.execute("""
                    SELECT 
                        df.ID_Producto,
                        df.Cantidad,
                        df.Costo,
                        df.Total as subtotal,
                        p.COD_Producto,
                        p.Descripcion,
                        p.Unidad_Medida
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                """, (id_factura,))
                
                productos_vendidos = cursor.fetchall()
                
                if not productos_vendidos:
                    flash('No hay productos en esta venta', 'error')
                    return redirect(url_for('admin.admin_ventas_salidas'))
                
                # Calcular total de la venta
                total_venta = sum(float(p['subtotal']) for p in productos_vendidos)
                
                # 3. DETERMINAR BODEGA
                id_bodega = None
                
                if venta['id_bodega_original']:
                    id_bodega = venta['id_bodega_original']
                    cursor.execute("SELECT Nombre FROM bodegas WHERE ID_Bodega = %s", (id_bodega,))
                    bodega = cursor.fetchone()
                    nombre_bodega = bodega['Nombre'] if bodega else "Desconocida"
                else:
                    cursor.execute("""
                        SELECT ID_Bodega, Nombre FROM bodegas WHERE Estado = 1 LIMIT 1
                    """)
                    bodega = cursor.fetchone()
                    if bodega:
                        id_bodega = bodega['ID_Bodega']
                        nombre_bodega = bodega['Nombre']
                    else:
                        flash('Error: No hay bodegas activas', 'error')
                        return redirect(url_for('admin.admin_ventas_salidas'))
                
                # ============ CAMBIAR ESTADO DE MOVIMIENTOS DE CAJA ============
                movimientos_caja_anulados = 0
                monto_total_revertido = 0
                
                
                cursor.execute("""
                    SELECT ID_Movimiento, Monto, Tipo_Movimiento, Estado, Descripcion, Es_Ajuste
                    FROM caja_movimientos 
                    WHERE (ID_Factura = %s OR Referencia_Documento = %s) AND Estado = 'ACTIVO'
                    ORDER BY Fecha DESC
                """, (id_factura, f'FAC-{id_factura:05d}'))
                
                movimientos_existentes = cursor.fetchall()
                
                if movimientos_existentes:
                    for movimiento in movimientos_existentes:
                        cursor.execute("""
                            UPDATE caja_movimientos 
                            SET Estado = 'ANULADO',
                                Fecha_Anulacion = NOW(),
                                ID_Usuario_Anula = %s,
                                Comentario_Ajuste = CONCAT(
                                    COALESCE(Comentario_Ajuste, ''), 
                                    CASE WHEN Comentario_Ajuste IS NOT NULL AND Comentario_Ajuste != '' THEN ' | ' ELSE '' END,
                                    'ANULADO POR ANULACIÓN DE VENTA #', %s, ': ', %s
                                )
                            WHERE ID_Movimiento = %s AND Estado = 'ACTIVO'
                        """, (id_usuario, id_factura, motivo_anulacion, movimiento['ID_Movimiento']))
                        
                        if cursor.rowcount > 0:
                            movimientos_caja_anulados += 1
                            monto_total_revertido += float(movimiento['Monto'] or 0)
                
                
                # 4. MODIFICAR EL MOVIMIENTO DE INVENTARIO ORIGINAL (NO CREAR NUEVO)
                if not venta['id_movimiento_original']:
                    flash('Error: No se encontró el movimiento de inventario original', 'error')
                    return redirect(url_for('admin.admin_ventas_salidas'))
                
                id_movimiento_original = venta['id_movimiento_original']
                
                # Preparar observación
                observacion_anulacion = f'ANULADA - Venta #{id_factura} - Cliente: {venta["cliente_nombre"]} - Motivo: {motivo_anulacion}'
                if comentario_reversion:
                    observacion_anulacion += f" - {comentario_reversion}"
                
                # CAMBIAR el tipo de movimiento a ANULACIÓN (ID 10) y estado a 'Anulada'
                cursor.execute("""
                    UPDATE movimientos_inventario 
                    SET ID_TipoMovimiento = 11,  -- Tipo ANULACIÓN
                        Estado = 'Anulada',
                        Observacion = %s,
                        Fecha_Modificacion = NOW(),
                        ID_Usuario_Modificacion = %s
                    WHERE ID_Movimiento = %s
                """, (observacion_anulacion, id_usuario, id_movimiento_original))
                
                
                # ELIMINAR detalles anteriores
                cursor.execute("""
                    DELETE FROM detalle_movimientos_inventario 
                    WHERE ID_Movimiento = %s
                """, (id_movimiento_original,))
                
                
                # INSERTAR nuevos detalles en el MISMO movimiento
                total_devolucion = 0
                productos_devueltos = []
                
                for producto in productos_vendidos:
                    cantidad = float(producto['Cantidad'])
                    costo = float(producto['Costo'])
                    subtotal = float(producto['subtotal'])
                    total_devolucion += subtotal
                    
                    cursor.execute("""
                        INSERT INTO detalle_movimientos_inventario (
                            ID_Movimiento, ID_Producto, Cantidad, 
                            Costo_Unitario, Precio_Unitario, Subtotal,
                            ID_Usuario_Creacion, Fecha_Creacion
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                    """, (id_movimiento_original, producto['ID_Producto'], cantidad, 
                          costo, costo, subtotal, id_usuario))
                    
                    # Devolver productos al inventario
                    cursor.execute("""
                        SELECT Existencias 
                        FROM inventario_bodega 
                        WHERE ID_Bodega = %s AND ID_Producto = %s
                    """, (id_bodega, producto['ID_Producto']))
                    
                    inventario = cursor.fetchone()
                    
                    if inventario:
                        nuevas_existencias = float(inventario['Existencias']) + cantidad
                        cursor.execute("""
                            UPDATE inventario_bodega 
                            SET Existencias = %s
                            WHERE ID_Bodega = %s AND ID_Producto = %s
                        """, (nuevas_existencias, id_bodega, producto['ID_Producto']))
                    else:
                        cursor.execute("""
                            INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                            VALUES (%s, %s, %s)
                        """, (id_bodega, producto['ID_Producto'], cantidad))
                    
                    productos_devueltos.append({
                        'codigo': producto['COD_Producto'],
                        'descripcion': producto['Descripcion'],
                        'cantidad': cantidad,
                        'precio': costo,
                        'total': subtotal
                    })
                
                
                # 5. ANULAR LA FACTURA
                nueva_observacion = f"{venta['Observacion'] or ''} | ANULADA: {motivo_anulacion}"
                if comentario_reversion:
                    nueva_observacion += f" | {comentario_reversion}"
                
                cursor.execute("""
                    UPDATE facturacion 
                    SET Estado = 'Anulada', Observacion = %s
                    WHERE ID_Factura = %s
                """, (nueva_observacion, id_factura))
                
                
                # 6. ANULAR CUENTA POR COBRAR SI ES CRÉDITO
                if venta['Credito_Contado'] == 1 and venta['id_cuenta_cobrar']:
                    cursor.execute("""
                        UPDATE cuentas_por_cobrar 
                        SET Estado = 'Anulada',
                            Saldo_Pendiente = 0,
                            Observacion = CONCAT(
                                COALESCE(Observacion, ''), 
                                ' | ANULADA: ', %s, ' | Fecha: ', CURDATE()
                            )
                        WHERE ID_Movimiento = %s AND Estado != 'Anulada'
                    """, (motivo_anulacion, venta['id_cuenta_cobrar']))
                    
                    if cursor.rowcount > 0:
                        pass
                
                # 7. VERIFICACIÓN FINAL - CONFIRMAR QUE NO HAY REGISTROS DUPLICADOS
                cursor.execute("""
                    SELECT COUNT(*) as total, 
                           GROUP_CONCAT(ID_Movimiento) as ids,
                           GROUP_CONCAT(Estado) as estados,
                           GROUP_CONCAT(ID_TipoMovimiento) as tipos
                    FROM movimientos_inventario 
                    WHERE ID_Factura_Venta = %s
                """, (id_factura,))
                
                verificacion = cursor.fetchone()
                
                if verificacion['total'] > 1:
                    pass
                
                # Mensaje de éxito
                mensaje = f'✅ VENTA #{id_factura} ANULADA EXITOSAMENTE\n'
                mensaje += f'📋 Movimiento: #{id_movimiento_original} (modificado, no duplicado)\n'
                mensaje += f'👤 Cliente: {venta["cliente_nombre"]}\n'
                mensaje += f'💰 Total anulado: C${total_devolucion:,.2f}\n'
                mensaje += f'📦 Productos devueltos: {len(productos_devueltos)}\n'
                if movimientos_caja_anulados > 0:
                    mensaje += f'🏧 Movimientos de caja anulados: {movimientos_caja_anulados}\n'
                
                flash(mensaje, 'success')
                
                return redirect(url_for('admin.admin_ventas_salidas'))
                
        except Exception as e:
            error_msg = f' Error al anular venta #{id_factura}: {str(e)}'
            print(error_msg)
            traceback.print_exc()
            flash(error_msg, 'error')
            return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/admin/facturas/ventas', methods=['GET'])
@admin_required
@bitacora_decorator("FACTURAS_VENTAS")
def admin_facturas_ventas():
    try:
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
        
        with get_db_cursor() as cursor:
            # Rutas y vendedores activos para los filtros
            cursor.execute("SELECT ID_Ruta, Nombre_Ruta FROM rutas WHERE Estado = 'Activa' ORDER BY Nombre_Ruta")
            rutas_disponibles = cursor.fetchall()
            
            cursor.execute("""
                SELECT ID_Usuario, NombreUsuario 
                FROM usuarios 
                WHERE ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1) 
                  AND Estado = 'Activo' 
                ORDER BY NombreUsuario
            """)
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
                # 1. Consulta para ventas de RUTA (todas las rutas)
                query_rutas = f"""
                    SELECT 
                        'RUTA' AS tipo,
                        r.Nombre_Ruta AS entidad,
                        r.ID_Ruta,
                        COALESCE(
                            (SELECT u.NombreUsuario 
                             FROM asignacion_vendedores av2 
                             INNER JOIN usuarios u ON av2.ID_Usuario = u.ID_Usuario
                             WHERE av2.ID_Ruta = r.ID_Ruta 
                             ORDER BY av2.Fecha_Asignacion DESC 
                             LIMIT 1),
                            'Sin asignar'
                        ) AS vendedor,
                        COALESCE(
                            (SELECT u.ID_Usuario 
                             FROM asignacion_vendedores av2 
                             INNER JOIN usuarios u ON av2.ID_Usuario = u.ID_Usuario
                             WHERE av2.ID_Ruta = r.ID_Ruta 
                             ORDER BY av2.Fecha_Asignacion DESC 
                             LIMIT 1),
                            NULL
                        ) AS id_vendedor,
                        r.Estado AS estado_ruta,
                        COUNT(DISTINCT fr.ID_FacturaRuta) AS total_facturas,
                        COALESCE(SUM(dfr.Total), 0) AS total_vendido,
                        SUM(CASE WHEN fr.Estado = 'Anulada' THEN 1 ELSE 0 END) AS facturas_anuladas,
                        MAX(fr.Fecha) AS ultima_fecha
                    FROM rutas r
                    LEFT JOIN asignacion_vendedores av ON r.ID_Ruta = av.ID_Ruta
                    LEFT JOIN facturacion_ruta fr ON av.ID_Asignacion = fr.ID_Asignacion 
                        {where_condition_ruta}
                    LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    GROUP BY r.ID_Ruta, r.Nombre_Ruta, r.Estado
                    ORDER BY total_vendido DESC
                """
                
                # 2. Consulta para ventas de LOCAL
                query_local = f"""
                    SELECT 
                        'LOCAL' AS tipo,
                        'Local General' AS entidad,
                        NULL AS ID_Ruta,
                        u.NombreUsuario AS vendedor,
                        u.ID_Usuario AS id_vendedor,
                        'Activo' AS estado_ruta,
                        COUNT(DISTINCT f.ID_Factura) AS total_facturas,
                        COALESCE(SUM(df.Total), 0) AS total_vendido,
                        SUM(CASE WHEN f.Estado = 'Anulada' THEN 1 ELSE 0 END) AS facturas_anuladas,
                        MAX(f.Fecha) AS ultima_fecha
                    FROM facturacion f
                    INNER JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                    LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.Estado = 'Activa'
                        {where_condition_local}
                    GROUP BY u.ID_Usuario
                    ORDER BY total_vendido DESC
                """
                
                # 3. Consulta para evolución de ventas (por día)
                query_evolucion_ruta = f"""
                    SELECT 
                        fr.Fecha,
                        SUM(dfr.Total) AS total_dia
                    FROM facturacion_ruta fr
                    INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.Estado = 'Activa'
                        {where_condition_ruta}
                    GROUP BY fr.Fecha
                    ORDER BY fr.Fecha
                """
                
                query_evolucion_local = f"""
                    SELECT 
                        f.Fecha,
                        SUM(df.Total) AS total_dia
                    FROM facturacion f
                    INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.Estado = 'Activa'
                        {where_condition_local}
                    GROUP BY f.Fecha
                    ORDER BY f.Fecha
                """
                
                # 4. Top 5 vendedores
                query_top_vendedores = f"""
                    (SELECT 
                        u.NombreUsuario AS vendedor,
                        u.ID_Usuario AS id_vendedor,
                        SUM(dfr.Total) AS total_vendido,
                        'RUTA' AS origen
                    FROM facturacion_ruta fr
                    INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                    WHERE fr.Estado = 'Activa'
                        {where_condition_ruta}
                    GROUP BY u.ID_Usuario)
                    
                    UNION ALL
                    
                    (SELECT 
                        u.NombreUsuario AS vendedor,
                        u.ID_Usuario AS id_vendedor,
                        SUM(df.Total) AS total_vendido,
                        'LOCAL' AS origen
                    FROM facturacion f
                    INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    INNER JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                    WHERE f.Estado = 'Activa'
                        {where_condition_local}
                    GROUP BY u.ID_Usuario)
                    
                    ORDER BY total_vendido DESC
                    LIMIT 5
                """
                
                # Ejecutar consultas
                cursor.execute(query_rutas, params)
                ventas_rutas = cursor.fetchall()
                
                cursor.execute(query_local, params)
                ventas_local = cursor.fetchall()
                
                cursor.execute(query_evolucion_ruta, params if 'BETWEEN' in where_condition_ruta else [])
                evolucion_ruta = cursor.fetchall()
                
                cursor.execute(query_evolucion_local, params if 'BETWEEN' in where_condition_local else [])
                evolucion_local = cursor.fetchall()
                
                cursor.execute(query_top_vendedores, params + params if 'BETWEEN' in where_condition_ruta else params)
                top_vendedores = cursor.fetchall()
                
                # Unir resultados
                ventas = list(ventas_rutas) + list(ventas_local)
                
                # Calcular totales asegurando que nunca sean None
                total_facturas = float(sum(v.get('total_facturas') or 0 for v in ventas) or 0)
                total_vendido = float(sum(v.get('total_vendido') or 0 for v in ventas) or 0)
                total_rutas = float(sum(v.get('total_vendido') or 0 for v in ventas if v.get('tipo') == 'RUTA') or 0)
                total_local = float(sum(v.get('total_vendido') or 0 for v in ventas if v.get('tipo') == 'LOCAL') or 0)
                total_anuladas = float(sum(v.get('facturas_anuladas') or 0 for v in ventas) or 0)

                # Preparar datos para gráficos
                fechas = sorted(set([e['Fecha'] for e in evolucion_ruta] + [e['Fecha'] for e in evolucion_local]))
                datos_ruta = []
                datos_local = []

                for fecha in fechas:
                    ruta_valor = next((e['total_dia'] if e['total_dia'] is not None else 0 for e in evolucion_ruta if e['Fecha'] == fecha), 0)
                    local_valor = next((e['total_dia'] if e['total_dia'] is not None else 0 for e in evolucion_local if e['Fecha'] == fecha), 0)
                    datos_ruta.append(float(ruta_valor or 0))
                    datos_local.append(float(local_valor or 0))

                # Datos para gráfico de torta (Ruta vs Local)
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
                # Construir condiciones para asignaciones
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

                # Construir las condiciones WHERE de facturación
                where_condition_ruta_formatted = where_condition_ruta + " " if where_condition_ruta else ""
                where_condition_local_formatted = where_condition_local + " " if where_condition_local else ""
                
                # 1. Vendedores de RUTA con sus asignaciones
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
                        COUNT(DISTINCT fr.ID_FacturaRuta) AS total_facturas,
                        COALESCE(SUM(dfr.Total), 0) AS total_vendido,
                        SUM(CASE WHEN fr.Estado = 'Activa' THEN 1 ELSE 0 END) AS facturas_activas,
                        SUM(CASE WHEN fr.Estado = 'Anulada' THEN 1 ELSE 0 END) AS facturas_anuladas,
                        MAX(fr.Fecha) AS ultima_venta
                    FROM usuarios u
                    INNER JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario {asignacion_cond}
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                    LEFT JOIN facturacion_ruta fr ON av.ID_Asignacion = fr.ID_Asignacion {where_condition_ruta_formatted}
                    LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE u.ID_Empresa = %s
                        AND u.ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1)
                    GROUP BY u.ID_Usuario, av.ID_Asignacion, r.ID_Ruta, v.ID_Vehiculo
                    ORDER BY es_hoy DESC, av.Fecha_Asignacion DESC, (CASE WHEN av.Estado = 'Activa' THEN 1 ELSE 2 END) ASC, total_vendido DESC, u.NombreUsuario
                """
                
                # 2. Vendedores de LOCAL
                cond_vendedor_local = ""
                params_local = [session.get('empresa_id', 1)]
                if id_vendedor_filtro:
                    cond_vendedor_local = " AND u.ID_Usuario = %s"
                    params_local.append(id_vendedor_filtro)
                if params and len(params) > 0:
                    params_local.extend(params)
                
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
                        COUNT(DISTINCT f.ID_Factura) AS total_facturas,
                        COALESCE(SUM(df.Total), 0) AS total_vendido,
                        SUM(CASE WHEN f.Estado = 'Activa' THEN 1 ELSE 0 END) AS facturas_activas,
                        SUM(CASE WHEN f.Estado = 'Anulada' THEN 1 ELSE 0 END) AS facturas_anuladas,
                        MAX(f.Fecha) AS ultima_venta
                    FROM usuarios u
                    INNER JOIN facturacion f ON u.ID_Usuario = f.ID_Usuario_Creacion
                    LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE u.ID_Empresa = %s
                        AND u.ID_Rol = (SELECT ID_Rol FROM roles WHERE Nombre_Rol = 'Vendedor' LIMIT 1)
                        {cond_vendedor_local}
                        {where_condition_local_formatted}
                    GROUP BY u.ID_Usuario
                    ORDER BY total_vendido DESC, u.NombreUsuario
                """
                
                params_ruta = asignacion_params + [session.get('empresa_id', 1)]
                if params and len(params) > 0:
                    params_ruta.extend(params)
                
                # Ejecutar consultas con parámetros correctos
                cursor.execute(query_vendedores_ruta, params_ruta)
                vendedores_ruta = cursor.fetchall()
                
                cursor.execute(query_vendedores_local, params_local)
                vendedores_local = cursor.fetchall()
                
                # Estadísticas generales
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
                # Verificar que el vendedor existe
                cursor.execute("""
                    SELECT u.ID_Usuario, u.NombreUsuario, u.Estado,
                           r.Nombre_Rol
                    FROM usuarios u
                    INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                    WHERE u.ID_Usuario = %s AND u.ID_Empresa = %s
                """, (id_vendedor, session.get('empresa_id',1)))
                
                vendedor = cursor.fetchone()
                if not vendedor:
                    flash("Vendedor no encontrado", "danger")
                    return redirect(url_for('admin.admin_facturas_ventas', vista='vendedores'))
                
                # Condición de estado para facturas
                estado_ruta = ""
                estado_local = ""
                if estado_factura == 'activas':
                    estado_ruta = "AND fr.Estado = 'Activa'"
                    estado_local = "AND f.Estado = 'Activa'"
                elif estado_factura == 'anuladas':
                    estado_ruta = "AND fr.Estado = 'Anulada'"
                    estado_local = "AND f.Estado = 'Anulada'"
                
                # Preparar parámetros
                params_ruta_vendedor = [id_vendedor, session.get('empresa_id',1)]
                params_local_vendedor = [id_vendedor, session.get('empresa_id',1)]
                
                if params and len(params) > 0:
                    params_ruta_vendedor.extend(params)
                    params_local_vendedor.extend(params)
                
                # Ventas de RUTA del vendedor - CORREGIDO para manejar fechas NULL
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
                        COALESCE(SUM(dfr.Total), 0) AS total_factura
                    FROM facturacion_ruta fr
                    INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE av.ID_Usuario = %s 
                        AND fr.ID_Empresa = %s
                        {where_condition_ruta}
                        {estado_ruta}
                    GROUP BY fr.ID_FacturaRuta
                    ORDER BY COALESCE(fr.Fecha, fr.Fecha_Creacion, '1900-01-01') DESC, fr.Fecha_Creacion DESC
                """
                
                # Ventas de LOCAL del vendedor - CORREGIDO para manejar fechas NULL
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
                        COALESCE(SUM(df.Total), 0) AS total_factura
                    FROM facturacion f
                    LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                    WHERE f.ID_Usuario_Creacion = %s 
                        AND f.ID_Empresa = %s
                        {where_condition_local}
                        {estado_local}
                    GROUP BY f.ID_Factura
                    ORDER BY COALESCE(f.Fecha, f.Fecha_Creacion, '1900-01-01') DESC, f.Fecha_Creacion DESC
                """
                
                # Ejecutar consultas
                cursor.execute(query_ventas_ruta, params_ruta_vendedor)
                ventas_ruta_vendedor = cursor.fetchall()
                
                cursor.execute(query_ventas_local, params_local_vendedor)
                ventas_local_vendedor = cursor.fetchall()
                
                # Combinar todas las ventas
                todas_ventas = list(ventas_ruta_vendedor) + list(ventas_local_vendedor)
                
                # Estadísticas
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
                    # Cabecera de factura de ruta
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
                    """, (id_factura, session.get('empresa_id',1)))
                    factura_detalle = cursor.fetchone()
                    
                    # Detalle de productos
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
                    """, (id_factura, session.get('empresa_id',1)))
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
                
                # Verificar si ya fue anulada y obtener info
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
                
                # Total de la factura
                total_factura = sum(d['Total'] or 0 for d in detalles_factura)
                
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
            
            # Vista por defecto
            return redirect(url_for('admin.admin_facturas_ventas', vista='general'))
            
    except Exception as e:
        flash(f"Error al cargar ventas: {str(e)}", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/factura/anular', methods=['POST'])
@admin_required
@bitacora_decorator("FACTURA_ANULAR")
def admin_anular_factura():
    """
    Anular una factura y devolver productos al inventario
    Lógica: MODIFICA el movimiento original, NO crea uno nuevo
    """
    try:
        # Obtener datos
        if request.is_json:
            data = request.get_json()
        else:
            data = request.form
        
        if not data:
            return jsonify({'success': False, 'message': 'No se recibieron datos'}), 400
        
        id_factura = data.get('id_factura')
        tipo = data.get('tipo', 'ruta')
        motivo = data.get('motivo', '').strip()
        id_vendedor = data.get('id_vendedor', '')
        
        # Validaciones
        if not id_factura:
            return jsonify({'success': False, 'message': 'ID de factura requerido'}), 400
        if not motivo:
            return jsonify({'success': False, 'message': 'Debe proporcionar un motivo de anulación'}), 400
        if len(motivo) < 10:
            return jsonify({'success': False, 'message': 'El motivo debe tener al menos 10 caracteres'}), 400
        
        try:
            id_factura = int(id_factura)
        except ValueError:
            return jsonify({'success': False, 'message': 'ID de factura inválido'}), 400
        
        with get_db_cursor() as cursor:
            user_id = current_user.id
            empresa_id = session.get('empresa_id', 1)
            
            if not user_id or not empresa_id:
                return jsonify({'success': False, 'message': 'Sesión inválida'}), 401
            
            # ============ OBTENER DATOS DE LA FACTURA ============
            if tipo == 'ruta':
                cursor.execute("""
                    SELECT 
                        fr.ID_FacturaRuta,
                        fr.Estado,
                        fr.ID_Asignacion,
                        fr.ID_Movimiento,
                        fr.ID_Pedido,
                        av.ID_Vehiculo,
                        av.ID_Ruta
                    FROM facturacion_ruta fr
                    INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    WHERE fr.ID_FacturaRuta = %s AND fr.ID_Empresa = %s
                """, (id_factura, empresa_id))
                factura = cursor.fetchone()
                
                if not factura:
                    return jsonify({'success': False, 'message': 'Factura de ruta #{} no encontrada'.format(id_factura)}), 404
                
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
                """, (id_factura, empresa_id))
                factura = cursor.fetchone()
                
                if not factura:
                    return jsonify({'success': False, 'message': 'Factura de local #{} no encontrada'.format(id_factura)}), 404
                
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
                return jsonify({'success': False, 'message': 'Esta factura ya está anulada'}), 400
            
            if not detalles:
                return jsonify({'success': False, 'message': 'La factura no tiene productos registrados'}), 400
            
            # ============ INICIAR TRANSACCIÓN ============
            cursor.execute("START TRANSACTION")
            
            try:
                motivo_completo = '[ANULADA {}] {}'.format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), motivo)
                
                # ============ 1. ANULAR LA FACTURA ============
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
                
                # ============ 2. PROCESAR MOVIMIENTO E INVENTARIO ============
                if tipo == 'ruta':
                    # Anular movimiento de ruta si existe
                    if factura.get('ID_Movimiento'):
                        cursor.execute("""
                            UPDATE movimientos_ruta_cabecera 
                            SET Estado = 'ANULADO', 
                                Motivo_Anulacion = %s, 
                                Fecha_Anulacion = NOW(), 
                                ID_Usuario_Anula = %s
                            WHERE ID_Movimiento = %s AND Estado = 'ACTIVO'
                        """, (motivo, user_id, factura['ID_Movimiento']))
                    
                    # Devolver al inventario de ruta
                    for detalle in detalles:
                        id_producto = detalle['ID_Producto']
                        cantidad = float(detalle['Cantidad'])
                        
                        cursor.execute("""
                            SELECT Cantidad FROM inventario_ruta 
                            WHERE ID_Asignacion = %s AND ID_Producto = %s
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
                    
                    # Si tiene vehículo, también devolver a bodega
                    if factura.get('ID_Vehiculo'):
                        cursor.execute("""
                            SELECT ID_Bodega, Nombre FROM bodegas 
                            WHERE ID_Empresa = %s AND Estado = 'Activa' LIMIT 1
                        """, (empresa_id,))
                        bodega = cursor.fetchone()
                        
                        if bodega:
                            for detalle in detalles:
                                id_producto = detalle['ID_Producto']
                                cantidad = float(detalle['Cantidad'])
                                
                                cursor.execute("""
                                    SELECT Existencias FROM inventario_bodega 
                                    WHERE ID_Bodega = %s AND ID_Producto = %s
                                """, (bodega['ID_Bodega'], id_producto))
                                inv_bodega = cursor.fetchone()
                                
                                if inv_bodega:
                                    cursor.execute("""
                                        UPDATE inventario_bodega 
                                        SET Existencias = Existencias + %s
                                        WHERE ID_Bodega = %s AND ID_Producto = %s
                                    """, (cantidad, bodega['ID_Bodega'], id_producto))
                                else:
                                    cursor.execute("""
                                        INSERT INTO inventario_bodega 
                                        (ID_Bodega, ID_Producto, Existencias)
                                        VALUES (%s, %s, %s)
                                    """, (bodega['ID_Bodega'], id_producto, cantidad))
                
                else:
                    # ============ LOCAL: MODIFICAR MOVIMIENTO ORIGINAL ============
                    # Buscar el movimiento original
                    cursor.execute("""
                        SELECT ID_Movimiento, ID_Bodega, Estado, ID_TipoMovimiento
                        FROM movimientos_inventario 
                        WHERE ID_Factura_Venta = %s AND ID_Empresa = %s 
                        AND (Estado = 'Activa' OR Estado = 'ACTIVA')
                    """, (id_factura, empresa_id))
                    movimientos_originales = cursor.fetchall()
                    
                    if not movimientos_originales:
                        raise Exception("No se encontró el movimiento de inventario original para la factura #{}".format(id_factura))
                    
                    observacion_anulacion = 'ANULADA - Factura #{} - Motivo: {}'.format(id_factura, motivo)
                    
                    for movimiento_original in movimientos_originales:
                        id_mov = movimiento_original['ID_Movimiento']
                        id_bodega = movimiento_original['ID_Bodega']
                        
                        # MODIFICAR el movimiento original - cambiar tipo a ANULACIÓN (11) y estado a 'Anulada'
                        cursor.execute("""
                            UPDATE movimientos_inventario 
                            SET ID_TipoMovimiento = 11,
                                Estado = 'Anulada',
                                Observacion = CONCAT(IFNULL(Observacion, ''), ' | ', %s),
                                Fecha_Modificacion = NOW(),
                                ID_Usuario_Modificacion = %s
                            WHERE ID_Movimiento = %s
                        """, (observacion_anulacion, user_id, id_mov))
                        
                        # Obtener los detalles de este movimiento específico para devolver al inventario de su bodega
                        cursor.execute("""
                            SELECT ID_Producto, Cantidad 
                            FROM detalle_movimientos_inventario 
                            WHERE ID_Movimiento = %s
                        """, (id_mov,))
                        detalles_mov = cursor.fetchall()
                        
                        for d_mov in detalles_mov:
                            id_producto = d_mov['ID_Producto']
                            cantidad = float(d_mov['Cantidad'])
                            
                            # Devolver al inventario de la bodega específica
                            cursor.execute("""
                                UPDATE inventario_bodega 
                                SET Existencias = Existencias + %s
                                WHERE ID_Bodega = %s AND ID_Producto = %s
                            """, (cantidad, id_bodega, id_producto))
                
                # ============ 3. ANULAR MOVIMIENTOS DE CAJA (EFECTIVO) Y ABONOS ============
                monto_caja_anulado = 0.0
                if tipo == 'ruta':
                    # Obtener cuentas por cobrar asociadas a esta factura de ruta primero
                    cursor.execute("""
                        SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                        FROM cuentas_por_cobrar 
                        WHERE (ID_FacturaRuta = %s OR Num_Documento = %s) AND Estado != 'Anulada'
                    """, (id_factura, f"FAC-R{id_factura}"))
                    cxc_ruta_rows = cursor.fetchall()
                    ids_cxc_ruta = set(c['ID_Movimiento'] for c in cxc_ruta_rows)

                    # Anular en movimientos_caja_ruta (Caja del vendedor de la ruta: venta y abono)
                    cursor.execute("""
                        SELECT ID_Movimiento, Monto, Tipo, ID_Cliente 
                        FROM movimientos_caja_ruta 
                        WHERE ID_FacturaRuta = %s AND Estado = 'ACTIVO'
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
                    
                    # Anular/eliminar abonos relacionados a la factura o a sus movimientos de caja de ruta
                    abonos_relacionados = []
                    if movs_caja_ruta_ids:
                        format_ids = ','.join(['%s'] * len(movs_caja_ruta_ids))
                        cursor.execute(f"""
                            SELECT ID_Detalle, ID_Cliente, Monto_Aplicado, ID_CuentaCobrar
                            FROM abonos_detalle
                            WHERE ID_Movimiento_Caja IN ({format_ids})
                        """, tuple(movs_caja_ruta_ids))
                        abonos_relacionados = cursor.fetchall()

                    # También buscar abonos vinculados a la cuenta por cobrar de esta factura
                    abonos_cxc = []
                    if ids_cxc_ruta:
                        format_cxc = ','.join(['%s'] * len(ids_cxc_ruta))
                        cursor.execute(f"""
                            SELECT ID_Detalle, ID_Cliente, Monto_Aplicado, ID_CuentaCobrar
                            FROM abonos_detalle
                            WHERE ID_CuentaCobrar IN ({format_cxc})
                        """, tuple(ids_cxc_ruta))
                        abonos_cxc = cursor.fetchall()

                    # Si el abono realizado en esta venta se aplicó a una factura anterior o saldo general,
                    # al anularse la venta y su efectivo en caja, esa deuda previa DEBE RESTAURARSE
                    for ab in abonos_relacionados:
                        id_cxc_abono = ab.get('ID_CuentaCobrar')
                        monto_abono = float(ab.get('Monto_Aplicado') or 0)
                        id_cli_abono = ab.get('ID_Cliente')
                        
                        if monto_abono > 0:
                            if id_cxc_abono and id_cxc_abono not in ids_cxc_ruta:
                                # Restaurar saldo de la cuenta anterior que había recibido el abono
                                cursor.execute("""
                                    UPDATE cuentas_por_cobrar
                                    SET Saldo_Pendiente = Saldo_Pendiente + %s,
                                        Estado = 'Pendiente'
                                    WHERE ID_Movimiento = %s
                                """, (monto_abono, id_cxc_abono))
                                # Restaurar saldo pendiente del cliente
                                if id_cli_abono:
                                    cursor.execute("""
                                        UPDATE clientes
                                        SET Saldo_Pendiente_Total = COALESCE(Saldo_Pendiente_Total, 0) + %s,
                                            Fecha_Ultimo_Movimiento = NOW()
                                        WHERE ID_Cliente = %s
                                    """, (monto_abono, id_cli_abono))
                            elif not id_cxc_abono and id_cli_abono:
                                # Era abono a saldo general del cliente: restaurar saldo
                                cursor.execute("""
                                    UPDATE clientes
                                    SET Saldo_Pendiente_Total = COALESCE(Saldo_Pendiente_Total, 0) + %s,
                                        Fecha_Ultimo_Movimiento = NOW()
                                    WHERE ID_Cliente = %s
                                """, (monto_abono, id_cli_abono))

                    # Combinar abonos evitando duplicados por ID_Detalle y eliminar de abonos_detalle
                    todos_abonos = {ab['ID_Detalle']: ab for ab in (abonos_relacionados + abonos_cxc)}
                    if todos_abonos:
                        detalles_eliminar = list(todos_abonos.keys())
                        format_abonos = ','.join(['%s'] * len(detalles_eliminar))
                        cursor.execute(f"""
                            DELETE FROM abonos_detalle
                            WHERE ID_Detalle IN ({format_abonos})
                        """, tuple(detalles_eliminar))
                    
                    # Buscar y anular si existiera algún registro en caja_movimientos general para la factura de ruta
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

                # ============ 4. ANULAR CUENTAS POR COBRAR ASOCIADAS ============
                if tipo == 'ruta':
                    cursor.execute("""
                        SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                        FROM cuentas_por_cobrar 
                        WHERE (ID_FacturaRuta = %s OR Num_Documento = %s) AND Estado != 'Anulada'
                    """, (id_factura, f"FAC-R{id_factura}"))
                else:
                    cursor.execute("""
                        SELECT ID_Movimiento, Saldo_Pendiente, ID_Cliente 
                        FROM cuentas_por_cobrar 
                        WHERE ID_Factura = %s AND Estado != 'Anulada'
                    """, (id_factura,))
                cxc_list = cursor.fetchall()

                for cxc in cxc_list:
                    id_cxc = cxc['ID_Movimiento']
                    saldo_cxc = float(cxc['Saldo_Pendiente'] or 0)
                    id_cliente = cxc['ID_Cliente']
                    
                    cursor.execute("""
                        UPDATE cuentas_por_cobrar 
                        SET Estado = 'Anulada',
                            Saldo_Pendiente = 0,
                            Observacion = CONCAT(
                                COALESCE(Observacion, ''), 
                                ' | [ANULADA POR ANULACION DE FACTURA #', %s, ': ', %s, ']'
                            )
                        WHERE ID_Movimiento = %s
                    """, (id_factura, motivo, id_cxc))
                    
                    if saldo_cxc > 0 and id_cliente:
                        cursor.execute("""
                            UPDATE clientes 
                            SET Saldo_Pendiente_Total = GREATEST(0, COALESCE(Saldo_Pendiente_Total, 0) - %s),
                                Fecha_Ultimo_Movimiento = NOW()
                            WHERE ID_Cliente = %s
                        """, (saldo_cxc, id_cliente))
                    
                    # Anular posibles movimientos en caja generados por pagos de esta CxC
                    cursor.execute("""
                        UPDATE caja_movimientos 
                        SET Estado = 'ANULADO',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Comentario_Ajuste = CONCAT(
                                COALESCE(Comentario_Ajuste, ''), 
                                ' | ANULADO POR ANULACIÓN DE CXC #', %s, ' (FACTURA #', %s, ')'
                            )
                        WHERE ID_Pagos_cxc IN (SELECT ID_Pago FROM pagos_cxc WHERE ID_Movimiento = %s)
                        AND Estado = 'ACTIVO'
                    """, (user_id, id_cxc, id_factura, id_cxc))

                # ============ 5. CANCELAR PEDIDO SI EXISTE ============
                if factura.get('ID_Pedido'):
                    cursor.execute("""
                        UPDATE pedidos 
                        SET Estado = 'Cancelado',
                            Observacion = CONCAT(IFNULL(Observacion, ''), 
                                '\n[CANCELADO POR ANULACION DE FACTURA #', %s, ']')
                        WHERE ID_Pedido = %s
                    """, (id_factura, factura['ID_Pedido']))
                
                # ============ 6. REGISTRAR EN LOG ============
                cursor.execute("""
                    INSERT INTO log_anulaciones 
                    (ID_Factura, Tipo, Motivo, ID_Usuario_Anula, Fecha_Anulacion, ID_Empresa)
                    VALUES (%s, %s, %s, %s, NOW(), %s)
                """, (id_factura, tipo, motivo, user_id, empresa_id))
                
                # ============ CONFIRMAR ============
                cursor.execute("COMMIT")
                
                # Mensaje de éxito
                total_cantidad = sum(float(d['Cantidad']) for d in detalles)
                total_monto = sum(float(d['Total']) for d in detalles if d['Total'])
                
                # Registrar detalle completo en la bitácora de auditoría
                from helpers.bitacora import registrar_bitacora
                registrar_bitacora(
                    id_usuario=user_id,
                    modulo="FACTURA_ANULAR",
                    accion=f"ANULACIÓN FACTURA ({tipo.upper()}) #{id_factura} | Monto: C${total_monto:,.2f} | Unids: {total_cantidad} | Motivo: {motivo}"
                )
                
                caja_msg = f' y C${monto_caja_anulado:,.2f} anulados de caja' if monto_caja_anulado > 0 else ''
                
                if tipo == 'ruta':
                    mensaje = 'Factura de ruta #{} anulada. {} unidades devueltas al inventario{}.'.format(
                        id_factura, total_cantidad, caja_msg)
                else:
                    movimientos_ids = ', '.join([str(m['ID_Movimiento']) for m in movimientos_originales])
                    mensaje = 'Factura de local #{} anulada. Movimientos [{}] modificados. {} unidades devueltas. Monto: C${:,.2f}{}.'.format(
                        id_factura, movimientos_ids, total_cantidad, total_monto, caja_msg)
                
                if id_vendedor:
                    redirect_url = url_for('admin.admin_facturas_ventas', vista='detalle_vendedor',
                                          id_vendedor=id_vendedor, filtro=request.args.get('filtro', 'mes'))
                else:
                    redirect_url = url_for('admin.admin_facturas_ventas', vista='general',
                                          filtro=request.args.get('filtro', 'mes'))
                
                return jsonify({'success': True, 'message': mensaje, 'redirect': redirect_url})
                
            except Exception as e:
                cursor.execute("ROLLBACK")
                raise e
                
    except Exception as e:
        print("Error al anular factura: {}".format(str(e)))
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': 'Error al anular factura: {}'.format(str(e))}), 500


@admin_bp.route('/admin/ventas/buscar-clientes')
@admin_required
def buscar_clientes():
    """
    API para buscar clientes (autocompletado)
    AHORA INCLUYE: perfil_cliente para determinar qué precio aplicar
    Retorna clientes activos que coincidan con nombre, documento o teléfono
    """
    try:
        termino = request.args.get('q', '')
        
        if not termino or len(termino) < 2:
            return jsonify([])
        
        with get_db_cursor(True) as cursor:
            sql = """
            SELECT 
                ID_Cliente,
                Nombre,
                RUC_CEDULA as Documento,
                Telefono,
                Direccion,
                tipo_cliente as Tipo,
                perfil_cliente as Perfil,  -- NUEVO: incluimos el perfil
                ID_Ruta  -- NUEVO: incluimos la ruta asignada
            FROM clientes 
            WHERE Estado = 'ACTIVO'
            AND (Nombre LIKE %s OR RUC_CEDULA LIKE %s OR Telefono LIKE %s)
            ORDER BY Nombre
            LIMIT 20
            """
            
            termino_busqueda = f"%{termino}%"
            cursor.execute(sql, (termino_busqueda, termino_busqueda, termino_busqueda))
            clientes = cursor.fetchall()
            
            # Convertir a lista de diccionarios incluyendo el perfil
            resultados = []
            for cliente in clientes:
                # Determinar qué tipo de precio aplica según el perfil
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
                    'perfil': cliente['Perfil'],  # NUEVO
                    'id_ruta': cliente['ID_Ruta'],  # NUEVO
                    'tipo_precio': tipo_precio  # NUEVO: para mostrar en el frontend
                })
            
            return jsonify(resultados)
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/buscar-productos')
@admin_required
def buscar_productos():
    """
    API para buscar productos (autocompletado)
    AHORA INCLUYE: TODOS los precios (Mercado, Mayorista, Ruta)
    para poder elegir según el perfil del cliente
    """
    try:
        termino = request.args.get('q', '')
        tipo_cliente = request.args.get('tipo_cliente', '')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')  # NUEVO: perfil del cliente
        
        if not termino or len(termino) < 2:
            return jsonify([])
        
        with get_db_cursor(True) as cursor:
            # Si hay tipo_cliente, filtrar por categorías visibles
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
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN config_visibilidad_categorias cv ON p.ID_Categoria = cv.ID_Categoria
                WHERE (p.Descripcion LIKE %s OR p.COD_Producto LIKE %s)
                AND p.Estado = 'activo'
                AND cv.tipo_cliente = %s
                AND cv.visible = 1
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                         p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                         p.Unidad_Medida, u.Descripcion, u.Abreviatura, cp.Descripcion
                HAVING Stock_Total > 0
                ORDER BY p.Descripcion
                LIMIT 20
                """
                termino_busqueda = f"%{termino}%"
                cursor.execute(sql, (termino_busqueda, termino_busqueda, tipo_cliente))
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
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                WHERE (p.Descripcion LIKE %s OR p.COD_Producto LIKE %s)
                AND p.Estado = 'activo'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                         p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                         p.Unidad_Medida, u.Descripcion, u.Abreviatura, cp.Descripcion
                HAVING Stock_Total > 0
                ORDER BY p.Descripcion
                LIMIT 20
                """
                termino_busqueda = f"%{termino}%"
                cursor.execute(sql, (termino_busqueda, termino_busqueda))
            
            productos = cursor.fetchall()
            
            # Convertir a lista de diccionarios con TODOS los precios
            resultados = []
            for producto in productos:
                # Determinar el precio según el perfil del cliente (si se proporciona)
                precio_segun_perfil = 0
                if perfil_cliente == 'Ruta':
                    precio_segun_perfil = float(producto['Precio_Ruta'] or 0)
                elif perfil_cliente == 'Mayorista':
                    precio_segun_perfil = float(producto['Precio_Mayorista'] or 0)
                elif perfil_cliente == 'Mercado':
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                elif perfil_cliente == 'Especial':
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                else:
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                
                resultados.append({
                    'id': producto['ID_Producto'],
                    'nombre': producto['Nombre_Producto'],
                    'codigo': producto['COD_Producto'],
                    # Todos los precios disponibles
                    'precio_mercado': float(producto['Precio_Mercado'] or 0),
                    'precio_mayorista': float(producto['Precio_Mayorista'] or 0),
                    'precio_ruta': float(producto['Precio_Ruta'] or 0),
                    # Precio según el perfil solicitado
                    'precio': precio_segun_perfil,
                    'perfil_aplicado': perfil_cliente,  # Para saber qué perfil se usó
                    'stock': float(producto['Stock_Total']) if producto['Stock_Total'] else 0,
                    'unidad_medida': producto['Unidad_Medida'],
                    'unidad_descripcion': producto['Unidad_Descripcion'] or 'Unidad',
                    'unidad_abreviatura': producto['Unidad_Abreviatura'] or '',
                    'categoria': producto['Categoria_Descripcion'] or ''
                })
            
            return jsonify(resultados)
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/obtener-categorias-visibles')
@admin_required
def obtener_categorias_visibles():
    """
    API para obtener categorías visibles según tipo de cliente
    Útil para cargar selectores dinámicos en formularios
    """
    try:
        tipo_cliente = request.args.get('tipo_cliente')
        
        if not tipo_cliente:
            return jsonify({'error': 'Tipo de cliente no especificado'}), 400
        
        with get_db_cursor(True) as cursor:
            # Obtener categorías visibles para el tipo de cliente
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
            
            # Convertir a lista de diccionarios
            categorias_lista = []
            for categoria in categorias:
                categorias_lista.append({
                    'id': categoria['ID_Categoria'],
                    'nombre': categoria['Nombre_Categoria']
                })
            
            return jsonify({'categorias': categorias_lista})
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/obtener-productos-categoria')
@admin_required
def obtener_productos_categoria():
    """
    API para obtener productos de una categoría específica
    AHORA INCLUYE: TODOS los precios y filtra por perfil_cliente
    """
    try:
        categoria_id = request.args.get('categoria_id')
        tipo_cliente = request.args.get('tipo_cliente')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')  # NUEVO
        
        if not categoria_id or not tipo_cliente:
            return jsonify({'error': 'Parámetros incompletos'}), 400
        
        with get_db_cursor(True) as cursor:
            # Verificar que la categoría es visible para este tipo de cliente
            sql_visibilidad = """
            SELECT visible FROM config_visibilidad_categorias 
            WHERE ID_Categoria = %s AND tipo_cliente = %s
            """
            cursor.execute(sql_visibilidad, (categoria_id, tipo_cliente))
            config = cursor.fetchone()
            
            if not config or not config['visible']:
                return jsonify({'productos': []})
            
            # Obtener productos activos de esta categoría con TODOS los precios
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
            LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
            WHERE p.ID_Categoria = %s 
            AND p.Estado = 'activo'
            GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, 
                     p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                     p.ID_Categoria, p.Unidad_Medida, u.Descripcion, u.Abreviatura, 
                     c.Descripcion
            HAVING Stock_Total > 0
            ORDER BY p.Descripcion
            """
            
            cursor.execute(sql_productos, (categoria_id,))
            productos = cursor.fetchall()
            
            # Convertir a lista de diccionarios con todos los precios
            productos_lista = []
            for producto in productos:
                # Calcular precio según perfil para mostrar por defecto
                if perfil_cliente == 'Ruta':
                    precio_segun_perfil = float(producto['Precio_Ruta'] or 0)
                elif perfil_cliente == 'Mayorista':
                    precio_segun_perfil = float(producto['Precio_Mayorista'] or 0)
                else:  # Mercado o Especial
                    precio_segun_perfil = float(producto['Precio_Mercado'] or 0)
                
                productos_lista.append({
                    'id': producto['ID_Producto'],
                    'nombre': producto['Nombre_Producto'],
                    'codigo': producto['COD_Producto'],
                    # Todos los precios
                    'precio_mercado': float(producto['Precio_Mercado'] or 0),
                    'precio_mayorista': float(producto['Precio_Mayorista'] or 0),
                    'precio_ruta': float(producto['Precio_Ruta'] or 0),
                    # Precio según perfil (para mostrar por defecto)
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
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/obtener-stock-producto/<int:producto_id>')
@admin_required
def obtener_stock_producto(producto_id):
    """
    API para obtener stock detallado de un producto por bodega
    AHORA INCLUYE: información de precios del producto
    """
    try:
        with get_db_cursor(True) as cursor:
            # Obtener stock por bodega
            sql_stock = """
            SELECT 
                ib.ID_Bodega,
                b.Nombre_Bodega,
                ib.Existencias
            FROM inventario_bodega ib
            LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE ib.ID_Producto = %s
            AND ib.Existencias > 0
            ORDER BY b.Nombre_Bodega
            """
            
            cursor.execute(sql_stock, (producto_id,))
            stock_bodegas = cursor.fetchall()
            
            # Calcular stock total
            sql_total = """
            SELECT COALESCE(SUM(Existencias), 0) as Stock_Total
            FROM inventario_bodega 
            WHERE ID_Producto = %s
            """
            cursor.execute(sql_total, (producto_id,))
            stock_total_result = cursor.fetchone()
            stock_total = stock_total_result['Stock_Total'] if stock_total_result else 0
            
            # Obtener información completa del producto (con todos los precios)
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
            WHERE ID_Producto = %s
            """
            cursor.execute(sql_producto, (producto_id,))
            producto_info = cursor.fetchone()
            
            return jsonify({
                'producto': producto_info['Descripcion'] if producto_info else 'Producto desconocido',
                'codigo': producto_info['COD_Producto'] if producto_info else '',
                'precios': {
                    'mercado': float(producto_info['Precio_Mercado'] or 0) if producto_info else 0,
                    'mayorista': float(producto_info['Precio_Mayorista'] or 0) if producto_info else 0,
                    'ruta': float(producto_info['Precio_Ruta'] or 0) if producto_info else 0
                },
                'unidad_medida': producto_info['Unidad_Medida'] if producto_info else None,
                'stock_minimo': float(producto_info['Stock_Minimo'] or 5) if producto_info else 5,
                'stock_total': float(stock_total),
                'bodegas': stock_bodegas
            })
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/admin/ventas/obtener-bodegas-empresa/<int:empresa_id>')
@admin_required
def obtener_bodegas_empresa(empresa_id):
    """
    API para obtener bodegas activas de una empresa
    """
    try:
        with get_db_cursor(True) as cursor:
            sql = """
            SELECT ID_Bodega, Nombre_Bodega 
            FROM bodegas 
            WHERE ID_Empresa = %s AND Estado = 'ACTIVO'
            ORDER BY Nombre_Bodega
            """
            cursor.execute(sql, (empresa_id,))
            bodegas = cursor.fetchall()
            
            return jsonify({'bodegas': bodegas})
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/admin/ventas/obtener-precio-segun-perfil')
@admin_required
def obtener_precio_segun_perfil():
    """
    API para obtener el precio de un producto según el perfil del cliente
    Útil para actualizar precios dinámicamente en el frontend
    """
    try:
        producto_id = request.args.get('producto_id')
        perfil_cliente = request.args.get('perfil_cliente', 'Mercado')
        
        if not producto_id:
            return jsonify({'error': 'ID de producto requerido'}), 400
        
        with get_db_cursor(True) as cursor:
            sql = """
            SELECT 
                Precio_Mercado,
                Precio_Mayorista,
                Precio_Ruta
            FROM productos 
            WHERE ID_Producto = %s AND Estado = 'activo'
            """
            
            cursor.execute(sql, (producto_id,))
            producto = cursor.fetchone()
            
            if not producto:
                return jsonify({'error': 'Producto no encontrado'}), 404
            
            # Determinar qué precio aplicar según el perfil
            if perfil_cliente == 'Ruta':
                precio = float(producto['Precio_Ruta'] or 0)
                tipo_precio = 'Precio Ruta'
            elif perfil_cliente == 'Mayorista':
                precio = float(producto['Precio_Mayorista'] or 0)
                tipo_precio = 'Precio Mayorista'
            else:  # Mercado o Especial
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
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/admin/ventas/productos-por-categoria/<int:id_categoria>')
@admin_or_bodega_required
def obtener_productos_por_categoria_venta(id_categoria):
    """
    Endpoint para obtener productos filtrados por categoría (con los 3 precios)
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        
        # Obtener la bodega principal
        with get_db_cursor(True) as cursor:
            cursor.execute("SELECT ID_Bodega FROM bodegas WHERE Estado = 1 ORDER BY ID_Bodega LIMIT 1")
            bodega_result = cursor.fetchone()
            id_bodega = bodega_result['ID_Bodega'] if bodega_result else 1
        
        
        with get_db_cursor(True) as cursor:
            if id_categoria == 0:  # Todas las categorías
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
                    AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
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
                    AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                    AND COALESCE(ib.Existencias, 0) > 0
                    ORDER BY p.Descripcion
                """, (id_bodega, id_categoria, id_empresa))
            
            productos = cursor.fetchall()
            
            productos_list = []
            for producto in productos:
                productos_list.append({
                    'ID_Producto': producto['ID_Producto'],
                    'COD_Producto': producto['COD_Producto'],
                    'Descripcion': producto['Descripcion'],
                    'Existencias': float(producto['Existencias']),
                    'Precio_Mercado': float(producto['Precio_Mercado'] or 0),
                    'Precio_Mayorista': float(producto['Precio_Mayorista'] or 0),
                    'Precio_Ruta': float(producto['Precio_Ruta'] or 0),
                    'ID_Categoria': producto['ID_Categoria'],
                    'Categoria': producto['Categoria']
                })
            
            return jsonify(productos_list)
            
    except Exception as e:
        print(f" [VENTAS] Error al obtener productos por categoría: {str(e)}")
        import traceback
        print(f" [VENTAS] Traceback: {traceback.format_exc()}")
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/todos-productos')
@admin_or_bodega_required
def obtener_todos_productos_venta():
    """
    Endpoint para obtener TODOS los productos activos con stock (con los 3 precios)
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        
        # Obtener la bodega principal
        with get_db_cursor(True) as cursor:
            cursor.execute("SELECT ID_Bodega FROM bodegas WHERE Estado = 1 ORDER BY ID_Bodega LIMIT 1")
            bodega_result = cursor.fetchone()
            id_bodega = bodega_result['ID_Bodega'] if bodega_result else 1
        
        with get_db_cursor(True) as cursor:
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
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.Estado = 'activo' 
                AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY c.Descripcion, p.Descripcion, b.Nombre
            """, (id_empresa,))
            
            productos = cursor.fetchall()
            
            productos_list = []
            for producto in productos:
                productos_list.append({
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
                })
            
            return jsonify(productos_list)
            
    except Exception as e:
        print(f" [VENTAS] Error al obtener todos los productos: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/admin/ventas/bodega-principal')
@admin_or_bodega_required
def obtener_bodega_principal():
    """
    Endpoint para obtener la bodega principal
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        
        with get_db_cursor(True) as cursor:
            cursor.execute("""
                SELECT ID_Bodega, Nombre 
                FROM bodegas 
                WHERE Estado = 1 
                AND (ID_Empresa = %s OR ID_Empresa IS NULL)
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
                
    except Exception as e:
        print(f" [BODEGA] Error al obtener bodega principal: {str(e)}")
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/verificar-stock/<int:id_producto>')
@admin_or_bodega_required
def verificar_stock_producto(id_producto):
    """
    Endpoint para verificar stock en tiempo real y obtener precios del producto
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        
        # Obtener bodega_id de los parámetros GET, o usar la principal
        bodega_id_param = request.args.get('bodega_id')
        
        if bodega_id_param and bodega_id_param.isdigit():
            id_bodega = int(bodega_id_param)
        else:
            # Obtener la bodega principal
            with get_db_cursor(True) as cursor:
                cursor.execute("SELECT ID_Bodega FROM bodegas WHERE Estado = 1 ORDER BY ID_Bodega LIMIT 1")
                bodega_result = cursor.fetchone()
                id_bodega = bodega_result['ID_Bodega'] if bodega_result else 1
        
        
        with get_db_cursor(True) as cursor:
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
                    (SELECT COALESCE(SUM(ib2.Existencias), 0) FROM inventario_bodega ib2 WHERE ib2.ID_Producto = p.ID_Producto) as Existencias_Totales
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.ID_Producto = %s 
                AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                AND p.Estado = 'activo'
            """, (id_bodega, id_producto, id_empresa))
            
            producto = cursor.fetchone()
            
            if producto:
                stock = float(producto['Existencias'])
                stock_total = float(producto['Existencias_Totales'])
                
                return jsonify({
                    'success': True,
                    'id_producto': producto['ID_Producto'],
                    'codigo': producto['COD_Producto'],
                    'descripcion': producto['Descripcion'],
                    'existencias': stock,
                    'existencias_totales': stock_total,
                    'bodega': producto['Bodega'],
                    'precios': {
                        'mercado': float(producto['Precio_Mercado'] or 0),
                        'mayorista': float(producto['Precio_Mayorista'] or 0),
                        'ruta': float(producto['Precio_Ruta'] or 0)
                    }
                })
            else:
                return jsonify({'success': False, 'error': 'Producto no encontrado'}), 404
                
    except Exception as e:
        print(f" [STOCK] Error al verificar stock: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/admin/ventas/categorias-productos')
@admin_or_bodega_required
def obtener_categorias_productos_venta():
    """
    Endpoint para obtener todas las categorías
    """
    try:
        with get_db_cursor(True) as cursor:
            cursor.execute("""
                SELECT ID_Categoria, Descripcion 
                FROM categorias_producto 
                ORDER BY Descripcion
            """)
            categorias = cursor.fetchall()
            
            categorias_list = []
            for categoria in categorias:
                categorias_list.append({
                    'id': categoria['ID_Categoria'],
                    'descripcion': categoria['Descripcion']
                })
            
            return jsonify(categorias_list)
            
    except Exception as e:
        print(f" [VENTAS] Error al obtener categorías: {str(e)}")
        return jsonify({'error': str(e)}), 500


@admin_bp.route('/ventas/confirmar-entrega/<int:id_factura>', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("CONFIRMAR_ENTREGA")
def admin_confirmar_entrega(id_factura):
    try:
        id_empresa = session.get('id_empresa', 1)
        id_usuario = current_user.id
        
        # CONSTANTES de huevo y separadores
        ID_SEPARADOR = 11
        ID_CATEGORIA_HUEVOS = 1
        ID_BODEGA_EMPAQUE = 1
        
        with get_db_cursor(True) as cursor:
            # 1. Obtener factura y cliente
            cursor.execute("""
                SELECT f.*, c.Nombre as Cliente, c.RUC_CEDULA as RUC_Cliente,
                       c.tipo_cliente, c.perfil_cliente, c.Saldo_Pendiente_Total
                FROM facturacion f
                LEFT JOIN clientes c ON f.IDCliente = c.ID_Cliente
                WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
            """, (id_factura, id_empresa))
            factura = cursor.fetchone()
            
            if not factura:
                flash('Factura no encontrada', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
                
            if factura['Estado'] != 'Activa':
                flash('La factura no está activa', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
                
            if factura['Credito_Contado'] != 2:
                flash('Esta factura ya ha sido liquidada / no está en reparto', 'error')
                return redirect(url_for('admin.admin_ventas_salidas'))
                
            # Obtener detalles de la factura (productos)
            cursor.execute("""
                SELECT df.*, p.Descripcion, p.COD_Producto, p.ID_Categoria
                FROM detalle_facturacion df
                INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                WHERE df.ID_Factura = %s
            """, (id_factura,))
            detalles = cursor.fetchall()
            
            # Obtener métodos de pago
            cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY ID_MetodoPago")
            metodos_pago = cursor.fetchall()
            
        if request.method == 'POST':
            tipo_venta = request.form.get('tipo_venta') # 'contado' o 'credito'
            fecha_vencimiento = request.form.get('fecha_vencimiento')
            observacion_adicional = request.form.get('observacion_adicional', '')
            
            # Métodos de pago
            metodos_pago_ids = request.form.getlist('metodo_pago_id[]')
            metodos_pago_nombres = request.form.getlist('metodo_pago_nombre[]')
            montos_pago = request.form.getlist('monto_pago[]')
            referencias_pago = request.form.getlist('referencia_pago[]')
            
            # Validar tipo_venta
            if tipo_venta not in ['contado', 'credito']:
                flash('Debe seleccionar el tipo de venta (Contado o Crédito)', 'error')
                return redirect(url_for('admin.admin_confirmar_entrega', id_factura=id_factura))
            # Obtener bodega principal de la factura desde el movimiento original
            with get_db_cursor(True) as cursor:
                cursor.execute("""
                    SELECT ID_Bodega FROM movimientos_inventario 
                    WHERE ID_Factura_Venta = %s AND Estado = 1 LIMIT 1
                """, (id_factura,))
                bodega_info = cursor.fetchone()
                id_bodega_principal = bodega_info['ID_Bodega'] if bodega_info else 1
                
                # Obtener tipo de movimiento de devolución (priorizando "Devolución Venta")
                cursor.execute("""
                    SELECT ID_TipoMovimiento FROM catalogo_movimientos 
                    WHERE Descripcion LIKE '%Devolución Venta%' 
                    LIMIT 1
                """)
                tipo_dev_info = cursor.fetchone()
                id_tipo_devolucion = tipo_dev_info['ID_TipoMovimiento'] if tipo_dev_info else 11
                
                # Procesar cada detalle original
                total_venta_final = Decimal('0.00')
                total_cajillas_huevos_final = 0
                devoluciones_a_realizar = [] # lista de dicts
                
                for det in detalles:
                    id_producto = det['ID_Producto']
                    if id_producto == ID_SEPARADOR:
                        continue # Los separadores los calculamos al final
                        
                    cant_original = Decimal(str(det['Cantidad']))
                    precio = Decimal(str(det['Costo']))
                    
                    # Leer cantidad entregada del form
                    cant_entregada_str = request.form.get(f'cantidad_{id_producto}', str(cant_original))
                    cant_entregada = Decimal(cant_entregada_str)
                    
                    if cant_entregada < 0:
                        raise Exception("La cantidad entregada no puede ser negativa")
                    if cant_entregada > cant_original:
                        raise Exception(f"La cantidad entregada ({cant_entregada}) no puede ser mayor a la cantidad original ({cant_original})")
                        
                    cant_devuelta = cant_original - cant_entregada
                    
                    # Calcular el total de la línea
                    total_linea = cant_entregada * precio
                    total_venta_final += total_linea
                    
                    # Actualizar detalle de factura
                    cursor.execute("""
                        UPDATE detalle_facturacion 
                        SET Cantidad = %s, Total = %s
                        WHERE ID_Factura = %s AND ID_Producto = %s
                    """, (float(cant_entregada), float(total_linea), id_factura, id_producto))
                    
                    if cant_devuelta > 0:
                        devoluciones_a_realizar.append({
                            'id_producto': id_producto,
                            'cantidad': cant_devuelta,
                            'precio': precio,
                            'subtotal': cant_devuelta * precio
                        })
                        # Devolver stock a la bodega principal
                        cursor.execute("""
                            UPDATE inventario_bodega 
                            SET Existencias = Existencias + %s
                            WHERE ID_Bodega = %s AND ID_Producto = %s
                        """, (float(cant_devuelta), id_bodega_principal, id_producto))
                        
                    if det['ID_Categoria'] == ID_CATEGORIA_HUEVOS:
                        total_cajillas_huevos_final += float(cant_entregada)
                        
                # Procesar separadores si corresponde
                separadores_detalle = next((d for d in detalles if d['ID_Producto'] == ID_SEPARADOR), None)
                if separadores_detalle:
                    cant_separadores_original = Decimal(str(separadores_detalle['Cantidad']))
                    
                    # Calcular nuevos separadores
                    separadores_entre_cajillas = total_cajillas_huevos_final
                    separadores_base_extra = (total_cajillas_huevos_final // 10) * 2
                    new_separadores_qty = Decimal(str(separadores_entre_cajillas + separadores_base_extra))
                    
                    if new_separadores_qty < cant_separadores_original:
                        separadores_devueltos = cant_separadores_original - new_separadores_qty
                        
                        # Actualizar detalle de separadores en la factura
                        cursor.execute("""
                            UPDATE detalle_facturacion 
                            SET Cantidad = %s, Total = 0
                            WHERE ID_Factura = %s AND ID_Producto = %s
                        """, (float(new_separadores_qty), id_factura, ID_SEPARADOR))
                        
                        # Devolver separadores a la bodega de empaque (ID_BODEGA_EMPAQUE)
                        cursor.execute("""
                            UPDATE inventario_bodega 
                            SET Existencias = Existencias + %s
                            WHERE ID_Bodega = %s AND ID_Producto = %s
                        """, (float(separadores_devueltos), ID_BODEGA_EMPAQUE, ID_SEPARADOR))
                        
                        devoluciones_a_realizar.append({
                            'id_producto': ID_SEPARADOR,
                            'cantidad': separadores_devueltos,
                            'precio': Decimal('0.00'),
                            'subtotal': Decimal('0.00')
                        })
                        
                # Registrar movimiento de inventario por devolución si hubo cambios
                if devoluciones_a_realizar:
                    observacion_dev = f"Devolución parcial por ajuste en entrega - Factura #{id_factura}"
                    cursor.execute("""
                        INSERT INTO movimientos_inventario (
                            ID_TipoMovimiento, ID_Bodega, Fecha, Tipo_Compra,
                            Observacion, ID_Empresa, ID_Usuario_Creacion, Estado,
                            ID_Factura_Venta
                        )
                        VALUES (%s, %s, CURDATE(), NULL, %s, %s, %s, 1, %s)
                    """, (id_tipo_devolucion, id_bodega_principal, observacion_dev, id_empresa, id_usuario, id_factura))
                    
                    cursor.execute("SELECT LAST_INSERT_ID() as id_mov_dev")
                    id_mov_dev = cursor.fetchone()['id_mov_dev']
                    
                    for dev in devoluciones_a_realizar:
                        cursor.execute("""
                            INSERT INTO detalle_movimientos_inventario (
                                ID_Movimiento, ID_Producto, Cantidad, 
                                Costo_Unitario, Precio_Unitario, Subtotal,
                                ID_Usuario_Creacion
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """, (id_mov_dev, dev['id_producto'], float(dev['cantidad']), 
                              float(dev['precio']), float(dev['precio']), float(dev['subtotal']), id_usuario))
                              
                # Modificar el movimiento de inventario original (VENTA) para reflejar las nuevas cantidades reales entregadas
                cursor.execute("""
                    SELECT ID_Movimiento FROM movimientos_inventario 
                    WHERE ID_Factura_Venta = %s AND ID_TipoMovimiento != %s AND Estado = 1 LIMIT 1
                """, (id_factura, id_tipo_devolucion))
                mov_venta = cursor.fetchone()
                if mov_venta:
                    id_mov_venta = mov_venta['ID_Movimiento']
                    # Actualizar tipo de compra
                    tipo_compra_final = 'CREDITO' if tipo_venta == 'credito' else 'CONTADO'
                    cursor.execute("""
                        UPDATE movimientos_inventario 
                        SET Tipo_Compra = %s
                        WHERE ID_Movimiento = %s
                    """, (tipo_compra_final, id_mov_venta))
                    
                    # Eliminar detalles viejos e insertar los nuevos de venta reales
                    cursor.execute("DELETE FROM detalle_movimientos_inventario WHERE ID_Movimiento = %s", (id_mov_venta,))
                    
                    # Obtener detalles actualizados de la factura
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
                import json
                metodos_pago_list = []
                total_pagado = Decimal('0.00')
                monto_efectivo = Decimal('0.00')
                
                if tipo_venta == 'contado':
                    for i in range(len(metodos_pago_ids)):
                        if i < len(montos_pago) and montos_pago[i]:
                            monto = Decimal(montos_pago[i])
                            if monto > 0:
                                nombre_metodo = metodos_pago_nombres[i] if i < len(metodos_pago_nombres) else ''
                                metodos_pago_list.append({
                                    'id_metodo': int(metodos_pago_ids[i]),
                                    'nombre': nombre_metodo,
                                    'monto': float(monto),
                                    'referencia': referencias_pago[i] if i < len(referencias_pago) else ''
                                })
                                total_pagado += monto
                                if nombre_metodo.upper() in ['EFECTIVO', 'EFECTIVO CORDODAS', 'EFECTIVO DOLARES', 'CASH']:
                                    monto_efectivo += monto
                                    
                    # Si no se ingresaron pagos detallados, asumir efectivo por defecto
                    if not metodos_pago_list:
                        total_pagado = total_venta_final
                        monto_efectivo = total_venta_final
                        metodos_pago_list.append({
                            'id_metodo': 1,
                            'nombre': 'Efectivo',
                            'monto': float(total_venta_final),
                            'referencia': ''
                        })
                        
                    if total_pagado > total_venta_final:
                        raise Exception("El total pagado no puede exceder el monto de la venta")
                        
                    # Registrar pago en caja si hay efectivo
                    if monto_efectivo > 0:
                        desc_pago = f"Pago entrega - Factura #{id_factura} - Cliente: {factura['Cliente']}"
                        cursor.execute("""
                            INSERT INTO caja_movimientos (
                                Fecha, Tipo_Movimiento, Descripcion, Monto, 
                                ID_Factura, ID_Usuario, Referencia_Documento
                            )
                            VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, %s)
                        """, (desc_pago, float(monto_efectivo), id_factura, id_usuario, f'FAC-{id_factura:05d}'))
                        
                    # Actualizar cliente
                    cursor.execute("""
                        UPDATE clientes 
                        SET Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s
                    """, (id_factura, factura['IDCliente']))
                    
                elif tipo_venta == 'credito':
                    saldo_pendiente = total_venta_final
                    if not fecha_vencimiento:
                        from datetime import date, timedelta
                        fecha_vencimiento = (date.today() + timedelta(days=30)).isoformat()
                        
                    # Crear cuenta por cobrar
                    cursor.execute("""
                        INSERT INTO cuentas_por_cobrar (
                            Fecha, ID_Cliente, Num_Documento, Observacion,
                            Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                            ID_Empresa, Saldo_Pendiente, ID_Factura, ID_Usuario_Creacion
                        )
                        VALUES (CURDATE(), %s, %s, %s, %s, 1, %s, %s, %s, %s, %s)
                    """, (factura['IDCliente'], f'FAC-{id_factura:05d}', f"Saldo de entrega factura #{id_factura}",
                          fecha_vencimiento, float(saldo_pendiente), id_empresa, float(saldo_pendiente), id_factura, id_usuario))
                          
                    # Actualizar saldo del cliente
                    nuevo_saldo_cliente = float(factura['Saldo_Pendiente_Total'] or 0) + float(saldo_pendiente)
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s
                    """, (nuevo_saldo_cliente, id_factura, factura['IDCliente']))
                    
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
                    except Exception as e_cruce:
                        logging.error(f"Error en auto-compensación cruce: {e_cruce}")
                    
                # Finalizar factura
                metodos_pago_json = json.dumps(metodos_pago_list, ensure_ascii=False) if metodos_pago_list else None
                es_credito_final = 1 if tipo_venta == 'credito' else 0
                
                cursor.execute("""
                    UPDATE facturacion 
                    SET Credito_Contado = %s,
                        Observacion = %s,
                        metodos_pago = %s
                    WHERE ID_Factura = %s
                """, (es_credito_final, nueva_obs, metodos_pago_json, id_factura))
                
                flash(f'✅ Entrega de Factura #{id_factura} confirmada exitosamente como {tipo_venta.upper()}!', 'success')
                return jsonify({
                    'success': True,
                    'redirect_url': url_for('admin.admin_generar_ticket', id_factura=id_factura)
                })
                
        # GET request: renderizar formulario de liquidación
        return render_template('admin/ventas/confirmar_entrega.html',
                             factura=factura,
                             detalles=detalles,
                             metodos_pago=metodos_pago,
                             total_productos=len(detalles),
                             total_cajillas_huevos=sum(float(d['Cantidad']) for d in detalles if d['ID_Categoria'] == ID_CATEGORIA_HUEVOS))
                             
    except Exception as e:
        print(f"Error al confirmar entrega: {str(e)}")
        import traceback
        traceback.print_exc()
        if request.method == 'POST':
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Error al cargar pantalla de confirmación: {str(e)}', 'error')
        return redirect(url_for('admin.admin_ventas_salidas'))


@admin_bp.route('/ventas/cliente/crear_rapido', methods=['POST'])
@admin_required
def admin_cliente_crear_rapido():
    try:
        data = request.get_json() or {}
        nombre = data.get('nombre', '').strip()
        if not nombre:
            return jsonify({'success': False, 'error': 'El nombre es obligatorio'}), 400
        
        id_empresa = session.get('empresa_id', 1)
        id_usuario = int(current_user.id)
        
        with get_db_cursor(commit=True) as cursor:
            # Insertar en la tabla clientes con valores por defecto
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
    except Exception as e:
        print(f"Error en admin_cliente_crear_rapido: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
