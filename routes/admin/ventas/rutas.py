# -*- coding: utf-8 -*-
import logging
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from helpers.formatters import format_cantidad
from helpers.reclasificaciones import (
    ReclasificacionError,
    ejecutar_reclasificacion_ruta,
    anular_reclasificacion_ruta,
    listar_reclasificaciones_ruta,
)
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)
_FACTURACION_RUTA_TIENE_DESCUENTO = None


def _liberar_vehiculo_si_libre(cursor, id_vehiculo, empresa_id, excluir_asignacion_id=None):
    """Marca un vehículo como Disponible solo si ninguna otra asignación activa lo utiliza."""
    if not id_vehiculo:
        return
    if excluir_asignacion_id is not None:
        cursor.execute("""
            SELECT COUNT(*) AS en_uso
            FROM asignacion_vendedores
            WHERE ID_Vehiculo = %s
              AND Estado = 'Activa'
              AND ID_Empresa = %s
              AND ID_Asignacion != %s
        """, (id_vehiculo, empresa_id, excluir_asignacion_id))
    else:
        cursor.execute("""
            SELECT COUNT(*) AS en_uso
            FROM asignacion_vendedores
            WHERE ID_Vehiculo = %s
              AND Estado = 'Activa'
              AND ID_Empresa = %s
        """, (id_vehiculo, empresa_id))
    row = cursor.fetchone() or {}
    if int(row.get('en_uso') or 0) == 0:
        cursor.execute("""
            UPDATE vehiculos
            SET Estado = 'Disponible'
            WHERE ID_Vehiculo = %s AND ID_Empresa = %s
        """, (id_vehiculo, empresa_id))


@admin_bp.route('/monitoreo-vendedores')
@admin_required
@bitacora_decorator("MONITOREO-VENDEDORES")
def admin_monitoreo_vendedores():
    """Panel de monitoreo de vendedores - Vista principal y API"""
    global _FACTURACION_RUTA_TIENE_DESCUENTO
    try:
        id_empresa = get_empresa_id()
        vendedor_id = request.args.get('id', type=int)

        # Si es petición API (tiene id)
        if vendedor_id:
            with get_db_cursor(commit=False) as cursor:
                # Verificar que el vendedor exista y pertenezca a la empresa
                cursor.execute("""
                    SELECT ID_Usuario, NombreUsuario
                    FROM usuarios
                    WHERE ID_Usuario = %s AND ID_Empresa = %s
                """, (vendedor_id, id_empresa))
                vendedor_info = cursor.fetchone()
                if not vendedor_info:
                    return jsonify({
                        'success': False,
                        'error': 'Vendedor no encontrado'
                    }), 404

                fecha_str = request.args.get('fecha')
                if fecha_str:
                    try:
                        fecha_consulta = datetime.strptime(fecha_str, '%Y-%m-%d').date()
                    except ValueError:
                        return jsonify({
                            'success': False,
                            'error': 'Formato de fecha inválido. Use YYYY-MM-DD'
                        }), 400
                else:
                    fecha_consulta = date.today()

                # Obtener asignación del vendedor (activa o finalizada en la fecha consultada)
                cursor.execute("""
                    SELECT av.ID_Asignacion, av.ID_Ruta, av.ID_Vehiculo,
                           r.Nombre_Ruta, r.Descripcion,
                           av.Fecha_Asignacion, av.Hora_Inicio, av.Hora_Fin,
                           v.Placa as VehiculoPlaca, av.Estado
                    FROM asignacion_vendedores av
                    LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                    WHERE av.ID_Usuario = %s
                      AND av.ID_Empresa = %s
                      AND (
                        (av.Estado = 'Activa' AND DATE(av.Fecha_Asignacion) <= %s)
                        OR
                        (av.Estado = 'Finalizada' AND DATE(av.Fecha_Asignacion) <= %s AND DATE(COALESCE(av.Fecha_Finalizacion, av.Fecha_Asignacion)) >= %s)
                      )
                    ORDER BY CASE WHEN av.Estado = 'Activa' THEN 0 ELSE 1 END,
                             av.Fecha_Asignacion DESC, av.ID_Asignacion DESC
                    LIMIT 1
                """, (vendedor_id, id_empresa, fecha_consulta, fecha_consulta, fecha_consulta))
                asignacion = cursor.fetchone()

                if not asignacion:
                    return jsonify({
                        'success': False,
                        'error': 'El vendedor no tiene una ruta asignada en esta fecha'
                    }), 404

                id_asignacion = asignacion['ID_Asignacion']
                id_ruta = asignacion.get('ID_Ruta')

                # CAJA EN EFECTIVO (desde movimientos_caja_ruta para la asignación, consistente con calcular_saldo_caja_ruta)
                cursor.execute("""
                    SELECT
                        COALESCE(SUM(CASE WHEN Tipo = 'APERTURA' THEN Monto ELSE 0 END), 0) as total_apertura,
                        COALESCE(SUM(CASE WHEN Tipo = 'VENTA' AND (Tipo_Pago = 'CONTADO' OR Tipo_Pago IS NULL) AND (ID_MetodoPago = 1 OR ID_MetodoPago IS NULL) THEN Monto ELSE 0 END), 0) as total_ventas_efectivo,
                        COALESCE(SUM(CASE WHEN Tipo = 'ABONO' AND (ID_MetodoPago = 1 OR ID_MetodoPago IS NULL) THEN Monto ELSE 0 END), 0) as total_abonos_efectivo,
                        COALESCE(SUM(CASE WHEN Tipo = 'GASTO' THEN Monto ELSE 0 END), 0) as total_gastos
                    FROM movimientos_caja_ruta
                    WHERE ID_Asignacion = %s
                      AND DATE(Fecha) <= %s
                      AND Estado = 'ACTIVO'
                """, (id_asignacion, fecha_consulta))
                caja_row = cursor.fetchone() or {}
                apertura = float(caja_row.get('total_apertura') or 0.0)
                ventas_efectivo = float(caja_row.get('total_ventas_efectivo') or 0.0)
                abonos_efectivo = float(caja_row.get('total_abonos_efectivo') or 0.0)
                gastos_caja = float(caja_row.get('total_gastos') or 0.0)

                # Total de efectivo en caja = apertura + ventas_efectivo + abonos_efectivo - gastos_caja
                caja_total = apertura + ventas_efectivo + abonos_efectivo - gastos_caja

                # ABONOS REGISTRADOS EN LA FECHA (todos los métodos de pago, AGRUPADOS por cliente y método)
                cursor.execute("""
                    SELECT
                        ad.ID_Cliente,
                        c.Nombre as cliente,
                        COALESCE(mp.Nombre, 'Efectivo') as metodo_pago,
                        COALESCE(SUM(ad.Monto_Aplicado), 0) as monto,
                        COUNT(DISTINCT COALESCE(CAST(ad.ID_Movimiento_Caja AS CHAR), CAST(ad.Fecha AS CHAR))) as cantidad_abonos,
                        COUNT(ad.ID_Detalle) as cantidad_facturas,
                        GROUP_CONCAT(DISTINCT COALESCE(cc.Num_Documento, 'Saldo General') ORDER BY cc.Num_Documento SEPARATOR ', ') as documentos,
                        MAX(ad.Fecha) as ultima_fecha
                    FROM abonos_detalle ad
                    INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
                    LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
                    LEFT JOIN cuentas_por_cobrar cc ON ad.ID_CuentaCobrar = cc.ID_Movimiento
                    LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                    WHERE ad.ID_Asignacion = %s
                      AND c.ID_Empresa = %s
                      AND DATE(ad.Fecha) = %s
                      AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                    GROUP BY ad.ID_Cliente, c.Nombre, COALESCE(mp.Nombre, 'Efectivo')
                    ORDER BY ultima_fecha DESC
                """, (id_asignacion, id_empresa, fecha_consulta))
                abonos_hoy = cursor.fetchall() or []

                # LISTA DE GASTOS DEL DÍA EN EFECTIVO (para mostrar)
                cursor.execute("""
                    SELECT
                        ID_Movimiento,
                        Concepto,
                        Monto,
                        Fecha
                    FROM movimientos_caja_ruta
                    WHERE ID_Asignacion = %s
                      AND DATE(Fecha) = %s
                      AND Tipo = 'GASTO'
                      AND Estado = 'ACTIVO'
                    ORDER BY Fecha DESC
                """, (id_asignacion, fecha_consulta))
                gastos_hoy = cursor.fetchall() or []
                total_gastos_dia = sum(float(g['Monto'] or 0) for g in gastos_hoy)

                # CARGAS DE COMBUSTIBLE POR CONVENIO (Estación San José - no descuentan efectivo de caja)
                cursor.execute("""
                    SELECT
                        gg.ID_Gasto,
                        gg.Monto,
                        gg.Fecha_Registro,
                        gg.Descripcion,
                        gvd.Kilometraje,
                        COALESCE(gvd.Taller, 'Estación de Servicio San José') as Gasolinera
                    FROM gastos_generales gg
                    LEFT JOIN gastos_vehiculo_detalle gvd ON gg.ID_Gasto = gvd.ID_Gasto
                    WHERE gg.ID_Usuario_Registro = %s
                      AND gg.ID_Empresa = %s
                      AND DATE(gg.Fecha) = %s
                      AND UPPER(gg.Estado) = 'ACTIVO'
                      AND (UPPER(gvd.Tipo_Mantenimiento) = 'COMBUSTIBLE' OR gg.Descripcion LIKE %s)
                    ORDER BY gg.ID_Gasto DESC
                """, (vendedor_id, id_empresa, fecha_consulta, 'Carga de combustible%'))
                cargas_combustible = cursor.fetchall() or []
                total_combustible = sum(float(c['Monto'] or 0) for c in cargas_combustible)

                # Inventario actual en ruta (usando el último precio facturado en la asignación o Precio_Ruta como respaldo)
                cursor.execute("""
                    SELECT ir.ID_Producto,
                           p.COD_Producto as Codigo,
                           p.Descripcion as NombreProducto,
                           p.ID_Categoria,
                           p.Unidad_Medida,
                           COALESCE(um.Descripcion, 'Unidad') as NombreUnidad,
                           COALESCE(um.Abreviatura, 'UND') as UnidadAbrev,
                           COALESCE(cp.Descripcion, '') as Categoria,
                           ir.Cantidad,
                           COALESCE(
                               (SELECT dfr.Precio
                                FROM detalle_facturacion_ruta dfr
                                INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                                WHERE fr.ID_Asignacion = %s
                                  AND fr.ID_Empresa = %s
                                  AND fr.Estado = 'Activa'
                                  AND dfr.ID_Producto = ir.ID_Producto
                                  AND dfr.Precio > 0
                                ORDER BY fr.ID_FacturaRuta DESC
                                LIMIT 1),
                               p.Precio_Ruta,
                               0
                           ) as PrecioVenta
                    FROM inventario_ruta ir
                    INNER JOIN productos p ON ir.ID_Producto = p.ID_Producto
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    LEFT JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                    WHERE ir.ID_Asignacion = %s
                      AND p.ID_Empresa = %s
                      AND ir.Cantidad > 0
                    ORDER BY p.Descripcion ASC
                """, (id_asignacion, id_empresa, id_asignacion, id_empresa))
                inventario = cursor.fetchall() or []

                reclasificaciones = listar_reclasificaciones_ruta(
                    cursor, id_asignacion, id_empresa=id_empresa, incluir_anuladas=True
                )

                cursor.execute("""
                    SELECT p.ID_Producto, p.Descripcion, p.ID_Categoria, p.Unidad_Medida,
                           COALESCE(p.Precio_Ruta, 0) as Precio_Ruta,
                           COALESCE(um.Descripcion, 'Unidad') as NombreUnidad,
                           COALESCE(um.Abreviatura, 'UND') as UnidadAbrev
                    FROM productos p
                    LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                    WHERE p.ID_Empresa = %s
                      AND LOWER(p.Estado) = 'activo'
                      AND p.ID_Categoria IS NOT NULL
                      AND p.Unidad_Medida IS NOT NULL
                    ORDER BY p.Descripcion ASC
                """, (id_empresa,))
                productos_activos = cursor.fetchall() or []

                # Cuentas a crédito y sus saldos actuales (desde cuentas_por_cobrar)
                if id_ruta:
                    cursor.execute("""
                        SELECT cxc.ID_Movimiento,
                               COALESCE(cxc.Num_Documento, CONCAT('CXC-', cxc.ID_Movimiento)) as Num_Documento,
                               c.Nombre as NombreCliente,
                               COALESCE(cxc.Monto_Movimiento, 0) as Monto_Original,
                               COALESCE(cxc.Saldo_Pendiente, 0) as Saldo_Actual,
                               COALESCE(c.Saldo_Pendiente_Total, 0) as Saldo_Cliente,
                               cxc.Fecha,
                               cxc.Fecha_Vencimiento,
                               CASE
                                   WHEN cxc.Fecha_Vencimiento IS NOT NULL AND cxc.Fecha_Vencimiento < CURDATE() THEN 'Vencida'
                                   ELSE cxc.Estado
                               END as Estado_Cuenta,
                               CASE WHEN fr.ID_Asignacion = %s THEN 1 ELSE 0 END as Es_Asignacion_Actual
                        FROM cuentas_por_cobrar cxc
                        INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                        LEFT JOIN facturacion_ruta fr ON cxc.ID_FacturaRuta = fr.ID_FacturaRuta
                        WHERE cxc.Estado IN ('Pendiente', 'Vencida')
                          AND cxc.Saldo_Pendiente > 0
                          AND c.ID_Empresa = %s
                          AND (fr.ID_Asignacion = %s OR c.ID_Ruta = %s)
                        ORDER BY Es_Asignacion_Actual DESC, cxc.Fecha_Vencimiento ASC, cxc.ID_Movimiento DESC
                    """, (id_asignacion, id_empresa, id_asignacion, id_ruta))
                else:
                    cursor.execute("""
                        SELECT cxc.ID_Movimiento,
                               COALESCE(cxc.Num_Documento, CONCAT('CXC-', cxc.ID_Movimiento)) as Num_Documento,
                               c.Nombre as NombreCliente,
                               COALESCE(cxc.Monto_Movimiento, 0) as Monto_Original,
                               COALESCE(cxc.Saldo_Pendiente, 0) as Saldo_Actual,
                               COALESCE(c.Saldo_Pendiente_Total, 0) as Saldo_Cliente,
                               cxc.Fecha,
                               cxc.Fecha_Vencimiento,
                               CASE
                                   WHEN cxc.Fecha_Vencimiento IS NOT NULL AND cxc.Fecha_Vencimiento < CURDATE() THEN 'Vencida'
                                   ELSE cxc.Estado
                               END as Estado_Cuenta,
                               CASE WHEN fr.ID_Asignacion = %s THEN 1 ELSE 0 END as Es_Asignacion_Actual
                        FROM cuentas_por_cobrar cxc
                        INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                        LEFT JOIN facturacion_ruta fr ON cxc.ID_FacturaRuta = fr.ID_FacturaRuta
                        WHERE cxc.Estado IN ('Pendiente', 'Vencida')
                          AND cxc.Saldo_Pendiente > 0
                          AND c.ID_Empresa = %s
                          AND (fr.ID_Asignacion = %s OR cxc.ID_Usuario_Creacion = %s)
                        ORDER BY Es_Asignacion_Actual DESC, cxc.Fecha_Vencimiento ASC, cxc.ID_Movimiento DESC
                    """, (id_asignacion, id_empresa, id_asignacion, vendedor_id))
                facturas_pendientes = cursor.fetchall() or []

                # Resumen del día (facturas únicas activas y monto neto) - cachear verificación de columna Descuento
                if _FACTURACION_RUTA_TIENE_DESCUENTO is None:
                    cursor.execute("SHOW COLUMNS FROM facturacion_ruta LIKE 'Descuento'")
                    _FACTURACION_RUTA_TIENE_DESCUENTO = bool(cursor.fetchone())
                tiene_descuento = _FACTURACION_RUTA_TIENE_DESCUENTO
                expr_neto = (
                    "GREATEST(0, COALESCE(SUM(dfr.Cantidad * dfr.Precio), 0) - COALESCE(fr.Descuento, 0))"
                    if tiene_descuento
                    else "COALESCE(SUM(dfr.Cantidad * dfr.Precio), 0)"
                )
                group_desc = ", fr.Descuento" if tiene_descuento else ""

                cursor.execute(f"""
                    SELECT COUNT(*) as total_facturas,
                           COALESCE(SUM(sub.Neto), 0) as total_vendido,
                           COALESCE(SUM(CASE WHEN sub.Credito_Contado = 1 THEN sub.Neto ELSE 0 END), 0) as total_contado,
                           COALESCE(SUM(CASE WHEN sub.Credito_Contado = 2 THEN sub.Neto ELSE 0 END), 0) as total_credito
                    FROM (
                        SELECT fr.ID_FacturaRuta, fr.Credito_Contado, {expr_neto} as Neto
                        FROM facturacion_ruta fr
                        JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                        WHERE fr.ID_Asignacion = %s
                          AND fr.ID_Empresa = %s
                          AND DATE(fr.Fecha) = %s
                          AND fr.Estado = 'Activa'
                        GROUP BY fr.ID_FacturaRuta, fr.Credito_Contado{group_desc}
                    ) sub
                """, (id_asignacion, id_empresa, fecha_consulta))
                resumen = cursor.fetchone() or {}

                return jsonify({
                    'success': True,
                    'vendedor': {
                        'id': vendedor_info['ID_Usuario'],
                        'nombre': vendedor_info['NombreUsuario']
                    },
                    'fecha_consulta': fecha_consulta.isoformat(),
                    'ruta': {
                        'asignacion_id': id_asignacion,
                        'nombre': asignacion['Nombre_Ruta'] or 'Sin nombre',
                        'vehiculo': asignacion.get('VehiculoPlaca', 'N/A'),
                        'hora_inicio': str(asignacion['Hora_Inicio']) if asignacion['Hora_Inicio'] else None,
                        'hora_fin': str(asignacion['Hora_Fin']) if asignacion['Hora_Fin'] else None,
                        'estado': asignacion.get('Estado', 'Activa')
                    },
                    'caja': {
                        'apertura': apertura,
                        'ventas_efectivo': ventas_efectivo,
                        'abonos_efectivo': abonos_efectivo,
                        'gastos': gastos_caja,
                        'total': caja_total
                    },
                    'inventario': [{
                        'id_producto': int(i['ID_Producto']),
                        'codigo': i.get('Codigo') or '',
                        'nombre': i['NombreProducto'],
                        'id_categoria': i.get('ID_Categoria'),
                        'categoria': i.get('Categoria') or '',
                        'unidad_medida': i.get('Unidad_Medida'),
                        'unidad_nombre': i.get('NombreUnidad') or 'Unidad',
                        'unidad_abrev': i.get('UnidadAbrev') or 'UND',
                        'cantidad': float(i['Cantidad'] or 0),
                        'cantidad_fmt': format_cantidad(i['Cantidad'] or 0, i.get('NombreUnidad') or 'UND'),
                        'precio': float(i['PrecioVenta'] or 0)
                    } for i in inventario],
                    'reclasificaciones': [{
                        'id': int(rc['ID_Reclasificacion']),
                        'codigo': rc['Codigo'],
                        'origen': rc['Producto_Origen'],
                        'destino': rc['Producto_Destino'],
                        'cantidad_texto': rc['Cantidad_Texto'],
                        'diferencia_valor': rc['Diferencia_Valor'],
                        'usuario': rc.get('Usuario_Registra') or '-',
                        'fecha': rc['Fecha_Registro_Str'],
                        'hora': rc['Hora_Registro_Str'],
                        'estado': rc['Estado'],
                        'observacion': rc.get('Observacion') or '',
                        'motivo_anulacion': rc.get('Motivo_Anulacion') or ''
                    } for rc in reclasificaciones],
                    'productos_activos': [{
                        'id': int(p['ID_Producto']),
                        'nombre': p['Descripcion'],
                        'id_categoria': p.get('ID_Categoria'),
                        'unidad_medida': p.get('Unidad_Medida'),
                        'precio_ruta': float(p['Precio_Ruta'] or 0),
                        'unidad_nombre': p.get('NombreUnidad') or 'Unidad',
                        'unidad_abrev': p.get('UnidadAbrev') or 'UND'
                    } for p in productos_activos],
                    'facturas_pendientes': [{
                        'documento': f['Num_Documento'],
                        'cliente': f['NombreCliente'],
                        'monto_original': float(f['Monto_Original'] or 0),
                        'total': float(f['Saldo_Actual'] or 0),
                        'saldo_actual': float(f['Saldo_Actual'] or 0),
                        'saldo_cliente': float(f['Saldo_Cliente'] or 0),
                        'fecha': f['Fecha'].strftime('%d/%m/%Y') if hasattr(f.get('Fecha'), 'strftime') else (str(f['Fecha']) if f.get('Fecha') else 'N/A'),
                        'fecha_vencimiento': f['Fecha_Vencimiento'].strftime('%d/%m/%Y') if hasattr(f.get('Fecha_Vencimiento'), 'strftime') else (str(f['Fecha_Vencimiento']) if f.get('Fecha_Vencimiento') else 'N/A'),
                        'estado': f['Estado_Cuenta'],
                        'es_asignacion_actual': bool(f['Es_Asignacion_Actual'])
                    } for f in facturas_pendientes],
                    'abonos_hoy': [{
                        'cliente': a['cliente'],
                        'monto': float(a['monto'] or 0),
                        'metodo_pago': a['metodo_pago'],
                        'cantidad_abonos': int(a['cantidad_abonos'] or 1),
                        'cantidad_facturas': int(a['cantidad_facturas'] or 1),
                        'documentos': a.get('documentos') or '',
                        'fecha': a['ultima_fecha'].isoformat() if a.get('ultima_fecha') else None
                    } for a in abonos_hoy],
                    'gastos_hoy': [{
                        'concepto': g['Concepto'],
                        'monto': float(g['Monto']),
                        'fecha': g['Fecha'].isoformat() if g['Fecha'] else None,
                        'es_convenio': False
                    } for g in gastos_hoy] + [{
                        'concepto': f"Combustible ({'Km ' + str(c['Kilometraje']) if c.get('Kilometraje') else 'Ruta'}) - Convenio {c['Gasolinera']}",
                        'monto': float(c['Monto']),
                        'fecha': c['Fecha_Registro'].isoformat() if c.get('Fecha_Registro') else None,
                        'es_convenio': True
                    } for c in cargas_combustible],
                    'resumen': {
                        'total_facturas': int(resumen.get('total_facturas') or 0),
                        'total_vendido': float(resumen.get('total_vendido') or 0),
                        'total_contado': float(resumen.get('total_contado') or 0),
                        'total_credito': float(resumen.get('total_credito') or 0),
                        'total_abonos': sum(int(a['cantidad_abonos'] or 1) for a in abonos_hoy),
                        'total_abonos_agrupados': len(abonos_hoy),
                        'total_abonos_monto': sum(float(a['monto'] or 0) for a in abonos_hoy),
                        'total_gastos': total_gastos_dia,
                        'total_gastos_cantidad': len(gastos_hoy),
                        'total_combustible_convenio': total_combustible,
                        'total_combustible_cantidad': len(cargas_combustible)
                    }
                })

        # Cargar página principal
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT u.ID_Usuario, u.NombreUsuario
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                WHERE u.ID_Empresa = %s
                  AND LOWER(r.Nombre_Rol) = 'vendedor'
                  AND UPPER(u.Estado) = 'ACTIVO'
                ORDER BY u.NombreUsuario
            """, (id_empresa,))
            vendedores = cursor.fetchall()

            hoy = date.today().isoformat()
            api_url = url_for('admin.admin_monitoreo_vendedores')

            return render_template(
                'admin/ventas/monitoreo/monitore_vendedores.html',
                vendedores=vendedores,
                hoy=hoy,
                api_url=api_url
            )

    except Exception:
        logger.exception("Error en admin_monitoreo_vendedores")
        if request.args.get('id'):
            return jsonify({'success': False, 'error': 'Error interno al consultar el monitoreo del vendedor'}), 500
        flash('Error al cargar el monitoreo de vendedores', 'danger')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/monitoreo-vendedores/reclasificacion', methods=['POST'])
@admin_required
@bitacora_decorator("RECLASIFICAR_PRODUCTO_RUTA_ADMIN")
def admin_reclasificar_producto_ruta():
    """Permite al administrador registrar una reclasificación en una ruta activa."""
    try:
        id_empresa = get_empresa_id()
        payload = request.get_json(silent=True) or request.form
        with get_db_cursor(commit=True) as cursor:
            res = ejecutar_reclasificacion_ruta(
                cursor=cursor,
                id_asignacion=payload.get('id_asignacion'),
                id_producto_origen=payload.get('id_producto_origen'),
                id_producto_destino=payload.get('id_producto_destino'),
                id_usuario=current_user.id,
                id_empresa=id_empresa,
                cajillas=payload.get('cajillas'),
                unidades=payload.get('unidades'),
                cantidad_decimal=payload.get('cantidad'),
                observacion=payload.get('observacion') or '',
            )
        return jsonify({
            'success': True,
            'message': f"Reclasificación {res['codigo']} registrada ({res['cantidad_texto']}: {res['origen']} → {res['destino']}).",
            'data': {
                'id_reclasificacion': res['id_reclasificacion'],
                'codigo': res['codigo'],
            }
        })
    except ReclasificacionError as re_err:
        return jsonify({'success': False, 'error': str(re_err)}), 400
    except Exception:
        logger.exception("Error en admin_reclasificar_producto_ruta")
        return jsonify({'success': False, 'error': 'Error interno al registrar la reclasificación.'}), 500


@admin_bp.route('/monitoreo-vendedores/reclasificacion/anular/<int:id_reclasificacion>', methods=['POST'])
@admin_required
@bitacora_decorator("ANULAR_RECLASIFICACION_RUTA_ADMIN")
def admin_anular_reclasificacion_ruta(id_reclasificacion):
    """Permite al administrador revertir una reclasificación en una ruta activa."""
    try:
        id_empresa = get_empresa_id()
        payload = request.get_json(silent=True) or request.form
        motivo = (payload.get('motivo') or 'Revertida por administrador').strip()
        with get_db_cursor(commit=True) as cursor:
            res = anular_reclasificacion_ruta(
                cursor=cursor,
                id_reclasificacion=id_reclasificacion,
                id_usuario=current_user.id,
                id_empresa=id_empresa,
                motivo=motivo,
            )
        return jsonify({
            'success': True,
            'message': f"Reclasificación {res['codigo']} revertida ({res['cantidad_texto']} devueltos a {res['origen']})."
        })
    except ReclasificacionError as re_err:
        return jsonify({'success': False, 'error': str(re_err)}), 400
    except Exception:
        logger.exception("Error en admin_anular_reclasificacion_ruta")
        return jsonify({'success': False, 'error': 'Error interno al revertir la reclasificación.'}), 500


@admin_bp.route('/admin/catalogos/rutas/asignacion')
@admin_required
def admin_asignacion_rutas():
    """Vista principal para gestionar asignaciones de rutas"""
    try:
        empresa_id = get_empresa_id()

        if not empresa_id:
            flash('No se ha identificado la empresa', 'danger')
            return redirect(url_for('admin.admin_dashboard'))
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener asignaciones activas
            cursor.execute("""
                SELECT 
                    a.ID_Asignacion,
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta,
                    r.ID_Ruta,
                    v.ID_Vehiculo,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    CONCAT(v.Placa, ' - ', v.Marca, ' ', v.Modelo) AS Vehiculo_Completo,
                    a.Fecha_Asignacion,
                    a.Fecha_Finalizacion,
                    a.Estado AS Estado_Asignacion,
                    ua.NombreUsuario AS Asignado_Por,
                    rol.Nombre_Rol AS Rol_Vendedor,
                    a.Hora_Inicio,
                    a.Hora_Fin,
                    a.ID_Usuario_Asigna
                FROM asignacion_vendedores a
                LEFT JOIN usuarios u ON a.ID_Usuario = u.ID_Usuario
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON a.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN usuarios ua ON a.ID_Usuario_Asigna = ua.ID_Usuario
                WHERE a.ID_Empresa = %s
                ORDER BY a.ID_Asignacion DESC, a.Estado
                LIMIT 10
            """, (empresa_id,))
            asignaciones_raw = cursor.fetchall()
            
            # Verificar el tipo de datos devuelto
            if asignaciones_raw:
                pass
            
            # Procesar asignaciones para formatear correctamente
            asignaciones = []
            for asignacion in asignaciones_raw:
                # Crear una copia del diccionario si ya es un diccionario
                if isinstance(asignacion, dict):
                    asignacion_dict = asignacion.copy()
                else:
                    # Si es una tupla, convertir a diccionario
                    asignacion_dict = {}
                    for i, col in enumerate(cursor.description):
                        col_name = col[0]
                        value = asignacion[i]
                        asignacion_dict[col_name] = value
                
                # Formatear fechas
                if asignacion_dict.get('Fecha_Asignacion'):
                    fecha_val = asignacion_dict['Fecha_Asignacion']
                    if isinstance(fecha_val, (datetime, date)):
                        asignacion_dict['Fecha_Asignacion_fmt'] = fecha_val.strftime('%d/%m/%Y')
                    else:
                        # Convertir a string y tomar los primeros 10 caracteres
                        fecha_str = str(fecha_val)
                        asignacion_dict['Fecha_Asignacion_fmt'] = fecha_str[:10] if len(fecha_str) >= 10 else fecha_str
                else:
                    asignacion_dict['Fecha_Asignacion_fmt'] = None
                
                if asignacion_dict.get('Fecha_Finalizacion'):
                    fecha_val = asignacion_dict['Fecha_Finalizacion']
                    if isinstance(fecha_val, (datetime, date)):
                        asignacion_dict['Fecha_Finalizacion_fmt'] = fecha_val.strftime('%d/%m/%Y')
                    else:
                        # Convertir a string y tomar los primeros 10 caracteres
                        fecha_str = str(fecha_val)
                        asignacion_dict['Fecha_Finalizacion_fmt'] = fecha_str[:10] if len(fecha_str) >= 10 else fecha_str
                else:
                    asignacion_dict['Fecha_Finalizacion_fmt'] = None
                
                # Formatear horas
                if asignacion_dict.get('Hora_Inicio'):
                    hora_val = asignacion_dict['Hora_Inicio']
                    if isinstance(hora_val, timedelta):
                        total_seconds = int(hora_val.total_seconds())
                        hours = total_seconds // 3600
                        minutes = (total_seconds % 3600) // 60
                        asignacion_dict['Hora_Inicio_fmt'] = f"{hours:02d}:{minutes:02d}"
                    elif isinstance(hora_val, time):
                        asignacion_dict['Hora_Inicio_fmt'] = hora_val.strftime('%H:%M')
                    else:
                        # Si es string, extraer solo la parte de tiempo
                        hora_str = str(hora_val)
                        if ':' in hora_str:
                            asignacion_dict['Hora_Inicio_fmt'] = hora_str[:5]
                        else:
                            asignacion_dict['Hora_Inicio_fmt'] = hora_str
                else:
                    asignacion_dict['Hora_Inicio_fmt'] = None
                
                if asignacion_dict.get('Hora_Fin'):
                    hora_val = asignacion_dict['Hora_Fin']
                    if isinstance(hora_val, timedelta):
                        total_seconds = int(hora_val.total_seconds())
                        hours = total_seconds // 3600
                        minutes = (total_seconds % 3600) // 60
                        asignacion_dict['Hora_Fin_fmt'] = f"{hours:02d}:{minutes:02d}"
                    elif isinstance(hora_val, time):
                        asignacion_dict['Hora_Fin_fmt'] = hora_val.strftime('%H:%M')
                    else:
                        # Si es string, extraer solo la parte de tiempo
                        hora_str = str(hora_val)
                        if ':' in hora_str:
                            asignacion_dict['Hora_Fin_fmt'] = hora_str[:5]
                        else:
                            asignacion_dict['Hora_Fin_fmt'] = hora_str
                else:
                    asignacion_dict['Hora_Fin_fmt'] = None
                
                asignaciones.append(asignacion_dict)
            
            # Obtener vendedores disponibles
            cursor.execute("""
                SELECT 
                    u.ID_Usuario, 
                    u.NombreUsuario AS Nombre,
                    rol.Nombre_Rol AS Rol
                FROM usuarios u
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s 
                AND u.Estado = 'ACTIVO'
                AND rol.Nombre_Rol LIKE '%%Vendedor%%'
                AND NOT EXISTS (
                    SELECT 1 
                    FROM asignacion_vendedores av
                    WHERE av.ID_Usuario = u.ID_Usuario 
                    AND av.Estado = 'Activa'
                    AND av.ID_Empresa = %s
                )
                ORDER BY u.NombreUsuario
            """, (empresa_id, empresa_id))
            
            vendedores = cursor.fetchall()
            
            # Obtener rutas activas
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (empresa_id,))
            rutas = cursor.fetchall()
            
            # Obtener vehículos disponibles
            cursor.execute("""
                SELECT 
                    ID_Vehiculo, 
                    Placa,
                    Marca,
                    Modelo,
                    CONCAT(Placa, ' - ', Marca, ' ', Modelo) AS Descripcion
                FROM vehiculos
                WHERE ID_Empresa = %s 
                AND Estado = 'Disponible'
                AND NOT EXISTS (
                    SELECT 1 
                    FROM asignacion_vendedores av 
                    WHERE av.ID_Vehiculo = vehiculos.ID_Vehiculo 
                    AND av.Estado = 'Activa' 
                    AND av.ID_Empresa = %s
                )
                ORDER BY Placa
            """, (empresa_id, empresa_id))
            vehiculos = cursor.fetchall()
            
            # Obtener usuarios que pueden asignar
            cursor.execute("""
                SELECT 
                    u.ID_Usuario, 
                    u.NombreUsuario AS Nombre,
                    rol.Nombre_Rol AS Rol
                FROM usuarios u
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s 
                AND u.Estado = 'ACTIVO'
                AND rol.Nombre_Rol IN ('Administrador', 'Supervisor', 'ADMINISTRADOR', 'SUPERVISOR')
                ORDER BY u.NombreUsuario
            """, (empresa_id,))
            asignadores = cursor.fetchall()
            
            # Obtener asignaciones activas de fechas anteriores (Alertas de Rutas Sin Liquidar)
            cursor.execute("""
                SELECT 
                    a.ID_Asignacion,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta,
                    a.Fecha_Asignacion
                FROM asignacion_vendedores a
                LEFT JOIN usuarios u ON a.ID_Usuario = u.ID_Usuario
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                WHERE a.ID_Empresa = %s
                  AND a.Estado = 'Activa'
                  AND DATE(a.Fecha_Asignacion) < CURDATE()
                ORDER BY a.Fecha_Asignacion ASC
            """, (empresa_id,))
            alertas_sin_liquidar = cursor.fetchall()

            return render_template(
                'admin/catalog/rutas/asignacion.html',
                asignaciones=asignaciones,
                vendedores=vendedores,
                rutas=rutas,
                vehiculos=vehiculos,
                asignadores=asignadores,
                alertas_sin_liquidar=alertas_sin_liquidar,
                hoy=datetime.now().strftime('%Y-%m-%d')
            )
        
    except Exception:
        logger.exception("Error al cargar asignación de rutas")
        flash('Error al cargar asignación de rutas', 'danger')
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalogos/rutas/asignacion/crear', methods=['POST'])
@admin_required
def crear_asignacion_ruta():
    """Crear nueva asignación de ruta"""
    try:
        empresa_id = get_empresa_id()

        # Obtener datos del formulario
        id_vendedor_raw = request.form.get('id_usuario')
        id_ruta_raw = request.form.get('id_ruta')
        id_vehiculo_raw = request.form.get('id_vehiculo')
        fecha_asignacion = request.form.get('fecha_asignacion')
        hora_inicio = request.form.get('hora_inicio')
        hora_fin = request.form.get('hora_fin')
        id_asignador = current_user.id

        # Validaciones básicas
        if not id_vendedor_raw or id_vendedor_raw == '':
            flash('Debe seleccionar un vendedor', 'danger')
            return redirect(url_for('admin.admin_asignacion_rutas'))

        if not id_ruta_raw or id_ruta_raw == '':
            flash('Debe seleccionar una ruta', 'danger')
            return redirect(url_for('admin.admin_asignacion_rutas'))

        if not fecha_asignacion or fecha_asignacion == '':
            flash('Debe seleccionar una fecha', 'danger')
            return redirect(url_for('admin.admin_asignacion_rutas'))

        try:
            id_vendedor = int(id_vendedor_raw)
            id_ruta = int(id_ruta_raw)
            id_vehiculo = int(id_vehiculo_raw) if id_vehiculo_raw and id_vehiculo_raw.strip() != '' else None
        except (ValueError, TypeError):
            flash('Los identificadores de vendedor, ruta o vehículo son inválidos', 'danger')
            return redirect(url_for('admin.admin_asignacion_rutas'))

        if hora_inicio == '':
            hora_inicio = None
        if hora_fin == '':
            hora_fin = None

        # Validar y crear asignación en una sola transacción atómica
        with get_db_cursor(commit=True) as cursor:
            # Validar que el vendedor exista, esté activo y pertenezca a la empresa
            cursor.execute("""
                SELECT u.ID_Usuario
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                WHERE u.ID_Usuario = %s
                  AND u.ID_Empresa = %s
                  AND UPPER(u.Estado) = 'ACTIVO'
                  AND LOWER(r.Nombre_Rol) LIKE '%%vendedor%%'
            """, (id_vendedor, empresa_id))
            if not cursor.fetchone():
                flash('El vendedor seleccionado no es válido o no está activo', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Validar que la ruta exista, esté activa y pertenezca a la empresa
            cursor.execute("""
                SELECT ID_Ruta
                FROM rutas
                WHERE ID_Ruta = %s AND ID_Empresa = %s AND Estado = 'Activa'
            """, (id_ruta, empresa_id))
            if not cursor.fetchone():
                flash('La ruta seleccionada no es válida o está inactiva', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Verificar si el vendedor ya tiene CUALQUIER asignación activa (sin importar la fecha)
            cursor.execute("""
                SELECT ID_Asignacion
                FROM asignacion_vendedores
                WHERE ID_Usuario = %s
                  AND Estado = 'Activa'
                  AND ID_Empresa = %s
                FOR UPDATE
            """, (id_vendedor, empresa_id))
            if cursor.fetchone():
                flash('El vendedor ya tiene una asignación activa pendiente de finalizar', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Si se asignó vehículo, bloquear y verificar disponibilidad
            if id_vehiculo is not None:
                cursor.execute("""
                    SELECT Estado FROM vehiculos
                    WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_vehiculo, empresa_id))
                vehiculo = cursor.fetchone()

                if not vehiculo or vehiculo['Estado'] != 'Disponible':
                    flash('El vehículo seleccionado no está disponible', 'danger')
                    return redirect(url_for('admin.admin_asignacion_rutas'))

                cursor.execute("""
                    SELECT ID_Asignacion
                    FROM asignacion_vendedores
                    WHERE ID_Vehiculo = %s
                      AND Estado = 'Activa'
                      AND ID_Empresa = %s
                    LIMIT 1
                """, (id_vehiculo, empresa_id))
                if cursor.fetchone():
                    flash('El vehículo seleccionado ya se encuentra asignado a una ruta activa', 'danger')
                    return redirect(url_for('admin.admin_asignacion_rutas'))

            # Crear la asignación
            cursor.execute("""
                INSERT INTO asignacion_vendedores
                (ID_Usuario, ID_Ruta, ID_Vehiculo, Fecha_Asignacion,
                 Estado, ID_Empresa, ID_Usuario_Asigna, Hora_Inicio, Hora_Fin)
                VALUES (%s, %s, %s, %s, 'Activa', %s, %s, %s, %s)
            """, (id_vendedor, id_ruta, id_vehiculo,
                  fecha_asignacion, empresa_id, id_asignador,
                  hora_inicio, hora_fin))

            # Si se asignó vehículo, cambiar su estado
            if id_vehiculo is not None:
                cursor.execute("""
                    UPDATE vehiculos
                    SET Estado = 'En Ruta'
                    WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                """, (id_vehiculo, empresa_id))

        flash('Asignación creada exitosamente', 'success')

    except Exception:
        logger.exception("Error al crear asignación de ruta")
        flash('Error al crear asignación de ruta', 'danger')

    return redirect(url_for('admin.admin_asignacion_rutas'))


@admin_bp.route('/admin/catalogos/rutas/asignacion/editar/<int:id>')
@admin_required
def editar_asignacion_ruta(id):
    """Vista para editar una asignación existente"""
    try:
        empresa_id = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            # Obtener la asignación específica - YA INCLUYE LOS NUEVOS CAMPOS EN a.*
            cursor.execute("""
                SELECT
                    a.*,
                    u.ID_Usuario,
                    u.NombreUsuario AS Nombre_Vendedor,
                    r.Nombre_Ruta,
                    r.ID_Ruta,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    v.ID_Vehiculo,
                    rol.Nombre_Rol AS Rol_Vendedor
                FROM asignacion_vendedores a
                LEFT JOIN usuarios u ON a.ID_Usuario = u.ID_Usuario
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON a.ID_Vehiculo = v.ID_Vehiculo
                WHERE a.ID_Asignacion = %s AND a.ID_Empresa = %s
            """, (id, empresa_id))

            asignacion = cursor.fetchone()

            if not asignacion:
                flash('Asignación no encontrada', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))
            
            # Obtener datos para el formulario
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (empresa_id,))
            rutas = cursor.fetchall()
            
            # Obtener vehículos disponibles + el vehículo actual
            cursor.execute("""
                SELECT 
                    ID_Vehiculo, 
                    Placa,
                    Marca,
                    Modelo,
                    CONCAT(Placa, ' - ', Marca, ' ', Modelo) AS Descripcion,
                    Estado
                FROM vehiculos
                WHERE ID_Empresa = %s 
                AND (Estado = 'Disponible' OR ID_Vehiculo = %s)
                ORDER BY Placa
            """, (empresa_id, asignacion['ID_Vehiculo']))
            vehiculos = cursor.fetchall()
            
            # Obtener usuarios que pueden asignar
            cursor.execute("""
                SELECT 
                    u.ID_Usuario, 
                    u.NombreUsuario AS Nombre,
                    rol.Nombre_Rol AS Rol
                FROM usuarios u
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s 
                AND rol.Nombre_Rol IN ('Administrador', 'Supervisor', 'ADMINISTRADOR', 'SUPERVISOR')
                AND u.Estado = 'ACTIVO'
                ORDER BY u.NombreUsuario
            """, (empresa_id,))
            asignadores = cursor.fetchall()
            
            # Obtener vendedores disponibles + vendedor actual
            cursor.execute("""
                SELECT 
                    u.ID_Usuario, 
                    u.NombreUsuario AS Nombre,
                    rol.Nombre_Rol AS Rol
                FROM usuarios u
                LEFT JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s 
                AND u.Estado = 'ACTIVO'
                AND (
                    rol.Nombre_Rol LIKE '%%Vendedor%%' 
                    AND NOT EXISTS (
                        SELECT 1 
                        FROM asignacion_vendedores av
                        WHERE av.ID_Usuario = u.ID_Usuario 
                        AND av.Estado = 'Activa'
                        AND av.ID_Empresa = %s
                    )
                    OR u.ID_Usuario = %s
                )
                ORDER BY u.NombreUsuario
            """, (empresa_id, empresa_id, asignacion['ID_Usuario']))
            vendedores = cursor.fetchall()
            
        return render_template(
            'admin/catalog/rutas/editar_asignacion.html',
            asignacion=asignacion,
            rutas=rutas,
            vehiculos=vehiculos,
            asignadores=asignadores,
            vendedores=vendedores
        )
        
    except Exception:
        logger.exception("Error al cargar asignación %s para editar", id)
        flash('Error al cargar asignación para editar', 'danger')
        return redirect(url_for('admin.admin_asignacion_rutas'))


@admin_bp.route('/admin/catalogos/rutas/asignacion/actualizar/<int:id>', methods=['POST'])
@admin_required
def actualizar_asignacion_ruta(id):
    """Actualizar una asignación existente"""
    try:
        empresa_id = get_empresa_id()

        # Obtener datos del formulario
        id_ruta_raw = request.form.get('id_ruta')
        id_vehiculo_raw = request.form.get('id_vehiculo')
        fecha_asignacion = request.form.get('fecha_asignacion')
        fecha_finalizacion = request.form.get('fecha_finalizacion')
        hora_inicio = request.form.get('hora_inicio')
        hora_fin = request.form.get('hora_fin')
        estado = request.form.get('estado')

        if not all([id_ruta_raw, fecha_asignacion, estado]):
            flash('Los campos ruta, fecha y estado son requeridos', 'danger')
            return redirect(url_for('admin.editar_asignacion_ruta', id=id))

        if estado not in ('Activa', 'Finalizada', 'Suspendida'):
            flash('Estado de asignación inválido', 'danger')
            return redirect(url_for('admin.editar_asignacion_ruta', id=id))

        if estado == 'Finalizada':
            flash('Para finalizar una asignación debe utilizar el flujo de liquidación de ruta para consolidar la caja.', 'danger')
            return redirect(url_for('admin.editar_asignacion_ruta', id=id))

        try:
            id_ruta = int(id_ruta_raw)
            nuevo_vehiculo = int(id_vehiculo_raw) if id_vehiculo_raw and id_vehiculo_raw.strip() != '' else None
        except (ValueError, TypeError):
            flash('Los identificadores de ruta o vehículo son inválidos', 'danger')
            return redirect(url_for('admin.editar_asignacion_ruta', id=id))

        # Convertir valores vacíos a None
        if hora_inicio == '':
            hora_inicio = None
        if hora_fin == '':
            hora_fin = None
        fecha_fin_val = fecha_finalizacion if fecha_finalizacion and fecha_finalizacion.strip() != '' else None

        with get_db_cursor(commit=True) as cursor:
            # Bloquear asignación actual para evitar condiciones de carrera
            cursor.execute("""
                SELECT ID_Vehiculo, Estado, ID_Usuario
                FROM asignacion_vendedores
                WHERE ID_Asignacion = %s AND ID_Empresa = %s
                FOR UPDATE
            """, (id, empresa_id))

            asignacion_actual = cursor.fetchone()

            if not asignacion_actual:
                flash('Asignación no encontrada', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            if asignacion_actual['Estado'] == 'Finalizada':
                flash('No se puede modificar una asignación que ya fue finalizada y liquidada', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Validar que la ruta pertenezca a la empresa y esté activa
            cursor.execute("""
                SELECT ID_Ruta
                FROM rutas
                WHERE ID_Ruta = %s AND ID_Empresa = %s AND Estado = 'Activa'
            """, (id_ruta, empresa_id))
            if not cursor.fetchone():
                flash('La ruta seleccionada no es válida o está inactiva', 'danger')
                return redirect(url_for('admin.editar_asignacion_ruta', id=id))

            # Si se reactiva una asignación suspendida, validar que el vendedor no tenga otra activa
            if estado == 'Activa' and asignacion_actual['Estado'] != 'Activa':
                cursor.execute("""
                    SELECT ID_Asignacion
                    FROM asignacion_vendedores
                    WHERE ID_Usuario = %s
                      AND Estado = 'Activa'
                      AND ID_Empresa = %s
                      AND ID_Asignacion != %s
                    LIMIT 1
                """, (asignacion_actual['ID_Usuario'], empresa_id, id))
                if cursor.fetchone():
                    flash('El vendedor ya tiene otra asignación activa en este momento', 'danger')
                    return redirect(url_for('admin.editar_asignacion_ruta', id=id))

            vehiculo_actual = int(asignacion_actual['ID_Vehiculo']) if asignacion_actual['ID_Vehiculo'] is not None else None
            necesita_tomar_nuevo_vehiculo = (
                estado == 'Activa'
                and nuevo_vehiculo is not None
                and (nuevo_vehiculo != vehiculo_actual or asignacion_actual['Estado'] != 'Activa')
            )

            # VALIDAR Y BLOQUEAR NUEVO VEHÍCULO ANTES DE LIBERAR EL ANTERIOR (cero commits parciales)
            if necesita_tomar_nuevo_vehiculo:
                cursor.execute("""
                    SELECT Estado FROM vehiculos
                    WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (nuevo_vehiculo, empresa_id))
                vehiculo_nuevo = cursor.fetchone()

                if not vehiculo_nuevo or vehiculo_nuevo['Estado'] != 'Disponible':
                    flash('El vehículo seleccionado no está disponible', 'danger')
                    return redirect(url_for('admin.editar_asignacion_ruta', id=id))

                cursor.execute("""
                    SELECT ID_Asignacion
                    FROM asignacion_vendedores
                    WHERE ID_Vehiculo = %s
                      AND Estado = 'Activa'
                      AND ID_Empresa = %s
                      AND ID_Asignacion != %s
                    LIMIT 1
                """, (nuevo_vehiculo, empresa_id, id))
                if cursor.fetchone():
                    flash('El vehículo seleccionado ya está asignado a otra ruta activa', 'danger')
                    return redirect(url_for('admin.editar_asignacion_ruta', id=id))

            # Todas las validaciones superadas: aplicar cambios de estado y vehículo
            cursor.execute("""
                UPDATE asignacion_vendedores
                SET ID_Ruta = %s,
                    ID_Vehiculo = %s,
                    Fecha_Asignacion = %s,
                    Fecha_Finalizacion = %s,
                    Estado = %s,
                    Hora_Inicio = %s,
                    Hora_Fin = %s
                WHERE ID_Asignacion = %s AND ID_Empresa = %s
            """, (id_ruta, nuevo_vehiculo, fecha_asignacion,
                  fecha_fin_val, estado, hora_inicio, hora_fin, id, empresa_id))

            if estado == 'Suspendida':
                # Al suspender, liberar vehículo actual (y nuevo si coincide) si ninguna otra asignación activa lo usa
                if vehiculo_actual is not None:
                    _liberar_vehiculo_si_libre(cursor, vehiculo_actual, empresa_id, excluir_asignacion_id=id)
            else:
                # Estado == 'Activa'
                if vehiculo_actual is not None and vehiculo_actual != nuevo_vehiculo:
                    _liberar_vehiculo_si_libre(cursor, vehiculo_actual, empresa_id, excluir_asignacion_id=id)
                if necesita_tomar_nuevo_vehiculo:
                    cursor.execute("""
                        UPDATE vehiculos
                        SET Estado = 'En Ruta'
                        WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                    """, (nuevo_vehiculo, empresa_id))

        flash('Asignación actualizada exitosamente', 'success')

    except Exception:
        logger.exception("Error al actualizar asignación %s", id)
        flash('Error al actualizar asignación', 'danger')

    return redirect(url_for('admin.admin_asignacion_rutas'))


@admin_bp.route('/admin/catalogos/rutas/asignacion/finalizar/<int:id>', methods=['POST'])
@admin_required
def finalizar_asignacion_ruta(id):
    """Finalizar y liquidar una asignación activa"""
    try:
        empresa_id = get_empresa_id()
        stock_restante_items = 0
        stock_restante_cantidad = 0.0

        with get_db_cursor(commit=True) as cursor:
            # Bloquear asignación y verificar estado y empresa
            cursor.execute("""
                SELECT av.ID_Asignacion, av.ID_Vehiculo, av.Estado, r.Nombre_Ruta
                FROM asignacion_vendedores av
                LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE av.ID_Asignacion = %s
                  AND av.ID_Empresa = %s
                FOR UPDATE
            """, (id, empresa_id))

            asignacion = cursor.fetchone()

            if not asignacion or asignacion['Estado'] != 'Activa':
                flash('Asignación no encontrada o ya finalizada', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Verificar si queda stock pendiente de devolución en inventario_ruta
            cursor.execute("""
                SELECT COUNT(*) AS items_restantes, COALESCE(SUM(Cantidad), 0) AS cantidad_restante
                FROM inventario_ruta
                WHERE ID_Asignacion = %s AND Cantidad > 0
            """, (id,))
            stock_info = cursor.fetchone() or {}
            stock_restante_items = int(stock_info.get('items_restantes') or 0)
            stock_restante_cantidad = float(stock_info.get('cantidad_restante') or 0.0)

            # Calcular efectivo real desde movimientos_caja_ruta solo para referencia informativa
            cursor.execute("""
                SELECT
                    COALESCE(SUM(CASE WHEN Tipo = 'APERTURA' THEN Monto ELSE 0 END), 0) AS total_apertura,
                    COALESCE(SUM(CASE WHEN Tipo = 'VENTA' AND (Tipo_Pago = 'CONTADO' OR Tipo_Pago IS NULL) AND (ID_MetodoPago = 1 OR ID_MetodoPago IS NULL) THEN Monto ELSE 0 END), 0) AS total_ventas_efectivo,
                    COALESCE(SUM(CASE WHEN Tipo = 'ABONO' AND (ID_MetodoPago = 1 OR ID_MetodoPago IS NULL) THEN Monto ELSE 0 END), 0) AS total_abonos_efectivo,
                    COALESCE(SUM(CASE WHEN Tipo = 'GASTO' THEN Monto ELSE 0 END), 0) AS total_gastos
                FROM movimientos_caja_ruta
                WHERE ID_Asignacion = %s
                  AND Estado = 'ACTIVO'
            """, (id,))
            caja_row = cursor.fetchone() or {}
            apertura = float(caja_row.get('total_apertura') or 0.0)
            ventas_efectivo = float(caja_row.get('total_ventas_efectivo') or 0.0)
            abonos_efectivo = float(caja_row.get('total_abonos_efectivo') or 0.0)
            gastos = float(caja_row.get('total_gastos') or 0.0)

            total_consolidado = apertura + ventas_efectivo + abonos_efectivo - gastos

            # Actualizar estado de la asignación CON HORA_FIN
            cursor.execute("""
                UPDATE asignacion_vendedores
                SET Estado = 'Finalizada',
                    Fecha_Finalizacion = CURDATE(),
                    Hora_Fin = CURTIME()
                WHERE ID_Asignacion = %s AND ID_Empresa = %s AND Estado = 'Activa'
            """, (id, empresa_id))

            # El efectivo de ruta NO se traslada automáticamente a caja_movimientos;
            # el ingreso a la caja del local se registra manualmente en Balance de Caja.

            # Liberar el vehículo solo si ninguna otra asignación activa lo utiliza
            if asignacion['ID_Vehiculo']:
                _liberar_vehiculo_si_libre(cursor, asignacion['ID_Vehiculo'], empresa_id, excluir_asignacion_id=id)

        if total_consolidado > 0:
            flash(
                f'Asignación finalizada exitosamente. Saldo en efectivo de la ruta: C$ {total_consolidado:,.2f} '
                f'(el ingreso a la caja del local debe registrarse manualmente en Balance de Caja).',
                'success'
            )
        else:
            flash('Asignación finalizada exitosamente', 'success')
        if stock_restante_items > 0 and stock_restante_cantidad > 0:
            flash(
                f'Advertencia: Quedaron {stock_restante_items} producto(s) ({stock_restante_cantidad:g} unidades) '
                f'en el inventario de la ruta. Recuerde registrar la devolución a bodega.',
                'warning'
            )

    except Exception:
        logger.exception("Error al finalizar asignación %s", id)
        flash('Error al finalizar asignación', 'danger')

    return redirect(url_for('admin.admin_asignacion_rutas'))


@admin_bp.route('/admin/catalogos/rutas/asignacion/eliminar/<int:id>', methods=['POST'])
@admin_required
def eliminar_asignacion_ruta(id):
    """Eliminar una asignación (solo si está en estado Finalizada o Suspendida)"""
    try:
        empresa_id = get_empresa_id()

        with get_db_cursor(commit=True) as cursor:
            # Verificar que la asignación exista y no esté activa
            cursor.execute("""
                SELECT ID_Vehiculo, Estado
                FROM asignacion_vendedores
                WHERE ID_Asignacion = %s
                  AND ID_Empresa = %s
                FOR UPDATE
            """, (id, empresa_id))

            asignacion = cursor.fetchone()

            if not asignacion:
                flash('Asignación no encontrada', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            if asignacion['Estado'] == 'Activa':
                flash('No se puede eliminar una asignación activa', 'danger')
                return redirect(url_for('admin.admin_asignacion_rutas'))

            # Eliminar la asignación
            cursor.execute("""
                DELETE FROM asignacion_vendedores
                WHERE ID_Asignacion = %s AND ID_Empresa = %s
            """, (id, empresa_id))

            # Liberar vehículo solo si ninguna otra asignación activa lo utiliza
            if asignacion['ID_Vehiculo']:
                _liberar_vehiculo_si_libre(cursor, asignacion['ID_Vehiculo'], empresa_id, excluir_asignacion_id=id)

        flash('Asignación eliminada exitosamente', 'success')

    except Exception:
        logger.exception("Error al eliminar asignación %s", id)
        flash('Error al eliminar asignación', 'danger')

    return redirect(url_for('admin.admin_asignacion_rutas'))


@admin_bp.route('/api/asignaciones/disponibilidad')
@admin_required
def api_disponibilidad_asignaciones():
    """API para verificar disponibilidad de vendedores y vehículos en una fecha"""
    try:
        empresa_id = get_empresa_id()
        fecha = request.args.get('fecha')

        if not fecha:
            return jsonify({'error': 'Fecha requerida'}), 400

        with get_db_cursor(commit=False) as cursor:
            # Obtener vendedores disponibles (sin asignación activa y filtrados por nombre de rol)
            cursor.execute("""
                SELECT
                    u.ID_Usuario,
                    u.NombreUsuario AS Nombre,
                    rol.Nombre_Rol AS Rol
                FROM usuarios u
                INNER JOIN roles rol ON u.ID_Rol = rol.ID_Rol
                WHERE u.ID_Empresa = %s
                  AND UPPER(u.Estado) = 'ACTIVO'
                  AND LOWER(rol.Nombre_Rol) = 'vendedor'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM asignacion_vendedores av
                      WHERE av.ID_Usuario = u.ID_Usuario
                        AND av.Estado = 'Activa'
                        AND av.ID_Empresa = %s
                  )
                ORDER BY u.NombreUsuario
            """, (empresa_id, empresa_id))

            vendedores = cursor.fetchall()

            # Obtener vehículos disponibles (NOT EXISTS evita el bug de NULL en NOT IN)
            cursor.execute("""
                SELECT
                    v.ID_Vehiculo,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    CONCAT(v.Placa, ' - ', v.Marca, ' ', v.Modelo) AS Descripcion
                FROM vehiculos v
                WHERE v.ID_Empresa = %s
                  AND v.Estado = 'Disponible'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM asignacion_vendedores av
                      WHERE av.ID_Vehiculo = v.ID_Vehiculo
                        AND av.Estado = 'Activa'
                        AND av.ID_Empresa = %s
                  )
                ORDER BY v.Placa
            """, (empresa_id, empresa_id))

            vehiculos = cursor.fetchall()

        return jsonify({
            'vendedores': vendedores,
            'vehiculos': vehiculos
        })

    except Exception:
        logger.exception("Error en api_disponibilidad_asignaciones")
        return jsonify({'error': 'Error al consultar disponibilidad'}), 500


@admin_bp.route('/api/asignaciones/vendedor/<int:id_vendedor>')
@admin_required
def api_asignaciones_vendedor(id_vendedor):
    """API para obtener asignaciones de un vendedor específico"""
    try:
        empresa_id = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    a.ID_Asignacion,
                    r.Nombre_Ruta,
                    a.Fecha_Asignacion,
                    a.Fecha_Finalizacion,
                    a.Estado,
                    v.Placa,
                    v.Marca,
                    v.Modelo
                FROM asignacion_vendedores a
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON a.ID_Vehiculo = v.ID_Vehiculo
                WHERE a.ID_Usuario = %s
                  AND a.ID_Empresa = %s
                ORDER BY a.Fecha_Asignacion DESC
                LIMIT 10
            """, (id_vendedor, empresa_id))

            asignaciones = cursor.fetchall()

        return jsonify(asignaciones)

    except Exception:
        logger.exception("Error en api_asignaciones_vendedor para vendedor %s", id_vendedor)
        return jsonify({'error': 'Error al obtener asignaciones del vendedor'}), 500


@admin_bp.route('/api/rutas/<int:id_ruta>/vendedores-activos')
@admin_or_bodega_required
def api_vendedores_activos(id_ruta):
    """
    API para obtener vendedores activos de una ruta
    """
    try:
        empresa_id = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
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
            """, (id_ruta, empresa_id))

            vendedores = cursor.fetchall()

            return jsonify({
                'success': True,
                'data': vendedores
            })
    except Exception:
        logger.exception("Error en api_vendedores_activos para ruta %s", id_ruta)
        return jsonify({
            'success': False,
            'message': 'Error al obtener vendedores activos de la ruta',
            'data': []
        }), 500


