# -*- coding: utf-8 -*-
import logging
from flask import render_template, redirect, url_for, request, flash
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)

ORIGENES_VALIDOS = {'INVENTARIO', 'GASTO_DIRECTO'}
ESTADOS_VALIDOS = {'Activo', 'Inactivo'}


@admin_bp.route('/admin/gastos/tipos', methods=['GET'])
@admin_required
@bitacora_decorator("VER_TIPOS_GASTO")
def admin_tipos_gasto():
    """Listar todos los tipos de gasto con estadísticas"""
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    tg.ID_Tipo_Gasto,
                    tg.Nombre,
                    tg.Descripcion,
                    tg.Origen,
                    tg.ID_Categoria_Inventario,
                    tg.Estado,
                    cp.Descripcion AS Categoria_Inventario_Nombre,
                    COUNT(DISTINCT sg.ID_Subcategoria) AS total_subcategorias,
                    COUNT(DISTINCT gg.ID_Gasto) AS total_gastos,
                    COALESCE(SUM(CASE WHEN gg.Estado = 'Activo' THEN gg.Monto ELSE 0 END), 0) AS total_monto
                FROM tipos_gasto tg
                LEFT JOIN categorias_producto cp ON tg.ID_Categoria_Inventario = cp.ID_Categoria
                LEFT JOIN subcategorias_gasto sg ON tg.ID_Tipo_Gasto = sg.ID_Tipo_Gasto
                LEFT JOIN gastos_generales gg ON tg.ID_Tipo_Gasto = gg.ID_Tipo_Gasto AND gg.ID_Empresa = tg.ID_Empresa
                WHERE tg.ID_Empresa = %s
                GROUP BY tg.ID_Tipo_Gasto, tg.Nombre, tg.Descripcion, tg.Origen, tg.ID_Categoria_Inventario, tg.Estado, cp.Descripcion
                ORDER BY tg.Nombre
            """, [id_empresa])
            tipos_gasto = cursor.fetchall()

            total_tipos_activos = sum(1 for t in tipos_gasto if t['Estado'] == 'Activo')
            total_gastos_acumulados = sum(float(t['total_monto'] or 0) for t in tipos_gasto)

        return render_template(
            'admin/catalog/gastos/tipos_gasto.html',
            tipos_gasto=tipos_gasto,
            total_tipos_activos=total_tipos_activos,
            total_gastos_acumulados=total_gastos_acumulados,
            titulo="Tipos de Gastos"
        )

    except Exception:
        logger.exception("Error al listar tipos de gasto")
        flash('Error al cargar los tipos de gasto.', 'danger')
        return redirect(url_for('admin.admin_gastos_operativos'))


@admin_bp.route('/admin/gastos/tipos/crear', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CREAR_TIPO_GASTO")
def crear_tipo_gasto():
    """Crear nuevo tipo de gasto"""
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Categoria, Descripcion
                    FROM categorias_producto
                    WHERE Estado = 'Activo'
                    ORDER BY Descripcion
                """)
                categorias_inventario = cursor.fetchall()

            return render_template(
                'admin/catalog/gastos/tipo_gasto_form.html',
                tipo=None,
                categorias_inventario=categorias_inventario,
                titulo="Crear Tipo de Gasto"
            )

        nombre = (request.form.get('nombre') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip() or None
        origen = (request.form.get('origen') or '').strip().upper()
        raw_cat = (request.form.get('id_categoria_inventario') or '').strip()
        estado = (request.form.get('estado') or 'Activo').strip()

        if not nombre:
            flash('El nombre del tipo de gasto es requerido', 'danger')
            return redirect(url_for('admin.crear_tipo_gasto'))

        if origen not in ORIGENES_VALIDOS:
            flash('El origen seleccionado no es válido', 'danger')
            return redirect(url_for('admin.crear_tipo_gasto'))

        if estado not in ESTADOS_VALIDOS:
            flash('El estado seleccionado no es válido', 'danger')
            return redirect(url_for('admin.crear_tipo_gasto'))

        if origen == 'INVENTARIO':
            if not raw_cat:
                flash('Debe seleccionar una categoría de inventario', 'danger')
                return redirect(url_for('admin.crear_tipo_gasto'))
            try:
                id_categoria_inventario = int(raw_cat)
            except (ValueError, TypeError):
                flash('La categoría de inventario seleccionada no es válida', 'danger')
                return redirect(url_for('admin.crear_tipo_gasto'))
        else:
            id_categoria_inventario = None

        with get_db_cursor(commit=True) as cursor:
            if id_categoria_inventario is not None:
                cursor.execute("""
                    SELECT ID_Categoria FROM categorias_producto
                    WHERE ID_Categoria = %s AND Estado = 'Activo'
                """, [id_categoria_inventario])
                if not cursor.fetchone():
                    flash('La categoría de inventario seleccionada no existe o está inactiva', 'danger')
                    return redirect(url_for('admin.crear_tipo_gasto'))

            cursor.execute("""
                SELECT ID_Tipo_Gasto FROM tipos_gasto
                WHERE LOWER(Nombre) = LOWER(%s) AND ID_Empresa = %s
            """, [nombre, id_empresa])
            if cursor.fetchone():
                flash('Ya existe un tipo de gasto con ese nombre', 'danger')
                return redirect(url_for('admin.crear_tipo_gasto'))

            cursor.execute("""
                INSERT INTO tipos_gasto (Nombre, Descripcion, Origen, ID_Categoria_Inventario, Estado, ID_Empresa)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, [nombre, descripcion, origen, id_categoria_inventario, estado, id_empresa])

        flash(f'Tipo de gasto "{nombre}" creado exitosamente', 'success')
        return redirect(url_for('admin.admin_tipos_gasto'))

    except Exception:
        logger.exception("Error al crear tipo de gasto")
        flash('Error al crear el tipo de gasto.', 'danger')
        return redirect(url_for('admin.admin_tipos_gasto'))


@admin_bp.route('/admin/gastos/tipos/editar/<int:id_tipo>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR_TIPO_GASTO")
def editar_tipo_gasto(id_tipo):
    """Editar tipo de gasto existente"""
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Tipo_Gasto, Nombre, Descripcion, Origen,
                           ID_Categoria_Inventario, Estado
                    FROM tipos_gasto
                    WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
                """, [id_tipo, id_empresa])
                tipo = cursor.fetchone()

                if not tipo:
                    flash('Tipo de gasto no encontrado', 'danger')
                    return redirect(url_for('admin.admin_tipos_gasto'))

                cursor.execute("""
                    SELECT ID_Categoria, Descripcion
                    FROM categorias_producto
                    WHERE Estado = 'Activo'
                    ORDER BY Descripcion
                """)
                categorias_inventario = cursor.fetchall()

            return render_template(
                'admin/catalog/gastos/tipo_gasto_form.html',
                tipo=tipo,
                categorias_inventario=categorias_inventario,
                titulo="Editar Tipo de Gasto"
            )

        nombre = (request.form.get('nombre') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip() or None
        origen = (request.form.get('origen') or '').strip().upper()
        raw_cat = (request.form.get('id_categoria_inventario') or '').strip()
        estado = (request.form.get('estado') or '').strip()

        if not nombre:
            flash('El nombre del tipo de gasto es requerido', 'danger')
            return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))

        if origen not in ORIGENES_VALIDOS:
            flash('El origen seleccionado no es válido', 'danger')
            return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))

        if estado not in ESTADOS_VALIDOS:
            flash('El estado seleccionado no es válido', 'danger')
            return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))

        if origen == 'INVENTARIO':
            if not raw_cat:
                flash('Debe seleccionar una categoría de inventario', 'danger')
                return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))
            try:
                id_categoria_inventario = int(raw_cat)
            except (ValueError, TypeError):
                flash('La categoría de inventario seleccionada no es válida', 'danger')
                return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))
        else:
            id_categoria_inventario = None

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Tipo_Gasto FROM tipos_gasto
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [id_tipo, id_empresa])
            if not cursor.fetchone():
                flash('Tipo de gasto no encontrado', 'danger')
                return redirect(url_for('admin.admin_tipos_gasto'))

            if id_categoria_inventario is not None:
                cursor.execute("""
                    SELECT ID_Categoria FROM categorias_producto
                    WHERE ID_Categoria = %s AND Estado = 'Activo'
                """, [id_categoria_inventario])
                if not cursor.fetchone():
                    flash('La categoría de inventario seleccionada no existe o está inactiva', 'danger')
                    return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))

            cursor.execute("""
                SELECT ID_Tipo_Gasto FROM tipos_gasto
                WHERE LOWER(Nombre) = LOWER(%s) AND ID_Empresa = %s AND ID_Tipo_Gasto != %s
            """, [nombre, id_empresa, id_tipo])
            if cursor.fetchone():
                flash('Ya existe otro tipo de gasto con ese nombre', 'danger')
                return redirect(url_for('admin.editar_tipo_gasto', id_tipo=id_tipo))

            cursor.execute("""
                UPDATE tipos_gasto
                SET Nombre = %s, Descripcion = %s, Origen = %s,
                    ID_Categoria_Inventario = %s, Estado = %s
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [nombre, descripcion, origen, id_categoria_inventario, estado, id_tipo, id_empresa])

        flash(f'Tipo de gasto "{nombre}" actualizado exitosamente', 'success')
        return redirect(url_for('admin.admin_tipos_gasto'))

    except Exception:
        logger.exception("Error al editar tipo de gasto %s", id_tipo)
        flash('Error al actualizar el tipo de gasto.', 'danger')
        return redirect(url_for('admin.admin_tipos_gasto'))


@admin_bp.route('/admin/gastos/tipos/eliminar/<int:id_tipo>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR_TIPO_GASTO")
def eliminar_tipo_gasto(id_tipo):
    """Eliminar (desactivar) tipo de gasto"""
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Tipo_Gasto
                FROM tipos_gasto
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [id_tipo, id_empresa])
            if not cursor.fetchone():
                flash('Tipo de gasto no encontrado', 'danger')
                return redirect(url_for('admin.admin_tipos_gasto'))

            cursor.execute("""
                SELECT COUNT(*) AS total
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE sg.ID_Tipo_Gasto = %s AND tg.ID_Empresa = %s
            """, [id_tipo, id_empresa])
            subcategorias = cursor.fetchone()

            if subcategorias['total'] > 0:
                flash(f'No se puede eliminar: tiene {subcategorias["total"]} subcategorías asociadas', 'danger')
                return redirect(url_for('admin.admin_tipos_gasto'))

            cursor.execute("""
                UPDATE tipos_gasto
                SET Estado = 'Inactivo'
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [id_tipo, id_empresa])

            if cursor.rowcount == 0:
                flash('El tipo de gasto ya estaba inactivo o no se pudo desactivar', 'warning')
            else:
                flash('Tipo de gasto desactivado exitosamente', 'success')

    except Exception:
        logger.exception("Error al eliminar tipo de gasto %s", id_tipo)
        flash('Error al desactivar el tipo de gasto.', 'danger')

    return redirect(url_for('admin.admin_tipos_gasto'))


@admin_bp.route('/admin/gastos/subcategorias', methods=['GET'])
@admin_required
@bitacora_decorator("VER_SUBCATEGORIAS")
def admin_subcategorias():
    """Listar todas las subcategorías con métricas"""
    try:
        id_empresa = get_empresa_id()
        tipo_filtro = (request.args.get('tipo') or '').strip()

        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT
                    sg.ID_Subcategoria,
                    sg.Nombre,
                    sg.Descripcion,
                    sg.Estado,
                    tg.Nombre AS tipo_gasto_nombre,
                    tg.ID_Tipo_Gasto,
                    COUNT(DISTINCT gg.ID_Gasto) AS total_gastos,
                    COALESCE(SUM(CASE WHEN gg.Estado = 'Activo' THEN gg.Monto ELSE 0 END), 0) AS total_monto
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                LEFT JOIN gastos_generales gg ON sg.ID_Subcategoria = gg.ID_Subcategoria AND gg.ID_Empresa = tg.ID_Empresa
                WHERE tg.ID_Empresa = %s
            """
            params = [id_empresa]

            if tipo_filtro:
                query += " AND tg.ID_Tipo_Gasto = %s"
                params.append(tipo_filtro)

            query += (
                " GROUP BY sg.ID_Subcategoria, sg.Nombre, sg.Descripcion, sg.Estado,"
                " tg.Nombre, tg.ID_Tipo_Gasto ORDER BY tg.Nombre, sg.Nombre"
            )

            cursor.execute(query, params)
            subcategorias = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Tipo_Gasto, Nombre
                FROM tipos_gasto
                WHERE ID_Empresa = %s AND Estado = 'Activo'
                ORDER BY Nombre
            """, [id_empresa])
            tipos_gasto = cursor.fetchall()

            total_subcategorias_activas = sum(1 for s in subcategorias if s['Estado'] == 'Activo')

        return render_template(
            'admin/catalog/gastos/subcategorias.html',
            subcategorias=subcategorias,
            tipos_gasto=tipos_gasto,
            tipo_filtro=tipo_filtro,
            total_subcategorias_activas=total_subcategorias_activas,
            titulo="Subcategorías de Gastos"
        )

    except Exception:
        logger.exception("Error al listar subcategorías")
        flash('Error al cargar las subcategorías.', 'danger')
        return redirect(url_for('admin.admin_gastos_operativos'))


@admin_bp.route('/admin/gastos/subcategorias/crear', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CREAR_SUBCATEGORIA")
def crear_subcategoria():
    """Crear nueva subcategoría"""
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Tipo_Gasto, Nombre
                    FROM tipos_gasto
                    WHERE ID_Empresa = %s AND Estado = 'Activo'
                    ORDER BY Nombre
                """, [id_empresa])
                tipos_gasto = cursor.fetchall()

            return render_template(
                'admin/catalog/gastos/subcategoria_form.html',
                subcategoria=None,
                tipos_gasto=tipos_gasto,
                titulo="Crear Subcategoría"
            )

        raw_tipo = (request.form.get('id_tipo_gasto') or '').strip()
        nombre = (request.form.get('nombre') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip() or None
        estado = (request.form.get('estado') or 'Activo').strip()

        if not raw_tipo:
            flash('Debe seleccionar un tipo de gasto', 'danger')
            return redirect(url_for('admin.crear_subcategoria'))

        try:
            id_tipo_gasto = int(raw_tipo)
        except (ValueError, TypeError):
            flash('El tipo de gasto seleccionado no es válido', 'danger')
            return redirect(url_for('admin.crear_subcategoria'))

        if not nombre:
            flash('El nombre de la subcategoría es requerido', 'danger')
            return redirect(url_for('admin.crear_subcategoria'))

        if estado not in ESTADOS_VALIDOS:
            flash('El estado seleccionado no es válido', 'danger')
            return redirect(url_for('admin.crear_subcategoria'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Tipo_Gasto
                FROM tipos_gasto
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [id_tipo_gasto, id_empresa])
            if not cursor.fetchone():
                flash('El tipo de gasto seleccionado no existe o no pertenece a su empresa', 'danger')
                return redirect(url_for('admin.crear_subcategoria'))

            cursor.execute("""
                SELECT ID_Subcategoria FROM subcategorias_gasto
                WHERE ID_Tipo_Gasto = %s AND LOWER(Nombre) = LOWER(%s)
            """, [id_tipo_gasto, nombre])
            if cursor.fetchone():
                flash('Ya existe una subcategoría con ese nombre para este tipo de gasto', 'danger')
                return redirect(url_for('admin.crear_subcategoria'))

            cursor.execute("""
                INSERT INTO subcategorias_gasto (ID_Tipo_Gasto, Nombre, Descripcion, Estado)
                VALUES (%s, %s, %s, %s)
            """, [id_tipo_gasto, nombre, descripcion, estado])

        flash(f'Subcategoría "{nombre}" creada exitosamente', 'success')
        return redirect(url_for('admin.admin_subcategorias'))

    except Exception:
        logger.exception("Error al crear subcategoría")
        flash('Error al crear la subcategoría.', 'danger')
        return redirect(url_for('admin.admin_subcategorias'))


@admin_bp.route('/admin/gastos/subcategorias/editar/<int:id_sub>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR_SUBCATEGORIA")
def editar_subcategoria(id_sub):
    """Editar subcategoría existente"""
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT sg.*, tg.ID_Tipo_Gasto, tg.Nombre AS tipo_nombre
                    FROM subcategorias_gasto sg
                    INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                    WHERE sg.ID_Subcategoria = %s AND tg.ID_Empresa = %s
                """, [id_sub, id_empresa])
                subcategoria = cursor.fetchone()

                if not subcategoria:
                    flash('Subcategoría no encontrada', 'danger')
                    return redirect(url_for('admin.admin_subcategorias'))

                cursor.execute("""
                    SELECT ID_Tipo_Gasto, Nombre
                    FROM tipos_gasto
                    WHERE ID_Empresa = %s AND Estado = 'Activo'
                    ORDER BY Nombre
                """, [id_empresa])
                tipos_gasto = cursor.fetchall()

            return render_template(
                'admin/catalog/gastos/subcategoria_form.html',
                subcategoria=subcategoria,
                tipos_gasto=tipos_gasto,
                titulo="Editar Subcategoría"
            )

        raw_tipo = (request.form.get('id_tipo_gasto') or '').strip()
        nombre = (request.form.get('nombre') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip() or None
        estado = (request.form.get('estado') or '').strip()

        if not raw_tipo:
            flash('Debe seleccionar un tipo de gasto', 'danger')
            return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

        try:
            id_tipo_gasto = int(raw_tipo)
        except (ValueError, TypeError):
            flash('El tipo de gasto seleccionado no es válido', 'danger')
            return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

        if not nombre:
            flash('El nombre de la subcategoría es requerido', 'danger')
            return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

        if estado not in ESTADOS_VALIDOS:
            flash('El estado seleccionado no es válido', 'danger')
            return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT sg.ID_Subcategoria
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE sg.ID_Subcategoria = %s AND tg.ID_Empresa = %s
            """, [id_sub, id_empresa])
            if not cursor.fetchone():
                flash('Subcategoría no encontrada', 'danger')
                return redirect(url_for('admin.admin_subcategorias'))

            cursor.execute("""
                SELECT ID_Tipo_Gasto
                FROM tipos_gasto
                WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
            """, [id_tipo_gasto, id_empresa])
            if not cursor.fetchone():
                flash('El tipo de gasto seleccionado no existe o no pertenece a su empresa', 'danger')
                return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

            cursor.execute("""
                SELECT ID_Subcategoria FROM subcategorias_gasto
                WHERE ID_Tipo_Gasto = %s AND LOWER(Nombre) = LOWER(%s) AND ID_Subcategoria != %s
            """, [id_tipo_gasto, nombre, id_sub])
            if cursor.fetchone():
                flash('Ya existe otra subcategoría con ese nombre para este tipo de gasto', 'danger')
                return redirect(url_for('admin.editar_subcategoria', id_sub=id_sub))

            cursor.execute("""
                UPDATE subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                SET sg.ID_Tipo_Gasto = %s, sg.Nombre = %s, sg.Descripcion = %s, sg.Estado = %s
                WHERE sg.ID_Subcategoria = %s AND tg.ID_Empresa = %s
            """, [id_tipo_gasto, nombre, descripcion, estado, id_sub, id_empresa])

        flash(f'Subcategoría "{nombre}" actualizada exitosamente', 'success')
        return redirect(url_for('admin.admin_subcategorias'))

    except Exception:
        logger.exception("Error al editar subcategoría %s", id_sub)
        flash('Error al actualizar la subcategoría.', 'danger')
        return redirect(url_for('admin.admin_subcategorias'))


@admin_bp.route('/admin/gastos/subcategorias/eliminar/<int:id_sub>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR_SUBCATEGORIA")
def eliminar_subcategoria(id_sub):
    """Eliminar (desactivar) subcategoría"""
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT sg.ID_Subcategoria
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE sg.ID_Subcategoria = %s AND tg.ID_Empresa = %s
            """, [id_sub, id_empresa])
            if not cursor.fetchone():
                flash('Subcategoría no encontrada', 'danger')
                return redirect(url_for('admin.admin_subcategorias'))

            cursor.execute("""
                SELECT COUNT(*) AS total FROM gastos_generales
                WHERE ID_Subcategoria = %s AND ID_Empresa = %s
            """, [id_sub, id_empresa])
            gastos = cursor.fetchone()

            if gastos['total'] > 0:
                flash(f'No se puede eliminar: tiene {gastos["total"]} gastos asociados', 'danger')
                return redirect(url_for('admin.admin_subcategorias'))

            cursor.execute("""
                UPDATE subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                SET sg.Estado = 'Inactivo'
                WHERE sg.ID_Subcategoria = %s AND tg.ID_Empresa = %s
            """, [id_sub, id_empresa])

            if cursor.rowcount == 0:
                flash('La subcategoría ya estaba inactiva o no se pudo desactivar', 'warning')
            else:
                flash('Subcategoría desactivada exitosamente', 'success')

    except Exception:
        logger.exception("Error al eliminar subcategoría %s", id_sub)
        flash('Error al desactivar la subcategoría.', 'danger')

    return redirect(url_for('admin.admin_subcategorias'))
