import logging
from decimal import Decimal
import threading
import traceback
from flask import render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user
from datetime import datetime, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from helpers.bitacora import bitacora_decorator

_DESCUENTO_COMPRA_LOCK = threading.Lock()
_COLUMNA_DESCUENTO_COMPRA_VERIFICADA = False

def _asegurar_columna_descuento_movimientos_inventario(cursor):
    """Asegura que la columna Descuento exista en movimientos_inventario."""
    global _COLUMNA_DESCUENTO_COMPRA_VERIFICADA
    if _COLUMNA_DESCUENTO_COMPRA_VERIFICADA:
        return True
    with _DESCUENTO_COMPRA_LOCK:
        if _COLUMNA_DESCUENTO_COMPRA_VERIFICADA:
            return True
        try:
            cursor.execute("SHOW COLUMNS FROM movimientos_inventario LIKE 'Descuento'")
            if cursor.fetchone():
                _COLUMNA_DESCUENTO_COMPRA_VERIFICADA = True
                return True
            try:
                with get_db_cursor(True) as ddl_cursor:
                    ddl_cursor.execute("SHOW COLUMNS FROM movimientos_inventario LIKE 'Descuento'")
                    if not ddl_cursor.fetchone():
                        ddl_cursor.execute(
                            "ALTER TABLE movimientos_inventario ADD COLUMN Descuento DECIMAL(10,2) NOT NULL DEFAULT 0.00"
                        )
                _COLUMNA_DESCUENTO_COMPRA_VERIFICADA = True
                return True
            except Exception as ddl_err:
                cursor.execute("SHOW COLUMNS FROM movimientos_inventario LIKE 'Descuento'")
                if cursor.fetchone():
                    _COLUMNA_DESCUENTO_COMPRA_VERIFICADA = True
                    return True
                print(f"⚠️ No se pudo verificar/crear columna Descuento en movimientos_inventario: {ddl_err}")
                return False
        except Exception as e:
            print(f"⚠️ No se pudo verificar/crear columna Descuento en movimientos_inventario: {e}")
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
    id_empresa = session.get('id_empresa', 1)

    try:
        with get_db_cursor(True) as cursor:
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
                      AND (mi.ID_Empresa = %s OR mi.ID_Empresa IS NULL)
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
                  AND (mi.ID_Empresa = %s OR mi.ID_Empresa IS NULL)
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
    except Exception as e:
        print(f"Error al obtener último costo del producto: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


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

        with get_db_cursor() as cursor:

            where_conditions = [
                "mi.ID_TipoMovimiento = 1",
                "(mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')"
            ]
            params = []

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
                    DATE_FORMAT(mi.Fecha, '%%d/%%m/%%Y') as Fecha_Formateada,
                    DATE_FORMAT(mi.Fecha_Creacion, '%%H:%%i') as Hora_Formateada,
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
                    AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')
                    {fecha_sql_extra}
            """, tuple(fecha_params))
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
                    AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')
                    {fecha_sql_extra}
                GROUP BY mi.Estado
            """, tuple(fecha_params))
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
                    AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')
                    {fecha_sql_extra}
                GROUP BY mi.Tipo_Compra
            """, tuple(fecha_params))
            estadisticas_tipo = cursor.fetchall()

            # ========== ESTADÍSTICAS PARA LAS ENTRADAS MOSTRADAS ==========
            total_compras = len(compras_procesadas)
            total_invertido_lista = sum(float(compra.get('Total_Compra') or 0) for compra in compras_procesadas)
            total_productos_mostrados = sum(int(compra.get('Total_Productos') or 0) for compra in compras_procesadas)
            contado_mostradas = sum(1 for compra in compras_procesadas if compra.get('Tipo_Compra') == 'CONTADO')
            credito_mostradas = sum(1 for compra in compras_procesadas if compra.get('Tipo_Compra') == 'CREDITO')
            activas_mostradas = sum(1 for compra in compras_procesadas if compra.get('Estado') == 'Activa')
            anuladas_mostradas = sum(1 for compra in compras_procesadas if compra.get('Estado') == 'Anulada')

            return render_template('admin/compras/compras_entradas.html',
                                 # Datos de la tabla
                                 compras=compras_procesadas,

                                 # Estadísticas de las compras MOSTRADAS
                                 total_compras=total_compras,
                                 total_invertido=total_invertido_lista,
                                 total_productos=total_productos_mostrados,
                                 compras_contado=contado_mostradas,
                                 compras_credito=credito_mostradas,
                                 compras_activas=activas_mostradas,
                                 compras_anuladas=anuladas_mostradas,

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

    except Exception as e:
        flash(f'Error al cargar entradas de compras: {str(e)}', 'error')
        return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/compras/compras-entradas/crear', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-CREAR")
def admin_crear_compra():
    try:
        if request.method == 'GET':
            id_empresa = session.get('id_empresa', 1)
            
            with get_db_cursor(True) as cursor:  
                cursor.execute("SELECT ID_Proveedor, Nombre FROM proveedores WHERE Estado = 'ACTIVO' ORDER BY Nombre")
                proveedores = cursor.fetchall()
                
                cursor.execute("SELECT ID_Bodega, Nombre FROM bodegas WHERE Estado = 'activa'")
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
                            WHERE ib.ID_Producto = p.ID_Producto
                        ), 0) as Existencias
                    FROM productos p
                    LEFT JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE p.Estado = 'activo'
                    AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                    GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.ID_Categoria, c.Descripcion, um.Descripcion, um.Abreviatura
                    ORDER BY c.Descripcion, p.Descripcion
                """, (id_empresa,))
                productos = cursor.fetchall()
                
                return render_template('admin/compras/crear_compra.html',
                                    proveedores=proveedores,
                                    bodegas=bodegas,
                                    productos=productos,
                                    categorias=categorias,
                                    metodos_pago=metodos_pago)
        
        elif request.method == 'POST':
            # Obtener datos del formulario
            id_usuario_creacion = current_user.id
            id_tipo_movimiento = 1
            n_factura_externa = request.form.get('n_factura_externa')
            fecha = request.form.get('fecha')
            id_proveedor = request.form.get('id_proveedor')
            tipo_compra = request.form.get('tipo_compra', 'CONTADO').upper()
            observacion = request.form.get('observacion')
            id_bodega = request.form.get('id_bodega')
            fecha_vencimiento = request.form.get('fecha_vencimiento')
            usar_pagos_avanzados = request.form.get('usar_pagos_avanzados', '0') == '1'
            try:
                descuento = max(0.0, round(float(request.form.get('descuento', '0') or 0), 2))
            except (ValueError, TypeError):
                descuento = 0.0
            
            # Obtener productos del formulario
            productos = []
            producto_ids = request.form.getlist('productos[]')
            cantidades = request.form.getlist('cantidades[]')
            costos_unitarios = request.form.getlist('costos_unitarios[]')
            
            # Validar datos requeridos
            if not all([id_tipo_movimiento, fecha, id_bodega, id_usuario_creacion]):
                flash('Todos los campos obligatorios deben ser completados', 'error')
                return redirect(url_for('admin.admin_crear_compra'))
            
            # Validar que hay productos
            if not producto_ids or len(producto_ids) == 0:
                flash('Debe agregar al menos un producto', 'error')
                return redirect(url_for('admin.admin_crear_compra'))
            
            # Construir lista de productos (permite costo 0 para regalías/bonificaciones de proveedor)
            for i in range(len(producto_ids)):
                if producto_ids[i] and cantidades[i] and costos_unitarios[i] is not None and costos_unitarios[i] != '':
                    cantidad = round(float(cantidades[i]), 2)
                    costo_unitario = max(0.0, round(float(costos_unitarios[i]), 2))
                    if cantidad <= 0:
                        continue
                    
                    productos.append({
                        'id_producto': producto_ids[i],
                        'cantidad': cantidad,
                        'costo_unitario': costo_unitario
                    })
            
            # Validar usuario
            try:
                id_usuario = int(id_usuario_creacion)
                if id_usuario <= 0:
                    raise ValueError("ID debe ser mayor a 0")
            except (ValueError, TypeError) as e:
                print(f"Error en ID usuario: {e}")
                flash('ID de usuario no válido', 'error')
                return redirect(url_for('admin.admin_crear_compra'))
            
            # USAR TRANSACCIÓN CON COMMIT
            with get_db_cursor(commit=True) as cursor:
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
                    
                    for i in range(len(metodos_ids)):
                        if metodos_ids[i] and montos_pago[i]:
                            try:
                                monto = float(montos_pago[i])
                            except (ValueError, TypeError):
                                monto = 0.0
                            if monto > 0:
                                id_metodo = int(metodos_ids[i])
                                nombre_metodo = metodos_nombres[i] if i < len(metodos_nombres) else ''
                                if not nombre_metodo:
                                    cursor.execute("SELECT Nombre FROM metodos_pago WHERE ID_MetodoPago = %s", (id_metodo,))
                                    mp_res = cursor.fetchone()
                                    nombre_metodo = mp_res['Nombre'] if mp_res else 'Método'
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
                        
                        if abono_inicial > 0:
                            total_pagado = abono_inicial
                            metodos_pago_list.append({
                                'id_metodo': 1,
                                'nombre': 'Efectivo',
                                'monto': abono_inicial,
                                'referencia': ''
                            })
                            monto_efectivo = abono_inicial
                
                # Determinar saldo pendiente (CxP)
                total_pago_imputable = min(total_pagado, total_compra)
                saldo_pendiente = round(total_compra - total_pago_imputable, 2)
                
                # Método de pago principal representativo para movimientos_inventario
                id_metodo_principal = metodos_pago_list[0]['id_metodo'] if metodos_pago_list else (1 if tipo_compra == 'CONTADO' else None)
                ref_principal = metodos_pago_list[0]['referencia'] if metodos_pago_list and metodos_pago_list[0]['referencia'] else None
                
                # Obtener nombre del proveedor si existe
                nombre_proveedor = "Proveedor General"
                if id_proveedor:
                    cursor.execute("SELECT Nombre FROM proveedores WHERE ID_Proveedor = %s", (id_proveedor,))
                    prov_info = cursor.fetchone()
                    if prov_info and prov_info['Nombre']:
                        nombre_proveedor = prov_info['Nombre']
                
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
                        id_proveedor if id_proveedor else None,
                        tipo_compra,
                        id_metodo_principal,
                        ref_principal,
                        observacion,
                        session.get('id_empresa', 1),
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
                        id_proveedor if id_proveedor else None,
                        tipo_compra,
                        id_metodo_principal,
                        ref_principal,
                        observacion,
                        session.get('id_empresa', 1),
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
                        from datetime import datetime, timedelta
                        try:
                            fecha_compra = datetime.strptime(fecha, '%Y-%m-%d')
                        except:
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
                        session.get('id_empresa', 1),
                        saldo_pendiente,
                        id_usuario,
                        estado_cxp
                    ))
                    
                    id_cuenta_pagar = cursor.lastrowid
                    
                    # Registrar los pagos iniciales en pagos_cuentaspagar
                    for mp in metodos_pago_list:
                        cursor.execute("""
                            INSERT INTO pagos_cuentaspagar 
                            (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion)
                            VALUES (%s, NOW(), %s, %s, %s, %s, %s)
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
                        WHERE ID_Proveedor = %s
                    """, (saldo_pendiente, id_proveedor))
                    
                    try:
                        from helpers.cruce_cuentas import procesar_compensacion_vinculada
                        res_cruce = procesar_compensacion_vinculada(
                            cursor,
                            id_proveedor=id_proveedor,
                            id_empresa=session.get('id_empresa', 1),
                            id_usuario=id_usuario,
                            observacion=f"Compensación automática por Compra #{id_movimiento}"
                        )
                        if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                            flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                    except Exception as e_cruce:
                        logging.error(f"Error en auto-compensación cruce en compra: {e_cruce}")
                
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
                    print(f" Se registró salida en caja_movimientos por C${monto_efectivo:,.2f} para Compra #{id_movimiento}")
                
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return jsonify({
                        'success': True,
                        'message': f'Compra #{id_movimiento} creada exitosamente',
                        'id_movimiento': id_movimiento,
                        'redirect_url': url_for('admin.admin_compras_entradas')
                    })
                
                flash(f'Compra creada exitosamente', 'success')
                return redirect(url_for('admin.admin_compras_entradas'))
                
    except Exception as e:
        print(f"Error completo al crear compra: {str(e)}")
        print(f"Traceback: {traceback.format_exc()}")
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({
                'success': False,
                'error': f'Error al crear compra: {str(e)}'
            }), 400
        flash(f'Error al crear compra: {str(e)}', 'error')
        return redirect(url_for('admin.admin_crear_compra'))

@admin_bp.route('/compras/productos-por-categoria/<int:id_categoria>')
@admin_required
def obtener_productos_por_categoria_compra(id_categoria):
    """
    Obtiene productos filtrados por categoría y bodega usando inventario_bodega evitando duplicados
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        id_bodega = request.args.get('id_bodega', type=int)
        
        with get_db_cursor(True) as cursor:
            nombre_bodega = None
            if id_bodega and id_bodega > 0:
                cursor.execute("SELECT Nombre FROM bodegas WHERE ID_Bodega = %s", (id_bodega,))
                b_row = cursor.fetchone()
                if b_row:
                    nombre_bodega = b_row['Nombre']

            join_bodega = "LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto AND ib.ID_Bodega = %s" if (id_bodega and id_bodega > 0) else "LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto"
            where_clauses = ["p.Estado = 'activo'", "(p.ID_Empresa = %s OR p.ID_Empresa IS NULL)"]
            params = [id_bodega] if (id_bodega and id_bodega > 0) else []
            params.append(id_empresa)

            if id_categoria != 0:
                where_clauses.append("p.ID_Categoria = %s")
                params.append(id_categoria)

            query = f"""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto, 
                    p.Descripcion,
                    p.ID_Categoria,
                    COALESCE(c.Descripcion, 'Sin categoría') as Categoria,
                    COALESCE(um.Descripcion, 'Unidad') as Unidad_Medida,
                    COALESCE(um.Abreviatura, 'und') as Simbolo_Medida,
                    COALESCE(SUM(ib.Existencias), 0) as Existencias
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
                'id_bodega': id_bodega,
                'nombre_bodega': nombre_bodega
            } for p in productos]
            
            return jsonify(productos_list)
            
    except Exception as e:
        print(f"❌ Error al obtener productos: {str(e)}")
        return jsonify({'error': str(e)}), 500

@admin_bp.route('/compras/verificar-existencias/<int:id_producto>')
@admin_required
def verificar_existencias_producto(id_producto):
    """
    Verifica existencias de un producto en una bodega específica usando inventario_bodega
    """
    try:
        id_empresa = session.get('id_empresa', 1)
        id_bodega = request.args.get('id_bodega', type=int)
        
        with get_db_cursor(True) as cursor:
            nombre_bodega = None
            if id_bodega and id_bodega > 0:
                cursor.execute("SELECT Nombre FROM bodegas WHERE ID_Bodega = %s", (id_bodega,))
                bodega_row = cursor.fetchone()
                if bodega_row:
                    nombre_bodega = bodega_row['Nombre']
                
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
                    AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                    AND p.Estado = 'activo'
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
                            WHERE ib.ID_Producto = p.ID_Producto
                        ), 0) as Existencias
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE p.ID_Producto = %s 
                    AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                    AND p.Estado = 'activo'
                    GROUP BY p.ID_Producto, p.Descripcion, p.Precio_Mercado, um.Descripcion, um.Abreviatura
                """, (id_producto, id_empresa))
            
            producto = cursor.fetchone()
            
            if producto:
                return jsonify({
                    'id_producto': producto['ID_Producto'],
                    'descripcion': producto['Descripcion'],
                    'existencias': float(producto['Existencias']),
                    'precio_venta': float(producto['Precio_Venta']),
                    'unidad_medida': producto['Unidad_Medida'],
                    'simbolo_medida': producto['Simbolo_Medida'] or 'und',
                    'id_bodega': id_bodega,
                    'nombre_bodega': nombre_bodega
                })
            else:
                return jsonify({'error': 'Producto no encontrado'}), 404
                
    except Exception as e:
        print(f"❌ Error al verificar existencias: {str(e)}")
        return jsonify({'error': str(e)}), 500

@admin_bp.route('/compras/categorias-productos')
@admin_required
def obtener_categorias_productos_compra():
    """
    Obtiene todas las categorías de productos
    RUTA FUNCIONANDO: ✅
    """
    try:
        with get_db_cursor(True) as cursor:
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
            
    except Exception as e:
        print(f"❌ Error al obtener categorías: {str(e)}")
        return jsonify({'error': str(e)}), 500

def obtener_id_bodega_empresa(id_empresa=None):
    """
    Obtiene el ID de la bodega principal de una empresa
    FUNCIÓN AUXILIAR: ✅
    """
    if id_empresa is None:
        id_empresa = session.get('id_empresa', 1)
    
    try:
        with get_db_cursor(True) as cursor:
            cursor.execute("""
                SELECT ID_Bodega 
                FROM bodegas 
                WHERE ID_Empresa = %s 
                AND Estado = 1
                LIMIT 1
            """, (id_empresa,))
            
            result = cursor.fetchone()
            return result['ID_Bodega'] if result else None
    except Exception as e:
        print(f"❌ Error al obtener bodega: {str(e)}")
        return None

@admin_bp.route('/compras/compras-entradas/anular/<int:id_movimiento>', methods=['GET', 'POST'])
@admin_bp.route('/compras/anular/<int:id_movimiento>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-ANULAR")
def admin_anular_compra(id_movimiento):
    """Anular una compra existente - REVIERTE INVENTARIO, CAJA Y CUENTAS POR PAGAR"""
    
    # Detectar si la petición es AJAX o espera JSON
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
                """, (id_movimiento,))
                
                compra = cursor.fetchone()
                
                if not compra:
                    return jsonify({'success': False, 'error': 'Compra no encontrada'}), 404
                
                if compra['Estado'] != 'Activa':
                    estado_texto = "anulada" if compra['Estado'] == 'Anulada' else compra['Estado'].lower()
                    return jsonify({'success': False, 'error': f'La compra #{id_movimiento} ya está {estado_texto}'}), 400
                
                carga_completa = request.args.get('completa', '0') == '1'
                total_compra = float(compra['Total_Compra'] or 0)
                
                cursor.execute("""
                    SELECT 
                        dmi.ID_Producto,
                        dmi.Cantidad,
                        p.Descripcion,
                        COALESCE(ib.Existencias, 0) as Existencias
                    FROM detalle_movimientos_inventario dmi
                    INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                    LEFT JOIN inventario_bodega ib ON ib.ID_Producto = dmi.ID_Producto AND ib.ID_Bodega = %s
                    WHERE dmi.ID_Movimiento = %s
                """, (compra['ID_Bodega'], id_movimiento))
                
                productos_stock = cursor.fetchall()
                stock_suficiente = True
                productos_sin_stock = []
                
                for ps in productos_stock:
                    existencias = float(ps['Existencias'] or 0)
                    cantidad_a_retirar = float(ps['Cantidad'] or 0)
                    if existencias < cantidad_a_retirar:
                        stock_suficiente = False
                        productos_sin_stock.append({
                            'producto': ps['Descripcion'],
                            'existencias': existencias,
                            'necesita': cantidad_a_retirar
                        })
                
                # Verificar cuenta por pagar asociada
                condiciones_cxp_get = ["ID_Movimiento = %s"]
                params_cxp_get = [id_movimiento]
                if compra.get('N_Factura_Externa') and compra.get('ID_Proveedor'):
                    condiciones_cxp_get.append("(Num_Documento = %s AND ID_Proveedor = %s)")
                    params_cxp_get.extend([compra['N_Factura_Externa'], compra['ID_Proveedor']])

                cursor.execute(f"""
                    SELECT ID_Cuenta, Saldo_Pendiente, Estado 
                    FROM cuentas_por_pagar 
                    WHERE ({' OR '.join(condiciones_cxp_get)})
                      AND Estado != 'Anulada'
                """, tuple(params_cxp_get))
                cxp_rows_get = cursor.fetchall() or []
                tiene_cxp = len(cxp_rows_get) > 0 or (compra['Tipo_Compra'] == 'CREDITO')
                saldo_cxp = sum(float(r['Saldo_Pendiente'] or 0) for r in cxp_rows_get)
                if not cxp_rows_get and compra['Tipo_Compra'] == 'CREDITO':
                    saldo_cxp = total_compra
                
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
                        'saldo_cuenta_pagar': saldo_cxp,
                        'saldo_pendiente': saldo_cxp
                    }
                }
                
                if carga_completa:
                    cursor.execute("""
                        SELECT 
                            p.COD_Producto,
                            p.Descripcion,
                            p.Unidad_Medida,
                            dmi.Cantidad,
                            dmi.Costo_Unitario,
                            dmi.Subtotal,
                            COALESCE(ib.Existencias, 0) as Existencias
                        FROM detalle_movimientos_inventario dmi
                        INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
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
                            
                            productos_formateados.append({
                                'codigo': producto['COD_Producto'],
                                'descripcion': producto['Descripcion'],
                                'unidad': producto['Unidad_Medida'],
                                'cantidad': cantidad,
                                'costo_unitario': float(producto['Costo_Unitario'] or 0),
                                'subtotal': float(producto['Subtotal'] or 0),
                                'existencias': existencias,
                                'suficiente_stock': existencias >= cantidad
                            })
                            total_cantidad += cantidad
                        
                        datos_respuesta['compra']['productos'] = productos_formateados
                        datos_respuesta['compra']['total_cantidad'] = total_cantidad
                        datos_respuesta['compra']['stock_suficiente'] = all(p['suficiente_stock'] for p in productos_formateados)
                
                return jsonify(datos_respuesta)
                
        except Exception as e:
            print(f"Error en GET anular compra {id_movimiento}: {str(e)}")
            import traceback
            traceback.print_exc()
            return jsonify({'success': False, 'error': f'Error al obtener datos: {str(e)}'}), 500
    
    # Si es POST, procesar la anulación CON REVERSIÓN DE INVENTARIO
    elif request.method == 'POST':
        try:
            # Obtener datos del formulario o JSON
            id_usuario_anulacion = getattr(current_user, 'id', None) or session.get('user_id')
            
            data_json = request.get_json(silent=True) if request.is_json else {}
            if not isinstance(data_json, dict):
                data_json = {}
                
            motivo_anulacion = data_json.get('motivo_anulacion', '').strip()
            if not motivo_anulacion:
                motivo_anulacion = request.form.get('motivo_anulacion', '').strip()
            
            # Validaciones básicas
            if not id_usuario_anulacion:
                error_msg = 'Error: No se especificó el usuario que realiza la anulación'
                if is_ajax:
                    return jsonify({'success': False, 'error': error_msg}), 401
                flash(error_msg, 'error')
                return redirect(url_for('admin.admin_compras_entradas'))
            
            try:
                id_usuario = int(id_usuario_anulacion)
            except (ValueError, TypeError):
                error_msg = 'Error: ID de usuario inválido'
                if is_ajax:
                    return jsonify({'success': False, 'error': error_msg}), 400
                flash(error_msg, 'error')
                return redirect(url_for('admin.admin_compras_entradas'))
            
            if not motivo_anulacion:
                motivo_anulacion = f"Compra anulada por usuario ID {id_usuario}"
            
            # 🔥 TRANSACCIÓN COMPLETA - Modifica inventario_bodega, cuentas por pagar y caja
            with get_db_cursor(commit=True) as cursor:
                # 1. Verificar que el movimiento existe, está activo y obtener datos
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
                    FOR UPDATE
                """, (id_movimiento,))
                
                movimiento = cursor.fetchone()
                
                if not movimiento:
                    raise Exception('Compra no encontrada')
                
                if movimiento['Estado'] != 'Activa':
                    raise Exception(f'La compra ya está {movimiento["Estado"].lower()}')
                
                n_factura_externa = movimiento['N_Factura_Externa']
                total_compra = float(movimiento['Total_Compra'] or 0)
                id_bodega = movimiento['ID_Bodega']
                id_proveedor = movimiento['ID_Proveedor']
                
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
                    raise Exception('No se encontraron productos en esta compra')
                
                # 3. 🔥 REVERTIR EL INVENTARIO - ACTUALIZAR Existencias en inventario_bodega
                productos_actualizados = []
                tiene_auditoria = False
                try:
                    cursor.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'auditoria_inventario' LIMIT 1")
                    tiene_auditoria = cursor.fetchone() is not None
                except Exception:
                    tiene_auditoria = False
                
                for detalle in detalles:
                    id_producto = detalle['ID_Producto']
                    cantidad = float(detalle['Cantidad'])
                    nombre_producto = detalle['Descripcion']
                    
                    # Obtener existencias actuales del producto en la bodega (con lock)
                    cursor.execute("""
                        SELECT Existencias 
                        FROM inventario_bodega 
                        WHERE ID_Producto = %s AND ID_Bodega = %s
                        FOR UPDATE
                    """, (id_producto, id_bodega))
                    
                    inventario = cursor.fetchone()
                    
                    if not inventario:
                        raise Exception(
                            f"No se puede anular la compra. El producto '{nombre_producto}' "
                            f"no tiene registro de inventario en la bodega #{id_bodega}. "
                            f"Debe tener existencias para poder retirar {cantidad} unidades."
                        )
                    else:
                        existencias_actuales = float(inventario['Existencias'])
                    
                    # 🔥 RESTAR la cantidad (esto es lo que QUITA del inventario)
                    nuevas_existencias = existencias_actuales - cantidad
                    
                    # Validar que no quede existencias negativo
                    if nuevas_existencias < 0:
                        raise Exception(
                            f"⚠️ Existencias insuficientes para anular la compra.\n"
                            f"Producto: {nombre_producto}\n"
                            f"Existencias actuales en bodega: {existencias_actuales}\n"
                            f"Cantidad a retirar (por la anulación): {cantidad}\n"
                            f"Resultaría en existencias negativas: {nuevas_existencias}\n\n"
                            f"Sugerencia: Revise si este producto ya fue vendido o trasladado."
                        )
                    
                    # 🔥 ACTUALIZAR inventario_bodega (RESTAR las existencias)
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
                        except Exception as e:
                            print(f"Nota: No se pudo registrar en auditoría: {e}")
                
                # 4. Actualizar observación con el motivo de anulación y detalle de inventario
                resumen_inventario = "\n".join([
                    f"  • {p['producto']}: se retiraron {p['cantidad_retirada']} unidades (existencias: {p['existencias_anteriores']} → {p['existencias_nuevas']})"
                    for p in productos_actualizados
                ])
                
                nueva_observacion = (
                    f"{movimiento['Observacion'] or ''}\n"
                    f"{'='*60}\n"
                    f"[ANULACIÓN] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"Usuario: {id_usuario}\n"
                    f"Motivo: {motivo_anulacion}\n"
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
                    WHERE ID_Movimiento = %s
                """, (id_usuario, nueva_observacion, id_movimiento))
                
                # 5.1 Revertir cuentas por pagar asociadas y descontar saldo del proveedor
                condiciones_cxp_post = ["ID_Movimiento = %s"]
                params_cxp_post = [id_movimiento]
                if n_factura_externa and id_proveedor:
                    condiciones_cxp_post.append("(Num_Documento = %s AND ID_Proveedor = %s)")
                    params_cxp_post.extend([n_factura_externa, id_proveedor])

                cursor.execute(f"""
                    SELECT ID_Cuenta, Saldo_Pendiente, Monto_Movimiento, Estado, ID_Proveedor 
                    FROM cuentas_por_pagar 
                    WHERE ({' OR '.join(condiciones_cxp_post)})
                    FOR UPDATE
                """, tuple(params_cxp_post))
                cuentas_pagar = cursor.fetchall() or []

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
                            WHERE ID_Cuenta = %s
                        """, (id_movimiento, cp['ID_Cuenta']))

                # Si no se encontraron cuentas por pagar pero la compra fue a CRÉDITO,
                # el valor de la compra incrementó el saldo adeudado del proveedor en su creación,
                # por lo que debe descontarse directamente.
                if not cuentas_pagar and movimiento.get('Tipo_Compra') == 'CREDITO' and total_compra > 0:
                    total_saldo_descontado = total_compra

                # Descontar del saldo pendiente del proveedor y sincronizar con exactitud
                saldo_proveedor_actualizado = None
                if id_prov_afectado:
                    if total_saldo_descontado > 0:
                        cursor.execute("""
                            UPDATE proveedores 
                            SET Saldo_Pendiente = GREATEST(0, COALESCE(Saldo_Pendiente, 0) - %s)
                            WHERE ID_Proveedor = %s
                        """, (total_saldo_descontado, id_prov_afectado))

                    # Sincronización exacta con la suma de cuentas por pagar activas restantes
                    cursor.execute("""
                        SELECT COALESCE(SUM(Saldo_Pendiente), 0) as Saldo_Real
                        FROM cuentas_por_pagar
                        WHERE ID_Proveedor = %s AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
                    """, (id_prov_afectado,))
                    row_real = cursor.fetchone()
                    if row_real is not None:
                        saldo_real_calc = float(row_real['Saldo_Real'] or 0.0)
                        cursor.execute("""
                            UPDATE proveedores 
                            SET Saldo_Pendiente = %s
                            WHERE ID_Proveedor = %s
                        """, (saldo_real_calc, id_prov_afectado))
                        saldo_proveedor_actualizado = saldo_real_calc
                    else:
                        cursor.execute("SELECT Saldo_Pendiente FROM proveedores WHERE ID_Proveedor = %s", (id_prov_afectado,))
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
                
                # 6. Registrar en bitácora
                try:
                    cursor.execute("""
                        INSERT INTO bitacora 
                        (ID_Usuario, Fecha, Modulo, Accion, IP_Acceso, Detalle)
                        VALUES (%s, NOW(), 'COMPRAS', 'ANULACION_COMPRA', %s, %s)
                    """, (id_usuario, request.remote_addr or '127.0.0.1', 
                          f"Compra #{id_movimiento} anulada. Se retiraron {len(detalles)} productos del inventario_bodega"))
                except Exception as e:
                    print(f"Nota: No se pudo registrar en bitácora: {e}")
                
                # 7. Mensaje de éxito DETALLADO
                resumen_html = "<br>".join([
                    f"• {p['producto']}: {p['cantidad_retirada']} unidades (existencias: {p['existencias_anteriores']} → {p['existencias_nuevas']})"
                    for p in productos_actualizados
                ])
                
                from markupsafe import Markup
                detalle_saldo_prov = ""
                if total_saldo_descontado > 0:
                    detalle_saldo_prov = f"• Saldo descontado a proveedor: <strong>C${total_saldo_descontado:,.2f}</strong><br>"
                if saldo_proveedor_actualizado is not None:
                    detalle_saldo_prov += f"• Saldo pendiente actual del proveedor: <strong>C${saldo_proveedor_actualizado:,.2f}</strong><br>"

                mensaje = Markup(
                    f"✅ <strong>Compra anulada exitosamente</strong><br>"
                    f"• Número de compra: #{id_movimiento}<br>"
                    f"• Factura: {n_factura_externa or 'N/A'}<br>"
                    f"• Total compra: C${total_compra:,.2f}<br>"
                    f"{detalle_saldo_prov}"
                    f"• Productos retirados del inventario: {len(detalles)}<br>"
                    f"• Motivo: {motivo_anulacion[:100]}<br><br>"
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
                        'saldo_proveedor_actualizado': saldo_proveedor_actualizado
                    })
            
            return redirect(url_for('admin.admin_compras_entradas'))
            
        except Exception as e:
            print(f"Error al anular compra {id_movimiento}: {str(e)}")
            import traceback
            traceback.print_exc()
            
            if is_ajax:
                return jsonify({
                    'success': False,
                    'error': str(e)
                }), 400
                
            flash(f'❌ Error al anular compra: {str(e)}', 'error')
            return redirect(url_for('admin.admin_compras_entradas'))

@admin_bp.route('/admin/compras/detalle-completo/<int:id_movimiento>', methods=['GET'])
@admin_required
@bitacora_decorator("COMPRAS-ENTRADAS-DETALLE-COMPLETO")
def admin_detalle_compra_completo(id_movimiento):
    try:
        # Obtener ID de empresa desde la sesión
        id_empresa = session.get('id_empresa', 1)
        
        with get_db_cursor(True) as cursor:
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
                        WHEN mi.Tipo_Compra = 'Crédito' THEN 'CRÉDITO'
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
                  AND mi.ID_Empresa = %s
                LIMIT 1
            """, (id_movimiento, id_empresa))
            
            movimiento = cursor.fetchone()
            
            if not movimiento:
                flash('Compra no encontrada o no pertenece a su empresa', 'error')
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
                    Saldo_Pendiente
                FROM cuentas_por_pagar 
                WHERE ID_Movimiento = %s
            """, (id_movimiento,))
            
            cuenta_por_pagar = cursor.fetchone()
            
            # 4. Calcular totales (Subtotal Bruto, Descuento y Total Neto)
            total_productos = len(detalles)
            total_cantidad = sum([float(detalle['Cantidad'] or 0) for detalle in detalles]) if detalles else 0
            descuento_compra = float(movimiento.get('Descuento') or 0)
            total_compra_neto = float(movimiento['Total_Compra'] or 0)
            subtotal_bruto = round(total_compra_neto + descuento_compra, 2)
            
            # 5. Calcular estadísticas de pago
            total_pagado = 0
            if cuenta_por_pagar:
                total_pagado = cuenta_por_pagar['Monto_Movimiento'] - cuenta_por_pagar['Saldo_Pendiente']
            
            return render_template(
                'admin/compras/detalle_compra.html',
                movimiento=movimiento,
                detalles=detalles,
                cuenta_por_pagar=cuenta_por_pagar,
                total_productos=total_productos,
                total_cantidad=total_cantidad,
                subtotal_bruto=subtotal_bruto,
                descuento_compra=descuento_compra,
                total_compra=total_compra_neto,
                total_pagado=total_pagado,
                now=datetime.now().date()
            )
            
    except Exception as e:
        print(f"Error al cargar detalle completo de compra: {str(e)}")
        print(f"Error detallado: {traceback.format_exc()}")
        flash(f'Error al cargar detalles: {str(e)}', 'error')
        return redirect(url_for('admin.admin_compras_entradas'))

