from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging

from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from helpers.bitacora import bitacora_decorator
from .utils import (
    get_empresa_id,
    safe_float,
    safe_int,
    obtener_catalogos_productos_admin,
    formatear_producto_para_listado,
    formatear_existencia_display
)

logger = logging.getLogger(__name__)


def _convertir_cantidad_base30(raw_cantidad, es_caja):
    """Convierte formato cajillas.unidades (base 30) validando 0 <= unidades < 30."""
    if not es_caja or raw_cantidad % 1 == 0:
        return raw_cantidad
    cajillas = int(raw_cantidad)
    unidades = int(round((raw_cantidad - cajillas) * 100))
    if unidades >= 30:
        raise ValueError("Para productos en cajas, las unidades decimales deben estar entre 00 y 29.")
    return cajillas + (unidades / 30.0)


@admin_bp.route('/admin/bodega/productos', methods=['GET'])
@admin_required
@bitacora_decorator("PRODUCTOS")
def admin_productos():
    try:
        id_empresa = get_empresa_id()
        categoria_filtro = request.args.get('categoria', 'todos')
        bodega_filtro = request.args.get('bodega', 'todas')
        stock_filtro = request.args.get('stock', 'todos')
        estado_filtro = request.args.get('estado', 'activo')
        search_term = request.args.get('search', '')
        
        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    COALESCE(um.Abreviatura, 'Und') as Unidad,
                    COALESCE(SUM(CASE WHEN LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s THEN ib.Existencias ELSE 0 END), 0) as Stock,
                    (SELECT GROUP_CONCAT(CONCAT(b2.Nombre, ': ', TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM CAST(ROUND(COALESCE(ib2.Existencias, 0), 2) AS CHAR)))) SEPARATOR ' | ')
                     FROM inventario_bodega ib2
                     INNER JOIN bodegas b2 ON ib2.ID_Bodega = b2.ID_Bodega
                     WHERE ib2.ID_Producto = p.ID_Producto AND ib2.Existencias > 0
                       AND LOWER(b2.Estado) = 'activa' AND b2.ID_Empresa = %s) as Desglose_Bodegas,
                    p.Estado,
                    COALESCE(cp.Descripcion, 'Sin categoría') as Categoria,
                    COALESCE(p.Precio_Mercado, 0) as Precio_Mercado,
                    COALESCE(p.Precio_Mayorista, 0) as Precio_Mayorista,
                    COALESCE(p.Precio_Ruta, 0) as Precio_Ruta,
                    COALESCE(e.Nombre_Empresa, 'Sin empresa') as Empresa,
                    COALESCE(p.Stock_Minimo, 5) as Stock_Minimo,
                    p.Unidad_Medida
                FROM productos p
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.ID_Empresa = %s
            """
            
            params = [id_empresa, id_empresa, id_empresa]
            
            if estado_filtro != 'todos':
                query += " AND LOWER(p.Estado) = %s"
                params.append(estado_filtro.lower())
            
            if categoria_filtro != 'todos':
                query += " AND p.ID_Categoria = %s"
                params.append(categoria_filtro)
            
            if bodega_filtro != 'todas':
                query += " AND EXISTS (SELECT 1 FROM inventario_bodega ib2 INNER JOIN bodegas b3 ON ib2.ID_Bodega = b3.ID_Bodega WHERE ib2.ID_Producto = p.ID_Producto AND ib2.ID_Bodega = %s AND b3.ID_Empresa = %s)"
                params.extend([bodega_filtro, id_empresa])
            
            if search_term:
                query += " AND (p.COD_Producto LIKE %s OR p.Descripcion LIKE %s)"
                params.append(f'%{search_term}%')
                params.append(f'%{search_term}%')
            
            query += """
                GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, um.Abreviatura, 
                         p.Estado, cp.Descripcion, p.Precio_Mercado, p.Precio_Mayorista, 
                         p.Precio_Ruta, e.Nombre_Empresa, p.Stock_Minimo, p.Unidad_Medida
                ORDER BY p.ID_Producto DESC
            """
            
            cursor.execute(query, params)
            productos = cursor.fetchall()
            
            productos_list = []
            for p in productos:
                prod_dict = formatear_producto_para_listado(p)
                stock_actual = prod_dict['stock']
                stock_min = prod_dict['stock_minimo']
                
                if stock_filtro == 'critico' and not (0 < stock_actual <= stock_min):
                    continue
                elif stock_filtro == 'bajo' and not (stock_min < stock_actual <= stock_min * 2):
                    continue
                elif stock_filtro == 'normal' and not (stock_actual > stock_min * 2):
                    continue
                elif stock_filtro == 'sin_stock' and stock_actual != 0:
                    continue
                
                productos_list.append(prod_dict)
            
            catalogos = obtener_catalogos_productos_admin(cursor, id_empresa)
            
            cursor.execute("""
                SELECT 
                    COALESCE(SUM(CASE WHEN LOWER(Estado) = 'activo' THEN 1 ELSE 0 END), 0) as total_activos,
                    COALESCE(SUM(CASE WHEN LOWER(Estado) = 'inactivo' THEN 1 ELSE 0 END), 0) as total_inactivos
                FROM productos
                WHERE ID_Empresa = %s
            """, (id_empresa,))
            conteo_estados = cursor.fetchone() or {}
            total_activos = conteo_estados.get('total_activos') or 0
            total_inactivos = conteo_estados.get('total_inactivos') or 0

            stats = {
                'total': len(productos_list),
                'critico': sum(1 for p in productos_list if 0 < p['stock'] <= p['stock_minimo']),
                'sin_stock': sum(1 for p in productos_list if p['stock'] == 0),
                'total_stock': sum(p['stock'] for p in productos_list),
                'total_activos': int(total_activos),
                'total_inactivos': int(total_inactivos)
            }
            
            return render_template('admin/bodega/producto/productos.html', 
                                 productos=productos_list,
                                 stats=stats,
                                 categorias=catalogos['categorias'],
                                 categoria_seleccionada=categoria_filtro,
                                 bodegas=catalogos['bodegas'],
                                 bodega_seleccionada=bodega_filtro,
                                 stock_seleccionado=stock_filtro,
                                 empresas=catalogos['empresas'],
                                 empresa_seleccionada=str(id_empresa),
                                 estado_seleccionado=estado_filtro,
                                 unidades=catalogos['unidades'],
                                 search_term=search_term)
                                 
    except Exception:
        logger.exception("Error al cargar productos")
        flash('Error al cargar productos.', 'danger')
        return render_template('admin/bodega/producto/productos.html',
                                productos=[], 
                                stats={'total': 0, 'critico': 0, 'sin_stock': 0, 'total_stock': 0, 'total_activos': 0, 'total_inactivos': 0},
                                categorias=[], 
                                categoria_seleccionada='todos',
                                bodega_seleccionada='todas',
                                bodegas=[],
                                stock_seleccionado='todos',
                                empresas=[],
                                empresa_seleccionada='todas',
                                estado_seleccionado='activo',
                                unidades=[],
                                search_term='')

@admin_bp.route('/admin/bodega/productos/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_PRODUCTO")
def admin_crear_producto():
    try:
        cod_producto = request.form.get('COD_Producto', '').strip()
        descripcion = request.form.get('Descripcion', '').strip()
        id_unidad_medida = safe_int(request.form.get('Unidad_Medida'))
        id_categoria = safe_int(request.form.get('ID_Categoria'))
        id_bodega = safe_int(request.form.get('ID_Bodega'))
        id_empresa = get_empresa_id()
        estado = 'activo' if request.form.get('Estado', 'activo').lower() == 'activo' else 'inactivo'
        usuario_creador = current_user.id

        if not all([descripcion, id_unidad_medida, id_categoria, id_bodega]):
            flash('Descripción, unidad de medida, categoría y bodega inicial son obligatorios', 'danger')
            return redirect(url_for('admin.admin_productos'))

        raw_cantidad = safe_float(request.form.get('Cantidad_Inicial'), 0.0)
        if raw_cantidad < 0:
            flash('La cantidad inicial no puede ser negativa', 'danger')
            return redirect(url_for('admin.admin_productos'))

        try:
            cantidad_inicial = _convertir_cantidad_base30(raw_cantidad, id_unidad_medida == 1)
        except ValueError as ve:
            flash(str(ve), 'danger')
            return redirect(url_for('admin.admin_productos'))

        precio_mercado = safe_float(request.form.get('Precio_Mercado'), 0.0)
        precio_mayorista = safe_float(request.form.get('Precio_Mayorista'), 0.0)
        precio_ruta = safe_float(request.form.get('Precio_Ruta'), 0.0)
        stock_minimo = safe_float(request.form.get('Stock_Minimo'), 5.0)

        if precio_mercado < 0 or precio_mayorista < 0 or precio_ruta < 0 or stock_minimo < 0:
            flash('Los precios y el stock mínimo no pueden ser negativos', 'danger')
            return redirect(url_for('admin.admin_productos'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Bodega, ID_Empresa FROM bodegas WHERE ID_Bodega = %s AND LOWER(Estado) = 'activa' AND ID_Empresa = %s",
                (id_bodega, id_empresa)
            )
            if not cursor.fetchone():
                flash('La bodega seleccionada no es válida o no pertenece a su empresa', 'danger')
                return redirect(url_for('admin.admin_productos'))

            if cod_producto:
                cursor.execute("SELECT ID_Producto FROM productos WHERE COD_Producto = %s AND ID_Empresa = %s", (cod_producto, id_empresa))
                if cursor.fetchone():
                    flash('El código de producto ya existe', 'danger')
                    return redirect(url_for('admin.admin_productos'))
            else:
                cursor.execute("SELECT GET_LOCK('ferdel_cod_producto_lock', 5) AS lck")
                lock_row = cursor.fetchone()
                if not lock_row or lock_row.get('lck') != 1:
                    flash('El sistema está generando otro código de producto. Intente nuevamente.', 'warning')
                    return redirect(url_for('admin.admin_productos'))
                try:
                    cursor.execute("""
                        SELECT COALESCE(MAX(CAST(COD_Producto AS UNSIGNED)), 0) + 1 as max_cod 
                        FROM productos WHERE COD_Producto REGEXP '^[0-9]+$'
                    """)
                    cod_producto = str((cursor.fetchone() or {}).get('max_cod') or 1)
                finally:
                    try:
                        cursor.execute("SELECT RELEASE_LOCK('ferdel_cod_producto_lock')")
                        cursor.fetchone()
                    except Exception:
                        pass

            cursor.execute("""
                INSERT INTO productos (
                    COD_Producto, Descripcion, Unidad_Medida, Estado,
                    ID_Categoria, Precio_Mercado, Precio_Mayorista, Precio_Ruta, 
                    ID_Empresa, Usuario_Creador, Stock_Minimo
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (cod_producto, descripcion, id_unidad_medida, estado,
                  id_categoria, precio_mercado, precio_mayorista, precio_ruta, 
                  id_empresa, usuario_creador, stock_minimo))

            producto_id = cursor.lastrowid
            cursor.execute("""
                INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
            """, (id_bodega, producto_id, cantidad_inicial))

            if cantidad_inicial > 0:
                cursor.execute("""
                    INSERT INTO movimientos_inventario
                    (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                    VALUES (8, CURDATE(), %s, %s, %s, %s, 'Activa')
                """, (id_bodega, f"Inventario inicial al crear producto {cod_producto}", id_empresa, usuario_creador))
                id_mov_ini = cursor.lastrowid
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, 0, %s, 0, %s)
                """, (id_mov_ini, producto_id, cantidad_inicial, precio_mercado, usuario_creador))

        flash(f'Producto "{descripcion}" creado exitosamente con {formatear_existencia_display(cantidad_inicial, id_unidad_medida)} unidades en la bodega seleccionada', 'success')
    except Exception:
        logger.exception("Error al crear producto")
        flash('Error al crear producto.', 'danger')
    
    return redirect(url_for('admin.admin_productos'))

@admin_bp.route('/admin/bodegas/por-empresa/<int:id_empresa>')
@admin_required
def obtener_bodegas_por_empresa(id_empresa):
    try:
        empresa_actual = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Bodega, Nombre 
                FROM bodegas 
                WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                ORDER BY Nombre
            """, (empresa_actual,))
            bodegas = cursor.fetchall()
        
        return jsonify({'bodegas': bodegas})
    except Exception:
        logger.exception("Error al obtener bodegas por empresa")
        return jsonify({'error': 'Error interno al consultar bodegas'}), 500


@admin_bp.route('/admin/bodega/productos/editar/<int:id_producto>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR_PRODUCTO")
def admin_editar_producto(id_producto):
    try:
        id_empresa = get_empresa_id()
        if request.method == 'POST':
            cod_producto = request.form.get('COD_Producto', '').strip()
            descripcion = request.form.get('Descripcion', '').strip()
            unidad_medida = safe_int(request.form.get('Unidad_Medida'))
            id_categoria = safe_int(request.form.get('ID_Categoria'))
            estado = 'activo' if request.form.get('Estado', '').strip().lower() == 'activo' else 'inactivo'

            if not all([descripcion, unidad_medida, id_categoria]):
                flash('Descripción, unidad y categoría son obligatorios', 'danger')
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            precio_mercado = safe_float(request.form.get('Precio_Mercado'), 0.0)
            precio_mayorista = safe_float(request.form.get('Precio_Mayorista'), 0.0)
            precio_ruta = safe_float(request.form.get('Precio_Ruta'), 0.0)
            stock_minimo = safe_float(request.form.get('Stock_Minimo'), 5.0)

            if precio_mercado < 0 or precio_mayorista < 0 or precio_ruta < 0 or stock_minimo < 0:
                flash('Los precios y el stock mínimo no pueden ser negativos', 'danger')
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            with get_db_cursor(commit=True) as cursor:
                cursor.execute(
                    "SELECT ID_Producto FROM productos WHERE ID_Producto = %s AND ID_Empresa = %s",
                    (id_producto, id_empresa)
                )
                if not cursor.fetchone():
                    flash('Producto no encontrado', 'danger')
                    return redirect(url_for('admin.admin_productos'))

                cursor.execute("SELECT ID_Unidad FROM unidades_medida WHERE ID_Unidad = %s", (unidad_medida,))
                if not cursor.fetchone():
                    flash('La unidad de medida seleccionada no es válida', 'danger')
                    return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

                cursor.execute("SELECT ID_Categoria FROM categorias_producto WHERE ID_Categoria = %s", (id_categoria,))
                if not cursor.fetchone():
                    flash('La categoría seleccionada no es válida', 'danger')
                    return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

                if cod_producto:
                    cursor.execute(
                        "SELECT ID_Producto FROM productos WHERE COD_Producto = %s AND ID_Producto != %s AND ID_Empresa = %s",
                        (cod_producto, id_producto, id_empresa)
                    )
                    if cursor.fetchone():
                        flash('El código de producto ya existe en otro producto', 'danger')
                        return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

                cursor.execute("""
                    UPDATE productos SET
                        COD_Producto = %s, Descripcion = %s, Unidad_Medida = %s,
                        ID_Categoria = %s, Precio_Mercado = %s, Precio_Mayorista = %s,
                        Precio_Ruta = %s, Stock_Minimo = %s, Estado = %s
                    WHERE ID_Producto = %s AND ID_Empresa = %s
                """, (cod_producto or None, descripcion, unidad_medida, id_categoria,
                      precio_mercado, precio_mayorista, precio_ruta,
                      stock_minimo, estado, id_producto, id_empresa))

            flash('Producto actualizado exitosamente', 'success')
            return redirect(url_for('admin.admin_productos'))

        else:
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT 
                        p.ID_Producto, p.COD_Producto, p.Descripcion, p.Unidad_Medida,
                        um.Descripcion as Nombre_Unidad, um.Abreviatura, p.Estado, p.ID_Categoria,
                        cp.Descripcion as Nombre_Categoria, p.Precio_Mercado, p.Precio_Mayorista,
                        p.Precio_Ruta, p.ID_Empresa, e.Nombre_Empresa, p.Fecha_Creacion,
                        p.Usuario_Creador, u.NombreUsuario as Usuario_Creador_Nombre, p.Stock_Minimo,
                        COALESCE(SUM(CASE WHEN LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s THEN ib.Existencias ELSE 0 END), 0) as Existencias_Totales
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                    LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                    LEFT JOIN usuarios u ON p.Usuario_Creador = u.ID_Usuario
                    LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                    LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE p.ID_Producto = %s AND p.ID_Empresa = %s
                    GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, p.Unidad_Medida,
                             um.Descripcion, um.Abreviatura, p.Estado, p.ID_Categoria,
                             cp.Descripcion, p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                             p.ID_Empresa, e.Nombre_Empresa, p.Fecha_Creacion, p.Usuario_Creador, 
                             u.NombreUsuario, p.Stock_Minimo
                """, (id_empresa, id_producto, id_empresa))
                producto = cursor.fetchone()
                
                if not producto:
                    flash('Producto no encontrado', 'danger')
                    return redirect(url_for('admin.admin_productos'))

                catalogos = obtener_catalogos_productos_admin(cursor, id_empresa)

                cursor.execute("""
                    SELECT b.ID_Bodega, b.Nombre as Nombre_Bodega, e.Nombre_Empresa, ib.Existencias
                    FROM inventario_bodega ib
                    JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    JOIN empresa e ON b.ID_Empresa = e.ID_Empresa
                    WHERE ib.ID_Producto = %s AND LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s
                    ORDER BY e.Nombre_Empresa, b.Nombre
                """, (id_producto, id_empresa))
                inventario_bodegas = cursor.fetchall() or []

                cursor.execute(
                    "SELECT ID_Bodega, Nombre as Nombre_Bodega FROM bodegas WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s ORDER BY Nombre",
                    (id_empresa,)
                )
                todas_bodegas = cursor.fetchall() or []

                return render_template('admin/bodega/producto/editar_producto.html', 
                                     producto=producto,
                                     categorias=catalogos['categorias'],
                                     unidades=catalogos['unidades'],
                                     empresas=catalogos['empresas'],
                                     inventario_bodegas=inventario_bodegas,
                                     todas_bodegas=todas_bodegas,
                                     fecha_actual=datetime.now().strftime('%d/%m/%Y %H:%M'))

    except Exception:
        logger.exception("Error al procesar producto %s", id_producto)
        flash('Error al procesar producto.', 'danger')
        return redirect(url_for('admin.admin_productos'))
    
@admin_bp.route('/admin/bodega/productos/activar/<int:id_producto>', methods=['POST'])
@admin_required
@bitacora_decorator("ACTIVAR_PRODUCTO")
def admin_activar_producto(id_producto):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                UPDATE productos 
                SET Estado = 'activo'
                WHERE ID_Producto = %s AND ID_Empresa = %s
            """, (id_producto, id_empresa))
            
            if cursor.rowcount > 0:
                flash('Producto activado exitosamente', 'success')
            else:
                flash('Producto no encontrado', 'danger')
                
    except Exception:
        logger.exception("Error al activar producto %s", id_producto)
        flash('Error al activar producto.', 'danger')
        
    return redirect(url_for('admin.admin_productos'))

@admin_bp.route('/admin/bodega/productos/desactivar/<int:id_producto>', methods=['POST'])
@admin_required
@bitacora_decorator("DESACTIVAR_PRODUCTO")
def admin_desactivar_producto(id_producto):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                UPDATE productos 
                SET Estado = 'inactivo'
                WHERE ID_Producto = %s AND ID_Empresa = %s
            """, (id_producto, id_empresa))
            
            if cursor.rowcount > 0:
                flash('Producto desactivado exitosamente', 'success')
            else:
                flash('Producto no encontrado', 'danger')
                
    except Exception:
        logger.exception("Error al desactivar producto %s", id_producto)
        flash('Error al desactivar producto.', 'danger')
        
    return redirect(url_for('admin.admin_productos'))

@admin_bp.route('/admin/bodega/productos/transferir/<int:id_producto>', methods=['POST'])
@admin_required
@bitacora_decorator("TRANSFERIR_PRODUCTO")
def admin_transferir_producto_bodega(id_producto):
    try:
        id_bodega_origen = request.form.get('id_bodega_origen')
        id_bodega_destino = request.form.get('id_bodega_destino')
        cantidad = request.form.get('cantidad')
        observacion = request.form.get('observacion', '').strip()
        
        if not all([id_bodega_origen, id_bodega_destino, cantidad]):
            flash("Todos los campos obligatorios deben ser completados", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
        try:
            id_bodega_origen = int(id_bodega_origen)
            id_bodega_destino = int(id_bodega_destino)
            cantidad = Decimal(str(cantidad))
        except (ValueError, InvalidOperation):
            flash("Valores inválidos", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
        if id_bodega_origen == id_bodega_destino:
            flash("La bodega origen y destino no pueden ser la misma", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
        if cantidad <= 0:
            flash("La cantidad debe ser mayor a 0", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
        id_usuario = current_user.id
        id_empresa = get_empresa_id()
        fecha_actual = datetime.now().strftime('%Y-%m-%d')
        
        ID_TS = 12
        ID_TE = 13
        
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT Descripcion, Precio_Mercado, Unidad_Medida FROM productos WHERE ID_Producto = %s AND LOWER(Estado) = 'activo' AND ID_Empresa = %s",
                (id_producto, id_empresa)
            )
            prod_info = cursor.fetchone()
            if not prod_info:
                flash("Producto no encontrado o inactivo", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
                
            es_caja = prod_info.get('Unidad_Medida') == 1
            try:
                cantidad = Decimal(str(_convertir_cantidad_base30(float(cantidad), es_caja))).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
            except ValueError as ve:
                flash(str(ve), "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            if cantidad <= 0:
                flash("La cantidad a transferir debe ser mayor a 0", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            cursor.execute(
                "SELECT Nombre FROM bodegas WHERE ID_Bodega = %s AND LOWER(Estado) = 'activa' AND ID_Empresa = %s",
                (id_bodega_origen, id_empresa)
            )
            origen_res = cursor.fetchone()
            cursor.execute(
                "SELECT Nombre FROM bodegas WHERE ID_Bodega = %s AND LOWER(Estado) = 'activa' AND ID_Empresa = %s",
                (id_bodega_destino, id_empresa)
            )
            destino_res = cursor.fetchone()
            if not origen_res or not destino_res:
                flash("Una de las bodegas seleccionadas no es válida o está inactiva", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            bodega_origen_nombre = origen_res['Nombre']
            bodega_destino_nombre = destino_res['Nombre']
            
            cursor.execute(
                "SELECT COALESCE(Existencias, 0) as Existencias FROM inventario_bodega WHERE ID_Bodega = %s AND ID_Producto = %s FOR UPDATE",
                (id_bodega_origen, id_producto)
            )
            stock_info = cursor.fetchone()
            stock_disponible = Decimal(str(stock_info['Existencias'])) if stock_info else Decimal('0')
            
            if stock_disponible < cantidad:
                flash(f"Stock insuficiente en la bodega de origen. Disponible: {formatear_existencia_display(stock_disponible, prod_info.get('Unidad_Medida'))}", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
            cursor.execute("""
                SELECT dmi.Costo_Unitario 
                FROM detalle_movimientos_inventario dmi
                JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
                WHERE dmi.ID_Producto = %s 
                AND dmi.Costo_Unitario > 0
                AND (cm.Letra = 'E' OR cm.Descripcion LIKE '%%entrada%%' OR cm.Descripcion LIKE '%%compra%%')
                AND mi.Estado = 'Activa'
                AND mi.ID_Empresa = %s
                ORDER BY mi.Fecha DESC, dmi.ID_Detalle_Movimiento DESC
                LIMIT 1
            """, (id_producto, id_empresa))
            costo_result = cursor.fetchone()
            costo_unitario = Decimal(str(costo_result['Costo_Unitario'])) if costo_result and costo_result.get('Costo_Unitario') is not None else Decimal('0')
            precio_venta = Decimal(str(prod_info['Precio_Mercado'])) if prod_info.get('Precio_Mercado') else Decimal('0')

            subtotal = cantidad * costo_unitario
            
            obs_salida = f"Salida por traslado a {bodega_destino_nombre}"
            if observacion:
                obs_salida += f" - {observacion}"
            obs_entrada = f"Entrada por traslado desde {bodega_origen_nombre}"
            if observacion:
                obs_entrada += f" - {observacion}"

            cursor.execute("""
                UPDATE inventario_bodega 
                SET Existencias = Existencias - %s
                WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
            """, (cantidad, id_bodega_origen, id_producto, cantidad))
            if cursor.rowcount == 0:
                flash("Stock insuficiente en la bodega de origen (actualizado concurrentemente).", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
            cursor.execute("""
                INSERT INTO movimientos_inventario 
                (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (ID_TS, fecha_actual, id_bodega_origen, id_bodega_destino, obs_salida, id_empresa, id_usuario))
            id_mov_salida = cursor.lastrowid
            
            cursor.execute("""
                INSERT INTO movimientos_inventario 
                (ID_TipoMovimiento, Fecha, ID_Bodega, ID_Bodega_Destino, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'Activa')
            """, (ID_TE, fecha_actual, id_bodega_destino, id_bodega_origen, obs_entrada, id_empresa, id_usuario))
            id_mov_entrada = cursor.lastrowid
            
            cursor.execute("""
                INSERT INTO detalle_movimientos_inventario
                (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (id_mov_salida, id_producto, cantidad, costo_unitario, precio_venta, subtotal, id_usuario))
            
            cursor.execute("""
                INSERT INTO detalle_movimientos_inventario
                (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (id_mov_entrada, id_producto, cantidad, costo_unitario, precio_venta, subtotal, id_usuario))
            
            cursor.execute("""
                INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
            """, (id_bodega_destino, id_producto, cantidad))
            
        flash(f"Se transfirieron {formatear_existencia_display(cantidad, prod_info.get('Unidad_Medida'))} unidades exitosamente", "success")
        
    except Exception:
        logger.exception("Error al transferir producto %s", id_producto)
        flash('Error al transferir producto.', 'danger')
        
    return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))


@admin_bp.route('/admin/bodega/productos/asignar_bodega/<int:id_producto>', methods=['POST'])
@admin_required
@bitacora_decorator("ASIGNAR_BODEGA_PRODUCTO")
def admin_asignar_bodega_producto(id_producto):
    try:
        id_empresa = get_empresa_id()
        id_bodega = safe_int(request.form.get('id_bodega'))
        raw_cantidad = safe_float(request.form.get('cantidad', 0))
        
        if not id_bodega:
            flash("Debe seleccionar una bodega", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

        if raw_cantidad < 0:
            flash("La cantidad a asignar no puede ser negativa", "danger")
            return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
            
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Producto, COD_Producto, Precio_Mercado, Unidad_Medida FROM productos WHERE ID_Producto = %s AND LOWER(Estado) = 'activo' AND ID_Empresa = %s",
                (id_producto, id_empresa)
            )
            prod_info = cursor.fetchone()
            if not prod_info:
                flash("Producto no encontrado o inactivo", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))

            cursor.execute(
                "SELECT ID_Bodega FROM bodegas WHERE ID_Bodega = %s AND LOWER(Estado) = 'activa' AND ID_Empresa = %s",
                (id_bodega, id_empresa)
            )
            if not cursor.fetchone():
                flash("La bodega seleccionada no es válida o está inactiva", "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
                
            try:
                cantidad = Decimal(str(_convertir_cantidad_base30(raw_cantidad, prod_info.get('Unidad_Medida') == 1))).quantize(
                    Decimal('0.01'), rounding=ROUND_HALF_UP
                )
            except ValueError as ve:
                flash(str(ve), "danger")
                return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))
                
            cursor.execute("""
                INSERT INTO inventario_bodega (ID_Bodega, ID_Producto, Existencias)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE Existencias = Existencias + VALUES(Existencias)
            """, (id_bodega, id_producto, cantidad))

            if cantidad > 0:
                cursor.execute("""
                    INSERT INTO movimientos_inventario
                    (ID_TipoMovimiento, Fecha, ID_Bodega, Observacion, ID_Empresa, ID_Usuario_Creacion, Estado)
                    VALUES (8, CURDATE(), %s, %s, %s, %s, 'Activa')
                """, (id_bodega, f"Asignación directa a bodega - Prod {prod_info.get('COD_Producto') or id_producto}", id_empresa, current_user.id))
                id_mov = cursor.lastrowid
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario
                    (ID_Movimiento, ID_Producto, Cantidad, Costo_Unitario, Precio_Unitario, Subtotal, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, 0, %s, 0, %s)
                """, (id_mov, id_producto, cantidad, float(prod_info.get('Precio_Mercado') or 0), current_user.id))
            
        flash("Bodega asignada exitosamente", "success")
        
    except Exception:
        logger.exception("Error al asignar bodega al producto %s", id_producto)
        flash('Error al asignar bodega.', 'danger')
        
    return redirect(url_for('admin.admin_editar_producto', id_producto=id_producto))


@admin_bp.route('/admin/bodega/productos/pdf_existencias', methods=['GET'])
@admin_required
@bitacora_decorator("PDF_EXISTENCIAS_PRODUCTOS")
def admin_productos_pdf_existencias():
    try:
        id_empresa = get_empresa_id()
        categoria_filtro = request.args.get('categoria', 'todos')
        bodega_filtro = request.args.get('bodega', 'todas')
        estado_filtro = request.args.get('estado', 'activo')
        stock_filtro = request.args.get('stock', 'todos')
        search_term = request.args.get('search', '')

        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT 
                    b.Nombre as Bodega,
                    p.COD_Producto as Codigo,
                    p.Descripcion as Producto,
                    COALESCE(um.Abreviatura, 'Und') as Unidad,
                    CAST(ib.Existencias AS DECIMAL(10,4)) as Existencias,
                    p.Unidad_Medida,
                    p.Stock_Minimo,
                    (SELECT SUM(ib2.Existencias)
                     FROM inventario_bodega ib2
                     INNER JOIN bodegas b2 ON ib2.ID_Bodega = b2.ID_Bodega
                     WHERE ib2.ID_Producto = p.ID_Producto
                       AND LOWER(b2.Estado) = 'activa'
                       AND b2.ID_Empresa = %s) as Stock_Global
                FROM inventario_bodega ib
                JOIN productos p ON ib.ID_Producto = p.ID_Producto
                JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE ib.Existencias > 0
                  AND LOWER(b.Estado) = 'activa'
                  AND b.ID_Empresa = %s
                  AND p.ID_Empresa = %s
            """
            params = [id_empresa, id_empresa, id_empresa]
            
            if estado_filtro != 'todos':
                query += " AND LOWER(p.Estado) = %s"
                params.append(estado_filtro.lower())
                
            if categoria_filtro != 'todos':
                query += " AND p.ID_Categoria = %s"
                params.append(categoria_filtro)
                
            if bodega_filtro != 'todas':
                query += " AND b.ID_Bodega = %s"
                params.append(bodega_filtro)
                
            if search_term:
                query += " AND (p.COD_Producto LIKE %s OR p.Descripcion LIKE %s)"
                params.append(f'%{search_term}%')
                params.append(f'%{search_term}%')

            query += " ORDER BY b.Nombre, p.Descripcion"
            
            cursor.execute(query, params)
            resultados = cursor.fetchall()

            datos_por_bodega = {}
            for row in resultados:
                bodega = row.get('Bodega', '')
                existencias_raw = float(row.get('Existencias', 0) or 0)
                stock_min = float(row.get('Stock_Minimo', 5) or 0)
                stock_actual = float(row.get('Stock_Global', 0) or 0)

                if stock_filtro != 'todos':
                    if stock_filtro == 'critico' and not (0 < stock_actual <= stock_min):
                        continue
                    elif stock_filtro == 'bajo' and not (stock_min < stock_actual <= stock_min * 2):
                        continue
                    elif stock_filtro == 'normal' and not (stock_actual > stock_min * 2):
                        continue
                    elif stock_filtro == 'sin_stock' and stock_actual != 0:
                        continue

                existencias_str = formatear_existencia_display(existencias_raw, row.get('Unidad_Medida'))

                item = {
                    'Código': row.get('Codigo', ''),
                    'Producto': row.get('Producto', ''),
                    'Unidad': row.get('Unidad', ''),
                    'Existencias': existencias_str
                }
                    
                datos_por_bodega.setdefault(bodega, []).append(item)

            if not datos_por_bodega:
                flash('No hay productos con existencias para generar el reporte con los filtros seleccionados.', 'warning')
                return redirect(url_for('admin.admin_productos'))

            from helpers.export import exportar_pdf_existencias_por_bodega
            return exportar_pdf_existencias_por_bodega(datos_por_bodega, "Reporte_Existencias_Bodegas")
            
    except Exception:
        logger.exception("Error al generar PDF de existencias")
        flash('Error al generar PDF de existencias.', 'danger')
        return redirect(url_for('admin.admin_productos'))

