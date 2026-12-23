# -*- coding: utf-8 -*-
from datetime import datetime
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

ESTADOS_PROVEEDOR_VALIDOS = {'ACTIVO', 'INACTIVO'}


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


@admin_bp.route('/admin/catalog/proveedor/proveedores', methods=['GET'])
@admin_required
@bitacora_decorator("PROVEEDORES")
def admin_proveedores():
    proveedores = []
    page = 1
    per_page = 20
    total = 0
    search_query = ""

    try:
        page = request.args.get("page", 1, type=int)
        if not page or page < 1:
            page = 1
        search_query = request.args.get("q", "").strip()
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            offset = (page - 1) * per_page

            base_query = """
                SELECT p.*, e.Nombre_Empresa,
                       cv.Nombre AS Nombre_Cliente_Vinculado,
                       cv.Saldo_Pendiente_Total AS Saldo_Cliente_Vinculado
                FROM proveedores p
                INNER JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                LEFT JOIN clientes cv ON p.ID_Cliente_Vinculado = cv.ID_Cliente
                WHERE p.Estado = 'ACTIVO' AND p.ID_Empresa = %s
            """
            params = [id_empresa]

            if search_query:
                base_query += " AND (p.Nombre LIKE %s OR p.Telefono LIKE %s)"
                search_param = f"%{search_query}%"
                params.extend([search_param, search_param])

            count_query = "SELECT COUNT(*) AS total FROM proveedores p WHERE p.Estado = 'ACTIVO' AND p.ID_Empresa = %s"
            count_params = [id_empresa]

            if search_query:
                count_query += " AND (p.Nombre LIKE %s OR p.Telefono LIKE %s)"
                count_params.extend([search_param, search_param])

            cursor.execute(count_query, count_params)
            total_result = cursor.fetchone()
            total = total_result['total'] if total_result else 0

            data_query = base_query + " ORDER BY p.Nombre LIMIT %s OFFSET %s"
            params.extend([per_page, offset])

            cursor.execute(data_query, params)
            proveedores = cursor.fetchall()

    except Exception:
        logger.exception("Error en ruta /admin/catalog/proveedor/proveedores")
        flash("Ocurrió un error al cargar los proveedores. Por favor intenta nuevamente.", "danger")

    return render_template(
        "admin/catalog/proveedor/proveedores.html",
        proveedores=proveedores,
        page=page,
        per_page=per_page,
        total=total,
        search=search_query
    )


@admin_bp.route('/admin/catalog/proveedor/crear-proveedor', methods=['POST'])
@admin_required
@bitacora_decorator("PROVEEDORES-CREAR")
def admin_crear_proveedor():
    try:
        nombre = (request.form.get('nombre') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        direccion = (request.form.get('direccion') or '').strip()
        ruc_cedula = (request.form.get('ruc_cedula') or '').strip().upper()
        saldo_pendiente_raw = (request.form.get('saldo_pendiente') or '').strip()
        id_usuario = current_user.id
        id_empresa = get_empresa_id()

        if not nombre:
            flash("El nombre del proveedor es obligatorio", "danger")
            return redirect(url_for('admin.admin_proveedores'))

        saldo_pendiente, err_saldo = _parse_non_negative_decimal(saldo_pendiente_raw, "El saldo pendiente")
        if err_saldo:
            flash(err_saldo, "danger")
            return redirect(url_for('admin.admin_proveedores'))

        with get_db_cursor(commit=True) as cursor:
            if ruc_cedula:
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    flash("El RUC/Cédula debe contener al menos una letra", "danger")
                    return redirect(url_for('admin.admin_proveedores'))

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM proveedores
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                    AND ID_Empresa = %s
                    AND Estado = 'ACTIVO'""",
                    (clean_ruc, id_empresa)
                )
                if cursor.fetchone():
                    flash("Ya existe un proveedor con este RUC/Cédula", "danger")
                    return redirect(url_for("admin.admin_proveedores"))

            cursor.execute("""
                INSERT INTO proveedores (Nombre, Telefono, Direccion, RUC_CEDULA, ID_Empresa, ID_Usuario_Creacion, Saldo_Pendiente)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (nombre, telefono, direccion, ruc_cedula, id_empresa, id_usuario, saldo_pendiente))

        flash("Proveedor agregado correctamente.", "success")
    except Exception:
        logger.exception("Error al crear proveedor")
        flash("Error al guardar el proveedor", "danger")
    return redirect(url_for('admin.admin_proveedores'))


@admin_bp.route('/admin/catalog/proveedor/editar-proveedor/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("PROVEEDORES-EDITAR")
def admin_editar_proveedor(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Cliente, Nombre, RUC_CEDULA, Saldo_Pendiente_Total
                    FROM clientes
                    WHERE ID_Empresa = %s
                      AND Estado = 'ACTIVO'
                    ORDER BY Nombre
                """, (id_empresa,))
                clientes = cursor.fetchall()

                cursor.execute("""
                    SELECT p.*
                    FROM proveedores p
                    INNER JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                    WHERE p.ID_Proveedor = %s AND p.ID_Empresa = %s AND e.Estado = 'Activo'
                """, (id, id_empresa))
                proveedor = cursor.fetchone()

                if not proveedor:
                    flash("Proveedor no encontrado.", "danger")
                    return redirect(url_for("admin.admin_proveedores"))

                return render_template(
                    "admin/catalog/proveedor/editar_proveedor.html",
                    proveedor=proveedor,
                    clientes=clientes
                )

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Cliente, Nombre, RUC_CEDULA, Saldo_Pendiente_Total
                FROM clientes
                WHERE ID_Empresa = %s
                  AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()

            cursor.execute("""
                SELECT p.*
                FROM proveedores p
                INNER JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Proveedor = %s AND p.ID_Empresa = %s AND e.Estado = 'Activo'
            """, (id, id_empresa))
            proveedor = cursor.fetchone()

            if not proveedor:
                flash("Proveedor no encontrado.", "danger")
                return redirect(url_for("admin.admin_proveedores"))

            nombre = (request.form.get('nombre') or '').strip()
            telefono = (request.form.get('telefono') or '').strip()
            direccion = (request.form.get('direccion') or '').strip()
            ruc_cedula = (request.form.get('ruc_cedula') or '').strip().upper()
            estado = (request.form.get('estado') or 'ACTIVO').strip().upper()
            saldo_pendiente_raw = (request.form.get('saldo_pendiente') or '').strip()
            id_cliente_vinculado = (request.form.get('id_cliente_vinculado') or '').strip()

            if not nombre:
                flash("El nombre del proveedor es obligatorio", "danger")
                return render_template(
                    "admin/catalog/proveedor/editar_proveedor.html",
                    proveedor=proveedor,
                    clientes=clientes
                )

            if estado not in ESTADOS_PROVEEDOR_VALIDOS:
                flash("El estado seleccionado no es válido.", "danger")
                return render_template(
                    "admin/catalog/proveedor/editar_proveedor.html",
                    proveedor=proveedor,
                    clientes=clientes
                )

            saldo_pendiente, err_saldo = _parse_non_negative_decimal(saldo_pendiente_raw, "El saldo pendiente")
            if err_saldo:
                flash(err_saldo, "danger")
                return render_template(
                    "admin/catalog/proveedor/editar_proveedor.html",
                    proveedor=proveedor,
                    clientes=clientes
                )

            if id_cliente_vinculado:
                try:
                    id_cliente_vinculado = int(id_cliente_vinculado)
                    if id_cliente_vinculado <= 0:
                        id_cliente_vinculado = None
                except (ValueError, TypeError):
                    id_cliente_vinculado = None

                if id_cliente_vinculado:
                    cursor.execute("""
                        SELECT 1 FROM clientes
                        WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
                    """, (id_cliente_vinculado, id_empresa))
                    if not cursor.fetchone():
                        id_cliente_vinculado = None
            else:
                id_cliente_vinculado = None

            if ruc_cedula and estado == 'ACTIVO':
                if not re.search(r'[A-Za-z]', ruc_cedula):
                    flash("El RUC/Cédula debe contener al menos una letra", "danger")
                    return render_template(
                        "admin/catalog/proveedor/editar_proveedor.html",
                        proveedor=proveedor,
                        clientes=clientes
                    )

                clean_ruc = ruc_cedula.replace("-", "").replace(" ", "")
                cursor.execute(
                    """SELECT 1 FROM proveedores
                    WHERE REPLACE(REPLACE(RUC_CEDULA, '-', ''), ' ', '') = %s
                    AND ID_Proveedor != %s
                    AND ID_Empresa = %s
                    AND Estado = 'ACTIVO'""",
                    (clean_ruc, id, id_empresa)
                )
                if cursor.fetchone():
                    flash("Ya existe otro proveedor activo con este RUC/Cédula", "danger")
                    return render_template(
                        "admin/catalog/proveedor/editar_proveedor.html",
                        proveedor=proveedor,
                        clientes=clientes
                    )

            # Evitar corrupción N:1 si el cliente ya estaba vinculado a otro proveedor
            if id_cliente_vinculado:
                cursor.execute("""
                    UPDATE proveedores
                    SET ID_Cliente_Vinculado = NULL
                    WHERE ID_Cliente_Vinculado = %s AND ID_Proveedor != %s AND ID_Empresa = %s
                """, (id_cliente_vinculado, id, id_empresa))

            cursor.execute("""
                UPDATE proveedores
                SET Nombre = %s, Telefono = %s, Direccion = %s, RUC_CEDULA = %s,
                    Estado = %s, Saldo_Pendiente = %s, ID_Cliente_Vinculado = %s
                WHERE ID_Proveedor = %s AND ID_Empresa = %s
            """, (nombre, telefono, direccion, ruc_cedula, estado, saldo_pendiente,
                  id_cliente_vinculado, id, id_empresa))

            # Sincronización bidireccional 1:1 en tabla clientes
            id_cliente_antiguo = proveedor.get('ID_Cliente_Vinculado')
            if id_cliente_antiguo and id_cliente_antiguo != id_cliente_vinculado:
                cursor.execute("""
                    UPDATE clientes
                    SET ID_Proveedor_Vinculado = NULL
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (id_cliente_antiguo, id_empresa))

            if id_cliente_vinculado:
                cursor.execute("""
                    UPDATE clientes
                    SET ID_Proveedor_Vinculado = %s
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (id, id_cliente_vinculado, id_empresa))

                try:
                    from helpers.cruce_cuentas import procesar_compensacion_vinculada
                    res_cruce = procesar_compensacion_vinculada(
                        cursor,
                        id_proveedor=id,
                        id_cliente=id_cliente_vinculado,
                        id_empresa=id_empresa,
                        id_usuario=id_usuario,
                        observacion="Compensación automática por vinculación de cuentas"
                    )
                    if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                        flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                except Exception:
                    logger.exception("Error en auto-compensación vinculación proveedor %s", id)

        accion = "actualizado" if estado == 'ACTIVO' else "desactivado"
        flash(f"Proveedor {accion} correctamente.", "success")
        return redirect(url_for("admin.admin_proveedores"))

    except Exception:
        logger.exception("Error en edición de proveedor %s", id)
        flash("Error al procesar la solicitud", "danger")
        return redirect(url_for("admin.admin_proveedores"))


@admin_bp.route('/admin/catalog/proveedor/eliminar-proveedor/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("PROVEEDORES-ELIMINAR")
def admin_eliminar_proveedor(id):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT p.ID_Proveedor
                FROM proveedores p
                INNER JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Proveedor = %s AND p.ID_Empresa = %s AND p.Estado = 'ACTIVO' AND e.Estado = 'Activo'
            """, (id, id_empresa))
            proveedor = cursor.fetchone()

            if not proveedor:
                flash("Proveedor no encontrado", "danger")
                return redirect(url_for("admin.admin_proveedores"))

            cursor.execute("""
                UPDATE proveedores SET Estado = 'INACTIVO'
                WHERE ID_Proveedor = %s AND ID_Empresa = %s
            """, (id, id_empresa))

        flash("Proveedor eliminado correctamente.", "success")

    except Exception:
        logger.exception("Error al eliminar proveedor %s", id)
        flash("Error al eliminar el proveedor", "danger")

    return redirect(url_for("admin.admin_proveedores"))


@admin_bp.route('/admin/catalog/detalle-proveedor/<int:id>', methods=['GET'])
@admin_required
@bitacora_decorator("DETALLE_PROVEEDOR")
def admin_detalle_proveedor(id):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            # 1. Datos básicos del proveedor
            cursor.execute("""
                SELECT p.*,
                       (SELECT COUNT(*) FROM cuentas_por_pagar cp
                        WHERE cp.ID_Proveedor = p.ID_Proveedor
                          AND cp.ID_Empresa = %s
                          AND cp.Estado IN ('Pendiente', 'Vencida', 'Parcial')) AS total_facturas_pendientes
                FROM proveedores p
                WHERE p.ID_Proveedor = %s AND p.ID_Empresa = %s
            """, (id_empresa, id, id_empresa))
            proveedor = cursor.fetchone()

            if not proveedor:
                flash("Proveedor no encontrado", "danger")
                return redirect(url_for("admin.admin_proveedores"))

            # 2. Facturas pendientes del proveedor
            cursor.execute("""
                SELECT
                    cp.ID_Cuenta,
                    cp.Num_Documento,
                    cp.Fecha,
                    cp.Fecha_Vencimiento,
                    cp.Monto_Movimiento,
                    cp.Saldo_Pendiente,
                    cp.Estado,
                    cp.Observacion,
                    DATEDIFF(CURDATE(), cp.Fecha_Vencimiento) AS Dias_Vencido,
                    CASE
                        WHEN cp.Estado = 'Vencida' THEN 'danger'
                        WHEN cp.Estado = 'Pendiente' AND cp.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY) THEN 'warning'
                        WHEN cp.Estado = 'Pendiente' THEN 'success'
                        WHEN cp.Estado = 'Parcial' THEN 'info'
                        ELSE 'secondary'
                    END AS Color_Estado
                FROM cuentas_por_pagar cp
                WHERE cp.ID_Proveedor = %s AND cp.ID_Empresa = %s
                  AND cp.Estado IN ('Pendiente', 'Vencida', 'Parcial')
                ORDER BY cp.Fecha_Vencimiento ASC
            """, (id, id_empresa))
            facturas_pendientes = cursor.fetchall()

            for factura in facturas_pendientes:
                if factura.get('Dias_Vencido') is None:
                    factura['Dias_Vencido'] = 0

            # 3. Facturas/Cuentas ya saldadas históricas
            cursor.execute("""
                SELECT
                    cp.ID_Cuenta,
                    cp.Num_Documento,
                    cp.Fecha,
                    cp.Fecha_Vencimiento,
                    cp.Monto_Movimiento,
                    cp.Saldo_Pendiente,
                    cp.Estado,
                    cp.Observacion
                FROM cuentas_por_pagar cp
                WHERE cp.ID_Proveedor = %s AND cp.ID_Empresa = %s
                  AND cp.Estado IN ('Pagada', 'Cancelada', 'Saldada')
                ORDER BY cp.Fecha DESC
                LIMIT 50
            """, (id, id_empresa))
            cuentas_saldadas = cursor.fetchall()

            # 4. Historial de Pagos y Abonos realizados
            cursor.execute("""
                SELECT
                    'Pago Directo' AS Origen,
                    pcp.ID_Pago AS ID_Registro,
                    pcp.Fecha,
                    pcp.Monto AS Monto_Aplicado,
                    pcp.Comentarios AS Observacion,
                    COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                    u.NombreUsuario AS Usuario,
                    cpp.Num_Documento AS Documento
                FROM pagos_cuentaspagar pcp
                INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
                INNER JOIN usuarios u ON pcp.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
                WHERE cpp.ID_Proveedor = %s AND cpp.ID_Empresa = %s
                  AND COALESCE(pcp.Estado, 'Activo') = 'Activo'

                UNION ALL

                SELECT
                    'Abono CXP' AS Origen,
                    apd.ID_Detalle AS ID_Registro,
                    apd.Fecha,
                    apd.Monto_Aplicado,
                    CASE
                        WHEN cpp2.Num_Documento = 'ABONO-GLOBAL' THEN 'Abono directo / Excedente a cuenta'
                        ELSE CONCAT('Abono a Doc: ', cpp2.Num_Documento)
                    END AS Observacion,
                    COALESCE(mp2.Nombre, 'Efectivo') AS Metodo_Pago,
                    u2.NombreUsuario AS Usuario,
                    COALESCE(cpp2.Num_Documento, 'ABONO-GLOBAL') AS Documento
                FROM abonos_proveedores_detalle apd
                INNER JOIN proveedores prov2 ON apd.ID_Proveedor = prov2.ID_Proveedor
                INNER JOIN usuarios u2 ON apd.ID_Usuario = u2.ID_Usuario
                LEFT JOIN metodos_pago mp2 ON apd.ID_MetodoPago = mp2.ID_MetodoPago
                LEFT JOIN cuentas_por_pagar cpp2 ON apd.ID_CuentaPagar = cpp2.ID_Cuenta
                WHERE apd.ID_Proveedor = %s AND prov2.ID_Empresa = %s
                  AND COALESCE(apd.Estado, 'Activo') = 'Activo'

                ORDER BY Fecha DESC
            """, (id, id_empresa, id, id_empresa))
            historial_abonos = cursor.fetchall()

            ultimo_abono = historial_abonos[0] if historial_abonos else None

            # 5. Últimas compras (agregación directa sin N+1)
            cursor.execute("""
                SELECT
                    mi.ID_Movimiento,
                    mi.Fecha,
                    mi.N_Factura_Externa,
                    mi.Tipo_Compra,
                    mi.Observacion,
                    u.NombreUsuario AS Usuario_Registro,
                    COALESCE(SUM(dmi.Subtotal), 0) AS total_compra,
                    COUNT(dmi.ID_Detalle_Movimiento) AS cantidad_productos
                FROM movimientos_inventario mi
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_Proveedor = %s AND mi.ID_Empresa = %s
                  AND mi.Estado = 'Activa'
                GROUP BY mi.ID_Movimiento, mi.Fecha, mi.N_Factura_Externa, mi.Tipo_Compra, mi.Observacion, u.NombreUsuario
                ORDER BY mi.Fecha DESC
                LIMIT 50
            """, (id, id_empresa))
            ultimas_compras = cursor.fetchall()

            for compra in ultimas_compras:
                compra['total_compra'] = float(compra.get('total_compra') or 0)
                compra['cantidad_productos'] = int(compra.get('cantidad_productos') or 0)

            # 6. Antigüedad de saldos (Aging)
            cursor.execute("""
                SELECT
                    COALESCE(SUM(CASE
                        WHEN cp.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 30 DAY)
                        THEN cp.Saldo_Pendiente ELSE 0 END), 0) AS Rango_0_30,
                    COALESCE(SUM(CASE
                        WHEN cp.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 31 DAY) AND DATE_ADD(CURDATE(), INTERVAL 60 DAY)
                        THEN cp.Saldo_Pendiente ELSE 0 END), 0) AS Rango_31_60,
                    COALESCE(SUM(CASE
                        WHEN cp.Fecha_Vencimiento BETWEEN DATE_ADD(CURDATE(), INTERVAL 61 DAY) AND DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                        THEN cp.Saldo_Pendiente ELSE 0 END), 0) AS Rango_61_90,
                    COALESCE(SUM(CASE
                        WHEN cp.Fecha_Vencimiento < CURDATE()
                        THEN cp.Saldo_Pendiente ELSE 0 END), 0) AS Vencido,
                    COALESCE(SUM(CASE
                        WHEN cp.Fecha_Vencimiento > DATE_ADD(CURDATE(), INTERVAL 90 DAY)
                        THEN cp.Saldo_Pendiente ELSE 0 END), 0) AS Mas_90
                FROM cuentas_por_pagar cp
                WHERE cp.ID_Proveedor = %s AND cp.ID_Empresa = %s
                  AND cp.Estado IN ('Pendiente', 'Vencida', 'Parcial')
            """, (id, id_empresa))
            aging = cursor.fetchone()
            if not aging:
                aging = {'Rango_0_30': 0, 'Rango_31_60': 0, 'Rango_61_90': 0, 'Vencido': 0, 'Mas_90': 0}

            # 7. Resumen de compras por mes (últimos 12 meses)
            cursor.execute("""
                SELECT
                    YEAR(mi.Fecha) AS Anio,
                    MONTH(mi.Fecha) AS Numero_Mes,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Cantidad_Compras,
                    COUNT(DISTINCT CASE WHEN mi.Tipo_Compra = 'CONTADO' THEN mi.ID_Movimiento END) AS Cantidad_Contado,
                    COUNT(DISTINCT CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN mi.ID_Movimiento END) AS Cantidad_Credito,
                    COALESCE(SUM(dmi.Subtotal), 0) AS Total_Compras,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CONTADO' THEN dmi.Subtotal ELSE 0 END), 0) AS Total_Contado,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN dmi.Subtotal ELSE 0 END), 0) AS Total_Credito,
                    COALESCE(AVG(dmi.Subtotal), 0) AS Promedio_Compra,
                    MIN(mi.Fecha) AS Primera_Compra_Mes,
                    MAX(mi.Fecha) AS Ultima_Compra_Mes
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_Proveedor = %s AND mi.ID_Empresa = %s
                  AND mi.Estado = 'Activa'
                GROUP BY YEAR(mi.Fecha), MONTH(mi.Fecha)
                ORDER BY YEAR(mi.Fecha) DESC, MONTH(mi.Fecha) DESC
                LIMIT 12
            """, (id, id_empresa))
            compras_por_mes = cursor.fetchall()

            nombres_meses = {
                1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril', 5: 'Mayo', 6: 'Junio',
                7: 'Julio', 8: 'Agosto', 9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
            }
            for mes in compras_por_mes:
                mes['Nombre_Mes'] = nombres_meses.get(mes['Numero_Mes'], f"Mes {mes['Numero_Mes']}")

            # 8. Top productos comprados
            cursor.execute("""
                SELECT
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    COALESCE(SUM(dmi.Cantidad), 0) AS Cantidad_Total,
                    COALESCE(SUM(dmi.Subtotal), 0) AS Total_Invertido,
                    COUNT(DISTINCT mi.ID_Movimiento) AS Veces_Comprado
                FROM detalle_movimientos_inventario dmi
                INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                WHERE mi.ID_Proveedor = %s AND mi.ID_Empresa = %s
                  AND mi.Estado = 'Activa'
                GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto
                ORDER BY Total_Invertido DESC
                LIMIT 10
            """, (id, id_empresa))
            top_productos = cursor.fetchall()

            # 9. Estadísticas completas y semáforo
            monto_vencido = float(aging.get('Vencido', 0) or 0)
            saldo_total = float(proveedor.get('Saldo_Pendiente') or 0)

            if monto_vencido > 0:
                estado_crediticio = "Con Deuda Vencida"
                color_crediticio = "danger"
            elif saldo_total > 0:
                estado_crediticio = "Con Saldo al Día"
                color_crediticio = "warning"
            else:
                estado_crediticio = "Al Día / Solvente"
                color_crediticio = "success"

            total_abonos_monto = sum(float(a['Monto_Aplicado'] or 0) for a in historial_abonos)

            stats = {
                'total_facturas': len(facturas_pendientes),
                'facturas_vencidas': sum(1 for f in facturas_pendientes if f['Estado'] == 'Vencida'),
                'saldo_total': saldo_total,
                'monto_vencido': monto_vencido,
                'estado_crediticio': estado_crediticio,
                'color_crediticio': color_crediticio,
                'total_abonos_count': len(historial_abonos),
                'total_abonos_monto': total_abonos_monto,
                'total_saldadas_count': len(cuentas_saldadas)
            }

            # Totales generales de compras (solo Activas)
            cursor.execute("""
                SELECT
                    COUNT(DISTINCT mi.ID_Movimiento) AS total_compras,
                    COALESCE(SUM(dmi.Subtotal), 0) AS total_invertido,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CONTADO' THEN dmi.Subtotal ELSE 0 END), 0) AS total_contado,
                    COALESCE(SUM(CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN dmi.Subtotal ELSE 0 END), 0) AS total_credito
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_Proveedor = %s AND mi.ID_Empresa = %s
                  AND mi.Estado = 'Activa'
            """, (id, id_empresa))
            totales = cursor.fetchone()
            if totales:
                stats.update(totales)

            total_inv = float(stats.get('total_invertido') or 0)
            total_comp = int(stats.get('total_compras') or 0)
            stats['ticket_promedio'] = (total_inv / total_comp) if total_comp > 0 else 0.0

            # Compras último año (solo Activas)
            cursor.execute("""
                SELECT COALESCE(SUM(dmi.Subtotal), 0) AS total
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_Proveedor = %s AND mi.ID_Empresa = %s
                  AND mi.Estado = 'Activa'
                  AND mi.Fecha >= DATE_SUB(CURDATE(), INTERVAL 12 MONTH)
            """, (id, id_empresa))
            stats['total_ultimo_anio'] = float(cursor.fetchone()['total'] or 0)

            # 10. Datos JSON para gráficos en frontend
            meses_ordenados = list(reversed(compras_por_mes))
            chart_labels = [f"{m['Nombre_Mes'][:3]} {m['Anio']}" for m in meses_ordenados]
            chart_contado = [float(m['Total_Contado'] or 0) for m in meses_ordenados]
            chart_credito = [float(m['Total_Credito'] or 0) for m in meses_ordenados]

            top_prod_labels = [p['Producto'][:20] + ('...' if len(p['Producto']) > 20 else '') for p in top_productos[:5]]
            top_prod_values = [float(p['Total_Invertido'] or 0) for p in top_productos[:5]]

            chart_data = {
                'labels': chart_labels,
                'contado': chart_contado,
                'credito': chart_credito,
                'top_prod_labels': top_prod_labels,
                'top_prod_values': top_prod_values
            }

            # 11. Balance Cruzado con Cliente Vinculado (solo lectura en GET)
            balance_cruzado = None
            if proveedor.get('ID_Cliente_Vinculado'):
                cursor.execute("""
                    SELECT ID_Cliente, Nombre, Telefono, RUC_CEDULA, Saldo_Pendiente_Total, Estado
                    FROM clientes
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (proveedor['ID_Cliente_Vinculado'], id_empresa))
                cli_vinculado = cursor.fetchone()

                if cli_vinculado:
                    saldo_cxp = float(proveedor.get('Saldo_Pendiente') or 0)
                    saldo_cxc = float(cli_vinculado.get('Saldo_Pendiente_Total') or 0)
                    diferencia = saldo_cxp - saldo_cxc
                    monto_compensable = min(saldo_cxp, saldo_cxc) if saldo_cxp > 0 and saldo_cxc > 0 else 0.0

                    if diferencia > 0.001:
                        tipo_balance = 'FAVOR_PROVEEDOR'
                        estado_balance = 'Saldo a favor del Proveedor (FerDel le debe más de lo que el cliente adeuda)'
                        color_balance = 'warning'
                    elif diferencia < -0.001:
                        tipo_balance = 'FAVOR_EMPRESA'
                        estado_balance = 'Saldo a favor de FerDel (Cliente debe más de lo que se le adeuda)'
                        color_balance = 'primary'
                    else:
                        tipo_balance = 'EQUILIBRADO'
                        estado_balance = 'Cuentas compensadas / Saldos en equilibrio'
                        color_balance = 'success'

                    balance_cruzado = {
                        'cliente': cli_vinculado,
                        'saldo_cxp': saldo_cxp,
                        'saldo_cxc': saldo_cxc,
                        'saldo_neto': abs(diferencia),
                        'diferencia_real': diferencia,
                        'tipo_balance': tipo_balance,
                        'estado_balance': estado_balance,
                        'color_balance': color_balance,
                        'monto_compensable': monto_compensable
                    }

            return render_template(
                'admin/catalog/proveedor/detalle_proveedor.html',
                proveedor=proveedor,
                facturas_pendientes=facturas_pendientes,
                cuentas_saldadas=cuentas_saldadas,
                historial_abonos=historial_abonos,
                ultimo_abono=ultimo_abono,
                ultimas_compras=ultimas_compras,
                aging=aging,
                compras_por_mes=compras_por_mes,
                top_productos=top_productos,
                stats=stats,
                balance_cruzado=balance_cruzado,
                chart_json=json.dumps(chart_data),
                today=datetime.now().date()
            )

    except Exception:
        logger.exception("Error al cargar detalle del proveedor %s", id)
        flash("Error al cargar el detalle del proveedor.", "danger")
        return redirect(url_for("admin.admin_proveedores"))


@admin_bp.route('/admin/catalog/proveedor/cruzar-cuentas/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("PROVEEDORES-CRUCE-CUENTAS")
def admin_cruzar_cuentas_proveedor(id):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        monto_cruce_str = (request.form.get("monto_cruce") or "0").strip()
        observacion = (request.form.get("observacion") or "").strip()

        monto_dec, err_monto = _parse_non_negative_decimal(monto_cruce_str, "El monto a cruzar")
        if err_monto or monto_dec <= 0:
            flash("El monto a cruzar / compensar debe ser mayor a 0.", "warning")
            return redirect(url_for("admin.admin_detalle_proveedor", id=id))

        monto_cruce = float(monto_dec)

        from helpers.cruce_cuentas import procesar_compensacion_vinculada
        with get_db_cursor(commit=True) as cursor:
            res = procesar_compensacion_vinculada(
                cursor,
                id_proveedor=id,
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
        logger.exception("Error en cruce de cuentas proveedor %s", id)
        flash("Error al procesar el cruce de cuentas.", "danger")

    return redirect(url_for("admin.admin_detalle_proveedor", id=id))


@admin_bp.route('/catalog/proveedor/compra-detalle/<int:id_movimiento>', methods=['GET'])
@admin_bp.route('/admin/catalog/proveedor/compra-detalle/<int:id_movimiento>', methods=['GET'])
@admin_required
def admin_proveedor_compra_detalle(id_movimiento):
    """Endpoint AJAX para consultar el desglose de productos de una factura de compra"""
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    mi.ID_Movimiento,
                    mi.Fecha,
                    mi.N_Factura_Externa,
                    mi.Tipo_Compra,
                    mi.Observacion,
                    mi.Estado,
                    p.Nombre AS Proveedor,
                    p.RUC_CEDULA,
                    u.NombreUsuario AS Usuario_Registro
                FROM movimientos_inventario mi
                INNER JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE mi.ID_Movimiento = %s AND mi.ID_Empresa = %s
            """, (id_movimiento, id_empresa))

            compra = cursor.fetchone()
            if not compra:
                return jsonify({'success': False, 'error': 'Compra o factura no encontrada'}), 404

            if compra.get('Fecha'):
                try:
                    compra['Fecha_Str'] = compra['Fecha'].strftime('%d/%m/%Y')
                except Exception:
                    compra['Fecha_Str'] = str(compra['Fecha'])
            else:
                compra['Fecha_Str'] = 'N/A'

            cursor.execute("""
                SELECT
                    dmi.ID_Detalle_Movimiento,
                    p.ID_Producto,
                    p.Descripcion AS Producto,
                    p.COD_Producto,
                    dmi.Cantidad,
                    dmi.Costo_Unitario,
                    dmi.Subtotal
                FROM detalle_movimientos_inventario dmi
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                WHERE dmi.ID_Movimiento = %s
                ORDER BY dmi.ID_Detalle_Movimiento ASC
            """, (id_movimiento,))

            detalles = cursor.fetchall()

            total_calculado = sum(float(item['Subtotal'] or 0) for item in detalles)
            for item in detalles:
                item['Cantidad'] = float(item['Cantidad'] or 0)
                item['Costo_Unitario'] = float(item['Costo_Unitario'] or 0)
                item['Subtotal'] = float(item['Subtotal'] or 0)

            return jsonify({
                'success': True,
                'compra': compra,
                'detalles': detalles,
                'total_calculado': total_calculado
            })

    except Exception:
        logger.exception("Error al obtener detalle de compra %s", id_movimiento)
        return jsonify({'success': False, 'error': 'Error al obtener el detalle de compra'}), 500
