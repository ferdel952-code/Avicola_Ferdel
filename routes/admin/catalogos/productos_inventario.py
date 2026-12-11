# -*- coding: utf-8 -*-
import logging
from flask import render_template, redirect, url_for, request, flash
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp

logger = logging.getLogger(__name__)

ESTADOS_CATEGORIA_VALIDOS = {'Activo', 'Inactivo'}


@admin_bp.route('/admin/catalog/medidas/unidades-medidas', methods=['GET'])
@admin_required
@bitacora_decorator("UNIDADES-MEDIDAS")
def admin_unidades_medidas():
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Unidad, Descripcion, Abreviatura
                FROM unidades_medida
                ORDER BY Descripcion DESC
            """)
            unidades = cursor.fetchall()
            return render_template(
                'admin/catalog/medidas/unidades_medidas.html',
                unidades=unidades
            )
    except Exception:
        logger.exception("Error al cargar unidades de medida")
        flash("Error al cargar unidades de medida.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalog/medidas/crear-unidad', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("UNIDAD-MEDIDA-CREAR")
def admin_crear_unidad_medida():
    if request.method == 'POST':
        descripcion = (request.form.get('descripcion') or '').strip()
        abreviatura = (request.form.get('abreviatura') or '').strip()

        if not descripcion or not abreviatura:
            flash("Descripción y abreviatura son obligatorias.", "danger")
            return redirect(url_for('admin.admin_unidades_medidas'))

        try:
            with get_db_cursor(commit=True) as cursor:
                cursor.execute("""
                    SELECT ID_Unidad
                    FROM unidades_medida
                    WHERE LOWER(Descripcion) = LOWER(%s) OR LOWER(Abreviatura) = LOWER(%s)
                """, (descripcion, abreviatura))
                if cursor.fetchone():
                    flash("Ya existe una unidad de medida con esa descripción o abreviatura.", "warning")
                    return redirect(url_for('admin.admin_unidades_medidas'))

                cursor.execute("""
                    INSERT INTO unidades_medida (Descripcion, Abreviatura)
                    VALUES (%s, %s)
                """, (descripcion, abreviatura))

            flash("Unidad de medida creada exitosamente.", "success")
            return redirect(url_for('admin.admin_unidades_medidas'))

        except Exception:
            logger.exception("Error al crear unidad de medida")
            flash("Error al crear unidad de medida.", "danger")
            return redirect(url_for('admin.admin_unidades_medidas'))

    return render_template('admin/catalog/medidas/crear_unidad.html')


@admin_bp.route('/admin/catalog/medidas/editar-unidad/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("UNIDAD-MEDIDA-EDITAR")
def admin_editar_unidad_medida(id):
    try:
        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Unidad, Descripcion, Abreviatura
                    FROM unidades_medida
                    WHERE ID_Unidad = %s
                """, (id,))
                unidad = cursor.fetchone()

                if not unidad:
                    flash("Unidad de medida no encontrada.", "danger")
                    return redirect(url_for('admin.admin_unidades_medidas'))

                return render_template(
                    'admin/catalog/medidas/editar_unidad_medida.html',
                    unidad=unidad
                )

        descripcion = (request.form.get('descripcion') or '').strip()
        abreviatura = (request.form.get('abreviatura') or '').strip()

        if not descripcion or not abreviatura:
            flash("Descripción y abreviatura son obligatorias.", "danger")
            return redirect(url_for('admin.admin_editar_unidad_medida', id=id))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Unidad FROM unidades_medida WHERE ID_Unidad = %s",
                (id,)
            )
            if not cursor.fetchone():
                flash("Unidad de medida no encontrada.", "danger")
                return redirect(url_for('admin.admin_unidades_medidas'))

            cursor.execute("""
                SELECT ID_Unidad
                FROM unidades_medida
                WHERE (LOWER(Descripcion) = LOWER(%s) OR LOWER(Abreviatura) = LOWER(%s))
                  AND ID_Unidad != %s
            """, (descripcion, abreviatura, id))
            if cursor.fetchone():
                flash("Ya existe otra unidad de medida con esa descripción o abreviatura.", "warning")
                return redirect(url_for('admin.admin_editar_unidad_medida', id=id))

            cursor.execute("""
                UPDATE unidades_medida
                SET Descripcion = %s, Abreviatura = %s
                WHERE ID_Unidad = %s
            """, (descripcion, abreviatura, id))

        flash("Unidad de medida actualizada exitosamente.", "success")
        return redirect(url_for('admin.admin_unidades_medidas'))

    except Exception:
        logger.exception("Error al editar unidad de medida %s", id)
        flash("Error al editar unidad de medida.", "danger")
        return redirect(url_for('admin.admin_unidades_medidas'))


@admin_bp.route('/admin/catalog/medidas/unidades-medidas/eliminar/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("UNIDADES-MEDIDAS-ELIMINAR")
def eliminar_unidad_medida(id):
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT Descripcion FROM unidades_medida WHERE ID_Unidad = %s", (id,))
            unidad = cursor.fetchone()

            if not unidad:
                flash("Unidad de medida no encontrada", "danger")
                return redirect(url_for('admin.admin_unidades_medidas'))

            cursor.execute("DELETE FROM unidades_medida WHERE ID_Unidad = %s", (id,))

        flash(f"Unidad de medida '{unidad['Descripcion']}' eliminada exitosamente", "success")

    except Exception as e:
        if getattr(e, 'errno', None) == 1451 or "foreign key constraint" in str(e).lower():
            flash("No se puede eliminar la unidad de medida porque está asociada a otros registros.", "danger")
        else:
            logger.exception("Error al eliminar unidad de medida %s", id)
            flash("Error al eliminar la unidad de medida.", "danger")

    return redirect(url_for('admin.admin_unidades_medidas'))


@admin_bp.route('/admin/catalog/categorias', methods=['GET'])
@admin_required
@bitacora_decorator("CATEGORIAS")
def admin_categorias():
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Categoria, Descripcion, Estado
                FROM categorias_producto
                ORDER BY ID_Categoria DESC
            """)
            categorias = cursor.fetchall()
            return render_template(
                'admin/catalog/categorias/categorias.html',
                categorias=categorias
            )
    except Exception:
        logger.exception("Error al cargar categorías")
        flash("Error al cargar las categorías", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalog/categorias/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CATEGORIAS_CREAR")
def admin_categorias_crear():
    try:
        descripcion = (request.form.get('descripcion') or '').strip()
        estado = (request.form.get('estado') or 'Activo').strip()

        if not descripcion:
            flash("La descripción es requerida", "danger")
            return redirect(url_for('admin.admin_categorias'))

        if estado not in ESTADOS_CATEGORIA_VALIDOS:
            flash("El estado seleccionado no es válido", "danger")
            return redirect(url_for('admin.admin_categorias'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Categoria
                FROM categorias_producto
                WHERE LOWER(Descripcion) = LOWER(%s)
            """, (descripcion,))
            if cursor.fetchone():
                flash("Ya existe una categoría con esa descripción", "warning")
                return redirect(url_for('admin.admin_categorias'))

            cursor.execute("""
                INSERT INTO categorias_producto (Descripcion, Estado)
                VALUES (%s, %s)
            """, (descripcion, estado))

        flash("Categoría creada exitosamente", "success")
    except Exception:
        logger.exception("Error al crear categoría")
        flash("Error al crear la categoría.", "danger")

    return redirect(url_for('admin.admin_categorias'))


@admin_bp.route('/admin/catalog/categorias/editar/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CATEGORIAS_EDITAR")
def admin_categorias_editar(id):
    try:
        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Categoria, Descripcion, Estado
                    FROM categorias_producto
                    WHERE ID_Categoria = %s
                """, (id,))
                categoria = cursor.fetchone()

                if not categoria:
                    flash("Categoría no encontrada", "danger")
                    return redirect(url_for('admin.admin_categorias'))

                return render_template(
                    'admin/catalog/categorias/editar_categoria.html',
                    categoria=categoria
                )

        descripcion = (request.form.get('descripcion') or '').strip()
        estado = (request.form.get('estado') or 'Activo').strip()

        if not descripcion:
            flash("La descripción es requerida", "danger")
            return redirect(url_for('admin.admin_categorias_editar', id=id))

        if estado not in ESTADOS_CATEGORIA_VALIDOS:
            flash("El estado seleccionado no es válido", "danger")
            return redirect(url_for('admin.admin_categorias_editar', id=id))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Categoria
                FROM categorias_producto
                WHERE ID_Categoria = %s
            """, (id,))

            if not cursor.fetchone():
                flash("Categoría no encontrada", "danger")
                return redirect(url_for('admin.admin_categorias'))

            cursor.execute("""
                SELECT ID_Categoria
                FROM categorias_producto
                WHERE LOWER(Descripcion) = LOWER(%s) AND ID_Categoria != %s
            """, (descripcion, id))
            if cursor.fetchone():
                flash("Ya existe otra categoría con esa descripción", "warning")
                return redirect(url_for('admin.admin_categorias_editar', id=id))

            cursor.execute("""
                UPDATE categorias_producto
                SET Descripcion = %s, Estado = %s
                WHERE ID_Categoria = %s
            """, (descripcion, estado, id))

        flash("Categoría actualizada exitosamente", "success")
        return redirect(url_for('admin.admin_categorias'))

    except Exception:
        logger.exception("Error al editar categoría %s", id)
        flash("Error al editar la categoría.", "danger")
        return redirect(url_for('admin.admin_categorias'))


@admin_bp.route('/admin/catalog/categorias/eliminar/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CATEGORIAS_ELIMINAR")
def admin_categorias_eliminar(id):
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Categoria, Estado FROM categorias_producto
                WHERE ID_Categoria = %s
            """, (id,))

            categoria = cursor.fetchone()
            if not categoria:
                flash("Categoría no encontrada", "warning")
                return redirect(url_for('admin.admin_categorias'))

            cursor.execute("""
                UPDATE categorias_producto
                SET Estado = 'Inactivo'
                WHERE ID_Categoria = %s
            """, (id,))

            affected_rows = cursor.rowcount

        if affected_rows > 0:
            flash("Categoría desactivada exitosamente", "success")
        else:
            flash("La categoría ya estaba inactiva o no se pudo desactivar", "warning")

    except Exception:
        logger.exception("Error al desactivar categoría ID %s", id)
        flash("Error al desactivar la categoría.", "danger")

    return redirect(url_for('admin.admin_categorias'))


@admin_bp.route('/admin/catalog/categorias/toggle-estado/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CATEGORIAS_TOGGLE_ESTADO")
def admin_categorias_toggle_estado(id):
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT Estado FROM categorias_producto
                WHERE ID_Categoria = %s
            """, (id,))

            categoria = cursor.fetchone()
            if not categoria:
                flash("Categoría no encontrada", "warning")
                return redirect(url_for('admin.admin_categorias'))

            nuevo_estado = 'Inactivo' if categoria['Estado'] == 'Activo' else 'Activo'
            cursor.execute("""
                UPDATE categorias_producto
                SET Estado = %s
                WHERE ID_Categoria = %s
            """, (nuevo_estado, id))

        flash(f"Categoría {nuevo_estado.lower()} exitosamente", "success")

    except Exception:
        logger.exception("Error al cambiar estado de categoría %s", id)
        flash("Error al cambiar el estado de la categoría.", "danger")

    return redirect(url_for('admin.admin_categorias'))


@admin_bp.route('/admin/catalog/movimientos/movimientos-inventario', methods=['GET'])
@admin_required
@bitacora_decorator("MOVIMIENTOS-INVENTARIO")
def admin_movimientos_inventario():
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute(
                "SELECT ID_TipoMovimiento, Descripcion, Adicion, Letra FROM catalogo_movimientos ORDER BY ID_TipoMovimiento"
            )
            movimientos = cursor.fetchall()
            return render_template(
                'admin/catalog/movimientos/movimientos_inventario.html',
                movimientos=movimientos
            )
    except Exception:
        logger.exception("Error al cargar movimientos de inventario")
        flash("Error al cargar movimientos de inventario.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalog/movimientos/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR-MOVIMIENTO-INVENTARIO")
def admin_crear_movimiento():
    try:
        descripcion = (request.form.get('descripcion') or '').strip()
        adicion_raw = (request.form.get('adicion') or '').strip().upper()
        adicion = adicion_raw if adicion_raw in ('ENTRADA', 'SALIDA', 'NEUTRO') else None
        letra = (request.form.get('letra') or '').strip().upper()

        if not descripcion or not letra or not adicion:
            flash("Descripción, Adición (ENTRADA/SALIDA/NEUTRO) y Letra son campos obligatorios", "warning")
            return redirect(url_for('admin.admin_movimientos_inventario'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_TipoMovimiento
                FROM catalogo_movimientos
                WHERE LOWER(Descripcion) = LOWER(%s)
            """, (descripcion,))
            if cursor.fetchone():
                flash("Ya existe un movimiento de inventario con esa descripción.", "warning")
                return redirect(url_for('admin.admin_movimientos_inventario'))

            cursor.execute(
                "INSERT INTO catalogo_movimientos (Descripcion, Adicion, Letra) VALUES (%s, %s, %s)",
                (descripcion, adicion, letra)
            )

        flash("Movimiento de inventario creado exitosamente", "success")
        return redirect(url_for('admin.admin_movimientos_inventario'))

    except Exception:
        logger.exception("Error al crear movimiento de inventario")
        flash("Error al crear movimiento de inventario.", "danger")
        return redirect(url_for('admin.admin_movimientos_inventario'))


@admin_bp.route('/admin/catalog/movimientos/editar/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR-MOVIMIENTO-INVENTARIO")
def admin_editar_movimiento(id):
    try:
        if request.method == 'POST':
            descripcion = (request.form.get('descripcion') or '').strip()
            adicion_raw = (request.form.get('adicion') or '').strip().upper()
            adicion = adicion_raw if adicion_raw in ('ENTRADA', 'SALIDA', 'NEUTRO') else None
            letra = (request.form.get('letra') or '').strip().upper()

            if not descripcion or not letra or not adicion:
                flash("Descripción, Adición (ENTRADA/SALIDA/NEUTRO) y Letra son campos obligatorios", "warning")
                return redirect(url_for('admin.admin_editar_movimiento', id=id))

            with get_db_cursor(commit=True) as cursor:
                cursor.execute(
                    "SELECT ID_TipoMovimiento FROM catalogo_movimientos WHERE ID_TipoMovimiento = %s",
                    (id,)
                )
                if not cursor.fetchone():
                    flash("Movimiento de inventario no encontrado", "danger")
                    return redirect(url_for('admin.admin_movimientos_inventario'))

                cursor.execute("""
                    SELECT ID_TipoMovimiento
                    FROM catalogo_movimientos
                    WHERE LOWER(Descripcion) = LOWER(%s)
                      AND ID_TipoMovimiento != %s
                """, (descripcion, id))
                if cursor.fetchone():
                    flash("Ya existe otro movimiento de inventario con esa descripción.", "warning")
                    return redirect(url_for('admin.admin_editar_movimiento', id=id))

                cursor.execute(
                    "UPDATE catalogo_movimientos SET Descripcion = %s, Adicion = %s, Letra = %s WHERE ID_TipoMovimiento = %s",
                    (descripcion, adicion, letra, id)
                )

            flash("Movimiento de inventario actualizado exitosamente", "success")
            return redirect(url_for('admin.admin_movimientos_inventario'))

        with get_db_cursor(commit=False) as cursor:
            cursor.execute(
                "SELECT ID_TipoMovimiento, Descripcion, Adicion, Letra FROM catalogo_movimientos WHERE ID_TipoMovimiento = %s",
                (id,)
            )
            movimiento = cursor.fetchone()

            if not movimiento:
                flash("Movimiento de inventario no encontrado", "danger")
                return redirect(url_for('admin.admin_movimientos_inventario'))

        return render_template('admin/catalog/movimientos/editar_movimiento.html', movimiento=movimiento)

    except Exception:
        logger.exception("Error al editar movimiento de inventario %s", id)
        flash("Error al editar movimiento de inventario.", "danger")
        return redirect(url_for('admin.admin_movimientos_inventario'))


@admin_bp.route('/admin/catalog/movimientos/eliminar/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR-MOVIMIENTO-INVENTARIO")
def admin_eliminar_movimiento(id):
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_TipoMovimiento FROM catalogo_movimientos WHERE ID_TipoMovimiento = %s",
                (id,)
            )
            movimiento = cursor.fetchone()

            if not movimiento:
                flash("Movimiento de inventario no encontrado", "danger")
                return redirect(url_for('admin.admin_movimientos_inventario'))

            cursor.execute("DELETE FROM catalogo_movimientos WHERE ID_TipoMovimiento = %s", (id,))

        flash("Movimiento de inventario eliminado exitosamente", "success")

    except Exception as e:
        if getattr(e, 'errno', None) == 1451 or "foreign key constraint" in str(e).lower():
            flash("No se puede eliminar el movimiento de inventario porque está asociado a otros registros.", "danger")
        else:
            logger.exception("Error al eliminar movimiento de inventario %s", id)
            flash("Error al eliminar movimiento de inventario.", "danger")

    return redirect(url_for('admin.admin_movimientos_inventario'))
