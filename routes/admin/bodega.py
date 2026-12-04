import logging
from flask import render_template, redirect, url_for, request, flash
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from . import admin_bp
from .utils import get_empresa_id, formatear_existencia_display
from helpers.bitacora import bitacora_decorator

logger = logging.getLogger(__name__)

@admin_bp.route('/admin/bodega', methods=['GET'])
@admin_or_bodega_required
@bitacora_decorator("BODEGA")
def admin_bodega():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # Obtener bodegas de la empresa con información de empresa
            cursor.execute("""
                SELECT b.*, e.Nombre_Empresa 
                FROM bodegas b
                INNER JOIN empresa e ON b.ID_Empresa = e.ID_Empresa
                WHERE b.ID_Empresa = %s
                ORDER BY b.ID_Bodega DESC
            """, (id_empresa,))
            bodegas = cursor.fetchall()
            
            # Obtener empresa actual para el modal de creación
            cursor.execute(
                "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE Estado = 'Activo' AND ID_Empresa = %s ORDER BY Nombre_Empresa",
                (id_empresa,)
            )
            empresas = cursor.fetchall()
            
            return render_template('admin/bodega/bodega.html', 
                                 bodegas=bodegas,
                                 empresas=empresas)
    except Exception:
        logger.exception("Error al cargar bodegas")
        flash("Error al cargar bodegas.", "danger")
        return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/admin/bodega/detalle-inventario-bodega/<int:id_bodega>', methods=['GET'])
@admin_or_bodega_required
@bitacora_decorator("INVENTARIO-BODEGA")
def admin_detalle_inventario_bodega(id_bodega):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # Obtener información de la bodega validando empresa
            cursor.execute("""
                SELECT 
                    b.ID_Bodega,
                    b.Nombre,
                    b.Ubicacion,
                    b.Estado,
                    b.ID_Empresa,
                    b.Fecha_Creacion,
                    e.Nombre_Empresa 
                FROM bodegas b
                INNER JOIN empresa e ON b.ID_Empresa = e.ID_Empresa
                WHERE b.ID_Bodega = %s AND b.ID_Empresa = %s AND LOWER(b.Estado) = 'activa'
            """, (id_bodega, id_empresa))
            bodega = cursor.fetchone()
            
            if not bodega:
                flash("Bodega no encontrada", "danger")
                return redirect(url_for('admin.admin_bodega'))
            
            # Obtener SOLO los productos que existen en esta bodega (Existencias > 0)
            cursor.execute("""
                SELECT 
                    p.ID_Producto,
                    p.COD_Producto,
                    p.Descripcion,
                    p.Stock_Minimo,
                    p.Precio_Mercado,
                    ib.Existencias,
                    p.Unidad_Medida
                FROM inventario_bodega ib
                INNER JOIN productos p ON ib.ID_Producto = p.ID_Producto
                WHERE ib.ID_Bodega = %s 
                AND ib.Existencias > 0 
                AND LOWER(p.Estado) = 'activo'
                AND p.ID_Empresa = %s
                ORDER BY p.COD_Producto ASC
            """, (id_bodega, id_empresa))
            
            inventario_raw = cursor.fetchall()
            
            inventario = []
            for item in inventario_raw:
                new_item = dict(item)
                existencias_raw = float(new_item.get('Existencias', 0) or 0)
                precio_mercado = float(new_item.get('Precio_Mercado') or 0)
                stock_minimo = float(new_item.get('Stock_Minimo') or 0)
                valor_total_item = existencias_raw * precio_mercado
                
                new_item['Existencias_Display'] = formatear_existencia_display(
                    existencias_raw, new_item.get('Unidad_Medida')
                )
                new_item['Existencias'] = existencias_raw
                new_item['Precio_Mercado'] = precio_mercado
                new_item['Stock_Minimo'] = stock_minimo
                new_item['Valor_Total'] = valor_total_item
                inventario.append(new_item)
            
            # Calcular estadísticas
            total_productos = len(inventario)
            total_unidades = sum(float(item['Existencias']) for item in inventario) if inventario else 0
            valor_total = sum(float(item['Valor_Total']) for item in inventario) if inventario else 0
            
            return render_template('admin/bodega/detalle_inventario.html',
                                 bodega=bodega,
                                 inventario=inventario,
                                 total_productos=total_productos,
                                 total_unidades=total_unidades,
                                 valor_total=valor_total)
                                 
    except Exception:
        logger.exception("Error al cargar inventario de bodega %s", id_bodega)
        flash("Error al cargar inventario de la bodega.", "danger")
        return redirect(url_for('admin.admin_bodega'))

@admin_bp.route('/admin/bodega/crear', methods=['POST'])
@admin_required
@bitacora_decorator("BODEGA-CREAR")
def admin_bodega_crear():
    try:
        nombre = request.form.get('nombre', '').strip()
        ubicacion = request.form.get('ubicacion', '').strip()
        id_empresa = get_empresa_id()

        if not nombre:
            flash("El nombre de la bodega es requerido", "danger")
            return redirect(url_for('admin.admin_bodega'))
        
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                INSERT INTO bodegas (Nombre, Ubicacion, ID_Empresa) 
                VALUES (%s, %s, %s)
            """, (nombre, ubicacion, id_empresa))

        flash("Bodega creada exitosamente", "success")
    except Exception:
        logger.exception("Error al crear bodega")
        flash("Error al crear bodega.", "danger")
    return redirect(url_for('admin.admin_bodega'))

@admin_bp.route('/admin/bodega/editar/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("BODEGA_EDITAR")
def admin_editar_bodega(id):
    id_empresa = get_empresa_id()
    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        ubicacion = request.form.get('ubicacion', '').strip()
        estado = request.form.get('estado', 'activa').strip().lower()
        
        if not nombre:
            flash("El nombre de la bodega es obligatorio", "danger")
            return redirect(url_for('admin.admin_editar_bodega', id=id))
        
        if estado not in ('activa', 'inactiva'):
            flash("El estado seleccionado no es válido", "danger")
            return redirect(url_for('admin.admin_editar_bodega', id=id))
        
        try:
            with get_db_cursor(commit=True) as cursor:
                cursor.execute(
                    "UPDATE bodegas SET Nombre = %s, Ubicacion = %s, Estado = %s WHERE ID_Bodega = %s AND ID_Empresa = %s",
                    (nombre, ubicacion, estado, id, id_empresa)
                )
                if cursor.rowcount == 0:
                    flash("Bodega no encontrada o sin cambios", "warning")
                else:
                    flash("Bodega actualizada exitosamente", "success")
                return redirect(url_for('admin.admin_bodega'))
        except Exception:
            logger.exception("Error al actualizar bodega %s", id)
            flash("Error al actualizar bodega.", "danger")
            return redirect(url_for('admin.admin_editar_bodega', id=id))
    
    # GET - Cargar datos de la bodega y empresas
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute(
                "SELECT * FROM bodegas WHERE ID_Bodega = %s AND ID_Empresa = %s",
                (id, id_empresa)
            )
            bodega = cursor.fetchone()
            
            if not bodega:
                flash("Bodega no encontrada", "danger")
                return redirect(url_for('admin.admin_bodega'))
            
            cursor.execute(
                "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE Estado = 'Activo' AND ID_Empresa = %s ORDER BY Nombre_Empresa",
                (id_empresa,)
            )
            empresas = cursor.fetchall()
            
            return render_template('admin/bodega/editar_bodega.html', 
                                 bodega=bodega, 
                                 empresas=empresas)
    except Exception:
        logger.exception("Error al cargar bodega %s", id)
        flash("Error al cargar bodega.", "danger")
        return redirect(url_for('admin.admin_bodega'))
