# -*- coding: utf-8 -*-
import logging
from decimal import Decimal
from flask import render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user, login_required
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)


def _obtener_tipo_movimiento_salida_anticipo(cursor):
    """Obtiene o crea un tipo de movimiento SALIDA válido para entregas de anticipos."""
    cursor.execute("""
        SELECT ID_TipoMovimiento
        FROM catalogo_movimientos
        WHERE UPPER(Descripcion) LIKE '%ANTICIPO%'
          AND UPPER(COALESCE(Adicion, '')) IN ('SALIDA', 'RESTA')
        ORDER BY ID_TipoMovimiento ASC
        LIMIT 1
    """)
    row = cursor.fetchone()
    if row:
        return int(row['ID_TipoMovimiento'])

    try:
        cursor.execute("""
            INSERT INTO catalogo_movimientos (Descripcion, Adicion, Letra)
            VALUES ('Salida por Anticipo', 'SALIDA', 'SA')
        """)
        return int(cursor.lastrowid)
    except Exception:
        logger.warning("No se pudo crear 'Salida por Anticipo' en catalogo_movimientos; usando respaldo de salida")
        cursor.execute("""
            SELECT ID_TipoMovimiento
            FROM catalogo_movimientos
            WHERE UPPER(COALESCE(Adicion, '')) IN ('SALIDA', 'RESTA')
               OR UPPER(COALESCE(Letra, '')) IN ('SA', 'AN', 'S')
            ORDER BY CASE WHEN ID_TipoMovimiento = 6 THEN 0 ELSE 1 END, ID_TipoMovimiento ASC
            LIMIT 1
        """)
        fallback = cursor.fetchone()
        if fallback:
            return int(fallback['ID_TipoMovimiento'])
        return 6


def _recalcular_resumen_anticipos_cliente(cursor, id_cliente, producto_anticipado=None):
    """Recalcula en clientes los acumulados reales a partir de sus anticipos activos."""
    cursor.execute("""
        SELECT
            COUNT(*) AS activos,
            COALESCE(SUM(Cantidad_Cajas), 0) AS limite_cajas,
            COALESCE(SUM(Cajas_Consumidas), 0) AS cajas_consumidas,
            COALESCE(SUM(GREATEST(0, Saldo_Restante)), 0) AS saldo_total
        FROM anticipos_clientes
        WHERE ID_Cliente = %s AND Estado = 'ACTIVO'
    """, (id_cliente,))
    resumen = cursor.fetchone() or {}

    tiene_activos = 1 if (resumen.get('activos') or 0) > 0 else 0
    limite_cajas = int(resumen.get('limite_cajas') or 0)
    cajas_consumidas = int(resumen.get('cajas_consumidas') or 0)
    saldo_total = float(resumen.get('saldo_total') or 0)

    if producto_anticipado is not None:
        cursor.execute("""
            UPDATE clientes
            SET Anticipo_Activo = %s,
                Limite_Anticipo_Cajas = %s,
                Cajas_Consumidas_Anticipo = %s,
                Saldo_Anticipos = %s,
                Producto_Anticipado = %s,
                Fecha_Ultimo_Movimiento = NOW()
            WHERE ID_Cliente = %s
        """, (tiene_activos, limite_cajas, cajas_consumidas, saldo_total,
              producto_anticipado, id_cliente))
    else:
        cursor.execute("""
            UPDATE clientes
            SET Anticipo_Activo = %s,
                Limite_Anticipo_Cajas = %s,
                Cajas_Consumidas_Anticipo = %s,
                Saldo_Anticipos = %s,
                Fecha_Ultimo_Movimiento = NOW()
            WHERE ID_Cliente = %s
        """, (tiene_activos, limite_cajas, cajas_consumidas, saldo_total, id_cliente))


def _parsear_entregas_formulario(sucursales, cantidades):
    """Valida y agrupa por sucursal las entregas enviadas desde el formulario."""
    if not sucursales or not cantidades or len(sucursales) != len(cantidades):
        return []

    sucursales_agrupadas = {}
    for sucursal_id, cantidad_str in zip(sucursales, cantidades):
        if not sucursal_id or not cantidad_str:
            continue
        try:
            sid = int(sucursal_id)
            cantidad = int(cantidad_str)
        except ValueError:
            continue
        if sid > 0 and cantidad > 0:
            sucursales_agrupadas[sid] = sucursales_agrupadas.get(sid, 0) + cantidad

    return [{'sucursal_id': sid, 'cantidad': cant} for sid, cant in sucursales_agrupadas.items()]


def _obtener_fecha_date(val):
    """Convierte un datetime, date o string YYYY-MM-DD a objeto date."""
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        try:
            return datetime.strptime(val[:10], '%Y-%m-%d').date()
        except ValueError:
            pass
    return datetime.now().date()


def _obtener_datos_empresa(cursor, id_empresa):
    """Obtiene los datos de la empresa actual con respaldo seguro."""
    cursor.execute("""
        SELECT ID_Empresa, Nombre_Empresa, RUC, Direccion, Telefono
        FROM empresa
        WHERE ID_Empresa = %s
        LIMIT 1
    """, (id_empresa,))
    empresa = cursor.fetchone()
    if not empresa:
        cursor.execute("""
            SELECT ID_Empresa, Nombre_Empresa, RUC, Direccion, Telefono
            FROM empresa
            LIMIT 1
        """)
        empresa = cursor.fetchone()
    return empresa


@admin_bp.route('/admin/ventas/anticipos/clientes-anticipos')
@admin_required
@bitacora_decorator("CLIENTES-ANTICIPOS")
def admin_clientes_anticipos():
    try:
        id_empresa = get_empresa_id()
        if not id_empresa:
            flash('No se encontró información de la empresa', 'danger')
            return redirect(url_for('admin.admin_dashboard'))

        with get_db_cursor(commit=False) as cursor:
            # Como anticipos_clientes no tiene ID_Empresa, se une con clientes
            cursor.execute("""
                SELECT 
                    a.ID_Anticipo,
                    a.Fecha_Anticipo as Fecha,
                    a.Monto_Pagado as Monto,
                    a.Saldo_Restante,
                    a.Cantidad_Cajas,
                    a.Cajas_Consumidas,
                    a.Estado,
                    a.Notas as Observacion,
                    c.Nombre as NombreCliente,
                    c.RUC_CEDULA as RUCCliente,
                    c.ID_Empresa,
                    c.Saldo_Anticipos,
                    c.Anticipo_Activo,
                    c.Limite_Anticipo_Cajas,
                    c.Cajas_Consumidas_Anticipo,
                    p.Descripcion as NombreProducto,
                    p.COD_Producto,
                    e.Nombre_Empresa,
                    DATEDIFF(NOW(), a.Fecha_Anticipo) as Dias_Transcurridos
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                LEFT JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Empresa = %s
                ORDER BY a.Fecha_Anticipo DESC, a.ID_Anticipo DESC
                LIMIT 100
            """, (id_empresa,))
            anticipos = cursor.fetchall()

            return render_template('admin/ventas/anticipos/clientes_anticipos.html',
                                   anticipos=anticipos)
    except Exception:
        logger.exception("Error obteniendo anticipos de clientes")
        flash('Error interno al obtener anticipos de clientes', 'danger')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/ventas/anticipos/nuevo', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CLIENTES-ANTICIPOS-NUEVO")
def admin_anticipo_nuevo():
    id_empresa = get_empresa_id()
    if not id_empresa:
        flash('No se encontró información de la empresa', 'danger')
        return redirect(url_for('admin.admin_dashboard'))

    if request.method == 'POST':
        try:
            id_cliente = request.form.get('id_cliente')
            id_producto = request.form.get('id_producto')
            fecha_vencimiento = request.form.get('fecha_vencimiento')
            notas = request.form.get('notas', '')
            precio_especial = request.form.get('precio_especial', '').strip()

            if not id_cliente or not id_producto:
                flash('Cliente y producto son requeridos', 'danger')
                return redirect(url_for('admin.admin_anticipo_nuevo'))

            try:
                cantidad_cajas = int(request.form.get('cantidad_cajas') or 0)
                monto_pagado = float(request.form.get('monto_pagado') or 0)
            except ValueError:
                flash('La cantidad de cajas y el monto pagado deben ser numéricos válidos', 'danger')
                return redirect(url_for('admin.admin_anticipo_nuevo'))

            if cantidad_cajas <= 0:
                flash('La cantidad de cajas debe ser mayor a 0', 'danger')
                return redirect(url_for('admin.admin_anticipo_nuevo'))

            if monto_pagado <= 0:
                flash('El monto pagado debe ser mayor a 0', 'danger')
                return redirect(url_for('admin.admin_anticipo_nuevo'))

            precio_unitario = 0.0
            if precio_especial:
                try:
                    precio_unitario = float(precio_especial)
                except ValueError:
                    flash('El precio especial debe ser un número válido', 'danger')
                    return redirect(url_for('admin.admin_anticipo_nuevo'))
                if precio_unitario <= 0:
                    flash('El precio especial por caja debe ser mayor a 0', 'danger')
                    return redirect(url_for('admin.admin_anticipo_nuevo'))
            else:
                precio_unitario = monto_pagado / cantidad_cajas

            if precio_unitario <= 0:
                flash('El precio por caja debe ser mayor a 0', 'danger')
                return redirect(url_for('admin.admin_anticipo_nuevo'))

            with get_db_cursor(commit=True) as cursor:
                # Verificar que el cliente pertenece a la empresa
                cursor.execute("""
                    SELECT ID_Cliente, Nombre, perfil_cliente, tipo_cliente, Anticipo_Activo
                    FROM clientes 
                    WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
                    FOR UPDATE
                """, (id_cliente, id_empresa))

                cliente = cursor.fetchone()
                if not cliente:
                    flash('Cliente no encontrado o no pertenece a su empresa', 'danger')
                    return redirect(url_for('admin.admin_anticipo_nuevo'))

                # Verificar que el producto pertenece a la empresa
                cursor.execute("""
                    SELECT 
                        p.ID_Producto,
                        p.Descripcion,
                        p.COD_Producto
                    FROM productos p
                    WHERE p.ID_Producto = %s AND p.ID_Empresa = %s AND p.Estado = 'activo'
                """, (id_producto, id_empresa))

                producto = cursor.fetchone()
                if not producto:
                    flash('Producto no encontrado o no pertenece a su empresa', 'danger')
                    return redirect(url_for('admin.admin_anticipo_nuevo'))

                saldo_restante = monto_pagado

                cursor.execute("""
                    INSERT INTO anticipos_clientes 
                    (ID_Cliente, ID_Producto, Cantidad_Cajas, Cajas_Consumidas, 
                     Monto_Pagado, Saldo_Restante, Precio_Unitario, Fecha_Anticipo, 
                     Fecha_Vencimiento, Estado, Notas)
                    VALUES (%s, %s, %s, 0, %s, %s, %s, NOW(), %s, 'ACTIVO', %s)
                """, (id_cliente, id_producto, cantidad_cajas, monto_pagado,
                      saldo_restante, precio_unitario, fecha_vencimiento or None, notas))

                id_anticipo = cursor.lastrowid

                # Registrar ingreso en caja cuando el pago es en efectivo (o por defecto efectivo)
                id_metodo_pago = request.form.get('id_metodo_pago') or request.form.get('metodo_pago')
                registrar_en_caja = True
                if id_metodo_pago:
                    cursor.execute(
                        "SELECT Nombre FROM metodos_pago WHERE ID_MetodoPago = %s",
                        (id_metodo_pago,)
                    )
                    mp_row = cursor.fetchone()
                    if mp_row:
                        mp_upper = (mp_row.get('Nombre') or '').upper()
                        registrar_en_caja = ('EFECTIVO' in mp_upper or 'CASH' in mp_upper or 'CONTADO' in mp_upper)

                if monto_pagado > 0 and registrar_en_caja:
                    desc_caja = (
                        f"Anticipo Cliente - {cliente['Nombre']} - "
                        f"Anticipo #{id_anticipo} ({cantidad_cajas} cajas de {producto['Descripcion']})"
                    )
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto,
                            ID_Usuario, Estado, Referencia_Documento
                        )
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, 'ACTIVO', %s)
                    """, (desc_caja, monto_pagado, current_user.id, f'ANTICIPO-{id_anticipo}'))

                _recalcular_resumen_anticipos_cliente(
                    cursor, id_cliente, producto_anticipado=id_producto
                )

                flash(f'💰 Precio establecido: C${precio_unitario:.2f} por caja', 'info')
                flash(f'✅ Anticipo registrado exitosamente. ID: {id_anticipo} - Precio por caja: C${precio_unitario:.2f}', 'success')
                return redirect(url_for('admin.admin_clientes_anticipos'))

        except Exception:
            logger.exception("Error registrando anticipo")
            flash('Error interno al registrar el anticipo', 'danger')
            return redirect(url_for('admin.admin_anticipo_nuevo'))

    # GET - Mostrar formulario
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Cliente, Nombre, RUC_CEDULA, perfil_cliente, tipo_cliente,
                       COALESCE(Saldo_Anticipos, 0) as Saldo_Anticipos, 
                       COALESCE(Limite_Anticipo_Cajas, 0) as Limite_Anticipo_Cajas
                FROM clientes 
                WHERE ID_Empresa = %s AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, (id_empresa,))
            clientes = cursor.fetchall()

            cursor.execute("""
                SELECT ID_Producto, Descripcion, COD_Producto, 
                       COALESCE(Precio_Mercado, 0) as Precio_Mercado, 
                       COALESCE(Precio_Mayorista, 0) as Precio_Mayorista, 
                       COALESCE(Precio_Ruta, 0) as Precio_Ruta
                FROM productos 
                WHERE ID_Empresa = %s AND Estado = 'activo'
                ORDER BY Descripcion
            """, (id_empresa,))
            productos = cursor.fetchall()

            return render_template('admin/ventas/anticipos/nuevo_anticipo.html',
                                   clientes=clientes, productos=productos)
    except Exception:
        logger.exception("Error cargando formulario de nuevo anticipo")
        flash('Error cargando el formulario', 'danger')
        return redirect(url_for('admin.admin_clientes_anticipos'))


@admin_bp.route('/admin/ventas/anticipos/detalle/<int:id_anticipo>')
@admin_required
@bitacora_decorator("CLIENTES-ANTICIPOS-DETALLE")
def admin_anticipo_detalle(id_anticipo):
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    a.*,
                    c.Nombre as NombreCliente,
                    c.RUC_CEDULA,
                    c.Telefono,
                    c.Direccion,
                    c.perfil_cliente,
                    c.Saldo_Anticipos as Cliente_Saldo_Anticipos,
                    c.Limite_Anticipo_Cajas,
                    c.Cajas_Consumidas_Anticipo,
                    p.Descripcion as NombreProducto,
                    p.COD_Producto,
                    CASE 
                        WHEN c.perfil_cliente = 'Mayorista' THEN p.Precio_Mayorista
                        WHEN c.perfil_cliente = 'Ruta' THEN p.Precio_Ruta
                        ELSE p.Precio_Mercado
                    END as Precio_Actual
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE a.ID_Anticipo = %s AND c.ID_Empresa = %s
            """, (id_anticipo, id_empresa))

            anticipo = cursor.fetchone()

            if not anticipo:
                flash('Anticipo no encontrado', 'danger')
                return redirect(url_for('admin.admin_clientes_anticipos'))

            cursor.execute("""
                SELECT 
                    e.ID_Entrega,
                    e.Cantidad_Cajas,
                    e.Total,
                    e.Fecha_Entrega,
                    DATE_FORMAT(e.Fecha_Entrega, '%d/%m/%Y %H:%i') as Fecha_Formato,
                    DATE_FORMAT(e.Fecha_Entrega, '%Y-%m-%d') as Fecha_Raw,
                    e.Notas,
                    s.Nombre_Sucursal,
                    u.NombreUsuario as Registrado_Por
                FROM entregas e
                INNER JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                LEFT JOIN usuarios u ON e.ID_Usuario = u.ID_Usuario
                WHERE e.ID_Anticipo = %s
                ORDER BY e.Fecha_Entrega DESC
            """, (id_anticipo,))
            entregas = cursor.fetchall()

            for e in entregas:
                if hasattr(e['Fecha_Entrega'], 'strftime'):
                    e['Fecha_Formato'] = e['Fecha_Entrega'].strftime('%d/%m/%Y %H:%M')
                    e['Fecha_Raw'] = e['Fecha_Entrega'].strftime('%Y-%m-%d')

            return render_template('admin/ventas/anticipos/detalle_anticipo.html',
                                   anticipo=anticipo,
                                   entregas=entregas)
    except Exception:
        logger.exception("Error obteniendo detalle del anticipo %s", id_anticipo)
        flash('Error al obtener el detalle del anticipo', 'danger')
        return redirect(url_for('admin.admin_clientes_anticipos'))


@admin_bp.route('/admin/ventas/anticipos/cancelar/<int:id_anticipo>', methods=['POST'])
@admin_required
@bitacora_decorator("CLIENTES-ANTICIPOS-CANCELAR")
def admin_anticipo_cancelar(id_anticipo):
    try:
        id_empresa = get_empresa_id()
        motivo = request.form.get('motivo', 'Cancelado por usuario')

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT a.ID_Cliente, a.Estado
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                WHERE a.ID_Anticipo = %s AND c.ID_Empresa = %s AND a.Estado = 'ACTIVO'
                FOR UPDATE
            """, (id_anticipo, id_empresa))

            anticipo = cursor.fetchone()

            if not anticipo:
                flash('Anticipo no encontrado o ya está cancelado/completado', 'danger')
                return redirect(url_for('admin.admin_clientes_anticipos'))

            cursor.execute("""
                UPDATE anticipos_clientes 
                SET Estado = 'CANCELADO', 
                    Notas = CONCAT(COALESCE(Notas, ''), '\n[', NOW(), '] Cancelado: ', %s)
                WHERE ID_Anticipo = %s
            """, (motivo, id_anticipo))

            _recalcular_resumen_anticipos_cliente(cursor, anticipo['ID_Cliente'])

            flash('Anticipo cancelado exitosamente', 'success')
            return redirect(url_for('admin.admin_clientes_anticipos'))

    except Exception:
        logger.exception("Error cancelando anticipo %s", id_anticipo)
        flash('Error al cancelar el anticipo', 'danger')
        return redirect(url_for('admin.admin_clientes_anticipos'))


@admin_bp.route('/admin/ventas/anticipos/entregas', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("CLIENTES-ANTICIPOS-ENTREGAS")
def admin_anticipo_entregas():
    """Visualizar y realizar entregas de productos con anticipos (múltiples sucursales)"""

    if request.method == 'POST':
        try:
            id_anticipo = request.form.get('id_anticipo')
            id_bodega = request.form.get('id_bodega')
            notas = request.form.get('notas', '')

            sucursales = request.form.getlist('sucursales[]')
            cantidades = request.form.getlist('cantidades[]')

            if not id_anticipo:
                flash('Por favor seleccione un anticipo', 'danger')
                return redirect(request.url)

            if not id_bodega:
                flash('Por favor seleccione una bodega', 'danger')
                return redirect(request.url)

            if not sucursales or not cantidades:
                flash('Debe agregar al menos una entrega', 'danger')
                return redirect(request.url)

            if len(sucursales) != len(cantidades):
                flash('Error en los datos de entregas', 'danger')
                return redirect(request.url)

            entregas_validas = _parsear_entregas_formulario(sucursales, cantidades)
            if not entregas_validas:
                flash('No hay entregas válidas para procesar', 'danger')
                return redirect(request.url)

            total_cajas = sum(e['cantidad'] for e in entregas_validas)
            id_usuario = current_user.id
            id_empresa = get_empresa_id()

            with get_db_cursor(commit=True) as cursor:
                # 1. Bloquear y validar anticipo y pertenencia a la empresa
                cursor.execute("""
                    SELECT 
                        a.ID_Anticipo, 
                        a.ID_Cliente, 
                        a.ID_Producto, 
                        a.Cantidad_Cajas as Anticipo_Total_Cajas,
                        a.Cajas_Consumidas as Anticipo_Cajas_Consumidas,
                        a.Precio_Unitario,
                        a.Monto_Pagado,
                        a.Saldo_Restante,
                        a.Estado,
                        p.Descripcion as Nombre_Producto,
                        c.Nombre as Nombre_Cliente,
                        c.Telefono,
                        c.ID_Empresa
                    FROM anticipos_clientes a
                    INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                    INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                    WHERE a.ID_Anticipo = %s AND c.ID_Empresa = %s
                    FOR UPDATE
                """, (id_anticipo, id_empresa))
                anticipo = cursor.fetchone()

                if not anticipo:
                    flash('Anticipo no encontrado para su empresa', 'danger')
                    return redirect(request.url)

                if anticipo['Estado'] != 'ACTIVO':
                    flash(f'El anticipo #{id_anticipo} ya está {anticipo["Estado"].lower()} y no permite más despachos', 'danger')
                    return redirect(request.url)

                # Validar límite de cajas disponibles del anticipo (evitar sobregiro sin pago/CxC)
                cajas_disponibles = int(anticipo['Anticipo_Total_Cajas'] or 0) - int(anticipo['Anticipo_Cajas_Consumidas'] or 0)
                if cajas_disponibles <= 0:
                    flash(f'El anticipo #{id_anticipo} ya no tiene cajas disponibles para despachar.', 'danger')
                    return redirect(request.url)
                if total_cajas > cajas_disponibles:
                    flash(
                        f'No se pueden entregar {total_cajas} caja(s): el anticipo #{id_anticipo} solo tiene {cajas_disponibles} caja(s) disponible(s).',
                        'danger'
                    )
                    return redirect(request.url)

                # 2. Verificar que la bodega existe, está activa y pertenece a la empresa
                cursor.execute("""
                    SELECT ID_Bodega, Nombre
                    FROM bodegas
                    WHERE ID_Bodega = %s AND ID_Empresa = %s AND LOWER(Estado) = 'activa'
                """, (id_bodega, id_empresa))
                bodega = cursor.fetchone()

                if not bodega:
                    flash('Bodega no encontrada, inactiva o no pertenece a su empresa', 'danger')
                    return redirect(request.url)

                # 3. Validar que todas las sucursales pertenezcan al cliente y estén activas
                sucursal_ids = [e['sucursal_id'] for e in entregas_validas]
                placeholders = ','.join(['%s'] * len(sucursal_ids))
                cursor.execute(f"""
                    SELECT ID_Sucursal
                    FROM sucursales
                    WHERE ID_Cliente = %s
                      AND Estado = 'ACTIVO'
                      AND ID_Sucursal IN ({placeholders})
                """, [anticipo['ID_Cliente']] + sucursal_ids)
                sucursales_permitidas = {row['ID_Sucursal'] for row in cursor.fetchall()}

                if len(sucursales_permitidas) != len(sucursal_ids):
                    flash('Una o más sucursales seleccionadas no pertenecen al cliente o están inactivas', 'danger')
                    return redirect(request.url)

                # 4. Bloquear y verificar inventario en bodega
                cursor.execute("""
                    SELECT Existencias
                    FROM inventario_bodega
                    WHERE ID_Bodega = %s AND ID_Producto = %s
                    FOR UPDATE
                """, (id_bodega, anticipo['ID_Producto']))
                inventario = cursor.fetchone()

                if not inventario:
                    flash(f'⚠️ El producto {anticipo["Nombre_Producto"]} no tiene inventario en la bodega {bodega["Nombre"]}', 'danger')
                    return redirect(request.url)

                existencias_actuales = float(inventario['Existencias'])

                if total_cajas > existencias_actuales:
                    flash(f'⚠️ Existencias insuficientes en bodega. Disponibles: {existencias_actuales} cajas, solicitadas: {total_cajas} cajas', 'danger')
                    return redirect(request.url)

                # 5. Calcular precio y total
                precio_unitario = float(anticipo['Precio_Unitario'])
                total_monto = total_cajas * precio_unitario

                # 6. REGISTRAR MOVIMIENTO DE INVENTARIO (SALIDA)
                id_tipo_movimiento = _obtener_tipo_movimiento_salida_anticipo(cursor)
                observacion_movimiento = (
                    f"Salida por anticipo - Cliente: {anticipo['Nombre_Cliente']} - "
                    f"Anticipo #{id_anticipo} - Bodega: {bodega['Nombre']} - "
                    f"Producto: {anticipo['Nombre_Producto']} - Total Cajas: {total_cajas}"
                )
                if notas:
                    observacion_movimiento += f" - Notas: {notas}"

                cursor.execute("""
                    INSERT INTO movimientos_inventario 
                    (ID_TipoMovimiento, Fecha, Observacion, ID_Empresa, ID_Bodega, 
                     ID_Usuario_Creacion, Fecha_Creacion, Estado)
                    VALUES (%s, CURDATE(), %s, %s, %s, %s, NOW(), 'Activa')
                """, (id_tipo_movimiento, observacion_movimiento,
                      anticipo['ID_Empresa'], id_bodega, id_usuario))

                id_movimiento = cursor.lastrowid

                # 7. REGISTRAR DETALLE DEL MOVIMIENTO DE INVENTARIO
                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario 
                    (ID_Movimiento, ID_Producto, Cantidad, Precio_Unitario, 
                     Subtotal, ID_Usuario_Creacion, Fecha_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s, NOW())
                """, (id_movimiento, anticipo['ID_Producto'], total_cajas,
                      precio_unitario, total_monto, id_usuario))

                # 8. REGISTRAR CADA ENTREGA POR SUCURSAL
                ids_entregas = []
                for entrega in entregas_validas:
                    monto_entrega = entrega['cantidad'] * precio_unitario
                    cursor.execute("""
                        INSERT INTO entregas 
                        (ID_Cliente, ID_Sucursal, ID_Producto, Cantidad_Cajas, 
                         Precio_Unitario, Total, Usa_Anticipo, ID_Anticipo, 
                         ID_Usuario, Notas, Fecha_Entrega)
                        VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, NOW())
                    """, (anticipo['ID_Cliente'], entrega['sucursal_id'], anticipo['ID_Producto'],
                          entrega['cantidad'], precio_unitario, monto_entrega,
                          id_anticipo, id_usuario, notas))

                    id_entrega = cursor.lastrowid
                    ids_entregas.append(id_entrega)

                    cursor.execute("""
                        INSERT INTO detalle_entregas 
                        (ID_Entrega, ID_Producto, Cantidad_Cajas, Precio_Unitario, 
                         Total, Usa_Anticipo, ID_Anticipo)
                        VALUES (%s, %s, %s, %s, %s, 1, %s)
                    """, (id_entrega, anticipo['ID_Producto'], entrega['cantidad'],
                          precio_unitario, monto_entrega, id_anticipo))

                # 9. ACTUALIZAR EL ANTICIPO
                nuevas_cajas_consumidas = int(anticipo['Anticipo_Cajas_Consumidas'] or 0) + total_cajas
                cajas_restantes = int(anticipo['Anticipo_Total_Cajas'] or 0) - nuevas_cajas_consumidas
                nuevo_estado = 'COMPLETADO' if cajas_restantes <= 0 else 'ACTIVO'
                nuevo_saldo_restante = 0.0 if cajas_restantes <= 0 else max(0.0, float(anticipo['Saldo_Restante']) - total_monto)

                cursor.execute("""
                    UPDATE anticipos_clientes 
                    SET Cajas_Consumidas = %s, 
                        Estado = %s,
                        Saldo_Restante = %s
                    WHERE ID_Anticipo = %s
                """, (nuevas_cajas_consumidas, nuevo_estado, nuevo_saldo_restante, id_anticipo))

                # 10. RECALCULAR DATOS DEL CLIENTE SIN DESCUADRAR OTROS ANTICIPOS
                _recalcular_resumen_anticipos_cliente(cursor, anticipo['ID_Cliente'])

                # 11. DESCONTAR INVENTARIO DE LA BODEGA ATÓMICAMENTE
                cursor.execute("""
                    UPDATE inventario_bodega 
                    SET Existencias = Existencias - %s
                    WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                """, (total_cajas, id_bodega, anticipo['ID_Producto'], total_cajas))
                if cursor.rowcount == 0:
                    raise ValueError(
                        f'Existencias insuficientes en bodega {bodega["Nombre"]} al descontar inventario.'
                    )

                ids_str = ','.join(map(str, ids_entregas))
                if cajas_restantes == 0:
                    flash('🎉 ¡Anticipo completado exactamente al 100%! Cajas pendientes: 0.', 'success')
                else:
                    flash(f'✅ {len(ids_entregas)} sucursal(es) despachada(s) exitosamente. Cajas restantes del convenio: {cajas_restantes}.', 'success')

                return redirect(url_for('admin.admin_anticipo_entregas',
                                        entrega_exitosa=1,
                                        id_anticipo=id_anticipo,
                                        ids=ids_str,
                                        completado=1 if cajas_restantes <= 0 else 0,
                                        cajas_despachadas=total_cajas,
                                        cajas_restantes=max(0, cajas_restantes),
                                        cliente=anticipo['Nombre_Cliente']))

        except ValueError as e:
            flash(f'Error en los datos: {str(e)}', 'danger')
            return redirect(request.url)
        except Exception:
            logger.exception("Error al registrar entrega de anticipo")
            flash('Error interno al registrar la entrega', 'danger')
            return redirect(request.url)

    # Método GET - Mostrar la página con datos
    try:
        empresa_id = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:

            # 1. Obtener anticipos activos disponibles para despacho de la empresa
            cursor.execute("""
                SELECT 
                    a.ID_Anticipo,
                    a.ID_Cliente,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono,
                    c.RUC_CEDULA,
                    c.perfil_cliente,
                    c.Saldo_Anticipos as Cliente_Saldo_Anticipos,
                    c.Cajas_Consumidas_Anticipo as Cliente_Cajas_Consumidas,
                    c.Anticipo_Activo,
                    c.Limite_Anticipo_Cajas,
                    a.ID_Producto,
                    p.Descripcion as Nombre_Producto,
                    p.COD_Producto,
                    a.Cantidad_Cajas as Total_Cajas_Anticipo,
                    a.Cajas_Consumidas as Cajas_Consumidas_Anticipo,
                    (a.Cantidad_Cajas - a.Cajas_Consumidas) as Cajas_Disponibles,
                    a.Precio_Unitario,
                    a.Monto_Pagado,
                    a.Saldo_Restante,
                    DATE_FORMAT(a.Fecha_Anticipo, '%d/%m/%Y') as Fecha_Anticipo_Formato,
                    DATE_FORMAT(a.Fecha_Vencimiento, '%d/%m/%Y') as Fecha_Vencimiento_Formato,
                    DATEDIFF(a.Fecha_Vencimiento, CURDATE()) as Dias_Vencimiento,
                    CASE 
                        WHEN a.Fecha_Vencimiento < NOW() AND a.Estado = 'ACTIVO' THEN 'VENCIDO'
                        WHEN a.Fecha_Vencimiento IS NOT NULL AND a.Fecha_Vencimiento < DATE_ADD(NOW(), INTERVAL 7 DAY) THEN 'PRÓXIMO_A_VENCER'
                        ELSE 'VIGENTE'
                    END as Estado_Vencimiento
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE c.ID_Empresa = %s AND a.Estado = 'ACTIVO'
                ORDER BY c.Nombre, a.Fecha_Anticipo DESC
            """, (empresa_id,))
            anticipos_disponibles = cursor.fetchall()

            # 2. Obtener sucursales de clientes con anticipos activos de la empresa
            cursor.execute("""
                SELECT DISTINCT s.ID_Sucursal, s.Nombre_Sucursal, s.Direccion, s.Encargado,
                       c.Nombre as Nombre_Cliente, c.ID_Cliente
                FROM sucursales s
                INNER JOIN clientes c ON s.ID_Cliente = c.ID_Cliente
                INNER JOIN anticipos_clientes a ON a.ID_Cliente = c.ID_Cliente
                WHERE c.ID_Empresa = %s
                  AND s.Estado = 'ACTIVO' 
                  AND c.Estado = 'ACTIVO'
                  AND a.Estado = 'ACTIVO'
                ORDER BY c.Nombre, s.Nombre_Sucursal
            """, (empresa_id,))
            sucursales = cursor.fetchall()

            # 3. Obtener bodegas activas de la empresa
            cursor.execute("""
                SELECT ID_Bodega, Nombre, Ubicacion, Estado
                FROM bodegas
                WHERE ID_Empresa = %s AND LOWER(Estado) = 'activa'
                ORDER BY Nombre
            """, (empresa_id,))
            bodegas = cursor.fetchall()

            if not bodegas:
                flash('⚠️ No hay bodegas activas configuradas para su empresa', 'warning')

            # 4. Obtener historial detallado de despachos de la empresa
            cursor.execute("""
                SELECT 
                    e.ID_Entrega,
                    DATE_FORMAT(e.Fecha_Entrega, '%d/%m/%Y') as Fecha_Dia,
                    DATE_FORMAT(e.Fecha_Entrega, '%Y-%m-%d') as Fecha_Raw,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono as Cliente_Telefono,
                    p.Descripcion as Nombre_Producto,
                    s.Nombre_Sucursal,
                    e.Cantidad_Cajas as Total_Cajas,
                    u.NombreUsuario as Usuario,
                    e.ID_Anticipo,
                    a.Cantidad_Cajas as Total_Cajas_Anticipo,
                    a.Cajas_Consumidas as Cajas_Consumidas_Anticipo,
                    COALESCE(a.Cantidad_Cajas - a.Cajas_Consumidas, 0) as Cajas_Pendientes,
                    CASE 
                        WHEN a.Cantidad_Cajas > 0 THEN ROUND((a.Cajas_Consumidas / a.Cantidad_Cajas) * 100, 0)
                        ELSE 100 
                    END as Porcentaje_Consumo,
                    a.Estado as Estado_Anticipo
                FROM entregas e
                INNER JOIN clientes c ON e.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON e.ID_Producto = p.ID_Producto
                INNER JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                LEFT JOIN anticipos_clientes a ON e.ID_Anticipo = a.ID_Anticipo
                LEFT JOIN usuarios u ON e.ID_Usuario = u.ID_Usuario
                WHERE e.Usa_Anticipo = 1 AND c.ID_Empresa = %s
                ORDER BY e.Fecha_Entrega DESC, e.ID_Entrega DESC
                LIMIT 30
            """, (empresa_id,))
            entregas_recientes = cursor.fetchall()

            for e in entregas_recientes:
                if isinstance(e.get('Fecha_Dia'), (datetime, date)):
                    e['Fecha_Dia'] = e['Fecha_Dia'].strftime('%d/%m/%Y')

            # 5. Estadísticas separadas para evitar multiplicación por JOIN
            cursor.execute("""
                SELECT 
                    COUNT(e.ID_Entrega) as Total_Entregas_Hoy,
                    COALESCE(SUM(e.Total), 0) as Monto_Total_Entregado_Hoy
                FROM entregas e
                INNER JOIN clientes c ON e.ID_Cliente = c.ID_Cliente
                WHERE e.Usa_Anticipo = 1
                  AND DATE(e.Fecha_Entrega) = CURDATE()
                  AND c.ID_Empresa = %s
            """, (empresa_id,))
            stats_hoy = cursor.fetchone() or {}

            cursor.execute("""
                SELECT 
                    COUNT(a.ID_Anticipo) as Anticipos_Activos,
                    COALESCE(SUM(GREATEST(0, a.Cantidad_Cajas - a.Cajas_Consumidas)), 0) as Cajas_Disponibles_Total,
                    COUNT(DISTINCT a.ID_Cliente) as Clientes_Con_Anticipos,
                    COALESCE(SUM(GREATEST(0, a.Saldo_Restante)), 0) as Saldo_Total_Anticipos
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                WHERE a.Estado = 'ACTIVO' AND c.ID_Empresa = %s
            """, (empresa_id,))
            stats_activos = cursor.fetchone() or {}

            estadisticas = {
                'Total_Entregas_Hoy': stats_hoy.get('Total_Entregas_Hoy', 0) or 0,
                'Monto_Total_Entregado_Hoy': stats_hoy.get('Monto_Total_Entregado_Hoy', 0) or 0,
                'Anticipos_Activos': stats_activos.get('Anticipos_Activos', 0) or 0,
                'Cajas_Disponibles_Total': stats_activos.get('Cajas_Disponibles_Total', 0) or 0,
                'Clientes_Con_Anticipos': stats_activos.get('Clientes_Con_Anticipos', 0) or 0,
                'Saldo_Total_Anticipos': stats_activos.get('Saldo_Total_Anticipos', 0) or 0,
            }

            # 6. Anticipos casi agotados de la empresa
            cursor.execute("""
                SELECT 
                    c.ID_Cliente,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono,
                    a.ID_Anticipo,
                    p.Descripcion as Nombre_Producto,
                    (a.Cantidad_Cajas - a.Cajas_Consumidas) as Cajas_Restantes,
                    a.Precio_Unitario,
                    a.Saldo_Restante,
                    c.perfil_cliente
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE c.ID_Empresa = %s
                  AND a.Estado = 'ACTIVO'
                  AND (a.Cantidad_Cajas - a.Cajas_Consumidas) <= 5
                  AND (a.Cantidad_Cajas - a.Cajas_Consumidas) > 0
                ORDER BY Cajas_Restantes ASC
                LIMIT 10
            """, (empresa_id,))
            anticipos_bajos = cursor.fetchall()

            return render_template('admin/ventas/anticipos/anticipos_entregas.html',
                                   anticipos=anticipos_disponibles,
                                   sucursales=sucursales,
                                   bodegas=bodegas,
                                   entregas=entregas_recientes,
                                   estadisticas=estadisticas,
                                   anticipos_bajos=anticipos_bajos)

    except Exception:
        logger.exception("Error al cargar los datos de entregas de anticipos")
        flash('Error al cargar los datos de entregas de anticipos', 'danger')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/ventas/anticipos/entregas/ticket/<int:id_anticipo>')
@admin_required
def ticket_entregas(id_anticipo):
    """Generar ticket o factura consolidada de entregas del anticipo (soporta entrega actual, filtro por fecha o consolidado completo)"""
    try:
        fecha_param = request.args.get('fecha')
        id_entrega_param = request.args.get('id_entrega')
        ids_param = request.args.get('ids', '').strip()
        filtro_param = request.args.get('filtro', '').strip().lower()
        sucursal_param = request.args.get('sucursal', '').strip()
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:

            cursor.execute("""
                SELECT 
                    a.ID_Anticipo,
                    a.ID_Cliente,
                    a.ID_Producto,
                    a.Cantidad_Cajas as Total_Cajas_Anticipo,
                    a.Cajas_Consumidas as Cajas_Consumidas,
                    a.Precio_Unitario,
                    a.Monto_Pagado,
                    a.Saldo_Restante,
                    a.Fecha_Anticipo,
                    a.Estado,
                    a.Notas as Anticipo_Notas,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono,
                    c.Direccion as Direccion_Cliente,
                    c.RUC_CEDULA,
                    c.perfil_cliente,
                    p.Descripcion as Nombre_Producto,
                    p.COD_Producto
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE a.ID_Anticipo = %s AND c.ID_Empresa = %s
            """, (id_anticipo, id_empresa))
            anticipo = cursor.fetchone()

            if not anticipo:
                flash('Anticipo no encontrado', 'danger')
                return redirect(url_for('admin.admin_anticipo_entregas'))

            cursor.execute("""
                SELECT 
                    e.ID_Entrega,
                    e.Cantidad_Cajas,
                    e.Precio_Unitario,
                    e.Total,
                    e.Fecha_Entrega,
                    e.Notas,
                    s.Nombre_Sucursal,
                    s.Direccion as Direccion_Sucursal,
                    u.NombreUsuario as Registrado_Por,
                    DATE_FORMAT(e.Fecha_Entrega, '%d/%m/%Y') as Fecha_Entrega_Formato,
                    DATE_FORMAT(e.Fecha_Entrega, '%H:%i') as Hora_Entrega
                FROM entregas e
                INNER JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                LEFT JOIN usuarios u ON e.ID_Usuario = u.ID_Usuario
                WHERE e.ID_Anticipo = %s
                ORDER BY e.Fecha_Entrega ASC, e.ID_Entrega ASC
            """, (id_anticipo,))
            todas_las_entregas = cursor.fetchall()

            if not todas_las_entregas:
                flash('No hay entregas registradas para este anticipo', 'warning')
                return redirect(url_for('admin.admin_anticipo_entregas'))

            for e in todas_las_entregas:
                if hasattr(e['Fecha_Entrega'], 'strftime'):
                    e['Fecha_Entrega_Formato'] = e['Fecha_Entrega'].strftime('%d/%m/%Y')
                    e['Hora_Entrega'] = e['Fecha_Entrega'].strftime('%H:%M')
                elif isinstance(e['Fecha_Entrega'], str) and len(e['Fecha_Entrega']) >= 10:
                    try:
                        fe_obj = datetime.strptime(e['Fecha_Entrega'][:10], '%Y-%m-%d')
                        e['Fecha_Entrega_Formato'] = fe_obj.strftime('%d/%m/%Y')
                    except ValueError:
                        pass

            precio_unitario = float(anticipo['Precio_Unitario'])
            todas_las_sucursales_nombres = sorted({e['Nombre_Sucursal'] for e in todas_las_entregas})

            max_fecha = max(_obtener_fecha_date(e['Fecha_Entrega']) for e in todas_las_entregas)
            entregas_ultimo_despacho = [
                e for e in todas_las_entregas
                if _obtener_fecha_date(e['Fecha_Entrega']) == max_fecha
            ]

            ultimas_map = {}
            for e in sorted(todas_las_entregas, key=lambda x: (x['Fecha_Entrega'], x['ID_Entrega'])):
                ultimas_map[e['Nombre_Sucursal']] = e
            entregas_ultimas_sucursales = sorted(
                ultimas_map.values(), key=lambda x: x['Fecha_Entrega'], reverse=True
            )

            hoy_date = datetime.now().date()
            entregas_hoy = [
                e for e in todas_las_entregas
                if _obtener_fecha_date(e['Fecha_Entrega']) == hoy_date
            ]

            entregas_seleccionadas = []
            titulo_rango = ""
            es_consolidado = False

            if sucursal_param:
                entregas_seleccionadas = [
                    e for e in todas_las_entregas if e['Nombre_Sucursal'] == sucursal_param
                ]
                titulo_rango = f"Entregas - {sucursal_param}"
            elif ids_param:
                ids_lista = [int(x.strip()) for x in ids_param.split(',') if x.strip().isdigit()]
                entregas_seleccionadas = [
                    e for e in todas_las_entregas if e['ID_Entrega'] in ids_lista
                ]
                if entregas_seleccionadas:
                    titulo_rango = "Despacho de Entrega Actual"

            if not entregas_seleccionadas and not sucursal_param and not ids_param:
                if id_entrega_param:
                    entregas_seleccionadas = [
                        e for e in todas_las_entregas if str(e['ID_Entrega']) == str(id_entrega_param)
                    ]
                    titulo_rango = f"Entrega #{id_entrega_param}"
                elif filtro_param in ['todas', 'consolidado', 'historial', 'all']:
                    entregas_seleccionadas = todas_las_entregas
                    titulo_rango = "Factura Consolidada - Historial Completo"
                    es_consolidado = True
                elif filtro_param in ['ultimas_sucursales', 'sucursales']:
                    entregas_seleccionadas = entregas_ultimas_sucursales
                    titulo_rango = "Último Despacho de Cada Sucursal"
                elif filtro_param == 'hoy':
                    entregas_seleccionadas = entregas_hoy
                    titulo_rango = f"Entregas de Hoy ({hoy_date.strftime('%d/%m/%Y')})"
                elif filtro_param in ['actual', 'ultimo', 'ultimo_despacho']:
                    entregas_seleccionadas = entregas_ultimo_despacho
                    titulo_rango = f"Último Despacho ({max_fecha.strftime('%d/%m/%Y')})"
                elif fecha_param and fecha_param.lower() not in ['todas', 'historial', 'all']:
                    fecha_filtro = fecha_param
                    if '/' in fecha_param:
                        partes = fecha_param.split('/')
                        if len(partes) == 3:
                            fecha_filtro = f"{partes[2]}-{partes[1]}-{partes[0]}"
                    entregas_seleccionadas = [
                        e for e in todas_las_entregas
                        if (hasattr(e['Fecha_Entrega'], 'strftime') and e['Fecha_Entrega'].strftime('%Y-%m-%d') == fecha_filtro)
                        or e['Fecha_Entrega_Formato'] == fecha_param
                    ]
                    try:
                        fecha_obj = datetime.strptime(fecha_filtro, '%Y-%m-%d')
                        titulo_rango = f"Entregas del {fecha_obj.strftime('%d/%m/%Y')}"
                    except ValueError:
                        titulo_rango = f"Entregas del {fecha_param}"
                else:
                    entregas_seleccionadas = entregas_ultimo_despacho
                    titulo_rango = f"Último Despacho ({max_fecha.strftime('%d/%m/%Y')})"

            entregas_por_fecha = {}
            for e in entregas_seleccionadas:
                fecha = e['Fecha_Entrega_Formato']
                entregas_por_fecha.setdefault(fecha, []).append(e)

            sucursales_consolidadas = {}
            for e in entregas_seleccionadas:
                nombre_sucursal = e['Nombre_Sucursal']
                fecha_date = _obtener_fecha_date(e['Fecha_Entrega'])
                if nombre_sucursal not in sucursales_consolidadas:
                    sucursales_consolidadas[nombre_sucursal] = {
                        'nombre': nombre_sucursal,
                        'total_cajas': 0,
                        'total_monto': 0.0,
                        'fechas_map': {},
                        'ultima_fecha': e['Fecha_Entrega_Formato']
                    }
                sucursales_consolidadas[nombre_sucursal]['total_cajas'] += e['Cantidad_Cajas']
                sucursales_consolidadas[nombre_sucursal]['total_monto'] += float(e['Cantidad_Cajas'] * precio_unitario)
                sucursales_consolidadas[nombre_sucursal]['fechas_map'][fecha_date] = e['Fecha_Entrega_Formato']
                sucursales_consolidadas[nombre_sucursal]['ultima_fecha'] = e['Fecha_Entrega_Formato']

            for data in sucursales_consolidadas.values():
                fechas_ordenadas = [v for _, v in sorted(data['fechas_map'].items(), key=lambda item: item[0])]
                data['fechas_str'] = ', '.join(fechas_ordenadas)
                del data['fechas_map']

            sucursales_consolidadas = sorted(sucursales_consolidadas.values(), key=lambda x: x['nombre'])

            total_cajas_rango = sum(e['Cantidad_Cajas'] for e in entregas_seleccionadas)
            total_monto_rango = total_cajas_rango * precio_unitario

            total_cajas_anticipo = anticipo['Total_Cajas_Anticipo']
            total_cajas_consumidas = anticipo['Cajas_Consumidas']
            cajas_pendientes_calculadas = total_cajas_anticipo - total_cajas_consumidas
            cajas_pendientes = max(0, cajas_pendientes_calculadas)
            cajas_sobregiro = abs(cajas_pendientes_calculadas) if cajas_pendientes_calculadas < 0 else 0
            saldo_restante_monto = max(0.0, float(anticipo['Saldo_Restante']))
            anticipo_completado = (cajas_pendientes_calculadas <= 0) or (anticipo['Estado'] == 'COMPLETADO')

            sucursales_historico = {}
            for e in todas_las_entregas:
                ns = e['Nombre_Sucursal']
                if ns not in sucursales_historico:
                    sucursales_historico[ns] = {'nombre': ns, 'total_cajas': 0, 'total_monto': 0.0}
                sucursales_historico[ns]['total_cajas'] += e['Cantidad_Cajas']
                sucursales_historico[ns]['total_monto'] += float(e['Cantidad_Cajas'] * precio_unitario)
            sucursales_historico = sorted(sucursales_historico.values(), key=lambda x: x['nombre'])

            bodega_nombre = None
            cursor.execute("""
                SELECT b.Nombre
                FROM movimientos_inventario m
                INNER JOIN bodegas b ON m.ID_Bodega = b.ID_Bodega
                WHERE m.ID_Empresa = %s
                  AND m.Observacion LIKE %s
                ORDER BY m.Fecha_Creacion DESC
                LIMIT 1
            """, (id_empresa, f'%Anticipo #{id_anticipo} -%'))
            bodega = cursor.fetchone()
            if bodega:
                bodega_nombre = bodega['Nombre']

            empresa = _obtener_datos_empresa(cursor, id_empresa)
            notas_entregas = ' | '.join([e['Notas'] for e in entregas_seleccionadas if e['Notas']]) if entregas_seleccionadas else None

            return render_template('admin/ventas/anticipos/ticket_entregas.html',
                                   anticipo=anticipo,
                                   entregas=entregas_seleccionadas,
                                   todas_las_entregas=todas_las_entregas,
                                   entregas_por_fecha=entregas_por_fecha,
                                   sucursales_consolidadas=sucursales_consolidadas,
                                   sucursales_historico=sucursales_historico,
                                   total_cajas_rango=total_cajas_rango,
                                   total_monto_rango=total_monto_rango,
                                   cajas_pendientes=cajas_pendientes,
                                   cajas_sobregiro=cajas_sobregiro,
                                   saldo_restante_monto=saldo_restante_monto,
                                   anticipo_completado=anticipo_completado,
                                   es_consolidado=es_consolidado,
                                   empresa=empresa,
                                   bodega_nombre=bodega_nombre,
                                   notas_entregas=notas_entregas,
                                   titulo_rango=titulo_rango,
                                   mostrar_detalle=True if (len(entregas_por_fecha) > 1 or es_consolidado) else False,
                                   ids_param=ids_param,
                                   filtro_param=filtro_param,
                                   todas_las_sucursales_nombres=todas_las_sucursales_nombres,
                                   sucursal_param=sucursal_param,
                                   fecha_actual=datetime.now())

    except Exception:
        logger.exception("Error al generar ticket de entregas para anticipo %s", id_anticipo)
        flash('Error al generar ticket de entregas', 'danger')
        return redirect(url_for('admin.admin_anticipo_entregas'))


@admin_bp.route('/ventas/anticipos/proforma')
@admin_required
def proforma_anticipos_lista():
    """Lista de anticipos disponibles para ver proforma"""
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    a.ID_Anticipo,
                    a.Cantidad_Cajas as Total_Cajas,
                    a.Cajas_Consumidas,
                    (a.Cantidad_Cajas - a.Cajas_Consumidas) as Cajas_Pendientes,
                    a.Fecha_Anticipo,
                    a.Estado,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono,
                    p.Descripcion as Nombre_Producto,
                    DATE_FORMAT(a.Fecha_Anticipo, '%d/%m/%Y') as Fecha_Formato
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE c.ID_Empresa = %s
                ORDER BY a.Fecha_Anticipo DESC
            """, (id_empresa,))
            anticipos = cursor.fetchall()

            return render_template('admin/ventas/anticipos/proforma_lista.html',
                                   anticipos=anticipos,
                                   fecha_actual=datetime.now())

    except Exception:
        logger.exception("Error al cargar lista de proformas de anticipos")
        flash('Error al cargar anticipos', 'danger')
        return redirect(url_for('admin.admin_anticipo_entregas'))


@admin_bp.route('/ventas/anticipos/proforma/api/<int:id_anticipo>')
@admin_required
def proforma_anticipo_api(id_anticipo):
    """API para obtener datos de la proforma en formato JSON"""
    try:
        filtro = request.args.get('filtro', 'todas')
        fecha_inicio = request.args.get('fecha_inicio')
        fecha_fin = request.args.get('fecha_fin')
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:

            cursor.execute("""
                SELECT 
                    a.ID_Anticipo,
                    a.ID_Cliente,
                    a.ID_Producto,
                    a.Cantidad_Cajas as Total_Cajas_Anticipo,
                    a.Cajas_Consumidas as Cajas_Consumidas,
                    a.Precio_Unitario,
                    a.Monto_Pagado,
                    a.Saldo_Restante,
                    a.Fecha_Anticipo,
                    a.Notas as Anticipo_Notas,
                    c.Nombre as Nombre_Cliente,
                    c.Telefono,
                    c.Direccion as Direccion_Cliente,
                    c.RUC_CEDULA,
                    c.perfil_cliente,
                    p.Descripcion as Nombre_Producto,
                    p.COD_Producto
                FROM anticipos_clientes a
                INNER JOIN clientes c ON a.ID_Cliente = c.ID_Cliente
                INNER JOIN productos p ON a.ID_Producto = p.ID_Producto
                WHERE a.ID_Anticipo = %s AND c.ID_Empresa = %s
            """, (id_anticipo, id_empresa))
            anticipo = cursor.fetchone()

            if not anticipo:
                return jsonify({'error': 'Anticipo no encontrado'}), 404

            hoy = datetime.now().date()
            if filtro == 'hoy':
                fecha_inicio = hoy.strftime('%Y-%m-%d')
                fecha_fin = hoy.strftime('%Y-%m-%d')
                titulo_rango = f"Hoy - {hoy.strftime('%d/%m/%Y')}"
            elif filtro == 'rango' and fecha_inicio and fecha_fin:
                try:
                    fecha_inicio_obj = datetime.strptime(fecha_inicio, '%Y-%m-%d')
                    fecha_fin_obj = datetime.strptime(fecha_fin, '%Y-%m-%d')
                    titulo_rango = f"Del {fecha_inicio_obj.strftime('%d/%m/%Y')} al {fecha_fin_obj.strftime('%d/%m/%Y')}"
                except ValueError:
                    return jsonify({'success': False, 'error': 'Formato de fecha inválido (use YYYY-MM-DD)'}), 400
            else:
                fecha_inicio = None
                fecha_fin = None
                titulo_rango = "Historial Completo"

            if fecha_inicio and fecha_fin:
                cursor.execute("""
                    SELECT 
                        e.ID_Entrega,
                        e.Cantidad_Cajas,
                        e.Fecha_Entrega,
                        e.Notas,
                        s.Nombre_Sucursal,
                        s.Direccion as Direccion_Sucursal,
                        u.NombreUsuario as Registrado_Por,
                        DATE_FORMAT(e.Fecha_Entrega, '%d/%m/%Y') as Fecha_Formato,
                        DATE_FORMAT(e.Fecha_Entrega, '%H:%i') as Hora_Entrega
                    FROM entregas e
                    INNER JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                    LEFT JOIN usuarios u ON e.ID_Usuario = u.ID_Usuario
                    WHERE e.ID_Anticipo = %s 
                      AND DATE(e.Fecha_Entrega) >= %s 
                      AND DATE(e.Fecha_Entrega) <= %s
                    ORDER BY e.Fecha_Entrega ASC
                """, (id_anticipo, fecha_inicio, fecha_fin))
            else:
                cursor.execute("""
                    SELECT 
                        e.ID_Entrega,
                        e.Cantidad_Cajas,
                        e.Fecha_Entrega,
                        e.Notas,
                        s.Nombre_Sucursal,
                        s.Direccion as Direccion_Sucursal,
                        u.NombreUsuario as Registrado_Por,
                        DATE_FORMAT(e.Fecha_Entrega, '%d/%m/%Y') as Fecha_Formato,
                        DATE_FORMAT(e.Fecha_Entrega, '%H:%i') as Hora_Entrega
                    FROM entregas e
                    INNER JOIN sucursales s ON e.ID_Sucursal = s.ID_Sucursal
                    LEFT JOIN usuarios u ON e.ID_Usuario = u.ID_Usuario
                    WHERE e.ID_Anticipo = %s
                    ORDER BY e.Fecha_Entrega ASC
                """, (id_anticipo,))

            entregas = cursor.fetchall()

            for e in entregas:
                if hasattr(e['Fecha_Entrega'], 'strftime'):
                    e['Fecha_Formato'] = e['Fecha_Entrega'].strftime('%d/%m/%Y')
                    e['Hora_Entrega'] = e['Fecha_Entrega'].strftime('%H:%M')

            total_cajas_entregadas = sum(e['Cantidad_Cajas'] for e in entregas) if entregas else 0
            cajas_pendientes = anticipo['Total_Cajas_Anticipo'] - anticipo['Cajas_Consumidas']

            sucursales_consolidadas = {}
            for e in entregas:
                nombre = e['Nombre_Sucursal']
                sucursales_consolidadas[nombre] = sucursales_consolidadas.get(nombre, 0) + e['Cantidad_Cajas']

            sucursales_lista = [{'nombre': k, 'total': v} for k, v in sucursales_consolidadas.items()]
            sucursales_lista.sort(key=lambda x: x['nombre'])

            porcentaje_avance = (
                (anticipo['Cajas_Consumidas'] / anticipo['Total_Cajas_Anticipo'] * 100)
                if anticipo['Total_Cajas_Anticipo'] > 0 else 0
            )

            empresa = _obtener_datos_empresa(cursor, id_empresa)

            return jsonify({
                'success': True,
                'anticipo': {
                    'id': anticipo['ID_Anticipo'],
                    'cliente': anticipo['Nombre_Cliente'],
                    'ruc': anticipo['RUC_CEDULA'] or 'No registra',
                    'telefono': anticipo['Telefono'] or 'No registra',
                    'direccion': anticipo['Direccion_Cliente'] or 'No registra',
                    'perfil': anticipo['perfil_cliente'],
                    'producto': anticipo['Nombre_Producto'],
                    'codigo': anticipo['COD_Producto'] or 'N/A',
                    'total_contratado': anticipo['Total_Cajas_Anticipo'],
                    'total_entregado': anticipo['Cajas_Consumidas'],
                    'fecha_anticipo': anticipo['Fecha_Anticipo'].strftime('%d/%m/%Y') if anticipo['Fecha_Anticipo'] else 'N/A',
                    'pendiente': cajas_pendientes,
                    'porcentaje': round(porcentaje_avance, 1)
                },
                'entregas': [{
                    'fecha': e['Fecha_Formato'],
                    'hora': e['Hora_Entrega'],
                    'sucursal': e['Nombre_Sucursal'],
                    'direccion': e['Direccion_Sucursal'] or '-',
                    'cantidad': e['Cantidad_Cajas'],
                    'registrado_por': e['Registrado_Por'] or 'Sistema',
                    'notas': e['Notas'] or '-'
                } for e in entregas],
                'sucursales_consolidadas': sucursales_lista,
                'total_cajas': total_cajas_entregadas,
                'total_entregas': len(entregas),
                'titulo_rango': titulo_rango,
                'empresa': {
                    'nombre': empresa['Nombre_Empresa'] if empresa else 'SISTEMA DE VENTAS',
                    'ruc': empresa['RUC'] if empresa else '000-000-000',
                    'direccion': empresa['Direccion'] if empresa else '',
                    'telefono': empresa['Telefono'] if empresa else ''
                },
                'fecha_actual': datetime.now().strftime('%d/%m/%Y %H:%M:%S')
            })

    except Exception:
        logger.exception("Error en proforma_anticipo_api para anticipo %s", id_anticipo)
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500
