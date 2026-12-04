# -*- coding: utf-8 -*-
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)


def _parse_non_negative_decimal(raw_value, field_label="El saldo pendiente"):
    """Valida que el valor sea un Decimal finito >= 0."""
    if not raw_value:
        return Decimal('0.00'), None
    try:
        valor = Decimal(raw_value)
    except (InvalidOperation, ValueError):
        return None, f"{field_label} debe ser un valor numérico válido."
    if not valor.is_finite() or valor < 0:
        return None, f"{field_label} debe ser un número finito mayor o igual a 0."
    return valor.quantize(Decimal('0.01')), None


def _fecha_ordenamiento(val):
    """Normaliza valores date/datetime/None a datetime para evitar TypeError al ordenar."""
    if isinstance(val, datetime):
        return val
    if isinstance(val, date):
        return datetime.combine(val, time.min)
    return datetime.min


@admin_bp.route('/admin/catalog/client/clientes', methods=['GET'])
@admin_required
@bitacora_decorator("CLIENTES")
def admin_clientes():
    clientes = []
    rutas = []
    productos = []
    page = 1
    per_page = 20
    total = 0
    total_pages = 1
    search_query = ""
    ruta_id = ""
    estado = "ACTIVO"

    try:
        page = request.args.get("page", 1, type=int)
        if not page or page < 1:
            page = 1
        search_query = request.args.get("q", "").strip()
        ruta_id = request.args.get("ruta", "").strip()
        estado = request.args.get("estado", "ACTIVO").strip().upper()
        if estado not in ['ACTIVO', 'INACTIVO', 'TODOS']:
            estado = 'ACTIVO'

        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s
                  AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Producto, Descripcion AS Nombre
                FROM productos
                WHERE ID_Empresa = %s
                  AND Estado = 'Activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall()

            offset = (page - 1) * per_page

            base_query = """
                SELECT c.ID_Cliente, c.Nombre, c.Telefono,
                       c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                       c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                       c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                       c.tipo_cliente, c.perfil_cliente,
                       c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                       c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                       c.ID_Proveedor_Vinculado,
                       pv.Nombre AS Nombre_Proveedor_Vinculado,
                       pv.Saldo_Pendiente AS Saldo_Proveedor_Vinculado,
                       e.Nombre_Empresa, r.Nombre_Ruta,
                       p.Descripcion AS Nombre_Producto_Anticipado, p.COD_Producto AS Codigo_Producto_Anticipado
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                LEFT JOIN productos p ON c.Producto_Anticipado = p.ID_Producto
                LEFT JOIN proveedores pv ON c.ID_Proveedor_Vinculado = pv.ID_Proveedor
                WHERE c.ID_Empresa = %s
                  AND e.Estado = 'Activo'
            """
            params = [id_empresa]

            if estado != 'TODOS':
                base_query += " AND c.Estado = %s"
                params.append(estado)

            if search_query:
                base_query += " AND (c.Nombre LIKE %s OR c.Telefono LIKE %s)"
                search_param = f"%{search_query}%"
                params.extend([search_param, search_param])

            if ruta_id:
                base_query += " AND c.ID_Ruta = %s"
                params.append(ruta_id)

            count_query = """
                SELECT COUNT(*) AS total
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Empresa = %s
                  AND e.Estado = 'Activo'
            """
            count_params = [id_empresa]

            if estado != 'TODOS':
                count_query += " AND c.Estado = %s"
                count_params.append(estado)

            if search_query:
                count_query += " AND (c.Nombre LIKE %s OR c.Telefono LIKE %s)"
                count_params.extend([search_param, search_param])

            if ruta_id:
                count_query += " AND c.ID_Ruta = %s"
                count_params.append(ruta_id)

            cursor.execute(count_query, count_params)
            total_result = cursor.fetchone()
            total = total_result['total'] if total_result else 0

            total_pages = (total + per_page - 1) // per_page if total > 0 else 1

            if page > total_pages and total_pages > 0:
                page = total_pages
                offset = (page - 1) * per_page

            if total > 0:
                data_query = base_query + " ORDER BY c.Nombre LIMIT %s OFFSET %s"
                params.extend([per_page, offset])

                cursor.execute(data_query, params)
                clientes = cursor.fetchall()

    except Exception:
        logger.exception("Error en ruta /admin/catalog/client/clientes")
        flash("Ocurrió un error al cargar los clientes. Por favor intenta nuevamente.", "danger")

    return render_template(
        "admin/catalog/client/clientes.html",
        clientes=clientes,
        rutas=rutas,
        productos=productos,
        page=page,
        per_page=per_page,
        total=total,
        total_pages=total_pages,
        search=search_query,
        ruta_seleccionada=ruta_id,
        estado_seleccionado=estado
    )


@admin_bp.route('/admin/catalog/client/crear-cliente', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-CREAR")
def admin_crear_cliente():
    try:
        nombre = (request.form.get("nombre") or "").strip()
        telefono = (request.form.get("telefono") or "").strip()
        direccion = (request.form.get("direccion") or "").strip()
        ruc_cedula = (request.form.get("ruc_cedula") or "").strip().upper()
        tipo_cliente = (request.form.get("tipo_cliente") or "Comun").strip()
        perfil_cliente = (request.form.get("perfil_cliente") or "Mercado").strip()
        id_ruta = (request.form.get("id_ruta") or "").strip()

        anticipo_activo = (request.form.get("anticipo_activo") or "0").strip()
        limite_anticipo_cajas = (request.form.get("limite_anticipo_cajas") or "0").strip()
        saldo_anticipos = (request.form.get("saldo_anticipos") or "0").strip()
        producto_anticipado = (request.form.get("producto_anticipado") or "").strip()
        saldo_pendiente_raw = (request.form.get("saldo_pendiente") or "").strip()

        id_usuario = current_user.id
        id_empresa = get_empresa_id()

        if not nombre:
            flash("El nombre del cliente es obligatorio.", "danger")
            return redirect(url_for("admin.admin_clientes"))

        if not id_usuario:
            flash("Error de autenticación. Por favor, inicie sesión nuevamente.", "danger")
            return redirect(url_for("admin.admin_clientes"))

        saldo_pendiente, err_saldo = _parse_non_negative_decimal(saldo_pendiente_raw, "El saldo pendiente")
        if err_saldo:
            flash(err_saldo, "danger")
            return redirect(url_for("admin.admin_clientes"))

        anticipo_activo = 1 if anticipo_activo == "1" else 0

        try:
            limite_anticipo_cajas = int(limite_anticipo_cajas) if limite_anticipo_cajas else 0
            if limite_anticipo_cajas < 0:
                limite_anticipo_cajas = 0
        except ValueError:
            limite_anticipo_cajas = 0

        saldo_anticipos_dec, err_ant = _parse_non_negative_decimal(saldo_anticipos, "El saldo de anticipos")
        if err_ant:
            flash(err_ant, "danger")
            return redirect(url_for("admin.admin_clientes"))
        saldo_anticipos = saldo_anticipos_dec

        if producto_anticipado:
            try:
                producto_anticipado = int(producto_anticipado)
                if producto_anticipado <= 0:
                    producto_anticipado = None
            except (ValueError, TypeError):
                producto_anticipado = None
        else:
            producto_anticipado = None

        if tipo_cliente not in ['Comun', 'Especial']:
            tipo_cliente = 'Comun'

        if perfil_cliente not in ['Ruta', 'Mayorista', 'Mercado', 'Especial']:
            perfil_cliente = 'Mercado'

        if id_ruta:
            try:
                id_ruta = int(id_ruta)
                if id_ruta <= 0:
                    id_ruta = None
            except (ValueError, TypeError):
                id_ruta = None
        else:
            id_ruta = None

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                "SELECT 1 FROM empresa WHERE ID_Empresa = %s AND Estado = 'Activo'",
                (id_empresa,)
            )
            if not cursor.fetchone():
                flash("Empresa no válida o inactiva.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            if id_ruta:
                cursor.execute(
                    """SELECT 1 FROM rutas
                    WHERE ID_Ruta = %s
                      AND ID_Empresa = %s
                      AND Estado = 'Activa'""",
                    (id_ruta, id_empresa)
                )
                if not cursor.fetchone():
                    flash("La ruta seleccionada no es válida o está inactiva.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if producto_anticipado:
                cursor.execute(
                    """SELECT 1 FROM productos
                    WHERE ID_Producto = %s AND ID_Empresa = %s AND Estado = 'Activo'""",
                    (producto_anticipado, id_empresa)
                )
                if not cursor.fetchone():
                    flash("El producto anticipado seleccionado no es válido.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if ruc_cedula:
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    flash("El RUC/Cédula debe contener al menos una letra.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM clientes
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                      AND ID_Empresa = %s
                      AND Estado = 'ACTIVO'""",
                    (clean_ruc, id_empresa)
                )
                if cursor.fetchone():
                    flash("Ya existe un cliente con este RUC/Cédula", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            if anticipo_activo == 1:
                if limite_anticipo_cajas == 0 and saldo_anticipos == 0 and not producto_anticipado:
                    flash("Si activa anticipos, debe configurar al menos: límite de cajas, saldo o producto anticipado.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

            cursor.execute("""
                INSERT INTO clientes
                (Nombre, Telefono, Direccion, RUC_CEDULA, ID_Empresa,
                 ID_Usuario_Creacion, tipo_cliente, perfil_cliente, ID_Ruta,
                 Saldo_Pendiente_Total, Estado,
                 Anticipo_Activo, Limite_Anticipo_Cajas, Saldo_Anticipos,
                 Producto_Anticipado, Cajas_Consumidas_Anticipo)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (nombre, telefono, direccion, ruc_cedula, id_empresa,
                  id_usuario, tipo_cliente, perfil_cliente, id_ruta,
                  saldo_pendiente, 'ACTIVO',
                  anticipo_activo, limite_anticipo_cajas, saldo_anticipos,
                  producto_anticipado, 0))

        flash("Cliente agregado correctamente.", "success")

    except Exception:
        logger.exception("Error al crear cliente")
        flash("Error al guardar el cliente", "danger")

    return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/client/editar-cliente/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CLIENTES-EDITAR")
def admin_editar_cliente(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Ruta, Nombre_Ruta
                    FROM rutas
                    WHERE ID_Empresa = %s
                      AND Estado = 'Activa'
                    ORDER BY Nombre_Ruta
                """, (id_empresa,))
                rutas = cursor.fetchall()

                cursor.execute("""
                    SELECT ID_Producto, Descripcion, COD_Producto
                    FROM productos
                    WHERE ID_Empresa = %s
                      AND Estado = 'Activo'
                    ORDER BY Descripcion
                """, (id_empresa,))
                productos = cursor.fetchall()

                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, RUC_CEDULA, Saldo_Pendiente
                    FROM proveedores
                    WHERE ID_Empresa = %s
                      AND Estado = 'ACTIVO'
                    ORDER BY Nombre
                """, (id_empresa,))
                proveedores = cursor.fetchall()

                cursor.execute(
                    """SELECT c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                              c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                              c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                              c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                              c.tipo_cliente, c.perfil_cliente,
                              c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                              c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                              c.ID_Proveedor_Vinculado,
                              r.Nombre_Ruta
                       FROM clientes c
                       INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                       LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                       WHERE c.ID_Cliente = %s
                         AND c.ID_Empresa = %s
                         AND e.Estado = 'Activo'
                    """,
                    (id, id_empresa)
                )
                cliente = cursor.fetchone()

                if not cliente:
                    flash("Cliente no encontrado.", "danger")
                    return redirect(url_for("admin.admin_clientes"))

                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente,
                    rutas=rutas,
                    productos=productos,
                    proveedores=proveedores
                )

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s
                  AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Producto, Descripcion, COD_Producto
                FROM productos
                WHERE ID_Empresa = %s
                  AND Estado = 'Activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Proveedor, Nombre, RUC_CEDULA, Saldo_Pendiente
                FROM proveedores
                WHERE ID_Empresa = %s
                  AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, (id_empresa,))
            proveedores = cursor.fetchall()

            cursor.execute(
                """SELECT c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                          c.ID_Empresa, c.ID_Ruta, c.Saldo_Pendiente_Total,
                          c.Fecha_Ultimo_Movimiento, c.ID_Ultima_Factura, c.Fecha_Ultimo_Pago,
                          c.Estado, c.Fecha_Creacion, c.ID_Usuario_Creacion,
                          c.tipo_cliente, c.perfil_cliente,
                          c.Anticipo_Activo, c.Limite_Anticipo_Cajas,
                          c.Cajas_Consumidas_Anticipo, c.Saldo_Anticipos, c.Producto_Anticipado,
                          c.ID_Proveedor_Vinculado,
                          r.Nombre_Ruta
                   FROM clientes c
                   INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                   LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                   WHERE c.ID_Cliente = %s
                     AND c.ID_Empresa = %s
                     AND e.Estado = 'Activo'
                """,
                (id, id_empresa)
            )
            cliente = cursor.fetchone()

            if not cliente:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            nombre = (request.form.get("nombre") or "").strip()
            telefono = (request.form.get("telefono") or "").strip()
            direccion = (request.form.get("direccion") or "").strip()
            ruc_cedula = (request.form.get("ruc_cedula") or "").strip().upper()
            estado = (request.form.get("estado") or "ACTIVO").strip().upper()
            tipo_cliente = (request.form.get("tipo_cliente") or "Comun").strip()
            perfil_cliente = (request.form.get("perfil_cliente") or "Mercado").strip()
            id_ruta = (request.form.get("id_ruta") or "").strip()
            id_proveedor_vinculado = (request.form.get("id_proveedor_vinculado") or "").strip()

            anticipo_activo = (request.form.get("anticipo_activo") or "0").strip()
            limite_anticipo_cajas = (request.form.get("limite_anticipo_cajas") or "0").strip()
            saldo_anticipos = (request.form.get("saldo_anticipos") or "0").strip()
            producto_anticipado = (request.form.get("producto_anticipado") or "").strip()
            cajas_consumidas = (request.form.get("cajas_consumidas_anticipo") or "0").strip()
            saldo_pendiente_total_raw = (request.form.get("saldo_pendiente_total") or "").strip()

            if not nombre:
                flash("El nombre del cliente es obligatorio.", "danger")
                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                )

            if estado not in ['ACTIVO', 'INACTIVO']:
                estado = 'ACTIVO'

            if tipo_cliente not in ['Comun', 'Especial']:
                tipo_cliente = 'Comun'

            if perfil_cliente not in ['Ruta', 'Mayorista', 'Mercado', 'Especial']:
                perfil_cliente = 'Mercado'

            anticipo_activo = 1 if anticipo_activo == "1" else 0

            try:
                limite_anticipo_cajas = int(limite_anticipo_cajas) if limite_anticipo_cajas else 0
                if limite_anticipo_cajas < 0:
                    limite_anticipo_cajas = 0
            except ValueError:
                limite_anticipo_cajas = 0

            saldo_anticipos_dec, err_ant = _parse_non_negative_decimal(saldo_anticipos, "El saldo de anticipos")
            if err_ant:
                flash(err_ant, "danger")
                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                )
            saldo_anticipos = saldo_anticipos_dec

            try:
                cajas_consumidas = int(cajas_consumidas) if cajas_consumidas else 0
                if cajas_consumidas < 0:
                    cajas_consumidas = 0
                if cajas_consumidas > limite_anticipo_cajas and limite_anticipo_cajas > 0:
                    cajas_consumidas = limite_anticipo_cajas
            except ValueError:
                cajas_consumidas = 0

            if producto_anticipado:
                try:
                    producto_anticipado = int(producto_anticipado)
                    if producto_anticipado <= 0:
                        producto_anticipado = None
                except (ValueError, TypeError):
                    producto_anticipado = None
            else:
                producto_anticipado = None

            if id_ruta:
                try:
                    id_ruta = int(id_ruta)
                    if id_ruta <= 0:
                        id_ruta = None
                except (ValueError, TypeError):
                    id_ruta = None

                if id_ruta:
                    cursor.execute(
                        """SELECT 1 FROM rutas
                        WHERE ID_Ruta = %s
                          AND ID_Empresa = %s
                          AND Estado = 'Activa'""",
                        (id_ruta, id_empresa)
                    )
                    if not cursor.fetchone():
                        flash("La ruta seleccionada no es válida o está inactiva.", "danger")
                        return render_template(
                            "admin/catalog/client/editar_clientes.html",
                            cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                        )
            else:
                id_ruta = None

            if producto_anticipado:
                cursor.execute(
                    """SELECT 1 FROM productos
                    WHERE ID_Producto = %s AND ID_Empresa = %s AND Estado = 'Activo'""",
                    (producto_anticipado, id_empresa)
                )
                if not cursor.fetchone():
                    flash("El producto anticipado seleccionado no es válido.", "danger")
                    return render_template(
                        "admin/catalog/client/editar_clientes.html",
                        cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                    )

            if anticipo_activo == 1:
                if limite_anticipo_cajas == 0 and saldo_anticipos == 0 and not producto_anticipado:
                    flash("Si activa anticipos, debe configurar al menos: límite de cajas, saldo o producto anticipado.", "danger")
                    return render_template(
                        "admin/catalog/client/editar_clientes.html",
                        cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                    )

            if ruc_cedula and estado == 'ACTIVO':
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    flash("El RUC/Cédula debe contener al menos una letra", "danger")
                    return render_template(
                        "admin/catalog/client/editar_clientes.html",
                        cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                    )

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM clientes
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                      AND ID_Cliente != %s
                      AND ID_Empresa = %s
                      AND Estado = 'ACTIVO'""",
                    (clean_ruc, id, id_empresa)
                )
                if cursor.fetchone():
                    flash("Ya existe otro cliente activo con este RUC/Cédula", "danger")
                    return render_template(
                        "admin/catalog/client/editar_clientes.html",
                        cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                    )

            saldo_pendiente_total, err_saldo = _parse_non_negative_decimal(
                saldo_pendiente_total_raw,
                "El saldo pendiente total"
            )
            if err_saldo:
                flash(err_saldo, "danger")
                return render_template(
                    "admin/catalog/client/editar_clientes.html",
                    cliente=cliente, rutas=rutas, productos=productos, proveedores=proveedores
                )

            if id_proveedor_vinculado:
                try:
                    id_proveedor_vinculado = int(id_proveedor_vinculado)
                    if id_proveedor_vinculado <= 0:
                        id_proveedor_vinculado = None
                except (ValueError, TypeError):
                    id_proveedor_vinculado = None

                if id_proveedor_vinculado:
                    cursor.execute("""
                        SELECT 1 FROM proveedores
                        WHERE ID_Proveedor = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
                    """, (id_proveedor_vinculado, id_empresa))
                    if not cursor.fetchone():
                        id_proveedor_vinculado = None
            else:
                id_proveedor_vinculado = None

            # Evitar corrupción N:1 si el proveedor ya estaba vinculado a otro cliente
            if id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE clientes
                    SET ID_Proveedor_Vinculado = NULL
                    WHERE ID_Proveedor_Vinculado = %s AND ID_Cliente != %s AND ID_Empresa = %s
                """, (id_proveedor_vinculado, id, id_empresa))

            cursor.execute("""
                UPDATE clientes
                SET Nombre = %s,
                    Telefono = %s,
                    Direccion = %s,
                    RUC_CEDULA = %s,
                    Estado = %s,
                    tipo_cliente = %s,
                    perfil_cliente = %s,
                    ID_Ruta = %s,
                    Anticipo_Activo = %s,
                    Limite_Anticipo_Cajas = %s,
                    Saldo_Anticipos = %s,
                    Producto_Anticipado = %s,
                    Cajas_Consumidas_Anticipo = %s,
                    Saldo_Pendiente_Total = %s,
                    ID_Proveedor_Vinculado = %s
                WHERE ID_Cliente = %s
                  AND ID_Empresa = %s
            """, (nombre, telefono, direccion, ruc_cedula, estado,
                  tipo_cliente, perfil_cliente, id_ruta,
                  anticipo_activo, limite_anticipo_cajas, saldo_anticipos,
                  producto_anticipado, cajas_consumidas, saldo_pendiente_total,
                  id_proveedor_vinculado, id, id_empresa))

            # Sincronización bidireccional 1:1 en tabla proveedores
            id_proveedor_antiguo = cliente.get('ID_Proveedor_Vinculado')
            if id_proveedor_antiguo and id_proveedor_antiguo != id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE proveedores
                    SET ID_Cliente_Vinculado = NULL
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (id_proveedor_antiguo, id_empresa))

            if id_proveedor_vinculado:
                cursor.execute("""
                    UPDATE proveedores
                    SET ID_Cliente_Vinculado = %s
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (id, id_proveedor_vinculado, id_empresa))

                try:
                    from helpers.cruce_cuentas import procesar_compensacion_vinculada
                    res_cruce = procesar_compensacion_vinculada(
                        cursor,
                        id_cliente=id,
                        id_proveedor=id_proveedor_vinculado,
                        id_empresa=id_empresa,
                        id_usuario=id_usuario,
                        observacion="Compensación automática por vinculación de cuentas"
                    )
                    if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                        flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                except Exception:
                    logger.exception("Error en auto-compensación vinculación cliente %s", id)

        accion = "actualizado" if estado == 'ACTIVO' else "desactivado"
        flash(f"Cliente {accion} correctamente.", "success")
        return redirect(url_for("admin.admin_clientes"))

    except Exception:
        logger.exception("Error en edición de cliente %s", id)
        flash("Error al procesar la solicitud", "danger")
        return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/client/eliminar-cliente/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-ELIMINAR")
def admin_eliminar_cliente(id):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute(
                """SELECT c.ID_Cliente
                FROM clientes c
                INNER JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND c.Estado = 'ACTIVO' AND e.Estado = 'Activo'""",
                (id, id_empresa)
            )
            cliente = cursor.fetchone()

            if not cliente:
                flash("Cliente no encontrado.", "danger")
                return redirect(url_for("admin.admin_clientes"))

            cursor.execute(
                "UPDATE clientes SET Estado = 'INACTIVO' WHERE ID_Cliente = %s AND ID_Empresa = %s",
                (id, id_empresa)
            )

        flash("Cliente eliminado correctamente.", "success")

    except Exception:
        logger.exception("Error al eliminar cliente %s", id)
        flash("Error al eliminar el cliente", "danger")

    return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/detalle-cliente/<int:id>', methods=['GET'])
@admin_required
@bitacora_decorator("DETALLE_CLIENTE")
def admin_detalle_cliente(id):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            # 1. Datos básicos del cliente
            cursor.execute("""
                SELECT c.*,
                       r.Nombre_Ruta,
                       COUNT(DISTINCT cxc.ID_Movimiento) AS total_facturas_pendientes
                FROM clientes c
                LEFT JOIN rutas r ON c.ID_Ruta = r.ID_Ruta
                LEFT JOIN cuentas_por_cobrar cxc ON c.ID_Cliente = cxc.ID_Cliente
                    AND cxc.Estado IN ('Pendiente', 'Vencida')
                WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s
                GROUP BY c.ID_Cliente
            """, (id, id_empresa))

            cliente = cursor.fetchone()

            if not cliente:
                flash("Cliente no encontrado", "danger")
                return redirect(url_for("admin.admin_clientes"))

            # 2. Cuentas por cobrar pendientes
            cursor.execute("""
                SELECT
                    cxc.ID_Movimiento,
                    cxc.Num_Documento,
                    cxc.Fecha,
                    cxc.Fecha_Vencimiento,
                    cxc.Monto_Movimiento,
                    cxc.Saldo_Pendiente,
                    cxc.Estado,
                    cxc.Observacion,
                    DATEDIFF(CURDATE(), cxc.Fecha_Vencimiento) AS Dias_Vencido,
                    CASE
                        WHEN cxc.Estado = 'Vencida' THEN 'danger'
                        WHEN cxc.Estado = 'Pendiente' AND cxc.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY) THEN 'warning'
                        WHEN cxc.Estado = 'Pendiente' THEN 'success'
                        ELSE 'secondary'
                    END AS Color_Estado
                FROM cuentas_por_cobrar cxc
                WHERE cxc.ID_Cliente = %s
                  AND cxc.Estado IN ('Pendiente', 'Vencida')
                ORDER BY cxc.Fecha_Vencimiento ASC
            """, (id,))

            cuentas_pendientes = cursor.fetchall()

            for cuenta in cuentas_pendientes:
                if cuenta.get('Dias_Vencido') is None:
                    cuenta['Dias_Vencido'] = 0

            # 2.1 Cuentas por cobrar ya saldadas/pagadas
            cursor.execute("""
                SELECT
                    cxc.ID_Movimiento,
                    cxc.Num_Documento,
                    cxc.Fecha,
                    cxc.Fecha_Vencimiento,
                    cxc.Monto_Movimiento,
                    cxc.Saldo_Pendiente,
                    cxc.Estado,
                    cxc.Observacion
                FROM cuentas_por_cobrar cxc
                WHERE cxc.ID_Cliente = %s
                  AND cxc.Estado IN ('Pagada', 'Cancelada', 'Saldada')
                ORDER BY cxc.Fecha DESC
                LIMIT 40
            """, (id,))
            cuentas_saldadas = cursor.fetchall()

            # 3. Facturas (facturacion normal)
            cursor.execute("""
                SELECT
                    f.ID_Factura AS ID_Factura,
                    f.Fecha_Creacion AS Fecha,
                    f.Credito_Contado,
                    f.Observacion,
                    f.Estado,
                    'NORMAL' AS Tipo_Factura,
                    COALESCE(SUM(df.Total), 0) AS Total_Factura,
                    COUNT(df.ID_Detalle) AS Cantidad_Productos,
                    CASE
                        WHEN f.Credito_Contado = 0 THEN 'CONTADO'
                        WHEN f.Credito_Contado = 1 THEN 'CRÉDITO'
                        ELSE 'DESCONOCIDO'
                    END AS Tipo_Pago
                FROM facturacion f
                LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY f.ID_Factura, f.Fecha_Creacion, f.Credito_Contado, f.Observacion, f.Estado
                ORDER BY f.Fecha_Creacion DESC
                LIMIT 50
            """, (id, id_empresa))

            facturas_normales = cursor.fetchall()

            # 4. Facturas (facturacion ruta)
            cursor.execute("""
                SELECT
                    fr.ID_FacturaRuta AS ID_Factura,
                    fr.Fecha_Creacion AS Fecha,
                    fr.Credito_Contado,
                    fr.Observacion,
                    fr.Estado,
                    'RUTA' AS Tipo_Factura,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Factura,
                    COUNT(dfr.ID_DetalleRuta) AS Cantidad_Productos,
                    CASE
                        WHEN fr.Credito_Contado = 1 THEN 'CONTADO'
                        WHEN fr.Credito_Contado = 2 THEN 'CRÉDITO'
                        ELSE 'DESCONOCIDO'
                    END AS Tipo_Pago
                FROM facturacion_ruta fr
                LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, fr.Credito_Contado, fr.Observacion, fr.Estado
                ORDER BY fr.Fecha_Creacion DESC
                LIMIT 50
            """, (id, id_empresa))

            facturas_ruta = cursor.fetchall()

            # Combinar y ordenar las facturas usando datetime.min (sin mezclar date y datetime)
            ultimas_facturas = list(facturas_normales) + list(facturas_ruta)
            ultimas_facturas.sort(key=lambda x: _fecha_ordenamiento(x.get('Fecha')), reverse=True)
            ultimas_facturas = ultimas_facturas[:50]

            # 5. Antigüedad de saldos (Aging)
            cursor.execute("""
                SELECT
                    COALESCE(SUM(CASE
                        WHEN cxc.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 30 DAY)
                        THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_0_30,
                    COALESCE(SUM(CASE
                        WHEN cxc.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 31 DAY) AND DATE_ADD(CURDATE(), INTERVAL 60 DAY)
                        THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_31_60,
                    COALESCE(SUM(CASE
                        WHEN cxc.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 61 DAY) AND DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                        THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Rango_61_90,
                    COALESCE(SUM(CASE
                        WHEN cxc.Fecha_Vencimiento < CURDATE()
                        THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Vencido,
                    COALESCE(SUM(CASE
                        WHEN cxc.Fecha_Vencimiento > DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                        THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Mas_90
                FROM cuentas_por_cobrar cxc
                WHERE cxc.ID_Cliente = %s
                  AND cxc.Estado IN ('Pendiente', 'Vencida')
            """, (id,))

            aging = cursor.fetchone()
            if not aging:
                aging = {'Rango_0_30': 0, 'Rango_31_60': 0, 'Rango_61_90': 0, 'Vencido': 0, 'Mas_90': 0}

            # 6. Ventas por mes (facturacion normal)
            cursor.execute("""
                SELECT
                    YEAR(f.Fecha_Creacion) AS Anio,
                    MONTH(f.Fecha_Creacion) AS Numero_Mes,
                    MONTHNAME(f.Fecha_Creacion) AS Nombre_Mes,
                    COUNT(DISTINCT f.ID_Factura) AS Cantidad_Facturas,
                    COUNT(DISTINCT CASE WHEN f.Credito_Contado = 0 THEN f.ID_Factura END) AS Cantidad_Contado,
                    COUNT(DISTINCT CASE WHEN f.Credito_Contado = 1 THEN f.ID_Factura END) AS Cantidad_Credito,
                    COALESCE(SUM(df.Total), 0) AS Total_Ventas,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado = 0 THEN df.Total ELSE 0 END), 0) AS Total_Contado,
                    COALESCE(SUM(CASE WHEN f.Credito_Contado = 1 THEN df.Total ELSE 0 END), 0) AS Total_Credito,
                    MIN(f.Fecha_Creacion) AS Primera_Factura_Mes,
                    MAX(f.Fecha_Creacion) AS Ultima_Factura_Mes
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY YEAR(f.Fecha_Creacion), MONTH(f.Fecha_Creacion), MONTHNAME(f.Fecha_Creacion)
                ORDER BY YEAR(f.Fecha_Creacion) DESC, MONTH(f.Fecha_Creacion) DESC
            """, (id, id_empresa))

            ventas_normales = cursor.fetchall()

            # 7. Ventas por mes (facturacion ruta)
            cursor.execute("""
                SELECT
                    YEAR(fr.Fecha_Creacion) AS Anio,
                    MONTH(fr.Fecha_Creacion) AS Numero_Mes,
                    MONTHNAME(fr.Fecha_Creacion) AS Nombre_Mes,
                    COUNT(DISTINCT fr.ID_FacturaRuta) AS Cantidad_Facturas,
                    COUNT(DISTINCT CASE WHEN fr.Credito_Contado = 1 THEN fr.ID_FacturaRuta END) AS Cantidad_Contado,
                    COUNT(DISTINCT CASE WHEN fr.Credito_Contado = 2 THEN fr.ID_FacturaRuta END) AS Cantidad_Credito,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Ventas,
                    COALESCE(SUM(CASE WHEN fr.Credito_Contado = 1 THEN dfr.Total ELSE 0 END), 0) AS Total_Contado,
                    COALESCE(SUM(CASE WHEN fr.Credito_Contado = 2 THEN dfr.Total ELSE 0 END), 0) AS Total_Credito,
                    MIN(fr.Fecha_Creacion) AS Primera_Factura_Mes,
                    MAX(fr.Fecha_Creacion) AS Ultima_Factura_Mes
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY YEAR(fr.Fecha_Creacion), MONTH(fr.Fecha_Creacion), MONTHNAME(fr.Fecha_Creacion)
                ORDER BY YEAR(fr.Fecha_Creacion) DESC, MONTH(fr.Fecha_Creacion) DESC
            """, (id, id_empresa))

            ventas_ruta = cursor.fetchall()

            ventas_dict = defaultdict(lambda: {
                'Cantidad_Facturas': 0,
                'Cantidad_Contado': 0,
                'Cantidad_Credito': 0,
                'Total_Ventas': 0,
                'Total_Contado': 0,
                'Total_Credito': 0,
                'Primera_Factura_Mes': None,
                'Ultima_Factura_Mes': None,
                'Nombre_Mes': ''
            })

            for venta in ventas_normales:
                key = f"{venta['Anio']}-{venta['Numero_Mes']}"
                ventas_dict[key]['Anio'] = venta['Anio']
                ventas_dict[key]['Numero_Mes'] = venta['Numero_Mes']
                ventas_dict[key]['Nombre_Mes'] = venta['Nombre_Mes']
                ventas_dict[key]['Cantidad_Facturas'] += venta['Cantidad_Facturas']
                ventas_dict[key]['Cantidad_Contado'] += venta['Cantidad_Contado']
                ventas_dict[key]['Cantidad_Credito'] += venta['Cantidad_Credito']
                ventas_dict[key]['Total_Ventas'] += float(venta['Total_Ventas'] or 0)
                ventas_dict[key]['Total_Contado'] += float(venta['Total_Contado'] or 0)
                ventas_dict[key]['Total_Credito'] += float(venta['Total_Credito'] or 0)
                if venta['Primera_Factura_Mes'] and (not ventas_dict[key]['Primera_Factura_Mes'] or venta['Primera_Factura_Mes'] < ventas_dict[key]['Primera_Factura_Mes']):
                    ventas_dict[key]['Primera_Factura_Mes'] = venta['Primera_Factura_Mes']
                if venta['Ultima_Factura_Mes'] and (not ventas_dict[key]['Ultima_Factura_Mes'] or venta['Ultima_Factura_Mes'] > ventas_dict[key]['Ultima_Factura_Mes']):
                    ventas_dict[key]['Ultima_Factura_Mes'] = venta['Ultima_Factura_Mes']

            for venta in ventas_ruta:
                key = f"{venta['Anio']}-{venta['Numero_Mes']}"
                if key not in ventas_dict:
                    ventas_dict[key]['Anio'] = venta['Anio']
                    ventas_dict[key]['Numero_Mes'] = venta['Numero_Mes']
                    ventas_dict[key]['Nombre_Mes'] = venta['Nombre_Mes']
                ventas_dict[key]['Cantidad_Facturas'] += venta['Cantidad_Facturas']
                ventas_dict[key]['Cantidad_Contado'] += venta['Cantidad_Contado']
                ventas_dict[key]['Cantidad_Credito'] += venta['Cantidad_Credito']
                ventas_dict[key]['Total_Ventas'] += float(venta['Total_Ventas'] or 0)
                ventas_dict[key]['Total_Contado'] += float(venta['Total_Contado'] or 0)
                ventas_dict[key]['Total_Credito'] += float(venta['Total_Credito'] or 0)
                if venta['Primera_Factura_Mes'] and (not ventas_dict[key]['Primera_Factura_Mes'] or venta['Primera_Factura_Mes'] < ventas_dict[key]['Primera_Factura_Mes']):
                    ventas_dict[key]['Primera_Factura_Mes'] = venta['Primera_Factura_Mes']
                if venta['Ultima_Factura_Mes'] and (not ventas_dict[key]['Ultima_Factura_Mes'] or venta['Ultima_Factura_Mes'] > ventas_dict[key]['Ultima_Factura_Mes']):
                    ventas_dict[key]['Ultima_Factura_Mes'] = venta['Ultima_Factura_Mes']

            ventas_por_mes = sorted(ventas_dict.values(), key=lambda x: (x['Anio'], x['Numero_Mes']), reverse=True)

            # 8. Top productos comprados (facturacion normal)
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(SUM(df.Cantidad), 0) AS Cantidad_Total,
                    COALESCE(SUM(df.Total), 0) AS Total_Vendido
                FROM detalle_facturacion df
                INNER JOIN facturacion f ON df.ID_Factura = f.ID_Factura
                INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto
            """, (id, id_empresa))

            top_productos_normal = cursor.fetchall()

            # 9. Top productos comprados (facturacion ruta)
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(SUM(dfr.Cantidad), 0) AS Cantidad_Total,
                    COALESCE(SUM(dfr.Total), 0) AS Total_Vendido
                FROM detalle_facturacion_ruta dfr
                INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto
            """, (id, id_empresa))

            top_productos_ruta = cursor.fetchall()

            productos_dict = defaultdict(lambda: {'Cantidad_Total': 0, 'Total_Vendido': 0})
            for prod in top_productos_normal:
                key = prod['ID_Producto']
                productos_dict[key]['ID_Producto'] = prod['ID_Producto']
                productos_dict[key]['Producto'] = prod['Producto']
                productos_dict[key]['COD_Producto'] = prod['COD_Producto']
                productos_dict[key]['Cantidad_Total'] += float(prod['Cantidad_Total'] or 0)
                productos_dict[key]['Total_Vendido'] += float(prod['Total_Vendido'] or 0)

            for prod in top_productos_ruta:
                key = prod['ID_Producto']
                if key not in productos_dict:
                    productos_dict[key]['ID_Producto'] = prod['ID_Producto']
                    productos_dict[key]['Producto'] = prod['Producto']
                    productos_dict[key]['COD_Producto'] = prod['COD_Producto']
                productos_dict[key]['Cantidad_Total'] += float(prod['Cantidad_Total'] or 0)
                productos_dict[key]['Total_Vendido'] += float(prod['Total_Vendido'] or 0)

            top_productos = sorted(productos_dict.values(), key=lambda x: x['Total_Vendido'], reverse=True)[:10]

            # 10. Anticipos activos del cliente
            cursor.execute("""
                SELECT
                    a.ID_Anticipo,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    a.Cantidad_Cajas,
                    a.Cajas_Consumidas,
                    (a.Cantidad_Cajas - a.Cajas_Consumidas) AS Cajas_Restantes,
                    a.Monto_Pagado,
                    a.Saldo_Restante,
                    a.Fecha_Anticipo,
                    a.Fecha_Vencimiento,
                    a.Estado,
                    ROUND((a.Cajas_Consumidas / a.Cantidad_Cajas) * 100, 1) AS Porcentaje_Consumido,
                    ROUND(((a.Cantidad_Cajas - a.Cajas_Consumidas) / a.Cantidad_Cajas) * 100, 1) AS Porcentaje_Restante
                FROM anticipos_clientes a
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE a.ID_Cliente = %s AND a.Estado = 'ACTIVO'
                ORDER BY a.Fecha_Vencimiento ASC
            """, (id,))

            anticipos = cursor.fetchall()

            # 11. Últimas entregas del cliente (consumos de anticipos)
            cursor.execute("""
                SELECT
                    e.ID_Entrega,
                    e.Fecha_Entrega,
                    e.Cantidad_Cajas,
                    e.Precio_Unitario,
                    e.Total,
                    e.Notas,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    e.Usa_Anticipo,
                    e.ID_Sucursal,
                    s.Nombre_Sucursal
                FROM entregas e
                INNER JOIN productos p ON e.ID_Producto = p.ID_Producto
                LEFT JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                WHERE e.ID_Cliente = %s
                  AND e.Usa_Anticipo = 1
                ORDER BY e.Fecha_Entrega DESC
                LIMIT 20
            """, (id,))

            ultimas_entregas = cursor.fetchall()

            # 12. Historial completo de abonos del cliente
            cursor.execute("""
                SELECT * FROM (
                    SELECT
                        ad.ID_Detalle,
                        ad.Monto_Aplicado,
                        ad.Fecha,
                        ad.Saldo_Anterior,
                        ad.Saldo_Nuevo,
                        mp.Nombre AS Metodo_Pago,
                        u.NombreUsuario AS Vendedor,
                        a.Nombre_Ruta AS Ruta,
                        cxc.Num_Documento AS Documento,
                        'Ruta' AS Origen
                    FROM abonos_detalle ad
                    LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
                    LEFT JOIN usuarios u ON ad.ID_Usuario = u.ID_Usuario
                    LEFT JOIN asignacion_vendedores av ON ad.ID_Asignacion = av.ID_Asignacion
                    LEFT JOIN rutas a ON av.ID_Ruta = a.ID_Ruta
                    LEFT JOIN cuentas_por_cobrar cxc ON ad.ID_CuentaCobrar = cxc.ID_Movimiento
                    WHERE ad.ID_Cliente = %s

                    UNION ALL

                    SELECT
                        ag.ID_Detalle,
                        ag.Monto_Aplicado,
                        ag.Fecha,
                        ag.Saldo_Anterior,
                        ag.Saldo_Nuevo,
                        mp.Nombre AS Metodo_Pago,
                        u.NombreUsuario AS Vendedor,
                        NULL AS Ruta,
                        cxc.Num_Documento AS Documento,
                        'Oficina / General' AS Origen
                    FROM abonos_general ag
                    LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
                    LEFT JOIN usuarios u ON ag.ID_Usuario = u.ID_Usuario
                    LEFT JOIN cuentas_por_cobrar cxc ON ag.ID_CuentaCobrar = cxc.ID_Movimiento
                    WHERE ag.ID_Cliente = %s
                ) AS todos_abonos
                ORDER BY Fecha DESC
                LIMIT 50
            """, (id, id))

            historial_abonos = cursor.fetchall()
            ultimo_abono = historial_abonos[0] if historial_abonos else None
            total_abonos_monto = sum(float(a['Monto_Aplicado'] or 0) for a in historial_abonos)

            # 13. Sucursales del cliente
            cursor.execute("""
                SELECT ID_Sucursal, Nombre_Sucursal, Direccion, Telefono, Encargado, Estado, Fecha_Creacion
                FROM sucursales
                WHERE ID_Cliente = %s AND Estado = 'ACTIVO'
                ORDER BY Nombre_Sucursal ASC
            """, (id,))
            sucursales = cursor.fetchall()

            # 14. Estadísticas rápidas y semáforo de riesgo
            saldo_total = float(cliente.get('Saldo_Pendiente_Total') or 0)
            monto_vencido = float(aging.get('Vencido', 0) or 0)
            facturas_vencidas_count = sum(1 for f in cuentas_pendientes if f['Estado'] == 'Vencida')

            if saldo_total == 0:
                estado_crediticio = 'AL DÍA'
                color_crediticio = 'success'
            elif facturas_vencidas_count > 0 or monto_vencido > 0:
                estado_crediticio = 'EN MORA / VENCIDO'
                color_crediticio = 'danger'
            elif len(cuentas_pendientes) > 0:
                estado_crediticio = 'PENDIENTE AL CORRIENTE'
                color_crediticio = 'warning'
            else:
                estado_crediticio = 'SIN DEUDA'
                color_crediticio = 'info'

            cursor.execute("""
                SELECT COALESCE(SUM(df.Total), 0) AS total_ventas
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s AND f.ID_Empresa = %s AND f.Estado = 'Activa'
            """, (id, id_empresa))
            total_normal = cursor.fetchone()['total_ventas'] or 0

            cursor.execute("""
                SELECT COALESCE(SUM(dfr.Total), 0) AS total_ventas
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s AND fr.ID_Empresa = %s AND fr.Estado = 'Activa'
            """, (id, id_empresa))
            total_ruta = cursor.fetchone()['total_ventas'] or 0

            total_ventas = float(total_normal) + float(total_ruta)

            cursor.execute("""
                SELECT COALESCE(SUM(df.Total), 0) AS total
                FROM facturacion f
                INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s
                  AND f.ID_Empresa = %s
                  AND f.Estado = 'Activa'
                  AND f.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
            """, (id, id_empresa))
            anio_normal = cursor.fetchone()['total'] or 0

            cursor.execute("""
                SELECT COALESCE(SUM(dfr.Total), 0) AS total
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Cliente = %s
                  AND fr.ID_Empresa = %s
                  AND fr.Estado = 'Activa'
                  AND fr.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
            """, (id, id_empresa))
            anio_ruta = cursor.fetchone()['total'] or 0

            total_ultimo_anio = float(anio_normal) + float(anio_ruta)

            total_facturas_historicas = sum(m.get('Cantidad_Facturas', 0) for m in ventas_por_mes)
            ticket_promedio = (total_ventas / total_facturas_historicas) if total_facturas_historicas > 0 else 0

            stats = {
                'total_facturas_pendientes': len(cuentas_pendientes),
                'facturas_vencidas': facturas_vencidas_count,
                'saldo_total': saldo_total,
                'monto_vencido': monto_vencido,
                'anticipos_activos': len(anticipos),
                'total_anticipado': sum(float(a.get('Saldo_Restante') or 0) for a in anticipos),
                'total_ventas': total_ventas,
                'total_ultimo_anio': total_ultimo_anio,
                'total_abonos_monto': total_abonos_monto,
                'total_abonos_count': len(historial_abonos),
                'ticket_promedio': ticket_promedio,
                'total_facturas_count': total_facturas_historicas,
                'estado_crediticio': estado_crediticio,
                'color_crediticio': color_crediticio,
                'total_sucursales': len(sucursales)
            }

            # 15. Datos para gráficos Chart.js
            ventas_chart_data = list(reversed(ventas_por_mes[:12]))
            meses_nombres = {1: 'Ene', 2: 'Feb', 3: 'Mar', 4: 'Abr', 5: 'May', 6: 'Jun', 7: 'Jul', 8: 'Ago', 9: 'Sep', 10: 'Oct', 11: 'Nov', 12: 'Dic'}
            chart_labels = [f"{meses_nombres.get(v['Numero_Mes'], '')} {str(v['Anio'])[-2:]}" for v in ventas_chart_data]
            chart_contado = [float(v['Total_Contado']) for v in ventas_chart_data]
            chart_credito = [float(v['Total_Credito']) for v in ventas_chart_data]
            chart_totales = [float(v['Total_Ventas']) for v in ventas_chart_data]

            top_prod_labels = [p['Producto'][:18] + ('...' if len(p['Producto']) > 18 else '') for p in top_productos[:6]]
            top_prod_totals = [float(p['Total_Vendido']) for p in top_productos[:6]]

            chart_json = {
                'labels': chart_labels,
                'contado': chart_contado,
                'credito': chart_credito,
                'totales': chart_totales,
                'top_prod_labels': top_prod_labels,
                'top_prod_totals': top_prod_totals
            }

            # 16. Balance Cruzado con Proveedor Vinculado (solo lectura en GET)
            balance_cruzado = None
            if cliente.get('ID_Proveedor_Vinculado'):
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, Telefono, RUC_CEDULA, Saldo_Pendiente, Estado
                    FROM proveedores
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (cliente['ID_Proveedor_Vinculado'], id_empresa))
                prov_vinculado = cursor.fetchone()

                if prov_vinculado:
                    saldo_cxc = float(cliente.get('Saldo_Pendiente_Total') or 0)
                    saldo_cxp = float(prov_vinculado.get('Saldo_Pendiente') or 0)
                    diferencia = saldo_cxc - saldo_cxp
                    monto_compensable = min(saldo_cxc, saldo_cxp) if saldo_cxc > 0 and saldo_cxp > 0 else 0.0

                    if diferencia > 0.001:
                        tipo_balance = 'FAVOR_EMPRESA'
                        estado_balance = 'Saldo a favor de FerDel (Cliente debe más de lo que se le adeuda)'
                        color_balance = 'primary'
                    elif diferencia < -0.001:
                        tipo_balance = 'FAVOR_CONTRAPARTE'
                        estado_balance = 'Saldo a favor del Proveedor (FerDel le debe más de lo que el cliente adeuda)'
                        color_balance = 'warning'
                    else:
                        tipo_balance = 'EQUILIBRADO'
                        estado_balance = 'Cuentas compensadas / Saldos en equilibrio'
                        color_balance = 'success'

                    balance_cruzado = {
                        'proveedor': prov_vinculado,
                        'saldo_cxc': saldo_cxc,
                        'saldo_cxp': saldo_cxp,
                        'saldo_neto': abs(diferencia),
                        'diferencia_real': diferencia,
                        'tipo_balance': tipo_balance,
                        'estado_balance': estado_balance,
                        'color_balance': color_balance,
                        'monto_compensable': monto_compensable
                    }

            return render_template(
                'admin/catalog/client/detalle_clientes.html',
                cliente=cliente,
                cuentas_pendientes=cuentas_pendientes,
                cuentas_saldadas=cuentas_saldadas,
                ultimas_facturas=ultimas_facturas,
                aging=aging,
                ventas_por_mes=ventas_por_mes,
                top_productos=top_productos,
                anticipos=anticipos,
                ultimas_entregas=ultimas_entregas,
                historial_abonos=historial_abonos,
                ultimo_abono=ultimo_abono,
                sucursales=sucursales,
                stats=stats,
                balance_cruzado=balance_cruzado,
                chart_json=json.dumps(chart_json),
                today=datetime.now().date()
            )

    except Exception:
        logger.exception("Error al cargar detalle del cliente %s", id)
        flash("Error al cargar el detalle del cliente.", "danger")
        return redirect(url_for("admin.admin_clientes"))


@admin_bp.route('/admin/catalog/client/cruzar-cuentas/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-CRUCE-CUENTAS")
def admin_cruzar_cuentas_cliente(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        monto_cruce_str = (request.form.get("monto_cruce") or "0").strip()
        observacion = (request.form.get("observacion") or "").strip()

        monto_dec, err_monto = _parse_non_negative_decimal(monto_cruce_str, "El monto a cruzar")
        if err_monto or monto_dec <= 0:
            flash("El monto a cruzar / compensar debe ser mayor a 0.", "warning")
            return redirect(url_for("admin.admin_detalle_cliente", id=id))

        monto_cruce = float(monto_dec)

        from helpers.cruce_cuentas import procesar_compensacion_vinculada
        with get_db_cursor(commit=True) as cursor:
            res = procesar_compensacion_vinculada(
                cursor,
                id_cliente=id,
                id_empresa=id_empresa,
                id_usuario=id_usuario,
                monto_especifico=monto_cruce,
                observacion=observacion
            )

            if res.get('success') and res.get('monto_compensado', 0) > 0:
                flash(f"¡Cruce de cuentas aplicado con éxito! {res.get('mensaje')}", "success")
            else:
                flash(res.get('mensaje', 'No se pudo realizar la compensación.'), "info")

    except Exception:
        logger.exception("Error en cruce de cuentas cliente %s", id)
        flash("Error al procesar el cruce de cuentas.", "danger")

    return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/admin/catalog/client/saldar-proveedor-cruce/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-SALDAR-PROV-CRUCE")
def admin_saldar_proveedor_cruce(id):
    """
    Saldar la cuenta por pagar del proveedor vinculado cuando el monto de la compra
    ya fue amortizado / descontado del saldo del cliente, evitando el doble descuento.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT c.ID_Cliente, c.Nombre AS Nombre_Cliente, c.Saldo_Pendiente_Total, c.ID_Proveedor_Vinculado,
                       p.ID_Proveedor, p.Nombre AS Nombre_Proveedor, p.Saldo_Pendiente AS Saldo_PXP
                FROM clientes c
                INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE c.ID_Cliente = %s
                  AND c.ID_Empresa = %s
                  AND p.ID_Empresa = %s
                LIMIT 1
            """, (id, id_empresa, id_empresa))
            datos = cursor.fetchone()
            if not datos:
                flash("No se encontró proveedor vinculado para este cliente.", "warning")
                return redirect(url_for("admin.admin_detalle_cliente", id=id))

            id_prov = datos['ID_Proveedor']
            saldo_cxp = float(datos.get('Saldo_PXP') or 0)
            nombre_prov = datos.get('Nombre_Proveedor', 'Proveedor')
            nombre_cli = datos.get('Nombre_Cliente', 'Cliente')

            from helpers.cruce_cuentas import obtener_o_crear_metodo_pago_cruce
            id_metodo_pago = obtener_o_crear_metodo_pago_cruce(cursor)
            nota_cxp = f"Compensación contable por compra ya cruzada contra saldo de cliente #{id} ({nombre_cli})"

            cursor.execute("""
                SELECT ID_Cuenta, Saldo_Pendiente
                FROM cuentas_por_pagar
                WHERE ID_Proveedor = %s
                  AND ID_Empresa = %s
                  AND Estado IN ('Pendiente', 'Vencida', 'Parcial')
                  AND Saldo_Pendiente > 0
                ORDER BY ID_Cuenta ASC
            """, (id_prov, id_empresa))
            cuentas = cursor.fetchall()

            for c in cuentas:
                s_pend = float(c['Saldo_Pendiente'] or 0)
                if s_pend > 0:
                    cursor.execute("""
                        INSERT INTO pagos_cuentaspagar
                        (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion)
                        VALUES (%s, NOW(), %s, %s, %s, %s, %s)
                    """, (c['ID_Cuenta'], s_pend, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp, id_usuario))

                    cursor.execute("""
                        INSERT INTO abonos_proveedores_detalle
                        (ID_Usuario, ID_Proveedor, ID_CuentaPagar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, Detalles_Metodo, Comentarios)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (id_usuario, id_prov, c['ID_Cuenta'], s_pend, s_pend, 0.0, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp))

                    cursor.execute("""
                        UPDATE cuentas_por_pagar
                        SET Saldo_Pendiente = 0.0, Estado = 'Pagada'
                        WHERE ID_Cuenta = %s AND ID_Empresa = %s
                    """, (c['ID_Cuenta'], id_empresa))

            cursor.execute("""
                UPDATE proveedores
                SET Saldo_Pendiente = 0.0
                WHERE ID_Proveedor = %s AND ID_Empresa = %s
            """, (id_prov, id_empresa))

        flash(
            f"✅ ¡Se saldó exitosamente la cuenta de {nombre_prov} por C$ {saldo_cxp:,.2f}! "
            f"El saldo adeudado al proveedor ahora es C$ 0.00 y el saldo a cobrar al cliente queda en "
            f"C$ {float(datos.get('Saldo_Pendiente_Total') or 0):,.2f} a favor de FerDel.",
            "success"
        )

    except Exception:
        logger.exception("Error al saldar proveedor en cruce para cliente %s", id)
        flash("Error al saldar la cuenta del proveedor.", "danger")

    return redirect(url_for("admin.admin_detalle_cliente", id=id))


@admin_bp.route('/catalog/client/factura-detalle/<tipo>/<int:id_factura>', methods=['GET'])
@admin_bp.route('/admin/catalog/client/factura-detalle/<tipo>/<int:id_factura>', methods=['GET'])
@admin_required
def admin_cliente_factura_detalle(tipo, id_factura):
    try:
        tipo = tipo.upper()
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            if tipo == 'NORMAL':
                cursor.execute("""
                    SELECT f.ID_Factura, f.Fecha_Creacion AS Fecha, f.Credito_Contado, f.Observacion,
                           f.Estado, c.Nombre AS Cliente, u.NombreUsuario AS Vendedor
                    FROM facturacion f
                    INNER JOIN clientes c ON f.IDCliente = c.ID_Cliente
                    LEFT JOIN usuarios u ON f.ID_Usuario_Creacion = u.ID_Usuario
                    WHERE f.ID_Factura = %s AND f.ID_Empresa = %s
                """, (id_factura, id_empresa))
                factura = cursor.fetchone()
                if not factura:
                    return jsonify({'success': False, 'error': 'Factura no encontrada'}), 404

                cursor.execute("""
                    SELECT df.ID_Detalle, df.Cantidad, COALESCE(df.Costo, 0) AS Precio_Unitario, df.Total,
                           p.Descripcion AS Producto, p.COD_Producto
                    FROM detalle_facturacion df
                    INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                    WHERE df.ID_Factura = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            elif tipo == 'RUTA':
                cursor.execute("""
                    SELECT fr.ID_FacturaRuta AS ID_Factura, fr.Fecha_Creacion AS Fecha, fr.Credito_Contado,
                           fr.Observacion, fr.Estado, c.Nombre AS Cliente, u.NombreUsuario AS Vendedor,
                           r.Nombre_Ruta AS Ruta
                    FROM facturacion_ruta fr
                    INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                    LEFT JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                    LEFT JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                    LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    WHERE fr.ID_FacturaRuta = %s AND fr.ID_Empresa = %s
                """, (id_factura, id_empresa))
                factura = cursor.fetchone()
                if not factura:
                    return jsonify({'success': False, 'error': 'Factura no encontrada'}), 404

                cursor.execute("""
                    SELECT dfr.ID_DetalleRuta AS ID_Detalle, dfr.Cantidad, COALESCE(dfr.Precio, dfr.Costo, 0) AS Precio_Unitario, dfr.Total,
                           p.Descripcion AS Producto, p.COD_Producto
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                    WHERE dfr.ID_FacturaRuta = %s
                """, (id_factura,))
                detalles = cursor.fetchall()
            else:
                return jsonify({'success': False, 'error': 'Tipo de factura inválido'}), 400

            factura_data = dict(factura)
            if factura_data.get('Fecha'):
                try:
                    factura_data['Fecha_Str'] = factura_data['Fecha'].strftime('%d/%m/%Y %H:%M')
                except Exception:
                    factura_data['Fecha_Str'] = str(factura_data['Fecha'])
            else:
                factura_data['Fecha_Str'] = 'N/A'

            detalles_data = []
            total_calculado = 0.0
            for d in detalles:
                item = dict(d)
                item['Precio_Unitario'] = float(item['Precio_Unitario'] or 0)
                item['Total'] = float(item['Total'] or 0)
                item['Cantidad'] = float(item['Cantidad'] or 0)
                total_calculado += item['Total']
                detalles_data.append(item)

            return jsonify({
                'success': True,
                'factura': factura_data,
                'detalles': detalles_data,
                'total_calculado': total_calculado,
                'tipo': tipo
            })
    except Exception:
        logger.exception("Error al obtener detalle de factura %s (%s)", id_factura, tipo)
        return jsonify({'success': False, 'error': 'Error al obtener el detalle de la factura'}), 500


@admin_bp.route('/admin/catalog/client/sucursales', methods=['GET'])
@admin_required
@bitacora_decorator("SUCURSALES_CLIENTES")
def admin_sucursales_clientes():
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.Nombre_Sucursal, s.Direccion, s.Telefono,
                       s.Encargado, s.Estado, s.Fecha_Creacion,
                       s.ID_Cliente, c.Nombre AS Nombre_Cliente
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.Estado = 'ACTIVO' AND c.ID_Empresa = %s
                ORDER BY c.Nombre, s.Nombre_Sucursal
            """, (id_empresa,))
            sucursales = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Cliente, Nombre, RUC_CEDULA, Direccion
                FROM clientes
                WHERE Estado = 'ACTIVO' AND ID_Empresa = %s
                ORDER BY Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()

            return render_template(
                "admin/catalog/client/sucursales_clientes.html",
                sucursales=sucursales,
                clientes=clientes
            )
    except Exception:
        logger.exception("Error al cargar sucursales de clientes")
        flash("Error al cargar las sucursales de clientes", "danger")
        return render_template(
            "admin/catalog/client/sucursales_clientes.html",
            sucursales=[], clientes=[]
        )


@admin_bp.route('/admin/catalog/client/sucursales/create', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_SUCURSAL")
def admin_sucursales_create():
    try:
        id_empresa = get_empresa_id()
        id_cliente_raw = (request.form.get('id_cliente') or '').strip()
        nombre_sucursal = (request.form.get('nombre_sucursal') or '').strip().upper()
        direccion = (request.form.get('direccion') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        encargado = (request.form.get('encargado') or '').strip().upper()

        if not id_cliente_raw:
            flash("Debe seleccionar un cliente", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        try:
            id_cliente = int(id_cliente_raw)
        except (ValueError, TypeError):
            flash("Cliente inválido", "danger")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        if not nombre_sucursal:
            flash("El nombre de la sucursal es obligatorio", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        if len(nombre_sucursal) < 3:
            flash("El nombre de la sucursal debe tener al menos 3 caracteres", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Cliente, Nombre FROM clientes
                WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
            """, (id_cliente, id_empresa))
            cliente = cursor.fetchone()

            if not cliente:
                flash("El cliente seleccionado no existe o está inactivo", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                SELECT s.ID_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND s.Nombre_Sucursal = %s AND s.Estado = 'ACTIVO'
            """, (id_cliente, id_empresa, nombre_sucursal))

            if cursor.fetchone():
                flash(
                    f"Ya existe una sucursal activa con el nombre '{nombre_sucursal}' para el cliente {cliente['Nombre']}",
                    "warning"
                )
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                INSERT INTO sucursales (ID_Cliente, Nombre_Sucursal, Direccion, Telefono, Encargado, Estado, Fecha_Creacion)
                VALUES (%s, %s, %s, %s, %s, 'ACTIVO', %s)
            """, (id_cliente, nombre_sucursal, direccion, telefono, encargado, datetime.now()))

        flash(f"Sucursal '{nombre_sucursal}' creada exitosamente para el cliente {cliente['Nombre']}", "success")

    except Exception:
        logger.exception("Error al crear sucursal")
        flash("Error al crear la sucursal. Por favor, intente nuevamente", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/edit/<int:id_sucursal>', methods=['POST'])
@admin_required
@bitacora_decorator("EDITAR_SUCURSAL")
def admin_sucursales_edit(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        nombre_sucursal = (request.form.get('nombre_sucursal') or '').strip().upper()
        direccion = (request.form.get('direccion') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        encargado = (request.form.get('encargado') or '').strip().upper()

        if not nombre_sucursal:
            flash("El nombre de la sucursal es obligatorio", "warning")
            return redirect(url_for('admin.admin_sucursales_clientes'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.ID_Cliente, s.Nombre_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))
            sucursal = cursor.fetchone()

            if not sucursal:
                flash("La sucursal no existe", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                SELECT s.ID_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Cliente = %s AND c.ID_Empresa = %s
                  AND s.Nombre_Sucursal = %s AND s.ID_Sucursal != %s AND s.Estado = 'ACTIVO'
            """, (sucursal['ID_Cliente'], id_empresa, nombre_sucursal, id_sucursal))

            if cursor.fetchone():
                flash(f"Ya existe otra sucursal con el nombre '{nombre_sucursal}' para este cliente", "warning")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                UPDATE sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                SET s.Nombre_Sucursal = %s, s.Direccion = %s, s.Telefono = %s, s.Encargado = %s
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (nombre_sucursal, direccion, telefono, encargado, id_sucursal, id_empresa))

        flash("Sucursal actualizada exitosamente", "success")

    except Exception:
        logger.exception("Error al editar sucursal %s", id_sucursal)
        flash("Error al actualizar la sucursal", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/delete/<int:id_sucursal>', methods=['POST'])
@admin_required
@bitacora_decorator("ELIMINAR_SUCURSAL")
def admin_sucursales_delete(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT s.Nombre_Sucursal
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))
            sucursal = cursor.fetchone()

            if not sucursal:
                flash("La sucursal no existe", "danger")
                return redirect(url_for('admin.admin_sucursales_clientes'))

            cursor.execute("""
                UPDATE sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                SET s.Estado = 'INACTIVO'
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))

        flash(f"Sucursal '{sucursal['Nombre_Sucursal']}' desactivada exitosamente", "success")

    except Exception:
        logger.exception("Error al eliminar sucursal %s", id_sucursal)
        flash("Error al eliminar la sucursal", "danger")

    return redirect(url_for('admin.admin_sucursales_clientes'))


@admin_bp.route('/admin/catalog/client/sucursales/get/<int:id_sucursal>', methods=['GET'])
@admin_required
def admin_sucursales_get(id_sucursal):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT s.ID_Sucursal, s.ID_Cliente, s.Nombre_Sucursal, s.Direccion,
                       s.Telefono, s.Encargado, s.Estado
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                WHERE s.ID_Sucursal = %s AND c.ID_Empresa = %s
            """, (id_sucursal, id_empresa))

            sucursal = cursor.fetchone()
            if sucursal:
                return jsonify({'success': True, 'data': sucursal})
            return jsonify({'success': False, 'error': 'Sucursal no encontrada'}), 404

    except Exception:
        logger.exception("Error al obtener sucursal %s", id_sucursal)
        return jsonify({'success': False, 'error': 'Error al obtener la sucursal'}), 500
