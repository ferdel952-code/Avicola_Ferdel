# -*- coding: utf-8 -*-
from datetime import datetime
import logging
from flask import render_template, redirect, url_for, request, flash, jsonify
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)

COMBUSTIBLES_VALIDOS = {'Gasolina', 'Diesel'}
ESTADOS_VEHICULO_VALIDOS = {'Disponible', 'En Ruta', 'Mantenimiento', 'Inactivo'}


@admin_bp.route('/admin/rutas', methods=['GET'])
@admin_required
@bitacora_decorator("RUTAS")
def admin_rutas():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    r.ID_Ruta,
                    r.Nombre_Ruta,
                    r.Descripcion,
                    r.ID_Empresa,
                    r.Estado,
                    r.Fecha_Creacion,
                    e.Nombre_Empresa AS Nombre_Empresa
                FROM rutas r
                LEFT JOIN empresa e ON r.ID_Empresa = e.ID_Empresa
                WHERE r.ID_Empresa = %s
                ORDER BY r.ID_Ruta DESC
            """, (id_empresa,))
            rutas = cursor.fetchall() or []
            for r in rutas:
                fc = r.get('Fecha_Creacion')
                if hasattr(fc, 'strftime'):
                    r['Fecha_Creacion'] = fc.strftime('%d/%m/%Y %H:%M:%S')
                elif fc is None:
                    r['Fecha_Creacion'] = ''

            cursor.execute("""
                SELECT ID_Empresa, Nombre_Empresa
                FROM empresa
                WHERE Estado = 'Activo' AND ID_Empresa = %s
                ORDER BY Nombre_Empresa
            """, (id_empresa,))
            empresas = cursor.fetchall()

        return render_template('admin/catalog/rutas/rutas.html', rutas=rutas, empresas=empresas)
    except Exception:
        logger.exception("Error al cargar rutas")
        flash("Error al cargar las rutas.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/rutas/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR-RUTA")
def crear_ruta():
    try:
        id_empresa = get_empresa_id()
        nombre_ruta = (request.form.get('nombre_ruta') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip()

        if not nombre_ruta:
            flash("El nombre de la ruta es obligatorio", "danger")
            return redirect(url_for('admin.admin_rutas'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Ruta FROM rutas WHERE LOWER(Nombre_Ruta) = LOWER(%s) AND ID_Empresa = %s",
                (nombre_ruta, id_empresa)
            )
            if cursor.fetchone():
                flash("Ya existe una ruta con ese nombre. Por favor, use un nombre diferente.", "warning")
                return redirect(url_for('admin.admin_rutas'))

            cursor.execute(
                "SELECT ID_Empresa FROM empresa WHERE ID_Empresa = %s AND Estado = 'Activo'",
                (id_empresa,)
            )
            if not cursor.fetchone():
                flash("La empresa actual no existe o no está activa", "danger")
                return redirect(url_for('admin.admin_rutas'))

            cursor.execute("""
                INSERT INTO rutas (Nombre_Ruta, Descripcion, ID_Empresa, Estado)
                VALUES (%s, %s, %s, 'Activa')
            """, (nombre_ruta, descripcion or None, id_empresa))

        flash("✅ Ruta creada exitosamente", "success")
        return redirect(url_for('admin.admin_rutas'))

    except Exception:
        logger.exception("Error al crear ruta")
        flash("Error al crear la ruta.", "danger")
        return redirect(url_for('admin.admin_rutas'))


@admin_bp.route('/admin/rutas/editar/<int:id_ruta>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR-RUTA")
def admin_editar_ruta(id_ruta):
    """Maneja tanto la visualización como el procesamiento del formulario de edición"""
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Empresa, Nombre_Empresa
                    FROM empresa
                    WHERE Estado = 'Activo' AND ID_Empresa = %s
                    ORDER BY Nombre_Empresa
                """, (id_empresa,))
                empresas = cursor.fetchall()

                cursor.execute("""
                    SELECT
                        r.ID_Ruta,
                        r.Nombre_Ruta,
                        r.Descripcion,
                        r.Estado,
                        r.ID_Empresa,
                        r.Fecha_Creacion,
                        e.Nombre_Empresa
                    FROM rutas r
                    LEFT JOIN empresa e ON r.ID_Empresa = e.ID_Empresa
                    WHERE r.ID_Ruta = %s AND r.ID_Empresa = %s
                """, (id_ruta, id_empresa))
                ruta = cursor.fetchone()

                if not ruta:
                    flash("❌ La ruta no existe", "danger")
                    return redirect(url_for('admin.admin_rutas'))

                return render_template(
                    'admin/catalog/rutas/editar_ruta.html',
                    ruta=ruta,
                    empresas=empresas
                )

        nombre_ruta = (request.form.get('nombre_ruta') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Empresa, Nombre_Empresa
                FROM empresa
                WHERE Estado = 'Activo' AND ID_Empresa = %s
                ORDER BY Nombre_Empresa
            """, (id_empresa,))
            empresas = cursor.fetchall()

            cursor.execute("""
                SELECT
                    r.ID_Ruta,
                    r.Nombre_Ruta,
                    r.Descripcion,
                    r.Estado,
                    r.ID_Empresa,
                    e.Nombre_Empresa
                FROM rutas r
                LEFT JOIN empresa e ON r.ID_Empresa = e.ID_Empresa
                WHERE r.ID_Ruta = %s AND r.ID_Empresa = %s
            """, (id_ruta, id_empresa))
            ruta_existente = cursor.fetchone()

            if not ruta_existente:
                flash("❌ La ruta no existe", "danger")
                return redirect(url_for('admin.admin_rutas'))

            if not nombre_ruta:
                flash("❌ El nombre de la ruta es obligatorio", "danger")
                return render_template(
                    'admin/catalog/rutas/editar_ruta.html',
                    ruta=ruta_existente,
                    empresas=empresas
                )

            cursor.execute("""
                SELECT ID_Ruta
                FROM rutas
                WHERE LOWER(Nombre_Ruta) = LOWER(%s) AND ID_Empresa = %s AND ID_Ruta != %s
            """, (nombre_ruta, id_empresa, id_ruta))
            if cursor.fetchone():
                flash("⚠️ Ya existe otra ruta con ese nombre. Por favor, use un nombre diferente.", "warning")
                return render_template(
                    'admin/catalog/rutas/editar_ruta.html',
                    ruta=ruta_existente,
                    empresas=empresas
                )

            desc_actual = ruta_existente['Descripcion'] or ''
            desc_nueva = descripcion or ''
            if ruta_existente['Nombre_Ruta'] == nombre_ruta and desc_actual == desc_nueva:
                flash("ℹ No se realizaron cambios en la ruta", "info")
                return redirect(url_for('admin.admin_rutas'))

            cursor.execute("""
                UPDATE rutas
                SET Nombre_Ruta = %s,
                    Descripcion = %s
                WHERE ID_Ruta = %s AND ID_Empresa = %s
            """, (nombre_ruta, descripcion or None, id_ruta, id_empresa))

        flash("✅ Ruta actualizada exitosamente", "success")
        return redirect(url_for('admin.admin_rutas'))

    except Exception:
        logger.exception("Error al editar ruta %s", id_ruta)
        flash("❌ Error al procesar la ruta.", "danger")
        return redirect(url_for('admin.admin_rutas'))


@admin_bp.route('/admin/rutas/cambiar-estado/<int:id_ruta>', methods=['POST'])
@admin_required
@bitacora_decorator("CAMBIAR-ESTADO-RUTA")
def cambiar_estado_ruta(id_ruta):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT Estado, Nombre_Ruta FROM rutas WHERE ID_Ruta = %s AND ID_Empresa = %s",
                (id_ruta, id_empresa)
            )
            resultado = cursor.fetchone()

            if not resultado:
                flash("La ruta no existe", "danger")
                return redirect(url_for('admin.admin_rutas'))

            estado_actual = resultado['Estado']
            nombre_ruta = resultado['Nombre_Ruta']
            nuevo_estado = 'Inactiva' if estado_actual == 'Activa' else 'Activa'

            cursor.execute("""
                UPDATE rutas
                SET Estado = %s
                WHERE ID_Ruta = %s AND ID_Empresa = %s
            """, (nuevo_estado, id_ruta, id_empresa))

        estado_texto = "desactivada" if nuevo_estado == 'Inactiva' else "activada"
        flash(f"✅ Ruta '{nombre_ruta}' {estado_texto} exitosamente", "success")
        return redirect(url_for('admin.admin_rutas'))

    except Exception:
        logger.exception("Error al cambiar estado de ruta %s", id_ruta)
        flash("Error al cambiar el estado de la ruta.", "danger")
        return redirect(url_for('admin.admin_rutas'))


@admin_bp.route('/admin/rutas/eliminar', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR-RUTA")
def eliminar_ruta():
    try:
        id_empresa = get_empresa_id()
        id_ruta_raw = (request.form.get('id_ruta') or '').strip()

        if not id_ruta_raw:
            flash("ID de ruta no especificado", "danger")
            return redirect(url_for('admin.admin_rutas'))

        try:
            id_ruta = int(id_ruta_raw)
        except (ValueError, TypeError):
            flash("ID de ruta inválido", "danger")
            return redirect(url_for('admin.admin_rutas'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT Nombre_Ruta FROM rutas WHERE ID_Ruta = %s AND ID_Empresa = %s",
                (id_ruta, id_empresa)
            )
            ruta = cursor.fetchone()

            if not ruta:
                flash("La ruta no existe", "danger")
                return redirect(url_for('admin.admin_rutas'))

            nombre_ruta = ruta['Nombre_Ruta']

            cursor.execute(
                "DELETE FROM rutas WHERE ID_Ruta = %s AND ID_Empresa = %s",
                (id_ruta, id_empresa)
            )

        flash(f"✅ Ruta '{nombre_ruta}' eliminada exitosamente", "success")
        return redirect(url_for('admin.admin_rutas'))

    except Exception as e:
        if getattr(e, 'errno', None) == 1451 or "foreign key constraint" in str(e).lower():
            flash("No se puede eliminar la ruta porque tiene registros asociados.", "danger")
        else:
            logger.exception("Error al eliminar ruta")
            flash("Error al eliminar la ruta.", "danger")
        return redirect(url_for('admin.admin_rutas'))


@admin_bp.route('/admin/vehiculos/vehiculos', methods=['GET'])
@admin_required
@bitacora_decorator("VEHICULOS")
def admin_vehiculos():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT v.*, e.Nombre_Empresa AS Nombre_Empresa
                FROM vehiculos v
                LEFT JOIN empresa e ON v.ID_Empresa = e.ID_Empresa
                WHERE v.ID_Empresa = %s
                ORDER BY v.Fecha_Creacion DESC
            """, (id_empresa,))
            vehiculos = cursor.fetchall()

            cursor.execute(
                "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE Estado = 'Activo' AND ID_Empresa = %s",
                (id_empresa,)
            )
            empresas = cursor.fetchall()

        current_year = datetime.now().year

        return render_template(
            'admin/catalog/vehiculo/vehiculo.html',
            vehiculos=vehiculos,
            empresas=empresas,
            current_year=current_year
        )

    except Exception:
        logger.exception("Error al cargar vehículos")
        flash('Error al cargar los vehículos.', 'danger')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/vehiculos/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR-VEHICULO")
def crear_vehiculo():
    try:
        id_empresa = get_empresa_id()
        placa = (request.form.get('placa') or '').strip()
        marca = (request.form.get('marca') or '').strip() or None
        modelo = (request.form.get('modelo') or '').strip() or None
        anio_raw = (request.form.get('anio') or '').strip()
        tipo_combustible = (request.form.get('tipo_combustible') or 'Gasolina').strip()
        fecha_vencimiento_seguro = (request.form.get('fecha_vencimiento_seguro') or '').strip() or None

        if not placa:
            flash('La placa es un campo requerido', 'danger')
            return redirect(url_for('admin.admin_vehiculos'))

        if tipo_combustible not in COMBUSTIBLES_VALIDOS:
            flash('Tipo de combustible inválido', 'danger')
            return redirect(url_for('admin.admin_vehiculos'))

        if anio_raw:
            try:
                anio = int(anio_raw)
                if anio < 1901 or anio > 2155:
                    flash('El año del vehículo no es válido', 'danger')
                    return redirect(url_for('admin.admin_vehiculos'))
            except (ValueError, TypeError):
                flash('El año del vehículo debe ser numérico', 'danger')
                return redirect(url_for('admin.admin_vehiculos'))
        else:
            anio = None

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Vehiculo FROM vehiculos
                WHERE Placa = %s AND ID_Empresa = %s
            """, (placa, id_empresa))

            if cursor.fetchone():
                flash('La placa ya existe para esta empresa', 'danger')
                return redirect(url_for('admin.admin_vehiculos'))

            cursor.execute("""
                INSERT INTO vehiculos
                (Placa, Marca, Modelo, Anio, ID_Empresa, Tipo_Combustible, Fecha_Vencimiento_Seguro)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (placa, marca, modelo, anio, id_empresa, tipo_combustible, fecha_vencimiento_seguro))

        flash('Vehículo creado exitosamente', 'success')
        return redirect(url_for('admin.admin_vehiculos'))

    except Exception:
        logger.exception("Error al crear vehículo")
        flash('Error al crear el vehículo.', 'danger')
        return redirect(url_for('admin.admin_vehiculos'))


@admin_bp.route('/admin/vehiculos/<int:id>', methods=['GET'])
@admin_required
@bitacora_decorator("VER-VEHICULO")
def obtener_vehiculo(id):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT v.*, e.Nombre_Empresa AS Nombre_Empresa
                FROM vehiculos v
                LEFT JOIN empresa e ON v.ID_Empresa = e.ID_Empresa
                WHERE v.ID_Vehiculo = %s AND v.ID_Empresa = %s
            """, (id, id_empresa))

            vehiculo = cursor.fetchone()

            if not vehiculo:
                return jsonify({'error': 'Vehículo no encontrado'}), 404

            vehiculo_dict = dict(vehiculo)
            vehiculo_dict['Fecha_Vencimiento_Seguro'] = (
                vehiculo['Fecha_Vencimiento_Seguro'].isoformat()
                if vehiculo.get('Fecha_Vencimiento_Seguro') else None
            )

            return jsonify(vehiculo_dict)

    except Exception:
        logger.exception("Error al obtener vehículo %s", id)
        return jsonify({'error': 'Error al obtener los datos del vehículo'}), 500


@admin_bp.route('/admin/vehiculos/editar/<int:id>', methods=['GET'])
@admin_required
@bitacora_decorator("VER-EDITAR-VEHICULO")
def mostrar_editar_vehiculo(id):
    """Muestra el formulario de edición de vehículo (GET)"""
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT v.*, e.Nombre_Empresa AS Nombre_Empresa
                FROM vehiculos v
                LEFT JOIN empresa e ON v.ID_Empresa = e.ID_Empresa
                WHERE v.ID_Vehiculo = %s AND v.ID_Empresa = %s
            """, (id, id_empresa))

            vehiculo = cursor.fetchone()

            if not vehiculo:
                flash('Vehículo no encontrado', 'danger')
                return redirect(url_for('admin.admin_vehiculos'))

            cursor.execute(
                "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE Estado = 'Activo' AND ID_Empresa = %s",
                (id_empresa,)
            )
            empresas = cursor.fetchall()

        current_year = datetime.now().year

        if vehiculo.get('Anio'):
            vehiculo['Anio'] = int(vehiculo['Anio'])

        return render_template(
            'admin/catalog/vehiculo/vehiculo_editar.html',
            vehiculo=vehiculo,
            empresas=empresas,
            current_year=current_year
        )

    except Exception:
        logger.exception("Error al cargar formulario de edición del vehículo %s", id)
        flash('Error al cargar el formulario de edición.', 'danger')
        return redirect(url_for('admin.admin_vehiculos'))


@admin_bp.route('/admin/vehiculos/editar/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("EDITAR-VEHICULO")
def procesar_editar_vehiculo(id):
    """Procesa el formulario de edición de vehículo (POST)"""
    try:
        id_empresa = get_empresa_id()
        placa = (request.form.get('placa') or '').strip()
        marca = (request.form.get('marca') or '').strip() or None
        modelo = (request.form.get('modelo') or '').strip() or None
        anio_raw = (request.form.get('anio') or '').strip()
        tipo_combustible = (request.form.get('tipo_combustible') or '').strip()
        fecha_vencimiento_seguro = (request.form.get('fecha_vencimiento_seguro') or '').strip() or None
        estado = (request.form.get('estado') or '').strip()

        if not all([placa, estado]):
            flash('Placa y Estado son campos requeridos', 'danger')
            return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))

        if estado not in ESTADOS_VEHICULO_VALIDOS:
            flash('Estado inválido', 'danger')
            return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))

        if tipo_combustible not in COMBUSTIBLES_VALIDOS:
            flash('Tipo de combustible inválido', 'danger')
            return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))

        if anio_raw:
            try:
                anio = int(anio_raw)
                if anio < 1901 or anio > 2155:
                    flash('El año del vehículo no es válido', 'danger')
                    return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))
            except (ValueError, TypeError):
                flash('El año del vehículo debe ser numérico', 'danger')
                return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))
        else:
            anio = None

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Vehiculo FROM vehiculos WHERE ID_Vehiculo = %s AND ID_Empresa = %s",
                (id, id_empresa)
            )
            if not cursor.fetchone():
                flash('Vehículo no encontrado', 'danger')
                return redirect(url_for('admin.admin_vehiculos'))

            cursor.execute("""
                SELECT ID_Vehiculo FROM vehiculos
                WHERE Placa = %s AND ID_Empresa = %s AND ID_Vehiculo != %s
            """, (placa, id_empresa, id))

            if cursor.fetchone():
                flash('La placa ya existe para esta empresa en otro vehículo', 'danger')
                return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))

            cursor.execute("""
                UPDATE vehiculos
                SET Placa = %s,
                    Marca = %s,
                    Modelo = %s,
                    Anio = %s,
                    Tipo_Combustible = %s,
                    Fecha_Vencimiento_Seguro = %s,
                    Estado = %s
                WHERE ID_Vehiculo = %s AND ID_Empresa = %s
            """, (placa, marca, modelo, anio, tipo_combustible, fecha_vencimiento_seguro, estado, id, id_empresa))

            if cursor.rowcount == 0:
                flash('No se realizaron cambios en el vehículo', 'info')
            else:
                flash('Vehículo actualizado exitosamente', 'success')

        return redirect(url_for('admin.admin_vehiculos'))

    except Exception:
        logger.exception("Error al actualizar vehículo %s", id)
        flash('Error al actualizar el vehículo.', 'danger')
        return redirect(url_for('admin.mostrar_editar_vehiculo', id=id))


@admin_bp.route('/admin/vehiculos/cambiar-estado/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CAMBIAR-ESTADO-VEHICULO")
def cambiar_estado_vehiculo(id):
    """Cambia el estado del vehículo (POST)"""
    try:
        id_empresa = get_empresa_id()
        nuevo_estado = (request.form.get('nuevo_estado') or '').strip()

        if not nuevo_estado:
            flash('Estado no especificado', 'danger')
            return redirect(url_for('admin.admin_vehiculos'))

        if nuevo_estado not in ESTADOS_VEHICULO_VALIDOS:
            flash('Estado inválido', 'danger')
            return redirect(url_for('admin.admin_vehiculos'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT Estado FROM vehiculos WHERE ID_Vehiculo = %s AND ID_Empresa = %s",
                (id, id_empresa)
            )
            resultado = cursor.fetchone()
            if not resultado:
                flash('Vehículo no encontrado', 'danger')
                return redirect(url_for('admin.admin_vehiculos'))

            cursor.execute("""
                UPDATE vehiculos
                SET Estado = %s
                WHERE ID_Vehiculo = %s AND ID_Empresa = %s
            """, (nuevo_estado, id, id_empresa))

        flash(f'Estado del vehículo actualizado a {nuevo_estado}', 'success')
        return redirect(url_for('admin.admin_vehiculos'))

    except Exception:
        logger.exception("Error al cambiar estado del vehículo %s", id)
        flash('Error al cambiar el estado del vehículo.', 'danger')
        return redirect(url_for('admin.admin_vehiculos'))
