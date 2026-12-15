# -*- coding: utf-8 -*-
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import logging
from flask import render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator, registrar_bitacora
from helpers.notificaciones_pedidos import obtener_notificaciones_pedidos_pendientes
from helpers.webpush_service import (
    WEBPUSH_DISPONIBLE,
    obtener_llaves_vapid,
    guardar_suscripcion_push,
    eliminar_suscripcion_push,
    enviar_push_nuevo_pedido_async,
    enviar_push_a_suscripcion,
)
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)


def _parse_positive_decimal(value):
    """Convierte un valor a Decimal estrictamente positivo y finito; devuelve None si es inválido."""
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec <= 0:
        return None
    return dec


def _parse_non_negative_decimal(value, default=Decimal('0')):
    """Convierte un valor opcional a Decimal >= 0 y finito; devuelve None si es inválido o negativo."""
    if value is None or (isinstance(value, str) and value.strip() == ''):
        return default
    if isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def _obtener_stock_producto_empresa(cursor, id_producto, id_empresa):
    """Obtiene el stock total disponible de un producto en bodegas activas de la empresa."""
    cursor.execute("""
        SELECT COALESCE(SUM(ib.Existencias), 0) AS Stock_Total
        FROM inventario_bodega ib
        INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
        WHERE ib.ID_Producto = %s
          AND b.ID_Empresa = %s
          AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
    """, (id_producto, id_empresa))
    row = cursor.fetchone()
    return Decimal(str(row['Stock_Total'])) if row and row.get('Stock_Total') is not None else Decimal('0')


def _obtener_costo_compra_unitario(cursor, id_producto, id_empresa):
    """Obtiene el último Costo_Unitario > 0 de una compra/entrada activa para el producto y empresa."""
    cursor.execute("""
        SELECT dmi.Costo_Unitario
        FROM detalle_movimientos_inventario dmi
        INNER JOIN movimientos_inventario mi ON dmi.ID_Movimiento = mi.ID_Movimiento
        INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
        WHERE dmi.ID_Producto = %s
          AND dmi.Costo_Unitario > 0
          AND (cm.Letra = 'E' OR LOWER(cm.Descripcion) LIKE '%%entrada%%' OR LOWER(cm.Descripcion) LIKE '%%compra%%')
          AND mi.Estado = 'Activa'
          AND mi.ID_Empresa = %s
        ORDER BY mi.Fecha DESC, dmi.ID_Detalle_Movimiento DESC
        LIMIT 1
    """, (id_producto, id_empresa))
    row = cursor.fetchone()
    if row and row.get('Costo_Unitario') is not None:
        return Decimal(str(row['Costo_Unitario']))
    return Decimal('0')


@admin_bp.route('/admin/ventas/nuevo-pedido')
@admin_required
@bitacora_decorator("NUEVO_PEDIDO")
def nuevo_pedido():
    """
    Formulario para crear un nuevo pedido individual
    Los precios se muestran según el perfil del cliente seleccionado
    """
    try:
        id_empresa = get_empresa_id()
        cliente_id = request.args.get('cliente')

        with get_db_cursor(commit=False) as cursor:
            # Obtener clientes activos de la empresa con su perfil
            sql_clientes = """
            SELECT
                ID_Cliente,
                Nombre,
                Telefono,
                Direccion,
                RUC_CEDULA,
                tipo_cliente,
                perfil_cliente,
                ID_Ruta
            FROM clientes
            WHERE Estado = 'ACTIVO' AND ID_Empresa = %s
            ORDER BY Nombre
            """
            cursor.execute(sql_clientes, (id_empresa,))
            clientes = cursor.fetchall()

            # Obtener empresa del usuario autenticado
            sql_empresas = "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE ID_Empresa = %s ORDER BY Nombre_Empresa"
            cursor.execute(sql_empresas, (id_empresa,))
            empresas = cursor.fetchall()

            # Obtener perfiles disponibles para mostrar en el selector si es necesario
            perfiles = ['Ruta', 'Mayorista', 'Mercado', 'Especial']

            # Si se pasa un cliente específico, buscarlo en memoria sin repetir consulta a BD
            cliente_seleccionado = None
            if cliente_id:
                try:
                    cliente_id_int = int(cliente_id)
                    cliente_seleccionado = next(
                        (c for c in clientes if int(c['ID_Cliente']) == cliente_id_int),
                        None
                    )
                except (ValueError, TypeError):
                    cliente_seleccionado = None

            # Definir opciones de prioridad
            prioridades = ['Urgente', 'Normal', 'Bajo']

            return render_template('admin/ventas/pedidos/nuevo_pedido.html',
                                 clientes=clientes,
                                 empresas=empresas,
                                 cliente_seleccionado=cliente_seleccionado,
                                 prioridades=prioridades,
                                 perfiles=perfiles,
                                 now=datetime.now().date())

    except Exception:
        logger.exception("Error al cargar formulario de pedido")
        flash("Error al cargar formulario de pedido", "danger")
        return redirect(url_for('admin.admin_pedidos_venta'))


@admin_bp.route('/admin/ventas/crear-pedido', methods=['POST'])
@admin_required
@bitacora_decorator("CREAR_PEDIDO")
def crear_pedido():
    """
    Crear un nuevo pedido individual
    Aplica el precio según el perfil_cliente del cliente:
    - perfil_cliente = 'Ruta' → Precio_Ruta
    - perfil_cliente = 'Mayorista' → Precio_Mayorista
    - perfil_cliente = 'Mercado' → Precio_Mercado
    - perfil_cliente = 'Especial' → Precio_Mercado (por defecto)
    """
    try:
        data = request.get_json(silent=True) or {}
        user = current_user.id
        id_empresa = get_empresa_id()

        # Validar datos requeridos
        if not data.get('cliente_id'):
            return jsonify({'success': False, 'message': 'Se requiere un cliente'}), 400

        productos_raw = data.get('productos')
        if not isinstance(productos_raw, list) or len(productos_raw) == 0:
            return jsonify({'success': False, 'message': 'Se requiere al menos un producto'}), 400

        try:
            cliente_id = int(data['cliente_id'])
        except (ValueError, TypeError):
            return jsonify({'success': False, 'message': 'Identificador de cliente inválido'}), 400

        fecha_raw = (data.get('fecha') or '').strip()
        if not fecha_raw:
            return jsonify({'success': False, 'message': 'La fecha del pedido es requerida'}), 400
        try:
            fecha = datetime.strptime(fecha_raw, '%Y-%m-%d').strftime('%Y-%m-%d')
        except (ValueError, TypeError):
            return jsonify({'success': False, 'message': 'La fecha del pedido no tiene un formato válido (YYYY-MM-DD)'}), 400

        tipo_entrega = (data.get('tipo_entrega') or 'Retiro en local').strip()
        if tipo_entrega not in ('Retiro en local', 'Entrega a domicilio'):
            tipo_entrega = 'Retiro en local'

        prioridad = (data.get('prioridad') or 'Normal').strip()
        if prioridad not in ('Urgente', 'Normal', 'Bajo'):
            prioridad = 'Normal'

        observacion = (data.get('observacion') or '').strip()

        # Validar formato, cantidades > 0 y precios de TODAS las líneas antes de cualquier INSERT
        lineas_parseadas = []
        totales_por_producto = defaultdict(Decimal)
        nombres_por_producto = {}

        for producto in productos_raw:
            if not isinstance(producto, dict):
                return jsonify({'success': False, 'message': 'Formato de producto inválido'}), 400
            try:
                prod_id = int(producto['id'])
            except (KeyError, ValueError, TypeError):
                return jsonify({'success': False, 'message': 'Identificador de producto inválido'}), 400

            nombre_prod = producto.get('nombre') or f'ID {prod_id}'
            cantidad = _parse_positive_decimal(producto.get('cantidad'))
            if cantidad is None:
                return jsonify({
                    'success': False,
                    'message': f"La cantidad para {nombre_prod} debe ser un número mayor a 0"
                }), 400

            precio_enviado = _parse_non_negative_decimal(producto.get('precio'), default=Decimal('0'))
            if precio_enviado is None:
                return jsonify({
                    'success': False,
                    'message': f"El precio indicado para {nombre_prod} es inválido"
                }), 400

            totales_por_producto[prod_id] += cantidad
            nombres_por_producto[prod_id] = nombre_prod
            lineas_parseadas.append({
                'id': prod_id,
                'nombre': nombre_prod,
                'cantidad': cantidad,
                'precio_enviado': precio_enviado
            })

        with get_db_cursor(commit=True) as cursor:
            # Verificar que el cliente existe, está activo y pertenece a la empresa
            sql_cliente = """
            SELECT
                ID_Cliente,
                Nombre,
                tipo_cliente,
                perfil_cliente
            FROM clientes
            WHERE ID_Cliente = %s AND Estado = 'ACTIVO' AND ID_Empresa = %s
            """
            cursor.execute(sql_cliente, (cliente_id, id_empresa))
            cliente = cursor.fetchone()

            if not cliente:
                return jsonify({'success': False, 'message': 'Cliente no encontrado o inactivo'}), 400

            perfil_cliente = cliente['perfil_cliente']  # 'Ruta', 'Mayorista', 'Mercado', 'Especial'

            # Verificar que la empresa del usuario existe
            cursor.execute("SELECT ID_Empresa FROM empresa WHERE ID_Empresa = %s", (id_empresa,))
            if not cursor.fetchone():
                return jsonify({'success': False, 'message': 'Empresa no encontrada'}), 400

            # Validar TODOS los productos y stock agregado en UNA SOLA consulta (elimina N+1)
            prod_ids_unicos = sorted(totales_por_producto.keys())
            placeholders_prod = ','.join(['%s'] * len(prod_ids_unicos))
            cursor.execute(f"""
                SELECT
                    p.ID_Producto,
                    p.Descripcion,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    COALESCE(SUM(CASE
                        WHEN b.ID_Empresa = %s AND LOWER(b.Estado) = 'activa' THEN ib.Existencias
                        ELSE 0
                    END), 0) AS Stock_Total
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                WHERE p.ID_Producto IN ({placeholders_prod})
                  AND LOWER(p.Estado) = 'activo'
                  AND p.ID_Empresa = %s
                GROUP BY p.ID_Producto, p.Descripcion, p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta
            """, (id_empresa, *prod_ids_unicos, id_empresa))

            productos_info_map = {int(row['ID_Producto']): row for row in (cursor.fetchall() or [])}

            for prod_id, cantidad_agregada in totales_por_producto.items():
                producto_info = productos_info_map.get(prod_id)
                if not producto_info:
                    return jsonify({
                        'success': False,
                        'message': f"Producto {nombres_por_producto[prod_id]} no encontrado o inactivo"
                    }), 400

                stock_total = Decimal(str(producto_info['Stock_Total'] or 0))
                if stock_total < cantidad_agregada:
                    return jsonify({
                        'success': False,
                        'message': f"No hay disponibilidad suficiente para {producto_info['Descripcion']} con la cantidad solicitada ({float(cantidad_agregada):g})."
                    }), 400

            # Validar y calcular precios y subtotales para todas las líneas antes del INSERT
            detalles_validados = []
            productos_precio_personalizado = []
            for linea in lineas_parseadas:
                producto_info = productos_info_map[linea['id']]
                if perfil_cliente == 'Ruta':
                    precio_catalogo = Decimal(str(producto_info['Precio_Ruta'] or 0))
                elif perfil_cliente == 'Mayorista':
                    precio_catalogo = Decimal(str(producto_info['Precio_Mayorista'] or 0))
                else:
                    precio_catalogo = Decimal(str(producto_info['Precio_Mercado'] or 0))

                if linea['precio_enviado'] > 0:
                    precio_unitario = linea['precio_enviado']
                else:
                    precio_unitario = precio_catalogo

                if precio_unitario <= 0:
                    return jsonify({
                        'success': False,
                        'message': f"El producto {producto_info['Descripcion']} no tiene precio válido para el perfil {perfil_cliente}"
                    }), 400

                if abs(precio_unitario - precio_catalogo) >= Decimal('0.01'):
                    productos_precio_personalizado.append(producto_info['Descripcion'])

                detalles_validados.append({
                    'id': linea['id'],
                    'precio_unitario': precio_unitario,
                    'cantidad': linea['cantidad'],
                    'subtotal': precio_unitario * linea['cantidad']
                })

            # Todas las validaciones superadas: crear cabecera y detalles atómicamente
            sql_pedido = """
            INSERT INTO pedidos (
                Fecha, ID_Cliente, ID_Empresa, ID_Usuario_Creacion,
                Estado, Observacion, Tipo_Entrega, Prioridad
            )
            VALUES (%s, %s, %s, %s, 'Pendiente', %s, %s, %s)
            """
            cursor.execute(sql_pedido, (
                fecha,
                cliente_id,
                id_empresa,
                user,
                observacion,
                tipo_entrega,
                prioridad
            ))
            pedido_id = cursor.lastrowid

            sql_detalle = """
            INSERT INTO detalle_pedidos (
                ID_Pedido, ID_Producto, Precio_Unitario,
                Cantidad, Subtotal
            )
            VALUES (%s, %s, %s, %s, %s)
            """
            cursor.executemany(sql_detalle, [
                (pedido_id, det['id'], det['precio_unitario'], det['cantidad'], det['subtotal'])
                for det in detalles_validados
            ])

            redirect_url = url_for('admin.ver_pedido', id_pedido=pedido_id)
            cliente_nombre = cliente.get('Nombre') or f'Cliente #{cliente_id}'
            tiene_precio_personalizado = len(productos_precio_personalizado) > 0

            if tiene_precio_personalizado:
                try:
                    registrar_bitacora(
                        id_usuario=user,
                        modulo='PEDIDOS_PRECIO_PERSONALIZADO',
                        accion=f"Pedido #{pedido_id} ({cliente_nombre}): {len(productos_precio_personalizado)} prod. con precio personalizado"
                    )
                except Exception:
                    logger.warning("No se pudo registrar alerta de precio personalizado en bitácora para pedido %s", pedido_id)

            try:
                enviar_push_nuevo_pedido_async(
                    id_empresa=id_empresa,
                    id_pedido=pedido_id,
                    cliente=cliente_nombre,
                    total_productos=len(detalles_validados),
                    tiene_precio_personalizado=tiene_precio_personalizado,
                    url=redirect_url,
                )
            except Exception:
                logger.warning("No se pudo disparar Web Push para pedido %s", pedido_id)

            return jsonify({
                'success': True,
                'message': 'Pedido creado exitosamente',
                'pedido_id': pedido_id,
                'redirect_url': redirect_url,
                'perfil_cliente': perfil_cliente,
                'cliente_nombre': cliente_nombre,
                'total_productos': len(detalles_validados),
                'tiene_precio_personalizado': tiene_precio_personalizado,
                'productos_precio_personalizado': len(productos_precio_personalizado)
            })

    except Exception:
        logger.exception("Error al crear pedido")
        return jsonify({'success': False, 'message': 'Error interno al crear el pedido'}), 500


@admin_bp.route('/admin/ventas/editar-pedido/<int:id_pedido>', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("EDITAR_PEDIDO")
def editar_pedido(id_pedido):
    """
    Formulario y procesamiento para editar un pedido en estado Pendiente
    Permite modificar productos, cantidades, precios pactados, prioridad, fecha y observaciones.
    """
    try:
        id_empresa = get_empresa_id()

        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            user = current_user.id

            productos_raw = data.get('productos')
            if not isinstance(productos_raw, list) or len(productos_raw) == 0:
                return jsonify({'success': False, 'message': 'Se requiere al menos un producto en el pedido'}), 400

            fecha = data.get('fecha')
            tipo_entrega = data.get('tipo_entrega', 'Retiro en local')
            prioridad = data.get('prioridad', 'Normal')
            observacion = data.get('observacion', '')

            # Parsear y validar cantidades antes de escribir
            lineas_parseadas = []
            totales_por_producto = defaultdict(Decimal)
            nombres_por_producto = {}

            for item in productos_raw:
                if not isinstance(item, dict):
                    return jsonify({'success': False, 'message': 'Formato de producto inválido'}), 400
                try:
                    prod_id = int(item['id'])
                except (KeyError, ValueError, TypeError):
                    return jsonify({'success': False, 'message': 'Identificador de producto inválido'}), 400

                nombre_prod = item.get('nombre') or f'ID {prod_id}'
                cant = _parse_positive_decimal(item.get('cantidad'))
                if cant is None:
                    return jsonify({'success': False, 'message': 'La cantidad de cada producto debe ser mayor a 0'}), 400

                precio_enviado = _parse_non_negative_decimal(item.get('precio'), default=Decimal('0'))
                if precio_enviado is None:
                    return jsonify({'success': False, 'message': f"El precio indicado para {nombre_prod} es inválido"}), 400

                totales_por_producto[prod_id] += cant
                nombres_por_producto[prod_id] = nombre_prod
                lineas_parseadas.append({
                    'id': prod_id,
                    'nombre': nombre_prod,
                    'cantidad': cant,
                    'precio_enviado': precio_enviado
                })

            with get_db_cursor(commit=True) as cursor:
                # Verificar pedido con bloqueo atómico y aislamiento por empresa
                cursor.execute("""
                    SELECT p.*, c.perfil_cliente
                    FROM pedidos p
                    LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
                    WHERE p.ID_Pedido = %s AND p.ID_Empresa = %s
                    FOR UPDATE
                """, (id_pedido, id_empresa))
                pedido = cursor.fetchone()

                if not pedido:
                    return jsonify({'success': False, 'message': 'Pedido no encontrado'}), 404

                if pedido['Estado'] != 'Pendiente':
                    return jsonify({
                        'success': False,
                        'message': f"No se puede editar el pedido porque se encuentra en estado '{pedido['Estado']}'. Solo se pueden modificar pedidos Pendientes."
                    }), 400

                perfil_cliente = pedido.get('perfil_cliente') or 'Mercado'
                es_consolidado = (pedido['Tipo_Pedido'] == 'Consolidado')

                # Validar todos los productos y stock agregado en bodegas activas de la empresa
                productos_info_map = {}
                for prod_id, cantidad_agregada in totales_por_producto.items():
                    cursor.execute("""
                        SELECT ID_Producto, Descripcion, Precio_Mercado, Precio_Mayorista, Precio_Ruta
                        FROM productos
                        WHERE ID_Producto = %s AND LOWER(Estado) = 'activo' AND ID_Empresa = %s
                    """, (prod_id, id_empresa))
                    prod_info = cursor.fetchone()
                    if not prod_info:
                        return jsonify({'success': False, 'message': f"Producto {nombres_por_producto[prod_id]} no encontrado o inactivo"}), 400

                    stock_total = _obtener_stock_producto_empresa(cursor, prod_id, id_empresa)
                    if stock_total < cantidad_agregada:
                        return jsonify({
                            'success': False,
                            'message': f"Stock insuficiente para {prod_info['Descripcion']}. Disponible: {float(stock_total):g}, solicitado: {float(cantidad_agregada):g}"
                        }), 400

                    productos_info_map[prod_id] = prod_info

                productos_procesados = []
                for linea in lineas_parseadas:
                    prod_info = productos_info_map[linea['id']]
                    if es_consolidado:
                        precio_unitario = Decimal(str(prod_info['Precio_Ruta'] or 0))
                    else:
                        if linea['precio_enviado'] > 0:
                            precio_unitario = linea['precio_enviado']
                        elif perfil_cliente == 'Ruta':
                            precio_unitario = Decimal(str(prod_info['Precio_Ruta'] or 0))
                        elif perfil_cliente == 'Mayorista':
                            precio_unitario = Decimal(str(prod_info['Precio_Mayorista'] or 0))
                        elif perfil_cliente == 'Mercado':
                            precio_unitario = Decimal(str(prod_info['Precio_Mercado'] or 0))
                        else:
                            precio_unitario = Decimal(str(prod_info['Precio_Mercado'] or 0))

                    if precio_unitario <= 0:
                        return jsonify({
                            'success': False,
                            'message': f"El producto {prod_info['Descripcion']} no tiene precio válido"
                        }), 400

                    productos_procesados.append({
                        'id': linea['id'],
                        'cantidad': linea['cantidad'],
                        'precio': precio_unitario,
                        'subtotal': linea['cantidad'] * precio_unitario
                    })

                # Actualizar cabecera de pedido
                cursor.execute("""
                    UPDATE pedidos
                    SET Fecha = %s, Tipo_Entrega = %s, Prioridad = %s, Observacion = %s
                    WHERE ID_Pedido = %s AND ID_Empresa = %s
                """, (fecha, tipo_entrega, prioridad, observacion, id_pedido, id_empresa))

                # Actualizar detalles según el tipo
                if es_consolidado:
                    cursor.execute("DELETE FROM pedidos_consolidados_productos WHERE ID_Pedido = %s", (id_pedido,))
                    for prod_id, cant_total in totales_por_producto.items():
                        cursor.execute("""
                            INSERT INTO pedidos_consolidados_productos (
                                ID_Pedido, ID_Producto, Cantidad_Total, ID_Usuario_Creacion
                            )
                            VALUES (%s, %s, %s, %s)
                        """, (id_pedido, prod_id, cant_total, user))
                else:
                    cursor.execute("DELETE FROM detalle_pedidos WHERE ID_Pedido = %s", (id_pedido,))
                    for p in productos_procesados:
                        cursor.execute("""
                            INSERT INTO detalle_pedidos (
                                ID_Pedido, ID_Producto, Precio_Unitario, Cantidad, Subtotal
                            )
                            VALUES (%s, %s, %s, %s, %s)
                        """, (id_pedido, p['id'], p['precio'], p['cantidad'], p['subtotal']))

                return jsonify({
                    'success': True,
                    'message': f'Pedido #{id_pedido} actualizado exitosamente',
                    'redirect_url': url_for('admin.ver_pedido', id_pedido=id_pedido)
                })

        # GET: Mostrar formulario de edición
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    p.*,
                    c.Nombre as Nombre_Cliente,
                    c.RUC_CEDULA as Documento_Cliente,
                    c.Telefono as Telefono_Cliente,
                    c.Direccion as Direccion_Cliente,
                    c.tipo_cliente as Tipo_Cliente,
                    c.perfil_cliente as Perfil_Cliente,
                    r.Nombre_Ruta,
                    e.Nombre_Empresa
                FROM pedidos p
                LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
                LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
                LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Pedido = %s AND p.ID_Empresa = %s
            """, (id_pedido, id_empresa))
            pedido = cursor.fetchone()

            if not pedido:
                flash('Pedido no encontrado', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            if pedido['Estado'] != 'Pendiente':
                flash(f"El pedido #{id_pedido} está en estado '{pedido['Estado']}'. Solo se pueden editar pedidos Pendientes.", 'warning')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            es_consolidado = (pedido['Tipo_Pedido'] == 'Consolidado')
            perfil_cliente = pedido.get('Perfil_Cliente', 'Mercado')

            # Cargar items actuales del pedido
            if es_consolidado:
                cursor.execute("""
                    SELECT
                        pcp.ID_Producto as id,
                        pcp.Cantidad_Total as cantidad,
                        pr.COD_Producto as codigo,
                        pr.Descripcion as nombre,
                        pr.Precio_Ruta as precio,
                        (pcp.Cantidad_Total * pr.Precio_Ruta) as subtotal,
                        COALESCE((
                            SELECT SUM(ib.Existencias)
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Producto = pcp.ID_Producto
                              AND b.ID_Empresa = %s
                              AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                        ), 0) as stock
                    FROM pedidos_consolidados_productos pcp
                    INNER JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                    WHERE pcp.ID_Pedido = %s
                    ORDER BY pr.Descripcion
                """, (id_empresa, id_pedido))
            else:
                cursor.execute("""
                    SELECT
                        dp.ID_Producto as id,
                        dp.Cantidad as cantidad,
                        COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END) as precio,
                        COALESCE(dp.Subtotal, dp.Cantidad * COALESCE(dp.Precio_Unitario, pr.Precio_Mercado)) as subtotal,
                        pr.COD_Producto as codigo,
                        pr.Descripcion as nombre,
                        COALESCE((
                            SELECT SUM(ib.Existencias)
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Producto = dp.ID_Producto
                              AND b.ID_Empresa = %s
                              AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                        ), 0) as stock
                    FROM detalle_pedidos dp
                    INNER JOIN productos pr ON dp.ID_Producto = pr.ID_Producto
                    WHERE dp.ID_Pedido = %s
                    ORDER BY dp.ID_Detalle_Pedido
                """, (perfil_cliente, id_empresa, id_pedido))

            productos_actuales = cursor.fetchall()

            # Obtener catálogo de productos activos disponibles de la empresa
            cursor.execute("""
                SELECT
                    p.ID_Producto as id,
                    p.COD_Producto as codigo,
                    p.Descripcion as nombre,
                    p.Precio_Mercado as precio_mercado,
                    p.Precio_Mayorista as precio_mayorista,
                    p.Precio_Ruta as precio_ruta,
                    cp.Descripcion as categoria,
                    COALESCE((
                        SELECT SUM(ib.Existencias)
                        FROM inventario_bodega ib
                        INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                        WHERE ib.ID_Producto = p.ID_Producto
                          AND b.ID_Empresa = %s
                          AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                    ), 0) as stock
                FROM productos p
                LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                WHERE LOWER(p.Estado) = 'activo' AND p.ID_Empresa = %s
                ORDER BY p.Descripcion
            """, (id_empresa, id_empresa))
            catalogo_productos = cursor.fetchall()

            prioridades = ['Urgente', 'Normal', 'Bajo']
            tipos_entrega = ['Retiro en local', 'Entrega a domicilio']

            return render_template('admin/ventas/pedidos/editar_pedido.html',
                                 pedido=pedido,
                                 productos_actuales=productos_actuales,
                                 catalogo_productos=catalogo_productos,
                                 prioridades=prioridades,
                                 tipos_entrega=tipos_entrega,
                                 es_consolidado=es_consolidado,
                                 perfil_cliente=perfil_cliente)

    except Exception:
        logger.exception("Error al editar pedido %s", id_pedido)
        if request.method == 'POST':
            return jsonify({'success': False, 'message': 'Error interno al editar el pedido'}), 500
        flash("Error al editar pedido", "danger")
        return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))


@admin_bp.route('/admin/ventas/nuevo-pedido-consolidado', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("NUEVO_PEDIDO_CONSOLIDADO")
def nuevo_pedido_consolidado():
    """
    Crear un pedido consolidado - Carga total para una ruta específica
    Los consolidados SIEMPRE usan Precio_Ruta de los productos
    Independientemente del perfil del cliente (no aplica porque no hay cliente)
    """
    try:
        id_empresa = get_empresa_id()

        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            user = current_user.id

            # Validar datos requeridos
            if not data.get('id_ruta'):
                return jsonify({'success': False, 'message': 'Se requiere una ruta para el pedido consolidado'}), 400

            productos_raw = data.get('productos')
            if not isinstance(productos_raw, list) or len(productos_raw) == 0:
                return jsonify({'success': False, 'message': 'Se requiere al menos un producto'}), 400

            try:
                id_ruta = int(data['id_ruta'])
            except (ValueError, TypeError):
                return jsonify({'success': False, 'message': 'Identificador de ruta inválido'}), 400

            fecha = data.get('fecha')
            observacion = data.get('observacion', '')
            prioridad = data.get('prioridad', 'Normal')

            # Validar cantidades > 0 y agregar duplicados ANTES de insertar en pedidos
            totales_por_producto = defaultdict(Decimal)
            nombres_por_producto = {}

            for producto in productos_raw:
                if not isinstance(producto, dict):
                    return jsonify({'success': False, 'message': 'Formato de producto inválido'}), 400
                try:
                    prod_id = int(producto['id'])
                except (KeyError, ValueError, TypeError):
                    return jsonify({'success': False, 'message': 'Identificador de producto inválido'}), 400

                nombre_prod = producto.get('nombre') or f'ID {prod_id}'
                cant = _parse_positive_decimal(producto.get('cantidad'))
                if cant is None:
                    return jsonify({
                        'success': False,
                        'message': f"La cantidad para {nombre_prod} debe ser mayor a 0"
                    }), 400

                totales_por_producto[prod_id] += cant
                nombres_por_producto[prod_id] = nombre_prod

            with get_db_cursor(commit=True) as cursor:
                # Verificar que la ruta existe, está activa y pertenece a la empresa
                cursor.execute("""
                    SELECT ID_Ruta, Nombre_Ruta, Descripcion
                    FROM rutas
                    WHERE ID_Ruta = %s AND Estado = 'Activa' AND ID_Empresa = %s
                """, (id_ruta, id_empresa))
                ruta = cursor.fetchone()

                if not ruta:
                    return jsonify({'success': False, 'message': 'Ruta no encontrada o inactiva'}), 400

                # Validar TODOS los productos y stock agregado ANTES de ejecutar INSERT INTO pedidos
                for prod_id, cantidad_agregada in totales_por_producto.items():
                    cursor.execute("""
                        SELECT Descripcion, Precio_Ruta
                        FROM productos
                        WHERE ID_Producto = %s AND LOWER(Estado) = 'activo' AND ID_Empresa = %s
                    """, (prod_id, id_empresa))
                    producto_info = cursor.fetchone()

                    if not producto_info:
                        return jsonify({
                            'success': False,
                            'message': f"Producto {nombres_por_producto[prod_id]} no encontrado o inactivo"
                        }), 400

                    if producto_info['Precio_Ruta'] is None or Decimal(str(producto_info['Precio_Ruta'])) <= 0:
                        return jsonify({
                            'success': False,
                            'message': f"Producto {producto_info['Descripcion']} no tiene precio de ruta definido"
                        }), 400

                    stock_total = _obtener_stock_producto_empresa(cursor, prod_id, id_empresa)
                    if stock_total < cantidad_agregada:
                        return jsonify({
                            'success': False,
                            'message': f"Stock insuficiente para {producto_info['Descripcion']}. Disponible: {float(stock_total):g}, solicitado: {float(cantidad_agregada):g}"
                        }), 400

                # Todas las validaciones superadas: crear pedido consolidado y sus productos
                sql_pedido = """
                INSERT INTO pedidos (
                    Fecha, ID_Cliente, ID_Empresa, ID_Ruta,
                    ID_Usuario_Creacion, Estado, Observacion,
                    Tipo_Entrega, Prioridad, Tipo_Pedido, Es_Pedido_Ruta
                )
                VALUES (%s, NULL, %s, %s, %s, 'Pendiente', %s, 'Entrega a domicilio', %s, 'Consolidado', 'SI')
                """
                cursor.execute(sql_pedido, (
                    fecha,
                    id_empresa,
                    id_ruta,
                    user,
                    observacion,
                    prioridad
                ))
                pedido_id = cursor.lastrowid

                sql_consolidado = """
                INSERT INTO pedidos_consolidados_productos (
                    ID_Pedido, ID_Producto, Cantidad_Total, ID_Usuario_Creacion
                )
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    Cantidad_Total = Cantidad_Total + VALUES(Cantidad_Total)
                """
                for prod_id, cantidad_agregada in totales_por_producto.items():
                    cursor.execute(sql_consolidado, (
                        pedido_id,
                        prod_id,
                        cantidad_agregada,
                        user
                    ))

                redirect_url_cons = url_for('admin.ver_pedido', id_pedido=pedido_id)
                try:
                    enviar_push_nuevo_pedido_async(
                        id_empresa=id_empresa,
                        id_pedido=pedido_id,
                        cliente=f"Ruta {ruta['Nombre_Ruta']}",
                        total_productos=len(totales_por_producto),
                        tiene_precio_personalizado=False,
                        url=redirect_url_cons,
                    )
                except Exception:
                    logger.warning("No se pudo disparar Web Push para pedido consolidado %s", pedido_id)

                return jsonify({
                    'success': True,
                    'message': f'Pedido consolidado creado para ruta: {ruta["Nombre_Ruta"]}',
                    'pedido_id': pedido_id,
                    'redirect_url': redirect_url_cons
                })

        # GET: Mostrar formulario
        with get_db_cursor(commit=False) as cursor:
            # Obtener empresa del usuario autenticado
            cursor.execute("""
                SELECT ID_Empresa, Nombre_Empresa
                FROM empresa
                WHERE ID_Empresa = %s
                ORDER BY Nombre_Empresa
            """, (id_empresa,))
            empresas = cursor.fetchall()

            # Obtener rutas activas de la empresa
            cursor.execute("""
                SELECT
                    r.ID_Ruta,
                    r.Nombre_Ruta,
                    r.Descripcion,
                    COUNT(c.ID_Cliente) as Total_clientes
                FROM rutas r
                LEFT JOIN clientes c ON r.ID_Ruta = c.ID_Ruta AND c.Estado = 'ACTIVO' AND c.ID_Empresa = %s
                WHERE r.Estado = 'Activa' AND r.ID_Empresa = %s
                GROUP BY r.ID_Ruta, r.Nombre_Ruta, r.Descripcion
                ORDER BY r.Nombre_Ruta
            """, (id_empresa, id_empresa))
            rutas = cursor.fetchall()

            prioridades = ['Urgente', 'Normal', 'Bajo']

            return render_template('admin/ventas/pedidos/nuevo_pedido_consolidado.html',
                                 empresas=empresas,
                                 rutas=rutas,
                                 prioridades=prioridades,
                                 now=datetime.now().date())

    except Exception:
        logger.exception("Error en nuevo_pedido_consolidado")
        if request.method == 'POST':
            return jsonify({'success': False, 'message': 'Error interno al crear el pedido consolidado'}), 500
        flash("Error al cargar formulario de pedido consolidado", "danger")
        return redirect(url_for('admin.admin_pedidos_venta'))


@admin_bp.route('/admin/ventas/distribuir-carga/<int:id_pedido>')
@admin_or_bodega_required
def distribuir_carga(id_pedido):
    """
    Muestra el formulario de distribución de carga consolidada a vendedores
    Solo para pedidos consolidados en estado Pendiente
    """
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    p.ID_Pedido,
                    p.Fecha,
                    p.Estado,
                    p.Tipo_Pedido,
                    p.ID_Ruta,
                    r.Nombre_Ruta,
                    e.ID_Empresa
                FROM pedidos p
                LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
                LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Pedido = %s
                  AND p.Tipo_Pedido = 'Consolidado'
                  AND p.ID_Empresa = %s
            """, (id_pedido, id_empresa))

            pedido = cursor.fetchone()

            if not pedido:
                flash('Pedido no encontrado', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            if pedido['Estado'] not in ('Pendiente', 'Aprobado'):
                flash(f"Solo se puede distribuir un pedido consolidado en estado Pendiente o Aprobado (estado actual: {pedido['Estado']})", 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            if not pedido['ID_Ruta']:
                flash('El pedido no tiene una ruta asignada', 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            # 2. OBTENER VENDEDORES ACTIVOS DE LA RUTA Y EMPRESA
            cursor.execute("""
                SELECT
                    av.ID_Asignacion,
                    u.ID_Usuario,
                    u.NombreUsuario
                FROM asignacion_vendedores av
                INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE av.ID_Ruta = %s
                  AND av.Estado = 'Activa'
                  AND av.ID_Empresa = %s
                ORDER BY u.NombreUsuario
            """, (pedido['ID_Ruta'], id_empresa))

            vendedores = cursor.fetchall()

            # 3. OBTENER PRODUCTOS DEL CONSOLIDADO
            cursor.execute("""
                SELECT
                    pcp.ID_Producto,
                    pcp.Cantidad_Total,
                    pr.Descripcion as Nombre_Producto,
                    pr.COD_Producto,
                    pr.Precio_Ruta as Precio_Venta
                FROM pedidos_consolidados_productos pcp
                INNER JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                WHERE pcp.ID_Pedido = %s
                ORDER BY pr.Descripcion
            """, (id_pedido,))

            productos = cursor.fetchall()

            return render_template('admin/ventas/pedidos/distribuir_carga.html',
                                 pedido=pedido,
                                 vendedores=vendedores,
                                 productos=productos,
                                 now=datetime.now())

    except Exception:
        logger.exception("Error al cargar distribución de carga para pedido %s", id_pedido)
        flash('Error al cargar datos de distribución', 'danger')
        return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))


@admin_bp.route('/admin/ventas/procesar-carga-consolidada/<int:id_pedido>', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR_CARGA_CONSOLIDADA")
def procesar_carga_consolidada(id_pedido):
    """
    Procesa la distribución de carga consolidada a vendedores
    - Crea movimientos de salida de bodega principal
    - Crea movimientos de entrada en rutas de vendedores
    - Actualiza inventario de rutas
    - SOLO CAMBIA EL ESTADO, NO ELIMINA DATOS
    """
    try:
        id_empresa = get_empresa_id()
        distribucion = []
        index = 0

        while True:
            id_vendedor_raw = request.form.get(f'distribucion[{index}][id_vendedor]')
            id_producto_raw = request.form.get(f'distribucion[{index}][id_producto]')
            cantidad_raw = request.form.get(f'distribucion[{index}][cantidad]')

            if id_vendedor_raw is None or id_producto_raw is None or cantidad_raw is None:
                break

            cantidad_dec = _parse_non_negative_decimal(cantidad_raw, default=Decimal('0'))
            if cantidad_dec is None:
                flash('Se detectó una cantidad inválida o negativa en la distribución', 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            if cantidad_dec > 0:
                try:
                    distribucion.append({
                        'id_vendedor': int(id_vendedor_raw),
                        'id_producto': int(id_producto_raw),
                        'cantidad': cantidad_dec
                    })
                except (ValueError, TypeError):
                    flash('Identificador de vendedor o producto inválido en la distribución', 'danger')
                    return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))
            index += 1

        if not distribucion:
            flash('Debe asignar al menos un producto a un vendedor', 'danger')
            return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

        with get_db_cursor(commit=True) as cursor:
            # 2. BLOQUEAR Y VERIFICAR PEDIDO ATÓMICAMENTE
            cursor.execute("""
                SELECT
                    p.ID_Pedido,
                    p.ID_Ruta,
                    p.Estado,
                    p.ID_Empresa,
                    r.Nombre_Ruta
                FROM pedidos p
                LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
                WHERE p.ID_Pedido = %s
                  AND p.Tipo_Pedido = 'Consolidado'
                  AND p.ID_Empresa = %s
                FOR UPDATE
            """, (id_pedido, id_empresa))

            pedido = cursor.fetchone()

            if not pedido:
                flash('Pedido no encontrado', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            if pedido['Estado'] not in ('Pendiente', 'Aprobado'):
                flash(f'El pedido debe estar Pendiente o Aprobado, no {pedido["Estado"]}', 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            if not pedido['ID_Ruta']:
                flash('El pedido no tiene una ruta asignada', 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            # Obtener bodega origen de forma determinista para la empresa
            cursor.execute("""
                SELECT ID_Bodega
                FROM bodegas
                WHERE ID_Empresa = %s
                  AND (LOWER(Estado) IN ('activa', 'activo') OR Estado = 1)
                ORDER BY ID_Bodega ASC
                LIMIT 1
            """, (id_empresa,))
            bodega_row = cursor.fetchone()
            if not bodega_row or bodega_row.get('ID_Bodega') is None:
                flash('No existe una bodega activa configurada para esta empresa', 'danger')
                return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))
            bodega_origen_id = bodega_row['ID_Bodega']

            # 3. VERIFICAR VENDEDORES (activos, de la misma ruta y misma empresa)
            vendedores_ids = sorted(set(item['id_vendedor'] for item in distribucion))
            placeholders_v = ','.join(['%s'] * len(vendedores_ids))

            query_vendedores = f"""
                SELECT ID_Asignacion, ID_Usuario
                FROM asignacion_vendedores
                WHERE ID_Asignacion IN ({placeholders_v})
                  AND Estado = 'Activa'
                  AND ID_Ruta = %s
                  AND ID_Empresa = %s
            """
            cursor.execute(query_vendedores, vendedores_ids + [pedido['ID_Ruta'], id_empresa])

            vendedores_validos = cursor.fetchall()
            vendedores_dict = {v['ID_Asignacion']: v for v in vendedores_validos}

            for item in distribucion:
                if item['id_vendedor'] not in vendedores_dict:
                    flash('Uno o más vendedores no tienen asignación activa en esta ruta', 'danger')
                    return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            # 4. VERIFICAR PRODUCTOS Y BLOQUEAR INVENTARIO DE BODEGA CON FOR UPDATE
            productos_ids = sorted(set(item['id_producto'] for item in distribucion))
            placeholders_p = ','.join(['%s'] * len(productos_ids))

            query_productos = f"""
                SELECT
                    pcp.ID_Producto,
                    pcp.Cantidad_Total,
                    pr.Precio_Ruta AS Precio_Venta
                FROM pedidos_consolidados_productos pcp
                INNER JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                WHERE pcp.ID_Pedido = %s
                  AND pr.ID_Empresa = %s
                  AND pcp.ID_Producto IN ({placeholders_p})
                ORDER BY pcp.ID_Producto ASC
            """
            cursor.execute(query_productos, [id_pedido, id_empresa] + productos_ids)
            productos_consolidados = cursor.fetchall()

            # Bloquear filas de inventario_bodega en orden determinista
            query_lock_inv = f"""
                SELECT ID_Producto, COALESCE(Existencias, 0) AS Stock_Disponible
                FROM inventario_bodega
                WHERE ID_Bodega = %s
                  AND ID_Producto IN ({placeholders_p})
                ORDER BY ID_Producto ASC
                FOR UPDATE
            """
            cursor.execute(query_lock_inv, [bodega_origen_id] + productos_ids)
            stock_bloqueado = {
                row['ID_Producto']: Decimal(str(row['Stock_Disponible']))
                for row in cursor.fetchall()
            }

            productos_dict = {}
            for p in productos_consolidados:
                prod_id = p['ID_Producto']
                productos_dict[prod_id] = {
                    'ID_Producto': prod_id,
                    'Cantidad_Total': Decimal(str(p['Cantidad_Total'])),
                    'Precio_Venta': Decimal(str(p['Precio_Venta'] or 0)),
                    'Stock_Disponible': stock_bloqueado.get(prod_id, Decimal('0'))
                }

            total_por_producto = defaultdict(Decimal)
            for item in distribucion:
                total_por_producto[item['id_producto']] += item['cantidad']

            for id_producto, cantidad_solicitada in total_por_producto.items():
                if id_producto not in productos_dict:
                    flash('Producto no válido en el consolidado', 'danger')
                    return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

                producto = productos_dict[id_producto]

                if cantidad_solicitada > producto['Cantidad_Total']:
                    flash('La cantidad asignada excede el total del pedido consolidado', 'danger')
                    return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

                if cantidad_solicitada > producto['Stock_Disponible']:
                    flash('Stock insuficiente en bodega para completar la carga', 'danger')
                    return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

            # Obtener costo real de última compra para cada producto
            costos_compra = {
                prod_id: _obtener_costo_compra_unitario(cursor, prod_id, id_empresa)
                for prod_id in total_por_producto
            }

            # 5. MOVIMIENTO DE SALIDA DE BODEGA PRINCIPAL
            TRASLADO_SALIDA = 12
            TRASLADO_ENTRADA = 13

            cursor.execute("""
                INSERT INTO movimientos_inventario (
                    ID_TipoMovimiento, ID_Bodega, Fecha, Observacion,
                    ID_Empresa, ID_Usuario_Creacion, Estado, ID_Pedido_Origen
                )
                VALUES (%s, %s, CURDATE(), %s, %s, %s, 'Activa', %s)
            """, (
                TRASLADO_SALIDA,
                bodega_origen_id,
                f'SALIDA POR CARGA #{id_pedido} - {pedido["Nombre_Ruta"]}',
                id_empresa,
                current_user.id,
                id_pedido
            ))

            movimiento_salida_id = cursor.lastrowid

            for id_producto, cantidad_total in total_por_producto.items():
                producto = productos_dict[id_producto]

                cursor.execute("""
                    UPDATE inventario_bodega
                    SET Existencias = Existencias - %s
                    WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                """, (cantidad_total, bodega_origen_id, id_producto, cantidad_total))

                if cursor.rowcount != 1:
                    raise ValueError(f"Stock insuficiente al descontar producto ID {id_producto} en bodega origen")

                subtotal = cantidad_total * producto['Precio_Venta']
                costo_unitario = costos_compra[id_producto]

                cursor.execute("""
                    INSERT INTO detalle_movimientos_inventario (
                        ID_Movimiento, ID_Producto, Cantidad,
                        Costo_Unitario, Precio_Unitario, Subtotal,
                        ID_Usuario_Creacion
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (
                    movimiento_salida_id,
                    id_producto,
                    cantidad_total,
                    costo_unitario,
                    producto['Precio_Venta'],
                    subtotal,
                    current_user.id
                ))

            # 6. DISTRIBUIR A VENDEDORES
            distribucion_por_vendedor = defaultdict(list)

            for item in distribucion:
                distribucion_por_vendedor[item['id_vendedor']].append({
                    'id_producto': item['id_producto'],
                    'cantidad': item['cantidad'],
                    'precio': productos_dict[item['id_producto']]['Precio_Venta']
                })

            for id_vendedor, productos_vendedor in distribucion_por_vendedor.items():
                total_items = sum((p['cantidad'] for p in productos_vendedor), Decimal('0'))
                total_productos = len(productos_vendedor)
                total_subtotal = sum((p['cantidad'] * p['precio'] for p in productos_vendedor), Decimal('0'))

                cursor.execute("""
                    INSERT INTO movimientos_ruta_cabecera (
                        ID_Asignacion,
                        ID_TipoMovimiento,
                        Fecha_Movimiento,
                        ID_Usuario_Registra,
                        Documento_Numero,
                        ID_Pedido,
                        Total_Productos,
                        Total_Items,
                        Total_Subtotal,
                        ID_Empresa,
                        Estado
                    )
                    VALUES (%s, %s, NOW(), %s, %s, %s, %s, %s, %s, %s, 'ACTIVO')
                """, (
                    id_vendedor,
                    TRASLADO_ENTRADA,
                    current_user.id,
                    f'CARGA-{id_pedido}',
                    id_pedido,
                    total_productos,
                    total_items,
                    total_subtotal,
                    id_empresa
                ))

                movimiento_ruta_id = cursor.lastrowid

                for producto in productos_vendedor:
                    subtotal = producto['cantidad'] * producto['precio']

                    cursor.execute("""
                        INSERT INTO movimientos_ruta_detalle (
                            ID_Movimiento,
                            ID_Producto,
                            Cantidad,
                            Precio_Unitario,
                            Subtotal
                        )
                        VALUES (%s, %s, %s, %s, %s)
                    """, (
                        movimiento_ruta_id,
                        producto['id_producto'],
                        producto['cantidad'],
                        producto['precio'],
                        subtotal
                    ))

                for producto in productos_vendedor:
                    cursor.execute("""
                        INSERT INTO inventario_ruta (
                            ID_Asignacion,
                            ID_Producto,
                            Cantidad,
                            Fecha_Actualizacion
                        )
                        VALUES (%s, %s, %s, NOW())
                        ON DUPLICATE KEY UPDATE
                            Cantidad = Cantidad + VALUES(Cantidad),
                            Fecha_Actualizacion = NOW()
                    """, (
                        id_vendedor,
                        producto['id_producto'],
                        producto['cantidad']
                    ))

            # 7. SOLO CAMBIAR EL ESTADO - NO ELIMINAR NADA
            cursor.execute("""
                UPDATE pedidos
                SET Estado = 'Entregado'
                WHERE ID_Pedido = %s AND ID_Empresa = %s AND Estado = 'Pendiente'
            """, (id_pedido, id_empresa))

            flash(f'✅ Carga #{id_pedido} procesada exitosamente - Pedido marcado como Entregado', 'success')

            return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))

    except Exception:
        logger.exception("Error al procesar carga consolidada para pedido %s", id_pedido)
        flash('Error al procesar la carga consolidada', 'danger')
        return redirect(url_for('admin.ver_pedido', id_pedido=id_pedido))


@admin_bp.route('/admin/ventas/pedidos-venta')
@admin_or_bodega_required
@bitacora_decorator("PEDIDOS-VENTA")
def admin_pedidos_venta():
    """
    Listado principal de pedidos (individuales y consolidados)
    """
    try:
        id_empresa = get_empresa_id()
        es_rol_bodega = (getattr(current_user, 'rol', None) == 'Bodega')

        with get_db_cursor(commit=False) as cursor:
            # CONSULTA PRINCIPAL (sin filtrar clientes inactivos para preservar historial)
            sql = """
            SELECT
                p.ID_Pedido,
                p.Fecha,
                p.Estado,
                p.Tipo_Entrega,
                p.Observacion,
                p.Fecha_Creacion,
                p.Prioridad,
                p.Tipo_Pedido,
                p.Es_Pedido_Ruta,
                p.ID_Ruta,
                r.Nombre_Ruta,
                r.Descripcion as Descripcion_Ruta,
                c.ID_Cliente,
                c.Nombre as Nombre_Cliente,
                c.Telefono as Telefono_Cliente,
                c.Direccion as Direccion_Cliente,
                c.RUC_CEDULA as Documento_Cliente,
                c.tipo_cliente as Tipo_Cliente,
                c.perfil_cliente as Perfil_Cliente,
                c.Estado as Estado_Cliente,
                e.Nombre_Empresa,
                u.NombreUsuario as Usuario_Creacion,
                CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                        SELECT COALESCE(SUM(pcp.Cantidad_Total), 0)
                        FROM pedidos_consolidados_productos pcp
                        WHERE pcp.ID_Pedido = p.ID_Pedido
                    )
                    ELSE COALESCE(SUM(dp.Cantidad), 0)
                END as Total_Items,
                CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                        SELECT COALESCE(SUM(pcp.Cantidad_Total * pr2.Precio_Ruta), 0)
                        FROM pedidos_consolidados_productos pcp
                        LEFT JOIN productos pr2 ON pcp.ID_Producto = pr2.ID_Producto
                        WHERE pcp.ID_Pedido = p.ID_Pedido
                    )
                    ELSE COALESCE(SUM(COALESCE(dp.Subtotal, dp.Cantidad * dp.Precio_Unitario)), 0)
                END as Total_Pedido,
                COUNT(DISTINCT CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN pcp2.ID_Pedido_Consolidado_Producto
                    ELSE dp.ID_Detalle_Pedido
                END) as Numero_Items
            FROM pedidos p
            LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
            LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
            LEFT JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
            LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
            LEFT JOIN detalle_pedidos dp ON p.ID_Pedido = dp.ID_Pedido AND p.Tipo_Pedido != 'Consolidado'
            LEFT JOIN productos pr ON dp.ID_Producto = pr.ID_Producto
            LEFT JOIN pedidos_consolidados_productos pcp2 ON p.ID_Pedido = pcp2.ID_Pedido AND p.Tipo_Pedido = 'Consolidado'
            WHERE p.ID_Empresa = %s
            """

            # APLICAR FILTRO SEGÚN EL ROL
            if es_rol_bodega:
                # Mostrar pedidos de los últimos 7 días para Bodega
                sql += " AND DATE(p.Fecha) >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)"

            # Group by, Order by y límite máximo
            sql += """
            GROUP BY
                p.ID_Pedido, p.Fecha, p.Estado, p.Tipo_Entrega, p.Observacion,
                p.Fecha_Creacion, p.Prioridad, p.Tipo_Pedido, p.Es_Pedido_Ruta,
                p.ID_Ruta, r.Nombre_Ruta, r.Descripcion,
                c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                c.tipo_cliente, c.perfil_cliente, c.Estado, e.Nombre_Empresa, u.NombreUsuario
            ORDER BY
                p.Fecha DESC,
                p.ID_Pedido DESC
            LIMIT 300
            """

            cursor.execute(sql, (id_empresa,))
            pedidos = cursor.fetchall()

            # Obtener opciones de filtro
            estados = ['Pendiente', 'Aprobado', 'Entregado', 'Cancelado']
            if es_rol_bodega:
                estados.insert(2, 'En Proceso')

            tipos_entrega = ['Retiro en local', 'Entrega a domicilio']
            tipos_cliente = ['Comun', 'Especial']
            prioridades = ['Urgente', 'Normal', 'Bajo']
            tipos_pedido = ['Individual', 'Consolidado']
            opciones_ruta = ['SI', 'NO']
            perfiles_cliente = ['Ruta', 'Mayorista', 'Mercado', 'Especial']

            # Obtener lista de rutas de la empresa
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE Estado = 'Activa' AND ID_Empresa = %s
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            # Estadísticas
            stats = None
            if es_rol_bodega and pedidos:
                fecha_hoy = datetime.now().strftime('%Y-%m-%d')
                pedidos_hoy = [p for p in pedidos if p.get('Fecha') and p['Fecha'].strftime('%Y-%m-%d') == fecha_hoy]
                stats = {
                    'total_hoy': len(pedidos_hoy),
                    'urgentes_hoy': len([p for p in pedidos_hoy if p.get('Prioridad') == 'Urgente']),
                    'aprobados_hoy': len([p for p in pedidos_hoy if p.get('Estado') == 'Aprobado']),
                    'pendientes_hoy': len([p for p in pedidos_hoy if p.get('Estado') == 'Pendiente']),
                    'consolidados_hoy': len([p for p in pedidos_hoy if p.get('Tipo_Pedido') == 'Consolidado']),
                    'fecha_hoy': fecha_hoy
                }

            return render_template('admin/ventas/pedidos/pedidos_venta.html',
                                 pedidos=pedidos,
                                 estados=estados,
                                 tipos_entrega=tipos_entrega,
                                 tipos_cliente=tipos_cliente,
                                 prioridades=prioridades,
                                 tipos_pedido=tipos_pedido,
                                 opciones_ruta=opciones_ruta,
                                 rutas=rutas,
                                 perfiles_cliente=perfiles_cliente,
                                 es_rol_bodega=es_rol_bodega,
                                 stats=stats,
                                 filtros_aplicados=None,
                                 now=datetime.now())

    except Exception:
        logger.exception("Error en admin_pedidos_venta")
        flash("Error al cargar pedidos de venta", "danger")
        if current_user.is_authenticated and getattr(current_user, 'rol', '') == 'Bodega':
            return redirect(url_for('bodega.bodega_dashboard'))
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/ventas/pedidos-venta/filtrar', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("FILTRAR-PEDIDOS-VENTA")
def filtrar_pedidos():
    """
    Filtro avanzado para el listado de pedidos
    """
    try:
        id_empresa = get_empresa_id()
        es_rol_bodega = (getattr(current_user, 'rol', None) == 'Bodega')

        with get_db_cursor(commit=False) as cursor:
            # Obtener parámetros del formulario
            estado = request.form.get('estado', 'todos')
            fecha_inicio = request.form.get('fecha_inicio')
            fecha_fin = request.form.get('fecha_fin')
            tipo_entrega = request.form.get('tipo_entrega', 'todos')
            tipo_cliente = request.form.get('tipo_cliente', 'todos')
            prioridad = request.form.get('prioridad', 'todos')
            tipo_pedido = request.form.get('tipo_pedido', 'todos')
            es_pedido_ruta = request.form.get('es_pedido_ruta', 'todos')
            id_ruta = request.form.get('id_ruta', 'todos')
            perfil_cliente = request.form.get('perfil_cliente', 'todos')
            documento_cliente = request.form.get('documento_cliente', '').strip()
            nombre_cliente = request.form.get('nombre_cliente', '').strip()

            # Construir condiciones (sin filtrar clientes inactivos para preservar historial)
            condiciones = ["p.ID_Empresa = %s"]
            parametros = [id_empresa]

            # Si es rol Bodega y NO se aplicaron filtros de fecha, filtrar últimos 7 días
            if es_rol_bodega and not fecha_inicio and not fecha_fin:
                condiciones.append("DATE(p.Fecha) >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)")

            # Aplicar filtros
            if estado != 'todos':
                condiciones.append("p.Estado = %s")
                parametros.append(estado)

            if fecha_inicio:
                condiciones.append("DATE(p.Fecha) >= %s")
                parametros.append(fecha_inicio)

            if fecha_fin:
                condiciones.append("DATE(p.Fecha) <= %s")
                parametros.append(fecha_fin)

            if tipo_entrega != 'todos':
                condiciones.append("p.Tipo_Entrega = %s")
                parametros.append(tipo_entrega)

            if tipo_cliente != 'todos':
                condiciones.append("c.tipo_cliente = %s")
                parametros.append(tipo_cliente)

            if perfil_cliente != 'todos':
                condiciones.append("c.perfil_cliente = %s")
                parametros.append(perfil_cliente)

            if prioridad != 'todos':
                condiciones.append("p.Prioridad = %s")
                parametros.append(prioridad)

            if tipo_pedido != 'todos':
                condiciones.append("p.Tipo_Pedido = %s")
                parametros.append(tipo_pedido)

            if es_pedido_ruta != 'todos':
                condiciones.append("p.Es_Pedido_Ruta = %s")
                parametros.append(es_pedido_ruta)

            if id_ruta != 'todos' and id_ruta.isdigit():
                condiciones.append("p.ID_Ruta = %s")
                parametros.append(int(id_ruta))

            if documento_cliente:
                condiciones.append("c.RUC_CEDULA LIKE %s")
                parametros.append(f"%{documento_cliente}%")

            if nombre_cliente:
                condiciones.append("c.Nombre LIKE %s")
                parametros.append(f"%{nombre_cliente}%")

            # Construir consulta SQL (la misma que en admin_pedidos_venta)
            sql = """
            SELECT
                p.ID_Pedido,
                p.Fecha,
                p.Estado,
                p.Tipo_Entrega,
                p.Observacion,
                p.Fecha_Creacion,
                p.Prioridad,
                p.Tipo_Pedido,
                p.Es_Pedido_Ruta,
                p.ID_Ruta,
                r.Nombre_Ruta,
                r.Descripcion as Descripcion_Ruta,
                c.ID_Cliente,
                c.Nombre as Nombre_Cliente,
                c.Telefono as Telefono_Cliente,
                c.Direccion as Direccion_Cliente,
                c.RUC_CEDULA as Documento_Cliente,
                c.tipo_cliente as Tipo_Cliente,
                c.perfil_cliente as Perfil_Cliente,
                c.Estado as Estado_Cliente,
                e.Nombre_Empresa,
                u.NombreUsuario as Usuario_Creacion,
                CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                        SELECT COALESCE(SUM(pcp.Cantidad_Total), 0)
                        FROM pedidos_consolidados_productos pcp
                        WHERE pcp.ID_Pedido = p.ID_Pedido
                    )
                    ELSE COALESCE(SUM(dp.Cantidad), 0)
                END as Total_Items,
                CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN (
                        SELECT COALESCE(SUM(pcp.Cantidad_Total * pr2.Precio_Ruta), 0)
                        FROM pedidos_consolidados_productos pcp
                        LEFT JOIN productos pr2 ON pcp.ID_Producto = pr2.ID_Producto
                        WHERE pcp.ID_Pedido = p.ID_Pedido
                    )
                    ELSE COALESCE(SUM(COALESCE(dp.Subtotal, dp.Cantidad * dp.Precio_Unitario)), 0)
                END as Total_Pedido,
                COUNT(DISTINCT CASE
                    WHEN p.Tipo_Pedido = 'Consolidado' THEN pcp2.ID_Pedido_Consolidado_Producto
                    ELSE dp.ID_Detalle_Pedido
                END) as Numero_Items
            FROM pedidos p
            LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
            LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
            LEFT JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
            LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
            LEFT JOIN detalle_pedidos dp ON p.ID_Pedido = dp.ID_Pedido AND p.Tipo_Pedido != 'Consolidado'
            LEFT JOIN productos pr ON dp.ID_Producto = pr.ID_Producto
            LEFT JOIN pedidos_consolidados_productos pcp2 ON p.ID_Pedido = pcp2.ID_Pedido AND p.Tipo_Pedido = 'Consolidado'
            WHERE """ + " AND ".join(condiciones) + """
            GROUP BY
                p.ID_Pedido, p.Fecha, p.Estado, p.Tipo_Entrega, p.Observacion,
                p.Fecha_Creacion, p.Prioridad, p.Tipo_Pedido, p.Es_Pedido_Ruta,
                p.ID_Ruta, r.Nombre_Ruta, r.Descripcion,
                c.ID_Cliente, c.Nombre, c.Telefono, c.Direccion, c.RUC_CEDULA,
                c.tipo_cliente, c.perfil_cliente, c.Estado, e.Nombre_Empresa, u.NombreUsuario
            ORDER BY
                p.Fecha DESC,
                p.ID_Pedido DESC
            LIMIT 300
            """

            cursor.execute(sql, tuple(parametros))
            pedidos = cursor.fetchall()

            # Obtener opciones de filtro
            estados = ['Pendiente', 'Aprobado', 'Entregado', 'Cancelado']
            if es_rol_bodega:
                estados.insert(2, 'En Proceso')

            tipos_entrega = ['Retiro en local', 'Entrega a domicilio']
            tipos_cliente = ['Comun', 'Especial']
            prioridades = ['Urgente', 'Normal', 'Bajo']
            tipos_pedido = ['Individual', 'Consolidado']
            opciones_ruta = ['SI', 'NO']
            perfiles_cliente = ['Ruta', 'Mayorista', 'Mercado', 'Especial']

            # Obtener rutas de la empresa
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE Estado = 'Activa' AND ID_Empresa = %s
                ORDER BY Nombre_Ruta
            """, (id_empresa,))
            rutas = cursor.fetchall()

            # Estadísticas
            stats = None
            if es_rol_bodega and pedidos:
                fecha_hoy = datetime.now().strftime('%Y-%m-%d')
                pedidos_hoy = [p for p in pedidos if p.get('Fecha') and p['Fecha'].strftime('%Y-%m-%d') == fecha_hoy]
                stats = {
                    'total_hoy': len(pedidos_hoy),
                    'urgentes_hoy': len([p for p in pedidos_hoy if p.get('Prioridad') == 'Urgente']),
                    'aprobados_hoy': len([p for p in pedidos_hoy if p.get('Estado') == 'Aprobado']),
                    'pendientes_hoy': len([p for p in pedidos_hoy if p.get('Estado') == 'Pendiente']),
                    'consolidados_hoy': len([p for p in pedidos_hoy if p.get('Tipo_Pedido') == 'Consolidado']),
                    'fecha_hoy': fecha_hoy
                }

            filtros_aplicados = {
                'estado': estado if estado != 'todos' else None,
                'fecha_inicio': fecha_inicio,
                'fecha_fin': fecha_fin,
                'tipo_entrega': tipo_entrega if tipo_entrega != 'todos' else None,
                'tipo_cliente': tipo_cliente if tipo_cliente != 'todos' else None,
                'perfil_cliente': perfil_cliente if perfil_cliente != 'todos' else None,
                'prioridad': prioridad if prioridad != 'todos' else None,
                'tipo_pedido': tipo_pedido if tipo_pedido != 'todos' else None,
                'es_pedido_ruta': es_pedido_ruta if es_pedido_ruta != 'todos' else None,
                'id_ruta': id_ruta if id_ruta != 'todos' else None,
                'documento_cliente': documento_cliente if documento_cliente else None,
                'nombre_cliente': nombre_cliente if nombre_cliente else None
            }

            return render_template('admin/ventas/pedidos/pedidos_venta.html',
                                 pedidos=pedidos,
                                 estados=estados,
                                 tipos_entrega=tipos_entrega,
                                 tipos_cliente=tipos_cliente,
                                 prioridades=prioridades,
                                 tipos_pedido=tipos_pedido,
                                 opciones_ruta=opciones_ruta,
                                 rutas=rutas,
                                 perfiles_cliente=perfiles_cliente,
                                 es_rol_bodega=es_rol_bodega,
                                 stats=stats,
                                 filtros_aplicados=filtros_aplicados,
                                 now=datetime.now())

    except Exception:
        logger.exception("Error en filtrar_pedidos")
        flash("Error al filtrar pedidos", "danger")
        return redirect(url_for('admin.admin_pedidos_venta'))


@admin_bp.route('/ventas/pedido-venta/<int:id_pedido>')
@admin_or_bodega_required
def ver_pedido(id_pedido):
    """
    Ver detalle completo de un pedido
    - Individuales: muestra el precio según perfil_cliente del cliente
    - Consolidados: siempre muestra Precio_Ruta
    """
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # Obtener información del pedido filtrado por empresa
            sql_pedido = """
            SELECT
                p.*,
                c.ID_Cliente,
                c.Nombre as Nombre_Cliente,
                c.Telefono as Telefono_Cliente,
                c.Direccion as Direccion_Cliente,
                c.RUC_CEDULA as Documento_Cliente,
                c.tipo_cliente as Tipo_Cliente,
                c.perfil_cliente as Perfil_Cliente,
                c.Estado as Estado_Cliente,
                e.Nombre_Empresa,
                e.Direccion as Direccion_Empresa,
                e.Telefono as Telefono_Empresa,
                e.RUC as RUC_Empresa,
                u.NombreUsuario as Usuario_Creacion,
                r.Nombre_Ruta,
                r.Descripcion as Descripcion_Ruta
            FROM pedidos p
            LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
            LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
            LEFT JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
            LEFT JOIN rutas r ON p.ID_Ruta = r.ID_Ruta
            WHERE p.ID_Pedido = %s AND p.ID_Empresa = %s
            """

            cursor.execute(sql_pedido, (id_pedido, id_empresa))
            pedido = cursor.fetchone()

            if not pedido:
                flash("Pedido no encontrado", "danger")
                return redirect(url_for('admin.admin_pedidos_venta'))

            # Obtener detalles según tipo de pedido
            if pedido['Tipo_Pedido'] == 'Consolidado':
                # PARA CONSOLIDADOS: SIEMPRE usar Precio_Ruta
                cursor.execute("""
                    SELECT
                        pcp.ID_Pedido_Consolidado_Producto,
                        pcp.ID_Producto,
                        pcp.Cantidad_Total as Cantidad,
                        pcp.Fecha_Creacion,
                        u.NombreUsuario as Usuario_Creacion,
                        pr.COD_Producto,
                        pr.Descripcion as Nombre_Producto,
                        pr.Precio_Ruta as Precio_Unitario,
                        pr.Precio_Mercado,
                        pr.Precio_Mayorista,
                        pr.Precio_Ruta,
                        pr.Unidad_Medida,
                        um.Descripcion as Unidad_Nombre,
                        um.Abreviatura as Unidad_Abreviatura,
                        cat.Descripcion as Categoria,
                        (pcp.Cantidad_Total * pr.Precio_Ruta) as Subtotal
                    FROM pedidos_consolidados_productos pcp
                    LEFT JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                    LEFT JOIN unidades_medida um ON pr.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN categorias_producto cat ON pr.ID_Categoria = cat.ID_Categoria
                    LEFT JOIN usuarios u ON pcp.ID_Usuario_Creacion = u.ID_Usuario
                    WHERE pcp.ID_Pedido = %s
                    ORDER BY pr.Descripcion
                """, (id_pedido,))
                detalles = cursor.fetchall()

                # Calcular totales
                cursor.execute("""
                    SELECT
                        COALESCE(SUM(pcp.Cantidad_Total), 0) as Total_Cantidad,
                        COALESCE(SUM(pcp.Cantidad_Total * pr.Precio_Ruta), 0) as Total_General,
                        COUNT(DISTINCT pcp.ID_Producto) as Total_Productos
                    FROM pedidos_consolidados_productos pcp
                    LEFT JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                    WHERE pcp.ID_Pedido = %s
                """, (id_pedido,))
                totales = cursor.fetchone()

            else:
                # PARA INDIVIDUALES: usar precio según perfil_cliente
                perfil_cliente = pedido.get('Perfil_Cliente', 'Mercado')

                cursor.execute("""
                    SELECT
                        dp.*,
                        pr.COD_Producto,
                        pr.Descripcion as Nombre_Producto,
                        pr.Precio_Mercado,
                        pr.Precio_Mayorista,
                        pr.Precio_Ruta,
                        pr.Unidad_Medida,
                        um.Descripcion as Unidad_Nombre,
                        um.Abreviatura as Unidad_Abreviatura,
                        cat.Descripcion as Categoria,
                        -- Mostrar el precio acordado en el pedido (histórico fiel)
                        COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END) as Precio_Unitario,
                        COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END) as Precio_Segun_Perfil,
                        -- Subtotal guardado en el pedido
                        COALESCE(dp.Subtotal, dp.Cantidad * COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END)) as Subtotal
                    FROM detalle_pedidos dp
                    LEFT JOIN productos pr ON dp.ID_Producto = pr.ID_Producto
                    LEFT JOIN unidades_medida um ON pr.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN categorias_producto cat ON pr.ID_Categoria = cat.ID_Categoria
                    WHERE dp.ID_Pedido = %s
                    ORDER BY dp.ID_Detalle_Pedido
                """, (perfil_cliente, perfil_cliente, perfil_cliente, id_pedido))
                detalles = cursor.fetchall()

                cursor.execute("""
                    SELECT
                        COALESCE(SUM(dp.Cantidad), 0) as Total_Cantidad,
                        COALESCE(SUM(COALESCE(dp.Subtotal, dp.Cantidad * dp.Precio_Unitario)), 0) as Total_General,
                        COUNT(DISTINCT dp.ID_Producto) as Total_Productos
                    FROM detalle_pedidos dp
                    WHERE dp.ID_Pedido = %s
                """, (id_pedido,))
                totales = cursor.fetchone()

            return render_template('admin/ventas/pedidos/detalle_pedido.html',
                                 pedido=pedido,
                                 detalles=detalles,
                                 totales=totales)

    except Exception:
        logger.exception("Error al cargar el pedido %s", id_pedido)
        flash("Error al cargar el pedido", "danger")
        return redirect(url_for('admin.admin_pedidos_venta'))


@admin_bp.route('/admin/ventas/cambiar-estado/<int:id_pedido>', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("CAMBIAR_ESTADO_PEDIDO")
def cambiar_estado_pedido(id_pedido):
    """
    Cambiar estado de un pedido aplicando máquina de estados estricta:
    - Bloquea todos los cambios cuando el estado actual es Entregado o Cancelado
    - Permite solo Pendiente -> {Aprobado, Cancelado} y Aprobado -> {Pendiente, Cancelado}
    """
    try:
        id_empresa = get_empresa_id()
        data = request.get_json(silent=True) or {}
        nuevo_estado = data.get('estado')

        if nuevo_estado not in ('Pendiente', 'Aprobado', 'Entregado', 'Cancelado'):
            return jsonify({'success': False, 'message': 'Estado inválido'}), 400

        if nuevo_estado == 'Entregado':
            return jsonify({
                'success': False,
                'message': 'No se puede marcar como Entregado manualmente. Debe procesar la venta y facturación desde "Procesar Pedido".'
            }), 400

        transiciones_validas = {
            'Pendiente': {'Aprobado', 'Cancelado'},
            'Aprobado': {'Pendiente', 'Cancelado'}
        }

        with get_db_cursor(commit=True) as cursor:
            # Bloquear el pedido y validar pertenencia a la empresa
            cursor.execute("""
                SELECT Estado, Tipo_Pedido
                FROM pedidos
                WHERE ID_Pedido = %s AND ID_Empresa = %s
                FOR UPDATE
            """, (id_pedido, id_empresa))
            pedido = cursor.fetchone()

            if not pedido:
                return jsonify({'success': False, 'message': 'Pedido no encontrado'}), 404

            estado_actual = pedido['Estado']

            if estado_actual in ('Entregado', 'Cancelado'):
                return jsonify({
                    'success': False,
                    'message': f"No se puede cambiar el estado de un pedido en estado terminal '{estado_actual}'."
                }), 400

            if nuevo_estado not in transiciones_validas.get(estado_actual, set()):
                return jsonify({
                    'success': False,
                    'message': f"Transición de estado no permitida: '{estado_actual}' -> '{nuevo_estado}'."
                }), 400

            # Actualizar estado
            cursor.execute("""
                UPDATE pedidos
                SET Estado = %s
                WHERE ID_Pedido = %s AND ID_Empresa = %s
            """, (nuevo_estado, id_pedido, id_empresa))

            return jsonify({'success': True, 'message': 'Estado actualizado correctamente'})

    except Exception:
        logger.exception("Error al cambiar estado del pedido %s", id_pedido)
        return jsonify({'success': False, 'message': 'Error interno al actualizar el estado del pedido'}), 500


@admin_bp.route('/admin/ventas/cancelar-pedido/<int:pedido_id>', methods=['POST'])
@admin_or_bodega_required
@bitacora_decorator("CANCELAR_PEDIDO")
def cancelar_pedido(pedido_id):
    """
    Cancelar un pedido
    Solo aplica para pedidos en estado Pendiente o Aprobado.
    El stock real se descuenta únicamente al despachar/facturar, por lo que cancelar
    un pedido pendiente/aprobado no requiere alterar inventario.
    """
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=True) as cursor:
            # Bloquear y verificar que el pedido existe, pertenece a la empresa y está pendiente o aprobado
            cursor.execute("""
                SELECT Estado, Tipo_Pedido
                FROM pedidos
                WHERE ID_Pedido = %s
                  AND ID_Empresa = %s
                  AND Estado IN ('Pendiente', 'Aprobado')
                FOR UPDATE
            """, (pedido_id, id_empresa))
            pedido = cursor.fetchone()

            if not pedido:
                return jsonify({'success': False, 'message': 'Pedido no encontrado o no se puede cancelar (solo Pendientes o Aprobados)'}), 400

            # Actualizar estado del pedido a 'Cancelado'
            cursor.execute("""
                UPDATE pedidos
                SET Estado = 'Cancelado'
                WHERE ID_Pedido = %s AND ID_Empresa = %s
            """, (pedido_id, id_empresa))

            return jsonify({
                'success': True,
                'message': 'Pedido cancelado exitosamente'
            })

    except Exception:
        logger.exception("Error al cancelar pedido %s", pedido_id)
        return jsonify({'success': False, 'message': 'Error interno al cancelar el pedido'}), 500


@admin_bp.route('/admin/ventas/procesar-pedido/<int:id_pedido>', methods=['GET', 'POST'])
@admin_or_bodega_required
@bitacora_decorator("PROCESAR_VENTA_PEDIDO")
def admin_procesar_venta_pedido(id_pedido):
    """
    Procesar venta desde un pedido aprobado
    Respeta el perfil_cliente para elegir el precio correcto en individuales
    VERSIÓN MEJORADA CON VERIFICACIÓN DE STOCK ROBUSTA
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if not id_empresa:
            flash('No se pudo determinar la empresa', 'danger')
            return redirect(url_for('admin.admin_pedidos_venta'))

        if not id_usuario:
            flash('Usuario no autenticado', 'danger')
            return redirect(url_for('admin.admin_pedidos_venta'))

        with get_db_cursor(commit=False) as cursor:
            # Obtener información del pedido con perfil_cliente y aislamiento por empresa
            cursor.execute("""
                SELECT
                    p.ID_Pedido,
                    p.Fecha,
                    p.Estado,
                    p.Tipo_Entrega,
                    p.Observacion,
                    p.Prioridad,
                    p.ID_Cliente,
                    p.ID_Empresa,
                    p.Tipo_Pedido,
                    c.Nombre as Nombre_Cliente,
                    c.RUC_CEDULA as Documento_Cliente,
                    c.tipo_cliente as Tipo_Cliente,
                    c.perfil_cliente as Perfil_Cliente,
                    c.Direccion as Direccion_Cliente,
                    c.Telefono as Telefono_Cliente,
                    e.Nombre_Empresa,
                    e.RUC as RUC_Empresa,
                    e.Direccion as Direccion_Empresa,
                    e.Telefono as Telefono_Empresa
                FROM pedidos p
                LEFT JOIN clientes c ON p.ID_Cliente = c.ID_Cliente
                LEFT JOIN empresa e ON p.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Pedido = %s AND p.ID_Empresa = %s
            """, (id_pedido, id_empresa))

            pedido = cursor.fetchone()

            if not pedido:
                flash('Pedido no encontrado', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            # Validar que el pedido esté aprobado
            if pedido['Estado'] != 'Aprobado':
                flash('Solo se pueden procesar ventas de pedidos aprobados', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            perfil_cliente = pedido.get('Perfil_Cliente', 'Mercado')
            tipo_pedido = pedido.get('Tipo_Pedido')

            # Obtener los detalles del pedido según el tipo
            if tipo_pedido == 'Consolidado':
                cursor.execute("""
                    SELECT
                        pcp.ID_Pedido_Consolidado_Producto as ID_Detalle_Pedido,
                        pcp.ID_Producto,
                        pcp.Cantidad_Total as Cantidad,
                        pr.Precio_Ruta as Precio_Unitario,
                        (pcp.Cantidad_Total * pr.Precio_Ruta) as Subtotal,
                        pr.COD_Producto,
                        pr.Descripcion,
                        pr.Precio_Mercado,
                        pr.Precio_Mayorista,
                        pr.Precio_Ruta,
                        pr.ID_Categoria,
                        cp.Descripcion as Categoria
                    FROM pedidos_consolidados_productos pcp
                    LEFT JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                    LEFT JOIN categorias_producto cp ON pr.ID_Categoria = cp.ID_Categoria
                    WHERE pcp.ID_Pedido = %s
                    ORDER BY pr.Descripcion
                """, (id_pedido,))
            else:
                cursor.execute("""
                    SELECT
                        dp.ID_Detalle_Pedido,
                        dp.ID_Producto,
                        dp.Cantidad,
                        COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END) as Precio_Unitario,
                        COALESCE(dp.Subtotal, dp.Cantidad * COALESCE(dp.Precio_Unitario,
                            CASE %s
                                WHEN 'Ruta' THEN pr.Precio_Ruta
                                WHEN 'Mayorista' THEN pr.Precio_Mayorista
                                WHEN 'Mercado' THEN pr.Precio_Mercado
                                WHEN 'Especial' THEN pr.Precio_Mercado
                                ELSE pr.Precio_Mercado
                            END)) as Subtotal,
                        pr.COD_Producto,
                        pr.Descripcion,
                        pr.Precio_Mercado,
                        pr.Precio_Mayorista,
                        pr.Precio_Ruta,
                        pr.ID_Categoria,
                        cp.Descripcion as Categoria,
                        CASE %s
                            WHEN 'Ruta' THEN pr.Precio_Ruta
                            WHEN 'Mayorista' THEN pr.Precio_Mayorista
                            WHEN 'Mercado' THEN pr.Precio_Mercado
                            WHEN 'Especial' THEN pr.Precio_Mercado
                            ELSE pr.Precio_Mercado
                        END as Precio_Segun_Perfil
                    FROM detalle_pedidos dp
                    LEFT JOIN productos pr ON dp.ID_Producto = pr.ID_Producto
                    LEFT JOIN categorias_producto cp ON pr.ID_Categoria = cp.ID_Categoria
                    WHERE dp.ID_Pedido = %s
                    ORDER BY dp.ID_Detalle_Pedido
                """, (perfil_cliente, perfil_cliente, perfil_cliente, id_pedido))

            detalles_pedido = cursor.fetchall()

            if not detalles_pedido:
                flash('El pedido no tiene productos', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            # Validar cantidades > 0 y agregar cantidades por producto (control de líneas duplicadas)
            totales_solicitados_prod = defaultdict(Decimal)
            for detalle in detalles_pedido:
                cant_dec = _parse_positive_decimal(detalle.get('Cantidad'))
                if cant_dec is None:
                    flash(f"Cantidad inválida en el pedido para {detalle.get('Descripcion', 'producto')}", 'danger')
                    return redirect(url_for('admin.admin_pedidos_venta'))
                totales_solicitados_prod[detalle['ID_Producto']] += cant_dec

            # Obtener el ID_TipoMovimiento para VENTAS
            cursor.execute("""
                SELECT ID_TipoMovimiento, Descripcion, Letra
                FROM catalogo_movimientos
                WHERE Descripcion LIKE '%Venta%' OR Letra = 'S'
                LIMIT 1
            """)
            tipo_movimiento = cursor.fetchone()

            if not tipo_movimiento:
                flash('Error: No se encontró el tipo de movimiento para ventas', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            id_tipo_movimiento = tipo_movimiento['ID_TipoMovimiento']

            # Obtener bodegas activas de la empresa
            cursor.execute("""
                SELECT ID_Bodega, Nombre, Ubicacion
                FROM bodegas
                WHERE (LOWER(Estado) IN ('activa', 'activo') OR Estado = 1)
                  AND ID_Empresa = %s
                ORDER BY ID_Bodega ASC
            """, (id_empresa,))
            bodegas_activas = cursor.fetchall()
            if not bodegas_activas:
                flash('Error: No hay bodegas activas en el sistema para esta empresa', 'danger')
                return redirect(url_for('admin.admin_pedidos_venta'))

            bodega_principal = bodegas_activas[0]

            # VERIFICACIÓN DE STOCK MULTI-BODEGA (con control de cantidades agregadas por producto)
            productos_sin_stock = []
            productos_sin_registro = []
            productos_sin_stock_ids = set()
            total_pedido = 0.0

            for detalle in detalles_pedido:
                id_producto = detalle['ID_Producto']
                cantidad = float(detalle['Cantidad'])
                cantidad_total_prod = float(totales_solicitados_prod[id_producto])
                precio = float(detalle['Precio_Unitario'])
                nombre_producto = detalle.get('Descripcion', f'Producto ID:{id_producto}')

                cursor.execute("""
                    SELECT
                        ib.ID_Bodega,
                        b.Nombre as Nombre_Bodega,
                        COALESCE(ib.Existencias, 0) as Existencias
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE ib.ID_Producto = %s
                      AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                      AND b.ID_Empresa = %s
                    ORDER BY ib.Existencias DESC
                """, (id_producto, id_empresa))
                bodegas_stock = cursor.fetchall()

                stock_total = sum(float(b['Existencias']) for b in bodegas_stock) if bodegas_stock else 0.0

                if not bodegas_stock:
                    if id_producto not in productos_sin_stock_ids:
                        productos_sin_stock_ids.add(id_producto)
                        productos_sin_registro.append({
                            'producto': nombre_producto,
                            'id_producto': id_producto,
                            'cantidad_solicitada': cantidad_total_prod,
                            'motivo': 'Producto no registrado en ninguna bodega activa'
                        })
                        productos_sin_stock.append({
                            'producto': nombre_producto,
                            'stock_actual': 0,
                            'cantidad_solicitada': cantidad_total_prod,
                            'motivo': 'Sin existencias registradas en inventario'
                        })
                    detalle['bodegas_disponibles'] = []
                    detalle['bodega_seleccionada'] = None
                    detalle['stock_disponible'] = 0
                elif (stock_total + 0.001) < cantidad_total_prod:
                    if id_producto not in productos_sin_stock_ids:
                        productos_sin_stock_ids.add(id_producto)
                        productos_sin_stock.append({
                            'producto': nombre_producto,
                            'stock_actual': stock_total,
                            'cantidad_solicitada': cantidad_total_prod,
                            'motivo': f'Stock insuficiente en bodegas (disponible total: {stock_total:.2f}, necesita: {cantidad_total_prod:.2f})'
                        })
                    detalle['bodegas_disponibles'] = bodegas_stock
                    detalle['bodega_seleccionada'] = bodegas_stock[0]
                    detalle['stock_disponible'] = stock_total
                else:
                    bodega_optima = next((b for b in bodegas_stock if float(b['Existencias']) + 0.001 >= cantidad), bodegas_stock[0])
                    detalle['bodegas_disponibles'] = bodegas_stock
                    detalle['bodega_seleccionada'] = bodega_optima
                    detalle['stock_disponible'] = float(bodega_optima['Existencias'])

                total_pedido += cantidad * precio

            if productos_sin_stock:
                error_detalles = [f"{ps['producto']}: {ps['motivo']}" for ps in productos_sin_stock]
                error_msg = "No se puede procesar el pedido. Problemas de inventario:\n" + "\n".join(error_detalles)

                if request.method == 'GET':
                    return render_template('admin/ventas/pedidos/procesar_pedido.html',
                                        pedido=pedido,
                                        detalles_pedido=detalles_pedido,
                                        productos_sin_stock=productos_sin_stock,
                                        productos_sin_registro=productos_sin_registro,
                                        total_pedido=total_pedido,
                                        bodega_principal=bodega_principal,
                                        bodegas_activas=bodegas_activas,
                                        perfil_cliente=perfil_cliente,
                                        now=datetime.now(),
                                        current_user=current_user,
                                        error_stock=True)
                flash(error_msg, 'danger')
                return redirect(url_for('admin.admin_procesar_venta_pedido', id_pedido=id_pedido))

        # Si es GET, mostrar formulario de procesamiento
        if request.method == 'GET':
            return render_template('admin/ventas/pedidos/procesar_pedido.html',
                                pedido=pedido,
                                detalles_pedido=detalles_pedido,
                                productos_sin_stock=productos_sin_stock,
                                total_pedido=total_pedido,
                                bodega_principal=bodega_principal,
                                bodegas_activas=bodegas_activas,
                                perfil_cliente=perfil_cliente,
                                now=datetime.now(),
                                current_user=current_user)

        # Si es POST, procesar la venta
        if request.method == 'POST':
            tipo_venta = request.form.get('tipo_venta', 'contado')
            observacion_adicional = request.form.get('observacion_adicional', '')

            with get_db_cursor(commit=True) as cursor:
                # Verificar atómicamente que el pedido siga en estado Aprobado y pertenezca a la empresa
                cursor.execute("""
                    SELECT Estado
                    FROM pedidos
                    WHERE ID_Pedido = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_pedido, id_empresa))
                pedido_check = cursor.fetchone()
                if not pedido_check or pedido_check['Estado'] != 'Aprobado':
                    flash('El pedido ya fue procesado previamente o no se encuentra en estado Aprobado.', 'warning')
                    return redirect(url_for('admin.admin_pedidos_venta'))

                # VALIDACIÓN DE CLIENTE Y VISIBILIDAD DE PRODUCTOS
                cursor.execute("""
                    SELECT tipo_cliente, perfil_cliente, Saldo_Pendiente_Total
                    FROM clientes
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (pedido['ID_Cliente'], id_empresa))

                cliente_data = cursor.fetchone()
                if not cliente_data:
                    flash('Cliente no encontrado', 'danger')
                    return redirect(url_for('admin.admin_pedidos_venta'))

                tipo_cliente = cliente_data['tipo_cliente']
                perfil_cliente = cliente_data['perfil_cliente']
                saldo_actual_cliente = float(cliente_data['Saldo_Pendiente_Total'] or 0)

                productos_invalidos = []
                for detalle in detalles_pedido:
                    producto_id = detalle['ID_Producto']
                    cursor.execute("""
                        SELECT
                            COUNT(*) as valido,
                            p.Descripcion,
                            c.Descripcion as categoria_nombre
                        FROM productos p
                        INNER JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                        INNER JOIN config_visibilidad_categorias cfg ON c.ID_Categoria = cfg.ID_Categoria
                        WHERE p.ID_Producto = %s
                          AND p.ID_Empresa = %s
                          AND cfg.tipo_cliente = %s
                          AND cfg.visible = 1
                          AND LOWER(p.Estado) = 'activo'
                    """, (producto_id, id_empresa, tipo_cliente))

                    resultado = cursor.fetchone()
                    if not resultado or resultado['valido'] == 0:
                        productos_invalidos.append({
                            'id': producto_id,
                            'nombre': resultado['Descripcion'] if resultado else f"ID:{producto_id}",
                            'categoria': resultado['categoria_nombre'] if resultado else 'Desconocida'
                        })

                if productos_invalidos:
                    productos_error = ", ".join([f"{p['nombre']} ({p['categoria']})" for p in productos_invalidos])
                    error_msg = f"Los siguientes productos no están disponibles para este cliente ({tipo_cliente}): {productos_error}"
                    flash(error_msg, 'danger')
                    return redirect(url_for('admin.admin_procesar_venta_pedido', id_pedido=id_pedido))

                # DETERMINAR Y BLOQUEAR STOCK EN LA BODEGA CORRESPONDIENTE (controlando líneas duplicadas)
                asignaciones_despacho = []
                consumido_por_bodega_prod = defaultdict(Decimal)

                for detalle in detalles_pedido:
                    id_producto = detalle['ID_Producto']
                    cantidad_dec = _parse_positive_decimal(detalle.get('Cantidad'))
                    if cantidad_dec is None:
                        flash('Cantidad inválida en los detalles del pedido', 'danger')
                        return redirect(url_for('admin.admin_procesar_venta_pedido', id_pedido=id_pedido))

                    precio_dec = Decimal(str(detalle['Precio_Unitario'] or 0))
                    nombre_producto = detalle.get('Descripcion', f'ID:{id_producto}')

                    bodega_form_val = request.form.get(f'bodega_producto_{id_producto}')
                    id_bodega_deseada = None
                    if bodega_form_val:
                        try:
                            id_bodega_deseada = int(bodega_form_val)
                        except (ValueError, TypeError):
                            id_bodega_deseada = None

                    bodega_elegida = None
                    if id_bodega_deseada:
                        cursor.execute("""
                            SELECT ib.ID_Bodega, b.Nombre as Nombre_Bodega, COALESCE(ib.Existencias, 0) as Stock
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Bodega = %s
                              AND ib.ID_Producto = %s
                              AND b.ID_Empresa = %s
                              AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                            FOR UPDATE
                        """, (id_bodega_deseada, id_producto, id_empresa))
                        cand = cursor.fetchone()
                        if cand:
                            disponible_real = Decimal(str(cand['Stock'])) - consumido_por_bodega_prod[(cand['ID_Bodega'], id_producto)]
                            if disponible_real >= cantidad_dec:
                                bodega_elegida = cand

                    if not bodega_elegida:
                        cursor.execute("""
                            SELECT ib.ID_Bodega, b.Nombre as Nombre_Bodega, COALESCE(ib.Existencias, 0) as Stock
                            FROM inventario_bodega ib
                            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                            WHERE ib.ID_Producto = %s
                              AND (LOWER(b.Estado) IN ('activa', 'activo') OR b.Estado = 1)
                              AND b.ID_Empresa = %s
                            ORDER BY ib.Existencias DESC
                            FOR UPDATE
                        """, (id_producto, id_empresa))
                        candidatas = cursor.fetchall() or []
                        for cand in candidatas:
                            disponible_real = Decimal(str(cand['Stock'])) - consumido_por_bodega_prod[(cand['ID_Bodega'], id_producto)]
                            if disponible_real >= cantidad_dec:
                                bodega_elegida = cand
                                break

                    if not bodega_elegida:
                        stock_total = _obtener_stock_producto_empresa(cursor, id_producto, id_empresa)
                        flash(
                            f'Stock insuficiente para {nombre_producto}. Se necesitan {float(cantidad_dec):.2f} '
                            f'y solo hay {float(stock_total):.2f} disponibles en bodegas.',
                            'danger'
                        )
                        return redirect(url_for('admin.admin_procesar_venta_pedido', id_pedido=id_pedido))

                    id_bodega_despacho = bodega_elegida['ID_Bodega']
                    consumido_por_bodega_prod[(id_bodega_despacho, id_producto)] += cantidad_dec
                    total_linea = cantidad_dec * precio_dec
                    asignaciones_despacho.append({
                        'id_producto': id_producto,
                        'descripcion': nombre_producto,
                        'cantidad': cantidad_dec,
                        'precio': precio_dec,
                        'total_linea': total_linea,
                        'id_bodega': id_bodega_despacho,
                        'nombre_bodega': bodega_elegida['Nombre_Bodega']
                    })

                # Obtener costos reales de última compra por producto para detalle_movimientos_inventario
                costos_compra_cache = {}
                for item in asignaciones_despacho:
                    prod_id = item['id_producto']
                    if prod_id not in costos_compra_cache:
                        costos_compra_cache[prod_id] = _obtener_costo_compra_unitario(cursor, prod_id, id_empresa)

                # 1. Crear factura vinculada al pedido (ID_Pedido)
                observacion_completa = f"Pedido #{id_pedido} - {pedido['Observacion'] or 'Sin observación'}"
                if observacion_adicional:
                    observacion_completa += f" | {observacion_adicional}"

                cursor.execute("""
                    INSERT INTO facturacion (
                        Fecha, IDCliente, Credito_Contado, Observacion,
                        ID_Empresa, ID_Usuario_Creacion, Saldo_Anterior_Cliente, ID_Pedido
                    )
                    VALUES (CURDATE(), %s, %s, %s, %s, %s, %s, %s)
                """, (
                    pedido['ID_Cliente'],
                    2 if tipo_venta == 'reparto' else (1 if tipo_venta == 'credito' else 0),
                    observacion_completa,
                    id_empresa,
                    id_usuario,
                    saldo_actual_cliente,
                    id_pedido
                ))

                id_factura = cursor.lastrowid

                total_venta = Decimal('0')
                movimientos_por_bodega = {}  # { id_bodega: [items] }

                # 2. Procesar productos y crear detalles de facturación
                for item in asignaciones_despacho:
                    total_venta += item['total_linea']

                    cursor.execute("""
                        INSERT INTO detalle_facturacion (
                            ID_Factura, ID_Producto, Cantidad, Costo, Total
                        )
                        VALUES (%s, %s, %s, %s, %s)
                    """, (id_factura, item['id_producto'], item['cantidad'], item['precio'], item['total_linea']))

                    # Actualizar inventario atómicamente verificando existencias suficientes
                    cursor.execute("""
                        UPDATE inventario_bodega
                        SET Existencias = Existencias - %s
                        WHERE ID_Bodega = %s AND ID_Producto = %s AND Existencias >= %s
                    """, (item['cantidad'], item['id_bodega'], item['id_producto'], item['cantidad']))

                    if cursor.rowcount != 1:
                        raise ValueError(f"Stock insuficiente al descontar {item['descripcion']} en {item['nombre_bodega']}")

                    if item['id_bodega'] not in movimientos_por_bodega:
                        movimientos_por_bodega[item['id_bodega']] = []
                    movimientos_por_bodega[item['id_bodega']].append({
                        'id_producto': item['id_producto'],
                        'cantidad': item['cantidad'],
                        'costo': costos_compra_cache[item['id_producto']],
                        'precio': item['precio'],
                        'subtotal': item['total_linea']
                    })

                # 3. Registrar movimientos de inventario por cada bodega despachada
                tipo_compra_mov = 'CREDITO' if tipo_venta in ('reparto', 'credito') else 'CONTADO'
                for id_bodega_mov, items_mov in movimientos_por_bodega.items():
                    cursor.execute("""
                        INSERT INTO movimientos_inventario (
                            ID_TipoMovimiento, ID_Bodega, Fecha, Tipo_Compra,
                            Observacion, ID_Empresa, ID_Usuario_Creacion, Estado,
                            ID_Factura_Venta
                        )
                        VALUES (%s, %s, CURDATE(), %s, %s, %s, %s, 'Activa', %s)
                    """, (
                        id_tipo_movimiento,
                        id_bodega_mov,
                        tipo_compra_mov,
                        observacion_completa,
                        id_empresa,
                        id_usuario,
                        id_factura
                    ))

                    id_movimiento = cursor.lastrowid

                    for item_det in items_mov:
                        cursor.execute("""
                            INSERT INTO detalle_movimientos_inventario (
                                ID_Movimiento, ID_Producto, Cantidad,
                                Costo_Unitario, Precio_Unitario, Subtotal,
                                ID_Usuario_Creacion
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """, (
                            id_movimiento,
                            item_det['id_producto'],
                            item_det['cantidad'],
                            item_det['costo'],
                            item_det['precio'],
                            item_det['subtotal'],
                            id_usuario
                        ))

                # 9. Si es crédito, crear cuenta por cobrar
                if tipo_venta == 'credito':
                    cursor.execute("""
                        INSERT INTO cuentas_por_cobrar (
                            Fecha, ID_Cliente, Num_Documento, Observacion,
                            Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                            ID_Empresa, Saldo_Pendiente, ID_Factura, ID_Usuario_Creacion, Estado
                        )
                        VALUES (CURDATE(), %s, %s, %s, DATE_ADD(CURDATE(), INTERVAL 30 DAY),
                                1, %s, %s, %s, %s, %s, 'Pendiente')
                    """, (
                        pedido['ID_Cliente'],
                        f'FAC-{id_factura:05d}',
                        observacion_completa,
                        total_venta,
                        id_empresa,
                        total_venta,
                        id_factura,
                        id_usuario
                    ))

                    # Actualizar saldo pendiente consolidado del cliente
                    cursor.execute("""
                        UPDATE clientes
                        SET Saldo_Pendiente_Total = COALESCE(Saldo_Pendiente_Total, 0) + %s,
                            Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (total_venta, id_factura, pedido['ID_Cliente'], id_empresa))

                    # Cruce automático de cuentas si el cliente está vinculado como proveedor
                    try:
                        from helpers.cruce_cuentas import procesar_compensacion_vinculada
                        res_cruce = procesar_compensacion_vinculada(
                            cursor,
                            id_cliente=pedido['ID_Cliente'],
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            observacion=f"Compensación automática por Factura #{id_factura}"
                        )
                        if res_cruce.get('success') and res_cruce.get('monto_compensado', 0) > 0:
                            flash(f"ℹ️ {res_cruce.get('mensaje')}", "info")
                    except Exception:
                        logger.exception("Nota cruce de cuentas en factura %s", id_factura)

                # 10. Si es CONTADO, registrar entrada en caja
                if tipo_venta == 'contado':
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto,
                            ID_Factura, ID_Usuario, Referencia_Documento
                        )
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, %s)
                    """, (
                        f'Venta desde pedido #{id_pedido} - Factura #{id_factura} - Cliente: {pedido["Nombre_Cliente"]}',
                        total_venta,
                        id_factura,
                        id_usuario,
                        f'FAC-{id_factura:05d}'
                    ))

                    # Actualizar última fecha de movimiento y última factura en el cliente
                    cursor.execute("""
                        UPDATE clientes
                        SET Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (id_factura, pedido['ID_Cliente'], id_empresa))

                if tipo_venta == 'reparto':
                    cursor.execute("""
                        UPDATE clientes
                        SET Fecha_Ultimo_Movimiento = NOW(),
                            ID_Ultima_Factura = %s
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (id_factura, pedido['ID_Cliente'], id_empresa))

                # 11. Actualizar el estado del pedido a "Entregado"
                cursor.execute("""
                    UPDATE pedidos
                    SET Estado = 'Entregado'
                    WHERE ID_Pedido = %s AND ID_Empresa = %s
                """, (id_pedido, id_empresa))

                # 12. Guardar datos de la venta en la sesión para mostrarlos en el ticket
                session['venta_procesada'] = {
                    'id_factura': id_factura,
                    'id_pedido': id_pedido,
                    'total_venta': float(total_venta),
                    'tipo_venta': tipo_venta,
                    'nombre_cliente': pedido['Nombre_Cliente'],
                    'fecha': datetime.now().strftime('%d/%m/%Y %H:%M:%S')
                }

                # 13. Redirigir directamente al ticket
                return redirect(url_for('admin.admin_generar_ticket', id_factura=id_factura))

    except Exception:
        logger.exception("Error al procesar venta desde pedido %s", id_pedido)
        flash('Error al procesar venta desde pedido', 'danger')
        return redirect(url_for('admin.admin_pedidos_venta'))


@admin_bp.route('/api/pedidos/<int:id_pedido>/productos-consolidados')
@admin_or_bodega_required
def api_productos_consolidados(id_pedido):
    """
    API para obtener productos de un pedido consolidado
    """
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    pcp.ID_Producto,
                    pcp.Cantidad_Total,
                    pr.Descripcion as Nombre_Producto,
                    pr.COD_Producto,
                    pr.Precio_Ruta as Precio_Venta
                FROM pedidos_consolidados_productos pcp
                INNER JOIN pedidos p ON pcp.ID_Pedido = p.ID_Pedido
                INNER JOIN productos pr ON pcp.ID_Producto = pr.ID_Producto
                WHERE pcp.ID_Pedido = %s
                  AND p.ID_Empresa = %s
                ORDER BY pr.Descripcion
            """, (id_pedido, id_empresa))

            productos = cursor.fetchall()

            return jsonify({
                'success': True,
                'data': productos
            })
    except Exception:
        logger.exception("Error en api_productos_consolidados para pedido %s", id_pedido)
        return jsonify({
            'success': False,
            'message': 'Error al obtener productos del pedido consolidado',
            'data': []
        }), 500


@admin_bp.route('/api/clientes/<int:id_cliente>/ultima-factura-productos')
@admin_or_bodega_required
def api_ultima_factura_productos(id_cliente):
    """Obtiene los productos y precios facturados de la última factura activa de un cliente."""
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_Factura, Fecha
                FROM facturacion
                WHERE IDCliente = %s
                  AND Estado = 'Activa'
                  AND ID_Empresa = %s
                ORDER BY Fecha DESC, ID_Factura DESC
                LIMIT 1
            """, (id_cliente, id_empresa))
            factura = cursor.fetchone()

            if not factura:
                return jsonify({'success': True, 'factura': None, 'productos': []})

            cursor.execute("""
                SELECT
                    df.ID_Producto AS id,
                    p.Descripcion AS nombre,
                    p.COD_Producto AS codigo,
                    SUM(df.Cantidad) AS cantidad,
                    MAX(df.Costo) AS precio,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    COALESCE(um.Abreviatura, um.Descripcion, 'Unidad') AS unidad,
                    COALESCE(stk.stock, 0) AS stock
                FROM detalle_facturacion df
                INNER JOIN productos p ON df.ID_Producto = p.ID_Producto
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                LEFT JOIN (
                    SELECT ib.ID_Producto, SUM(ib.Existencias) AS stock
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE b.ID_Empresa = %s
                      AND LOWER(b.Estado) = 'activa'
                    GROUP BY ib.ID_Producto
                ) stk ON stk.ID_Producto = p.ID_Producto
                WHERE df.ID_Factura = %s
                  AND p.ID_Empresa = %s
                  AND LOWER(p.Estado) = 'activo'
                GROUP BY
                    df.ID_Producto, p.Descripcion, p.COD_Producto,
                    p.Precio_Mercado, p.Precio_Mayorista, p.Precio_Ruta,
                    um.Abreviatura, um.Descripcion, stk.stock
                HAVING stock > 0
                ORDER BY p.Descripcion
            """, (id_empresa, factura['ID_Factura'], id_empresa))
            productos = cursor.fetchall()

            productos_formateados = []
            for prod in productos:
                stock_disp = float(prod['stock'] or 0)
                cant_orig = float(prod['cantidad'] or 0)
                cantidad_segura = round(min(cant_orig, stock_disp), 2) if cant_orig > 0 else min(1.0, stock_disp)
                precio_fact = float(prod['precio'] or 0)
                if precio_fact <= 0:
                    precio_fact = float(prod['Precio_Mercado'] or prod['Precio_Mayorista'] or prod['Precio_Ruta'] or 0)
                if cantidad_segura <= 0 or precio_fact <= 0:
                    continue
                productos_formateados.append({
                    'id': int(prod['id']),
                    'nombre': prod['nombre'],
                    'codigo': prod['codigo'] or '',
                    'cantidad': cantidad_segura,
                    'precio': precio_fact,
                    'unidad': prod['unidad'] or 'Unidad',
                    'stock': stock_disp
                })

            return jsonify({
                'success': True,
                'factura': {
                    'id': factura['ID_Factura'],
                    'numero': factura['ID_Factura'],
                    'fecha': str(factura['Fecha']) if factura['Fecha'] else ''
                },
                'productos': productos_formateados
            })
    except Exception:
        logger.exception("Error en api_ultima_factura_productos para cliente %s", id_cliente)
        return jsonify({
            'success': False,
            'message': 'Error al obtener productos de la última factura del cliente',
            'productos': []
        }), 500


@admin_bp.route('/api/notificaciones/pedidos')
@admin_bp.route('/api/notificaciones/precios-personalizados')
@admin_or_bodega_required
def api_notificaciones_precios_personalizados():
    """Devuelve todos los pedidos pendientes de facturar para la campanita y notificaciones PWA (se eliminan al facturarse)."""
    try:
        id_empresa = get_empresa_id()
        pedidos_pendientes = obtener_notificaciones_pedidos_pendientes(id_empresa, limit=20)
        notificaciones = []
        for item in pedidos_pendientes:
            notificaciones.append({
                **item,
                'url': url_for('admin.ver_pedido', id_pedido=item['id_pedido'])
            })
        return jsonify({
            'success': True,
            'total': len(notificaciones),
            'notificaciones': notificaciones
        })
    except Exception:
        logger.exception("Error en api_notificaciones_precios_personalizados")
        return jsonify({
            'success': False,
            'total': 0,
            'notificaciones': []
        }), 500


@admin_bp.route('/api/push/vapid-public-key')
@admin_or_bodega_required
def api_push_vapid_public_key():
    """Devuelve la llave pública VAPID para suscribir navegadores/celulares a notificaciones Web Push."""
    try:
        if not WEBPUSH_DISPONIBLE:
            return jsonify({'success': False, 'available': False, 'public_key': None})
        pub, _ = obtener_llaves_vapid()
        return jsonify({
            'success': bool(pub),
            'available': bool(pub),
            'public_key': pub,
        })
    except Exception:
        logger.exception("Error en api_push_vapid_public_key")
        return jsonify({'success': False, 'available': False, 'public_key': None}), 500


@admin_bp.route('/api/push/subscribe', methods=['POST'])
@admin_or_bodega_required
def api_push_subscribe():
    """Registra la suscripción Web Push del dispositivo actual."""
    try:
        data = request.get_json(silent=True) or {}
        subscription = data.get('subscription') or data
        id_empresa = get_empresa_id()
        rol = getattr(current_user, 'rol', '')
        ok = guardar_suscripcion_push(subscription, current_user.id, rol, id_empresa)
        if not ok:
            return jsonify({'success': False, 'message': 'Suscripción Web Push inválida'}), 400
        return jsonify({'success': True, 'message': 'Dispositivo suscrito a notificaciones externas'})
    except Exception:
        logger.exception("Error en api_push_subscribe")
        return jsonify({'success': False, 'message': 'No se pudo guardar la suscripción push'}), 500


@admin_bp.route('/api/push/unsubscribe', methods=['POST'])
@admin_or_bodega_required
def api_push_unsubscribe():
    """Elimina la suscripción Web Push del dispositivo actual."""
    try:
        data = request.get_json(silent=True) or {}
        endpoint = (data.get('endpoint') or '').strip()
        if not endpoint:
            return jsonify({'success': False, 'message': 'Endpoint requerido'}), 400
        eliminar_suscripcion_push(endpoint)
        return jsonify({'success': True})
    except Exception:
        logger.exception("Error en api_push_unsubscribe")
        return jsonify({'success': False}), 500


@admin_bp.route('/api/push/test', methods=['POST'])
@admin_or_bodega_required
def api_push_test():
    """Envía una notificación Web Push de prueba al dispositivo actual."""
    try:
        data = request.get_json(silent=True) or {}
        subscription = data.get('subscription') or data
        if not subscription.get('endpoint') or not subscription.get('keys'):
            return jsonify({'success': False, 'message': 'Suscripción no disponible en este dispositivo'}), 400
        ok, status = enviar_push_a_suscripcion(
            subscription,
            {
                'title': 'Notificaciones FerDel activas',
                'body': 'Recibirás alertas fuera de la app cuando se registre un nuevo pedido.',
                'url': url_for('admin.admin_dashboard') if getattr(current_user, 'rol', '') == 'Administrador' else url_for('bodega.bodega_dashboard'),
                'tag': 'ferdel-push-test',
            },
        )
        if ok:
            return jsonify({'success': True, 'status': status})
        return jsonify({'success': False, 'status': status, 'message': 'El servicio push no aceptó la prueba'}), 502
    except Exception:
        logger.exception("Error en api_push_test")
        return jsonify({'success': False, 'message': 'Error enviando notificación de prueba'}), 500


