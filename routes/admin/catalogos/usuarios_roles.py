# -*- coding: utf-8 -*-
import logging
import re
from flask import render_template, redirect, url_for, request, flash
from flask_login import current_user
from werkzeug.security import generate_password_hash
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)

ESTADOS_ROL_VALIDOS = {'Activo', 'Inactivo'}
ESTADOS_USUARIO_VALIDOS = {'ACTIVO', 'INACTIVO', 'BLOQUEADO', 'PENDIENTE'}
ESTADOS_EMPRESA_VALIDOS = {'Activo', 'Inactivo'}


@admin_bp.route('/admin/roles', methods=['GET'])
@admin_required
@bitacora_decorator("ROLES")
def admin_roles():
    """Listar todos los roles"""
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("SELECT ID_Rol, Nombre_Rol, Estado FROM roles ORDER BY Estado DESC, ID_Rol")
            roles = cursor.fetchall()
            return render_template('admin/catalog/rol/roles.html', roles=roles)
    except Exception:
        logger.exception("Error al cargar roles")
        flash("Error al cargar los roles.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/roles/crear', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_ROL")
def crear_rol():
    """Crear un nuevo rol (formulario tradicional)"""
    try:
        nombre_rol = (request.form.get('nombre_rol') or '').strip()

        if not nombre_rol:
            flash("El nombre del rol es requerido", "danger")
            return redirect(url_for('admin.admin_roles'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT ID_Rol FROM roles WHERE LOWER(Nombre_Rol) = LOWER(%s)", (nombre_rol,))
            if cursor.fetchone():
                flash("Ya existe un rol con ese nombre", "warning")
                return redirect(url_for('admin.admin_roles'))

            cursor.execute(
                "INSERT INTO roles (Nombre_Rol, Estado) VALUES (%s, 'Activo')",
                (nombre_rol,)
            )

        flash("Rol creado exitosamente", "success")
        return redirect(url_for('admin.admin_roles'))

    except Exception:
        logger.exception("Error al crear rol")
        flash("Error al crear el rol.", "danger")
        return redirect(url_for('admin.admin_roles'))


@admin_bp.route('/admin/roles/editar/<int:id_rol>', methods=['POST'])
@admin_required
@bitacora_decorator("EDITAR_ROL")
def editar_rol(id_rol):
    """Editar un rol existente (formulario tradicional)"""
    try:
        nombre_rol = (request.form.get('nombre_rol') or '').strip()
        estado = (request.form.get('estado') or '').strip()

        if not nombre_rol:
            flash("El nombre del rol es requerido", "danger")
            return redirect(url_for('admin.admin_roles'))

        if estado not in ESTADOS_ROL_VALIDOS:
            flash("Estado de rol inválido", "danger")
            return redirect(url_for('admin.admin_roles'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT Nombre_Rol, Estado FROM roles WHERE ID_Rol = %s", (id_rol,))
            rol_existente = cursor.fetchone()

            if not rol_existente:
                flash("Rol no encontrado", "danger")
                return redirect(url_for('admin.admin_roles'))

            if (rol_existente['Nombre_Rol'] or '').strip().lower() == 'administrador':
                if nombre_rol.lower() != 'administrador' or estado != 'Activo':
                    flash("No se puede renombrar ni desactivar el rol Administrador.", "danger")
                    return redirect(url_for('admin.admin_roles'))

            cursor.execute(
                "SELECT ID_Rol FROM roles WHERE LOWER(Nombre_Rol) = LOWER(%s) AND ID_Rol != %s",
                (nombre_rol, id_rol)
            )
            if cursor.fetchone():
                flash("Ya existe otro rol con ese nombre", "warning")
                return redirect(url_for('admin.admin_roles'))

            cursor.execute(
                "UPDATE roles SET Nombre_Rol = %s, Estado = %s WHERE ID_Rol = %s",
                (nombre_rol, estado, id_rol)
            )

        flash("Rol actualizado exitosamente", "success")
        return redirect(url_for('admin.admin_roles'))

    except Exception:
        logger.exception("Error al actualizar rol %s", id_rol)
        flash("Error al actualizar el rol.", "danger")
        return redirect(url_for('admin.admin_roles'))


@admin_bp.route('/admin/roles/cambiar_estado/<int:id_rol>', methods=['POST'])
@admin_required
@bitacora_decorator("CAMBIAR_ESTADO_ROL")
def cambiar_estado_rol(id_rol):
    """Cambiar estado de Activo a Inactivo o viceversa (formulario tradicional)"""
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT Estado, Nombre_Rol FROM roles WHERE ID_Rol = %s", (id_rol,))
            rol = cursor.fetchone()

            if not rol:
                flash("Rol no encontrado", "danger")
                return redirect(url_for('admin.admin_roles'))

            nombre_rol = rol['Nombre_Rol']
            if (nombre_rol or '').strip().lower() == 'administrador' and rol['Estado'] == 'Activo':
                flash("No se puede desactivar el rol Administrador.", "danger")
                return redirect(url_for('admin.admin_roles'))

            nuevo_estado = 'Inactivo' if rol['Estado'] == 'Activo' else 'Activo'

            cursor.execute(
                "UPDATE roles SET Estado = %s WHERE ID_Rol = %s",
                (nuevo_estado, id_rol)
            )

        flash(f"Rol '{nombre_rol}' {nuevo_estado.lower()} correctamente", "success")
        return redirect(url_for('admin.admin_roles'))

    except Exception:
        logger.exception("Error al cambiar estado del rol %s", id_rol)
        flash("Error al cambiar el estado del rol.", "danger")
        return redirect(url_for('admin.admin_roles'))


@admin_bp.route('/admin/roles/eliminar/<int:id_rol>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR_ROL")
def eliminar_rol(id_rol):
    """Eliminar un rol (formulario tradicional)"""
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT Estado, Nombre_Rol FROM roles WHERE ID_Rol = %s", (id_rol,))
            rol = cursor.fetchone()

            if not rol:
                flash("Rol no encontrado", "danger")
                return redirect(url_for('admin.admin_roles'))

            if (rol['Nombre_Rol'] or '').strip().lower() == 'administrador':
                flash("No se puede eliminar el rol Administrador.", "danger")
                return redirect(url_for('admin.admin_roles'))

            if rol['Estado'] == 'Activo':
                flash("No se puede eliminar un rol activo. Primero debe inactivarlo.", "warning")
                return redirect(url_for('admin.admin_roles'))

            cursor.execute("SELECT COUNT(*) AS count FROM usuarios WHERE ID_Rol = %s", (id_rol,))
            usuarios_asociados = cursor.fetchone()['count']

            if usuarios_asociados > 0:
                flash(
                    f"No se puede eliminar el rol porque tiene {usuarios_asociados} usuario(s) asociado(s).",
                    "warning"
                )
                return redirect(url_for('admin.admin_roles'))

            cursor.execute("DELETE FROM roles WHERE ID_Rol = %s", (id_rol,))

        flash(f"Rol '{rol['Nombre_Rol']}' eliminado exitosamente", "success")
        return redirect(url_for('admin.admin_roles'))

    except Exception:
        logger.exception("Error al eliminar rol %s", id_rol)
        flash("Error al eliminar el rol.", "danger")
        return redirect(url_for('admin.admin_roles'))


@admin_bp.route('/admin/usuarios', methods=['GET'])
@admin_required
@bitacora_decorator("USUARIOS")
def admin_usuarios():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT u.ID_Usuario, u.NombreUsuario, u.ID_Rol, u.Estado,
                       u.Fecha_Creacion, u.ID_Empresa,
                       r.Nombre_Rol AS Rol, e.Nombre_Empresa
                FROM usuarios u
                JOIN roles r ON u.ID_Rol = r.ID_Rol
                JOIN empresa e ON u.ID_Empresa = e.ID_Empresa
                WHERE u.ID_Empresa = %s
                ORDER BY u.ID_Usuario
            """, (id_empresa,))
            usuarios = cursor.fetchall()

            cursor.execute("SELECT ID_Rol, Nombre_Rol, Estado FROM roles WHERE Estado = 'Activo' ORDER BY Nombre_Rol")
            roles = cursor.fetchall()

            cursor.execute(
                "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE ID_Empresa = %s AND Estado = 'Activo'",
                (id_empresa,)
            )
            empresas = cursor.fetchall()

            return render_template('admin/catalog/usuarios.html', usuarios=usuarios, roles=roles, empresas=empresas)
    except Exception:
        logger.exception("Error al cargar usuarios")
        flash("Error al cargar los usuarios.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalog/crear-usuario', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_USUARIO")
def crear_usuario():
    try:
        id_empresa = get_empresa_id()
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        rol_id_raw = (request.form.get('rol_id') or '').strip()

        if not username or not password or not rol_id_raw:
            flash("Todos los campos son requeridos", "danger")
            return redirect(url_for('admin.admin_usuarios'))

        if not password.strip() or len(password) < 6:
            flash("La contraseña debe tener al menos 6 caracteres y no puede ser solo espacios.", "danger")
            return redirect(url_for('admin.admin_usuarios'))

        if 'confirm_password' in request.form and password != request.form.get('confirm_password'):
            flash("Las contraseñas no coinciden.", "danger")
            return redirect(url_for('admin.admin_usuarios'))

        try:
            rol_id = int(rol_id_raw)
        except (ValueError, TypeError):
            flash("Rol inválido.", "danger")
            return redirect(url_for('admin.admin_usuarios'))

        hashed_password = generate_password_hash(password)

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT ID_Usuario FROM usuarios WHERE LOWER(NombreUsuario) = LOWER(%s)",
                (username,)
            )
            if cursor.fetchone():
                flash("Ya existe un usuario con ese nombre de usuario.", "warning")
                return redirect(url_for('admin.admin_usuarios'))

            cursor.execute(
                "SELECT ID_Rol FROM roles WHERE ID_Rol = %s AND Estado = 'Activo'",
                (rol_id,)
            )
            if not cursor.fetchone():
                flash("El rol seleccionado no existe o está inactivo.", "danger")
                return redirect(url_for('admin.admin_usuarios'))

            cursor.execute("""
                INSERT INTO usuarios (NombreUsuario, Contraseña, ID_Rol, ID_Empresa, Estado)
                VALUES (%s, %s, %s, %s, 'ACTIVO')
            """, (username, hashed_password, rol_id, id_empresa))

        flash("Usuario creado exitosamente", "success")
    except Exception:
        logger.exception("Error al crear usuario")
        flash("Error al crear el usuario.", "danger")

    return redirect(url_for('admin.admin_usuarios'))


@admin_bp.route('/admin/catalog/editar_usuario/<int:user_id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR_USUARIO")
def editar_usuario(user_id):
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT u.ID_Usuario, u.NombreUsuario, u.ID_Rol, u.Estado,
                           u.Fecha_Creacion, u.ID_Empresa,
                           r.Nombre_Rol AS Rol, e.Nombre_Empresa
                    FROM usuarios u
                    JOIN roles r ON u.ID_Rol = r.ID_Rol
                    JOIN empresa e ON u.ID_Empresa = e.ID_Empresa
                    WHERE u.ID_Usuario = %s AND u.ID_Empresa = %s
                """, (user_id, id_empresa))
                usuario = cursor.fetchone()

                if not usuario:
                    flash("Usuario no encontrado", "danger")
                    return redirect(url_for('admin.admin_usuarios'))

                cursor.execute(
                    "SELECT ID_Rol, Nombre_Rol, Estado FROM roles WHERE Estado = 'Activo' OR ID_Rol = %s ORDER BY Nombre_Rol",
                    (usuario['ID_Rol'],)
                )
                roles = cursor.fetchall()

                cursor.execute(
                    "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE ID_Empresa = %s",
                    (id_empresa,)
                )
                empresas = cursor.fetchall()

                return render_template(
                    'admin/catalog/editar_usuario.html',
                    usuario=usuario,
                    roles=roles,
                    empresas=empresas
                )

        username = (request.form.get('username') or '').strip()
        rol_id_raw = (request.form.get('rol_id') or '').strip()
        estado = (request.form.get('estado') or '').strip().upper()
        password = request.form.get('password') or ''

        if not all([username, rol_id_raw, estado]):
            flash("Todos los campos son requeridos", "danger")
            return redirect(url_for('admin.editar_usuario', user_id=user_id))

        if estado not in ESTADOS_USUARIO_VALIDOS:
            flash("Estado de usuario inválido.", "danger")
            return redirect(url_for('admin.editar_usuario', user_id=user_id))

        try:
            rol_id = int(rol_id_raw)
        except (ValueError, TypeError):
            flash("Rol inválido.", "danger")
            return redirect(url_for('admin.editar_usuario', user_id=user_id))

        if password:
            if not password.strip() or len(password) < 6:
                flash("La contraseña debe tener al menos 6 caracteres y no puede ser solo espacios.", "danger")
                return redirect(url_for('admin.editar_usuario', user_id=user_id))
            if 'confirm_password' in request.form and password != request.form.get('confirm_password'):
                flash("Las contraseñas no coinciden.", "danger")
                return redirect(url_for('admin.editar_usuario', user_id=user_id))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Usuario, NombreUsuario, ID_Rol, Estado, ID_Empresa
                FROM usuarios
                WHERE ID_Usuario = %s AND ID_Empresa = %s
            """, (user_id, id_empresa))
            usuario_actual = cursor.fetchone()

            if not usuario_actual:
                flash("Usuario no encontrado", "danger")
                return redirect(url_for('admin.admin_usuarios'))

            if str(current_user.id) == str(user_id):
                if estado != 'ACTIVO':
                    flash("No puede desactivar ni bloquear su propia cuenta.", "danger")
                    return redirect(url_for('admin.editar_usuario', user_id=user_id))
                if rol_id != int(usuario_actual['ID_Rol']):
                    flash("No puede cambiar su propio rol.", "danger")
                    return redirect(url_for('admin.editar_usuario', user_id=user_id))

            cursor.execute(
                "SELECT ID_Usuario FROM usuarios WHERE LOWER(NombreUsuario) = LOWER(%s) AND ID_Usuario != %s",
                (username, user_id)
            )
            if cursor.fetchone():
                flash("Ya existe otro usuario con ese nombre de usuario.", "warning")
                return redirect(url_for('admin.editar_usuario', user_id=user_id))

            cursor.execute(
                "SELECT ID_Rol FROM roles WHERE ID_Rol = %s AND (Estado = 'Activo' OR ID_Rol = %s)",
                (rol_id, usuario_actual['ID_Rol'])
            )
            if not cursor.fetchone():
                flash("El rol seleccionado no existe o está inactivo.", "danger")
                return redirect(url_for('admin.editar_usuario', user_id=user_id))

            update_fields = [
                "NombreUsuario = %s",
                "ID_Rol = %s",
                "Estado = %s"
            ]
            update_values = [username, rol_id, estado]

            if password:
                hashed_password = generate_password_hash(password)
                update_fields.append("Contraseña = %s")
                update_values.append(hashed_password)

            update_values.extend([user_id, id_empresa])

            query = f"UPDATE usuarios SET {', '.join(update_fields)} WHERE ID_Usuario = %s AND ID_Empresa = %s"
            cursor.execute(query, update_values)

        flash("Usuario actualizado exitosamente", "success")
        return redirect(url_for('admin.admin_usuarios'))

    except Exception:
        logger.exception("Error al editar usuario %s", user_id)
        flash("Error al editar el usuario.", "danger")
        return redirect(url_for('admin.admin_usuarios'))


@admin_bp.route('/admin/catalog/empresa/empresas', methods=['GET'])
@admin_required
@bitacora_decorator("EMPRESA")
def admin_empresas():
    """Listar todas las empresas"""
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Empresa, Nombre_Empresa, Direccion, Telefono, Estado, RUC
                FROM empresa
                ORDER BY Nombre_Empresa
            """)
            empresas = cursor.fetchall()

            return render_template('admin/catalog/empresa/empresas.html', empresas=empresas)
    except Exception:
        logger.exception("Error al cargar empresas")
        flash('Error al cargar las empresas.', 'danger')
        return render_template('admin/catalog/empresa/empresas.html', empresas=[])


@admin_bp.route('/admin/catalog/empresa/crear', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EMPRESA_CREAR")
def crear_empresa():
    """Crear nueva empresa (GET: mostrar modal, POST: procesar formulario)"""
    if request.method == 'POST':
        try:
            nombre = (request.form.get('nombre_empresa') or '').strip()
            direccion = (request.form.get('direccion') or '').strip() or None
            telefono = (request.form.get('telefono') or '').strip() or None
            ruc = (request.form.get('ruc') or '').strip().upper()
            estado = (request.form.get('estado') or 'Activo').strip()

            if not nombre:
                flash('El nombre de la empresa es obligatorio', 'danger')
                return redirect(url_for('admin.admin_empresas'))

            if estado not in ESTADOS_EMPRESA_VALIDOS:
                flash('Estado de empresa inválido', 'danger')
                return redirect(url_for('admin.admin_empresas'))

            if ruc and not re.search(r'[A-Za-z]', ruc):
                flash('El RUC debe contener al menos una letra', 'danger')
                return redirect(url_for('admin.admin_empresas'))

            with get_db_cursor(commit=True) as cursor:
                if ruc:
                    clean_ruc = ruc.replace("-", "").replace(" ", "")
                    cursor.execute("""
                        SELECT 1 FROM empresa
                        WHERE REPLACE(REPLACE(RUC, '-', ''), ' ', '') = %s
                          AND Estado = 'Activo'
                    """, (clean_ruc,))
                    if cursor.fetchone():
                        flash('Ya existe una empresa activa con este RUC', 'danger')
                        return redirect(url_for('admin.admin_empresas'))

                cursor.execute("""
                    INSERT INTO empresa (Nombre_Empresa, Direccion, Telefono, RUC, Estado)
                    VALUES (%s, %s, %s, %s, %s)
                """, (nombre, direccion, telefono, ruc or None, estado))

            flash('Empresa creada exitosamente', 'success')
            return redirect(url_for('admin.admin_empresas'))

        except Exception:
            logger.exception("Error al crear empresa")
            flash('Error al crear la empresa.', 'danger')
            return redirect(url_for('admin.admin_empresas'))

    return redirect(url_for('admin.admin_empresas'))


@admin_bp.route('/admin/catalog/empresa/editar/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EMPRESA_EDITAR")
def editar_empresa(id):
    """Editar empresa (GET: mostrar formulario, POST: procesar edición)"""
    if request.method == 'POST':
        try:
            nombre = (request.form.get('nombre_empresa') or '').strip()
            direccion = (request.form.get('direccion') or '').strip() or None
            telefono = (request.form.get('telefono') or '').strip() or None
            ruc = (request.form.get('ruc') or '').strip().upper()
            estado = (request.form.get('estado') or '').strip()

            if not nombre:
                flash('El nombre de la empresa es obligatorio', 'danger')
                return redirect(url_for('admin.editar_empresa', id=id))

            if estado not in ESTADOS_EMPRESA_VALIDOS:
                flash('Estado de empresa inválido', 'danger')
                return redirect(url_for('admin.editar_empresa', id=id))

            if ruc and not re.search(r'[A-Za-z]', ruc):
                flash('El RUC debe contener al menos una letra', 'danger')
                return redirect(url_for('admin.editar_empresa', id=id))

            with get_db_cursor(commit=True) as cursor:
                cursor.execute("SELECT ID_Empresa FROM empresa WHERE ID_Empresa = %s", (id,))
                if not cursor.fetchone():
                    flash('Empresa no encontrada', 'danger')
                    return redirect(url_for('admin.admin_empresas'))

                if ruc and estado == 'Activo':
                    clean_ruc = ruc.replace("-", "").replace(" ", "")
                    cursor.execute("""
                        SELECT 1 FROM empresa
                        WHERE REPLACE(REPLACE(RUC, '-', ''), ' ', '') = %s
                          AND ID_Empresa != %s
                          AND Estado = 'Activo'
                    """, (clean_ruc, id))
                    if cursor.fetchone():
                        flash('Ya existe otra empresa activa con este RUC', 'danger')
                        return redirect(url_for('admin.editar_empresa', id=id))

                cursor.execute("""
                    UPDATE empresa
                    SET Nombre_Empresa = %s, Direccion = %s, Telefono = %s,
                        RUC = %s, Estado = %s
                    WHERE ID_Empresa = %s
                """, (nombre, direccion, telefono, ruc or None, estado, id))

            flash('Empresa actualizada exitosamente', 'success')
            return redirect(url_for('admin.admin_empresas'))

        except Exception:
            logger.exception("Error al actualizar empresa %s", id)
            flash('Error al actualizar la empresa.', 'danger')
            return redirect(url_for('admin.editar_empresa', id=id))

    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Empresa, Nombre_Empresa, Direccion, Telefono, Estado, RUC
                FROM empresa
                WHERE ID_Empresa = %s
            """, (id,))
            empresa = cursor.fetchone()

            if not empresa:
                flash('Empresa no encontrada', 'danger')
                return redirect(url_for('admin.admin_empresas'))

            return render_template('admin/catalog/empresa/editar_empresa.html', empresa=empresa)

    except Exception:
        logger.exception("Error al cargar empresa %s", id)
        flash('Error al cargar la empresa.', 'danger')
        return redirect(url_for('admin.admin_empresas'))
