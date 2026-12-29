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
from helpers.cargas_ruta_pendientes import (
    aplicar_cargas_pendientes_a_asignacion,
    obtener_resumen_cargas_pendientes_empresa,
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

                # Obtener asignación del vendedor (activa, cargada en espera, o finalizada en la fecha consultada)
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
                        (av.Estado = 'Cargada')
                        OR
                        (av.Estado = 'Finalizada' AND DATE(av.Fecha_Asignacion) <= %s AND DATE(COALESCE(av.Fecha_Finalizacion, av.Fecha_Asignacion)) >= %s)
                      )
                    ORDER BY CASE WHEN av.Estado = 'Activa' THEN 0 WHEN av.Estado = 'Cargada' THEN 1 ELSE 2 END,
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
                    AND av.Estado IN ('Activa', 'Cargada')
                    AND av.ID_Empresa = %s
                )
                ORDER BY u.NombreUsuario
            """, (empresa_id, empresa_id))
            
            vendedores = cursor.fetchall()
            
            # Obtener rutas activas y sus cargas pendientes en espera
            cursor.execute("""
                SELECT ID_Ruta, Nombre_Ruta
                FROM rutas
                WHERE ID_Empresa = %s AND Estado = 'Activa'
                ORDER BY Nombre_Ruta
            """, (empresa_id,))
            rutas = cursor.fetchall() or []
            cargas_pendientes_rutas = obtener_resumen_cargas_pendientes_empresa(cursor, empresa_id)
            pendientes_ruta_map = {c['ID_Ruta']: c for c in cargas_pendientes_rutas}
            for r in rutas:
                pend = pendientes_ruta_map.get(r['ID_Ruta'])
                r['Cargas_Pendientes'] = int(pend['Cantidad_Cargas']) if pend else 0
                r['Unidades_Pendientes'] = float(pend['Total_Unidades']) if pend else 0.0
            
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
                cargas_pendientes_rutas=cargas_pendientes_rutas,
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
        estado_inicial = (request.form.get('estado_inicial') or 'Activa').strip()
        if estado_inicial not in ('Activa', 'Cargada'):
            estado_inicial = 'Activa'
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

            # Verificar si el vendedor ya tiene CUALQUIER asignación Activa o Cargada (sin importar la fecha)
            cursor.execute("""
                SELECT ID_Asignacion, Estado
                FROM asignacion_vendedores
                WHERE ID_Usuario = %s
                  AND Estado IN ('Activa', 'Cargada')
                  AND ID_Empresa = %s
                FOR UPDATE
            """, (id_vendedor, empresa_id))
            asig_dup = cursor.fetchone()
            if asig_dup:
                flash(f"El vendedor ya tiene una asignación en estado {asig_dup['Estado']} pendiente de finalizar", 'danger')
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

            # En estado 'Cargada' no se fija hora de inicio/fin ni se marca el vehículo 'En Ruta' aún
            if estado_inicial == 'Cargada':
                hora_inicio = None
                hora_fin = None

            # Crear la asignación
            cursor.execute("""
                INSERT INTO asignacion_vendedores
                (ID_Usuario, ID_Ruta, ID_Vehiculo, Fecha_Asignacion,
                 Estado, ID_Empresa, ID_Usuario_Asigna, Hora_Inicio, Hora_Fin)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (id_vendedor, id_ruta, id_vehiculo,
                  fecha_asignacion, estado_inicial, empresa_id, id_asignador,
                  hora_inicio, hora_fin))
            nueva_asig_id = cursor.lastrowid

            # Si es Activa y se asignó vehículo, cambiar su estado a En Ruta
            if estado_inicial == 'Activa' and id_vehiculo is not None:
                cursor.execute("""
                    UPDATE vehiculos
                    SET Estado = 'En Ruta'
                    WHERE ID_Vehiculo = %s AND ID_Empresa = %s
                """, (id_vehiculo, empresa_id))

            # Si nace Activa, heredar automáticamente cualquier pre-carga pendiente de esa ruta
            res_precarga = {'cargas_aplicadas': 0, 'total_items': 0, 'total_unidades': 0.0}
            if estado_inicial == 'Activa':
                res_precarga = aplicar_cargas_pendientes_a_asignacion(
                    cursor, nueva_asig_id, id_ruta, id_asignador, empresa_id
                )

        if estado_inicial == 'Cargada':
            flash('Asignación creada en estado Cargada (en espera de carga/inicio por el vendedor)', 'success')
        elif res_precarga['cargas_aplicadas'] > 0:
            flash(
                f"Asignación creada exitosamente. Se heredaron automáticamente "
                f"{res_precarga['cargas_aplicadas']} pre-carga(s) pendiente(s) de la ruta "
                f"({res_precarga['total_items']} producto(s), {res_precarga['total_unidades']:.2f} uds) al inventario del vendedor.",
                'success'
            )
        else:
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
                        AND av.Estado IN ('Activa', 'Cargada')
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

        if estado not in ('Cargada', 'Activa', 'Finalizada', 'Suspendida'):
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

            # Si se activa o pasa a Cargada una asignación suspendida, validar que el vendedor no tenga otra Activa/Cargada
            if estado in ('Activa', 'Cargada') and asignacion_actual['Estado'] not in ('Activa', 'Cargada'):
                cursor.execute("""
                    SELECT ID_Asignacion
                    FROM asignacion_vendedores
                    WHERE ID_Usuario = %s
                      AND Estado IN ('Activa', 'Cargada')
                      AND ID_Empresa = %s
                      AND ID_Asignacion != %s
                    LIMIT 1
                """, (asignacion_actual['ID_Usuario'], empresa_id, id))
                if cursor.fetchone():
                    flash('El vendedor ya tiene otra asignación activa o cargada en este momento', 'danger')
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

            if estado in ('Suspendida', 'Cargada'):
                # Al suspender o volver a Cargada, liberar vehículo actual si ninguna otra asignación activa lo usa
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
                if asignacion_actual['Estado'] != 'Activa':
                    aplicar_cargas_pendientes_a_asignacion(
                        cursor, id, id_ruta, current_user.id, empresa_id
                    )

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

            if asignacion['Estado'] == 'Cargada':
                cursor.execute("""
                    SELECT COALESCE(SUM(Cantidad), 0) AS stock_cargado
                    FROM inventario_ruta
                    WHERE ID_Asignacion = %s AND Cantidad > 0
                """, (id,))
                inv_row = cursor.fetchone() or {}
                if float(inv_row.get('stock_cargado') or 0) > 0:
                    flash('No se puede eliminar una asignación Cargada mientras tenga inventario asignado en ruta. Anule o devuelva la carga primero.', 'danger')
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
                        AND av.Estado IN ('Activa', 'Cargada')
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


def _formatear_hora_ruta(val):
    """Convierte time/timedelta/datetime/str de hora a formato 12h legible."""
    if val is None or val == '':
        return None
    try:
        if isinstance(val, timedelta):
            total_seg = int(val.total_seconds()) % 86400
            h, rem = divmod(total_seg, 3600)
            m = rem // 60
            dt = datetime(2000, 1, 1, h, m)
            return dt.strftime('%I:%M %p').lstrip('0')
        if isinstance(val, datetime):
            return val.strftime('%I:%M %p').lstrip('0')
        if isinstance(val, time):
            return datetime.combine(date.today(), val).strftime('%I:%M %p').lstrip('0')
        s = str(val).strip()
        for fmt in ('%H:%M:%S', '%H:%M'):
            try:
                return datetime.strptime(s[:8], fmt).strftime('%I:%M %p').lstrip('0')
            except ValueError:
                continue
        return s
    except Exception:
        return str(val)


def _obtener_resumen_completo_asignacion(cursor, id_asignacion, id_empresa):
    """
    Construye el resumen administrativo completo de una asignación de ruta
    (ventas, abonos agrupados, arqueo de caja, gastos, combustible convenio,
    productos vendidos, inventario restante, devoluciones/mermas, cambios y reclasificaciones).
    """
    global _FACTURACION_RUTA_TIENE_DESCUENTO
    from routes.vendedor.movimientos import agrupar_abonos_cierre
    from routes.vendedor.utils import formatear_cambio_cantidad

    # 1. Datos de la asignación y empresa
    cursor.execute("""
        SELECT
            av.ID_Asignacion,
            av.ID_Usuario,
            av.ID_Ruta,
            av.ID_Vehiculo,
            av.Fecha_Asignacion,
            av.Fecha_Finalizacion,
            av.Hora_Inicio,
            av.Hora_Fin,
            av.Estado,
            u.NombreUsuario AS Vendedor,
            ua.NombreUsuario AS Asignado_Por,
            r.Nombre_Ruta AS Ruta,
            r.Descripcion AS Descripcion_Ruta,
            v.Placa,
            v.Marca,
            v.Modelo,
            emp.Nombre_Empresa,
            emp.RUC AS RUC_Empresa,
            emp.Direccion AS Direccion_Empresa,
            emp.Telefono AS Telefono_Empresa
        FROM asignacion_vendedores av
        INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
        INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
        LEFT JOIN usuarios ua ON av.ID_Usuario_Asigna = ua.ID_Usuario
        LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
        LEFT JOIN empresa emp ON av.ID_Empresa = emp.ID_Empresa
        WHERE av.ID_Asignacion = %s
          AND av.ID_Empresa = %s
        LIMIT 1
    """, (id_asignacion, id_empresa))
    asignacion = cursor.fetchone()
    if not asignacion:
        return None

    asignacion['Hora_Inicio_fmt'] = _formatear_hora_ruta(asignacion.get('Hora_Inicio'))
    asignacion['Hora_Fin_fmt'] = _formatear_hora_ruta(asignacion.get('Hora_Fin'))
    f_asig = asignacion.get('Fecha_Asignacion')
    f_fin = asignacion.get('Fecha_Finalizacion')
    asignacion['Fecha_Asignacion_fmt'] = f_asig.strftime('%d/%m/%Y') if hasattr(f_asig, 'strftime') else (str(f_asig)[:10] if f_asig else '-')
    asignacion['Fecha_Finalizacion_fmt'] = f_fin.strftime('%d/%m/%Y') if hasattr(f_fin, 'strftime') else (str(f_fin)[:10] if f_fin else None)

    vendedor_id = asignacion['ID_Usuario']
    fecha_inicio_date = f_asig.date() if isinstance(f_asig, datetime) else (f_asig if isinstance(f_asig, date) else date.today())
    fecha_fin_date = f_fin.date() if isinstance(f_fin, datetime) else (f_fin if isinstance(f_fin, date) else fecha_inicio_date)
    if fecha_fin_date < fecha_inicio_date:
        fecha_fin_date = fecha_inicio_date

    # 2. Movimientos de caja de la asignación
    cursor.execute("""
        SELECT ID_Movimiento, Tipo, Concepto, Monto, Saldo_Acumulado, Fecha
        FROM movimientos_caja_ruta
        WHERE ID_Asignacion = %s AND Estado = 'ACTIVO'
        ORDER BY ID_Movimiento ASC
    """, (id_asignacion,))
    movimientos_caja = cursor.fetchall() or []
    for mc in movimientos_caja:
        mc['Monto'] = float(mc.get('Monto') or 0)
        mc['Saldo_Acumulado'] = float(mc.get('Saldo_Acumulado') or 0) if mc.get('Saldo_Acumulado') is not None else None

    # 3. Facturas / ventas realizadas en la asignación
    if _FACTURACION_RUTA_TIENE_DESCUENTO is None:
        cursor.execute("""
            SELECT COUNT(*) AS cnt
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'facturacion_ruta'
              AND COLUMN_NAME = 'Descuento'
        """)
        col_row = cursor.fetchone() or {}
        _FACTURACION_RUTA_TIENE_DESCUENTO = bool(int(col_row.get('cnt') or 0) > 0)

    expr_desc = " - COALESCE(fr.Descuento, 0)" if _FACTURACION_RUTA_TIENE_DESCUENTO else ""
    cursor.execute(f"""
        SELECT
            fr.ID_FacturaRuta,
            fr.Fecha,
            fr.Credito_Contado,
            fr.ID_MetodoPago,
            COALESCE(mp.Nombre, 'Efectivo') AS MetodoPago,
            COALESCE(c.Nombre, 'Consumidor Final') AS Cliente,
            fr.Observacion,
            GREATEST(0, (
                SELECT COALESCE(SUM(dfr.Cantidad * dfr.Precio), 0)
                FROM detalle_facturacion_ruta dfr
                WHERE dfr.ID_FacturaRuta = fr.ID_FacturaRuta
            ){expr_desc}) AS Total
        FROM facturacion_ruta fr
        LEFT JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
        LEFT JOIN metodos_pago mp ON fr.ID_MetodoPago = mp.ID_MetodoPago
        WHERE fr.ID_Asignacion = %s
          AND fr.ID_Empresa = %s
          AND fr.Estado = 'Activa'
        ORDER BY fr.ID_FacturaRuta ASC
    """, (id_asignacion, id_empresa))
    ventas = cursor.fetchall() or []
    for v in ventas:
        v['Total'] = float(v.get('Total') or 0)
        v['Es_Contado'] = (int(v.get('Credito_Contado') or 0) == 1)
        v['Tipo_Label'] = 'Contado' if v['Es_Contado'] else 'Crédito'

    # 4. Abonos cobrados en la asignación (agrupados por transacción)
    cursor.execute("""
        SELECT
            ad.ID_Detalle,
            ad.Monto_Aplicado,
            ad.Saldo_Anterior,
            ad.Saldo_Nuevo,
            c.Nombre AS Cliente,
            COALESCE(mp.Nombre, 'Efectivo') AS MetodoPago,
            COALESCE(cxc.Num_Documento, 'Saldo Inicial/Manual') AS Num_Documento,
            ad.Fecha,
            ad.ID_Movimiento_Caja,
            ad.ID_Cliente,
            ad.ID_MetodoPago
        FROM abonos_detalle ad
        LEFT JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
        LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
        LEFT JOIN cuentas_por_cobrar cxc ON ad.ID_CuentaCobrar = cxc.ID_Movimiento
        LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
        WHERE ad.ID_Asignacion = %s
          AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
          AND (cxc.Estado IS NULL OR cxc.Estado != 'Anulada')
        ORDER BY ad.ID_Detalle ASC
    """, (id_asignacion,))
    abonos_raw = cursor.fetchall() or []
    abonos = agrupar_abonos_cierre(abonos_raw)

    # 5. Productos vendidos consolidados en la ruta
    cursor.execute("""
        SELECT
            p.ID_Producto,
            p.COD_Producto,
            p.Descripcion AS Producto,
            COALESCE(um.Descripcion, 'Unidad') AS NombreUnidad,
            COALESCE(um.Abreviatura, 'UND') AS Unidad,
            SUM(dfr.Cantidad) AS Cantidad_Vendida,
            COALESCE(SUM(dfr.Total), SUM(dfr.Cantidad * dfr.Precio), 0) AS Monto_Vendido
        FROM detalle_facturacion_ruta dfr
        INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
        INNER JOIN productos p ON dfr.ID_Producto = p.ID_Producto
        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
        WHERE fr.ID_Asignacion = %s
          AND fr.ID_Empresa = %s
          AND fr.Estado = 'Activa'
        GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, um.Descripcion, um.Abreviatura
        ORDER BY Monto_Vendido DESC, p.Descripcion ASC
    """, (id_asignacion, id_empresa))
    productos_vendidos = cursor.fetchall() or []
    for pv in productos_vendidos:
        pv['Cantidad_Vendida'] = float(pv.get('Cantidad_Vendida') or 0)
        pv['Monto_Vendido'] = float(pv.get('Monto_Vendido') or 0)
        pv['Cantidad_Texto'] = format_cantidad(pv['Cantidad_Vendida'], pv.get('NombreUnidad') or pv.get('Unidad') or 'Unidad')

    # 6. Inventario actual/sobrante en la asignación
    cursor.execute("""
        SELECT
            ir.ID_Producto,
            p.COD_Producto,
            p.Descripcion AS Producto,
            COALESCE(um.Descripcion, 'Unidad') AS NombreUnidad,
            COALESCE(um.Abreviatura, 'UND') AS Unidad,
            ir.Cantidad
        FROM inventario_ruta ir
        INNER JOIN productos p ON ir.ID_Producto = p.ID_Producto
        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
        WHERE ir.ID_Asignacion = %s
          AND p.ID_Empresa = %s
          AND ir.Cantidad > 0
        ORDER BY p.Descripcion ASC
    """, (id_asignacion, id_empresa))
    inventario_restante = cursor.fetchall() or []
    for inv in inventario_restante:
        inv['Cantidad'] = float(inv.get('Cantidad') or 0)
        inv['Cantidad_Texto'] = format_cantidad(inv['Cantidad'], inv.get('NombreUnidad') or inv.get('Unidad') or 'Unidad')

    # 6b. Carga inicial / entradas de productos registradas a la ruta
    cursor.execute("""
        SELECT
            mrc.ID_Movimiento,
            mrc.Fecha_Movimiento,
            mrc.ID_TipoMovimiento,
            mrc.Documento_Numero,
            COALESCE(u_reg.NombreUsuario, 'Sistema') AS Registrado_Por,
            mrd.ID_Producto,
            p.COD_Producto,
            p.Descripcion AS Producto,
            COALESCE(um.Descripcion, 'Unidad') AS NombreUnidad,
            COALESCE(um.Abreviatura, 'UND') AS Unidad,
            COALESCE(mrd.Cantidad, 0) AS Cantidad,
            COALESCE(mrd.Precio_Unitario, 0) AS Precio_Unitario,
            COALESCE(mrd.Subtotal, mrd.Cantidad * mrd.Precio_Unitario, 0) AS Subtotal
        FROM movimientos_ruta_cabecera mrc
        INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
        INNER JOIN productos p ON mrd.ID_Producto = p.ID_Producto
        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
        LEFT JOIN usuarios u_reg ON mrc.ID_Usuario_Registra = u_reg.ID_Usuario
        WHERE mrc.ID_Asignacion = %s
          AND mrc.ID_TipoMovimiento IN (1, 3, 5, 8, 13, 14, 15)
          AND mrc.Estado = 'ACTIVO'
        ORDER BY mrc.Fecha_Movimiento ASC, mrc.ID_Movimiento ASC, p.Descripcion ASC
    """, (id_asignacion,))
    cargas_raw = cursor.fetchall() or []

    vendido_por_prod = {int(pv['ID_Producto']): pv for pv in productos_vendidos}
    restante_por_prod = {int(inv['ID_Producto']): inv for inv in inventario_restante}

    cargas_por_prod = {}
    cargas_por_doc = {}
    tipo_carga_labels = {
        1: 'Compra / Entrada',
        3: 'Carga Inicial',
        5: 'Ajuste Positivo',
        8: 'Ajuste Entrada',
        13: 'Carga desde Bodega',
        14: 'Producción',
        15: 'Carga a Ruta',
    }

    for cr in cargas_raw:
        id_prod = int(cr['ID_Producto'])
        id_mov = int(cr['ID_Movimiento'])
        cant = float(cr.get('Cantidad') or 0)
        subt = float(cr.get('Subtotal') or 0)
        nom_u = cr.get('NombreUnidad') or cr.get('Unidad') or 'Unidad'
        abrev_u = cr.get('Unidad') or 'UND'
        tipo_id = int(cr.get('ID_TipoMovimiento') or 0)
        doc_num = cr.get('Documento_Numero') or f"CARGA-{id_mov}"

        if id_prod not in cargas_por_prod:
            cargas_por_prod[id_prod] = {
                'ID_Producto': id_prod,
                'COD_Producto': cr.get('COD_Producto') or '-',
                'Producto': cr.get('Producto') or 'Producto',
                'NombreUnidad': nom_u,
                'Unidad': abrev_u,
                'Cantidad_Cargada': 0.0,
                'Subtotal_Cargado': 0.0,
                'Cant_Cargas': 0,
            }
        cp = cargas_por_prod[id_prod]
        cp['Cantidad_Cargada'] += cant
        cp['Subtotal_Cargado'] += subt
        cp['Cant_Cargas'] += 1

        if id_mov not in cargas_por_doc:
            cargas_por_doc[id_mov] = {
                'ID_Movimiento': id_mov,
                'Fecha_Movimiento': cr.get('Fecha_Movimiento'),
                'Documento_Numero': doc_num,
                'Tipo_Origen': tipo_carga_labels.get(tipo_id, 'Carga a Ruta'),
                'Registrado_Por': cr.get('Registrado_Por') or 'Sistema',
                'Total_Subtotal': 0.0,
                'items': [],
            }
        cd = cargas_por_doc[id_mov]
        cd['Total_Subtotal'] += subt
        cd['items'].append({
            'COD_Producto': cr.get('COD_Producto') or '-',
            'Producto': cr.get('Producto') or 'Producto',
            'Cantidad': cant,
            'Cantidad_Texto': format_cantidad(cant, nom_u),
            'Unidad': abrev_u,
            'Subtotal': subt,
        })

    carga_inicial_productos = []
    for id_prod, cp in sorted(cargas_por_prod.items(), key=lambda kv: kv[1]['Producto']):
        pv_match = vendido_por_prod.get(id_prod)
        inv_match = restante_por_prod.get(id_prod)
        cp['Cantidad_Cargada_Texto'] = format_cantidad(cp['Cantidad_Cargada'], cp['NombreUnidad'])
        cp['Cantidad_Vendida'] = pv_match['Cantidad_Vendida'] if pv_match else 0.0
        cp['Cantidad_Vendida_Texto'] = pv_match['Cantidad_Texto'] if pv_match else '0'
        cp['Cantidad_Restante'] = inv_match['Cantidad'] if inv_match else 0.0
        cp['Cantidad_Restante_Texto'] = inv_match['Cantidad_Texto'] if inv_match else '0'
        carga_inicial_productos.append(cp)

    cargas_registradas = list(cargas_por_doc.values())
    carga_total_monto = sum(cp['Subtotal_Cargado'] for cp in carga_inicial_productos)

    # 7. Devoluciones y mermas en la asignación
    cursor.execute("""
        SELECT
            mrc.Documento_Numero,
            mrc.Fecha_Movimiento,
            mrc.ID_TipoMovimiento,
            p.Descripcion AS Producto,
            COALESCE(um.Descripcion, 'Unidad') AS NombreUnidad,
            COALESCE(um.Abreviatura, 'UND') AS Unidad,
            mrd.Cantidad,
            mrd.Precio_Unitario,
            mrd.Subtotal
        FROM movimientos_ruta_cabecera mrc
        INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
        INNER JOIN productos p ON mrd.ID_Producto = p.ID_Producto
        LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
        WHERE mrc.ID_Asignacion = %s
          AND mrc.ID_TipoMovimiento IN (7, 11, 19)
          AND mrc.Estado = 'ACTIVO'
        ORDER BY mrc.Fecha_Movimiento ASC
    """, (id_asignacion,))
    devoluciones_mermas = cursor.fetchall() or []
    for dm in devoluciones_mermas:
        dm['Cantidad'] = float(dm.get('Cantidad') or 0)
        dm['Subtotal'] = float(dm.get('Subtotal') or 0)
        dm['Cantidad_Texto'] = format_cantidad(dm['Cantidad'], dm.get('NombreUnidad') or dm.get('Unidad') or 'Unidad')
        dm['Tipo_Label'] = 'Merma' if int(dm.get('ID_TipoMovimiento') or 0) == 19 else 'Devolución'

    # 8. Cambios a clientes registrados en la asignación (solo lectura)
    cursor.execute("""
        SELECT ID_TipoMovimiento
        FROM catalogo_movimientos
        WHERE UPPER(Descripcion) LIKE '%%CAMBIO%%'
        LIMIT 1
    """)
    row_cambio = cursor.fetchone()
    cambios = []
    if row_cambio:
        cursor.execute("""
            SELECT
                mrc.Documento_Numero,
                mrc.Fecha_Movimiento,
                COALESCE(c.Nombre, 'Cliente General') AS Cliente,
                p.Descripcion AS Producto,
                mrd.Cantidad,
                COALESCE(um.Abreviatura, um.Descripcion, 'UND') AS Unidad
            FROM movimientos_ruta_cabecera mrc
            INNER JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
            INNER JOIN productos p ON mrd.ID_Producto = p.ID_Producto
            LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
            LEFT JOIN clientes c ON mrc.ID_Cliente = c.ID_Cliente
            WHERE mrc.ID_Asignacion = %s
              AND mrc.ID_TipoMovimiento = %s
              AND mrc.Estado = 'ACTIVO'
            ORDER BY mrc.Fecha_Movimiento ASC
        """, (id_asignacion, int(row_cambio['ID_TipoMovimiento'])))
        cambios = cursor.fetchall() or []
        for ch in cambios:
            ch['Cantidad_Texto'] = formatear_cambio_cantidad(ch.get('Cantidad'), ch.get('Unidad'))

    # 9. Reclasificaciones activas en la asignación
    reclasificaciones = listar_reclasificaciones_ruta(
        cursor, id_asignacion, id_empresa=id_empresa, incluir_anuladas=False
    ) or []

    # 10. Cargas de combustible por convenio en el período de la ruta (no descuentan efectivo)
    cursor.execute("""
        SELECT
            gg.ID_Gasto,
            gg.Monto,
            gg.Fecha,
            gg.Fecha_Registro,
            gg.Descripcion,
            gvd.Kilometraje,
            COALESCE(gvd.Taller, 'Estación de Servicio') AS Gasolinera
        FROM gastos_generales gg
        LEFT JOIN gastos_vehiculo_detalle gvd ON gg.ID_Gasto = gvd.ID_Gasto
        WHERE gg.ID_Usuario_Registro = %s
          AND gg.ID_Empresa = %s
          AND DATE(gg.Fecha) BETWEEN %s AND %s
          AND UPPER(gg.Estado) = 'ACTIVO'
          AND (UPPER(gvd.Tipo_Mantenimiento) = 'COMBUSTIBLE' OR gg.Descripcion LIKE %s)
        ORDER BY gg.Fecha_Registro DESC, gg.ID_Gasto DESC
    """, (vendedor_id, id_empresa, fecha_inicio_date, fecha_fin_date, 'Carga de combustible%'))
    cargas_combustible = cursor.fetchall() or []
    for cc in cargas_combustible:
        cc['Monto'] = float(cc.get('Monto') or 0)
    total_combustible = sum(c['Monto'] for c in cargas_combustible)

    # 11. Consolidado entregado a caja central
    cursor.execute("""
        SELECT Monto, Descripcion, Fecha
        FROM caja_movimientos
        WHERE Referencia_Documento IN (%s, %s) AND Estado = 'ACTIVO'
        LIMIT 1
    """, (f"RUTA-{id_asignacion}", f"RUT-LIQ-{id_asignacion}"))
    consolidado = cursor.fetchone()

    # 12. Cálculos consolidados de caja y ventas
    apertura = 0.0
    cierre = 0.0
    caja_cerrada = False
    gastos_monto = 0.0
    concepto_cierre = ""
    gastos = []

    for mov in movimientos_caja:
        tipo_m = mov.get('Tipo')
        if tipo_m == 'APERTURA':
            apertura += mov['Monto']
        elif tipo_m == 'CIERRE':
            cierre = mov['Monto']
            caja_cerrada = True
            concepto_cierre = mov.get('Concepto') or ""
        elif tipo_m == 'GASTO':
            gastos_monto += mov['Monto']
            gastos.append(mov)

    if consolidado and not caja_cerrada:
        cierre = float(consolidado.get('Monto') or 0)
        caja_cerrada = True
        if not concepto_cierre:
            concepto_cierre = consolidado.get('Descripcion') or f"Consolidado entregado: C$ {cierre:,.2f}"

    ventas_contado = [v for v in ventas if v['Es_Contado']]
    ventas_credito = [v for v in ventas if not v['Es_Contado']]

    ventas_contado_monto = sum(v['Total'] for v in ventas_contado)
    ventas_credito_monto = sum(v['Total'] for v in ventas_credito)
    ventas_contado_efectivo = sum(
        v['Total'] for v in ventas_contado
        if (v.get('ID_MetodoPago') == 1 or not v.get('ID_MetodoPago') or v.get('MetodoPago') == 'Efectivo')
    )
    ventas_contado_otros = max(0.0, ventas_contado_monto - ventas_contado_efectivo)

    abonos_monto = sum(float(a.get('Monto_Aplicado') or 0) for a in abonos)
    abonos_efectivo = sum(float(a.get('Monto_Aplicado') or 0) for a in abonos if (a.get('MetodoPago') or 'Efectivo') == 'Efectivo')
    abonos_otros = max(0.0, abonos_monto - abonos_efectivo)

    efectivo_esperado = round(apertura + ventas_contado_efectivo + abonos_efectivo - gastos_monto, 2)
    ingresos_totales_ruta = round(ventas_contado_monto + abonos_monto, 2)
    diferencia = round(cierre - efectivo_esperado, 2) if caja_cerrada else 0.0

    es_cuadrada = abs(diferencia) <= 0.01 if caja_cerrada else False
    es_sobrante = diferencia > 0.01 if caja_cerrada else False
    es_faltante = diferencia < -0.01 if caja_cerrada else False

    if not caja_cerrada:
        estado_validacion = 'PENDIENTE'
        color_validacion = 'warning'
        mensaje_validacion = 'Arqueo de caja aún no registrado'
    elif es_cuadrada:
        estado_validacion = 'CUADRADA'
        color_validacion = 'success'
        mensaje_validacion = 'Efectivo entregado coincide con el esperado'
    elif es_sobrante:
        estado_validacion = 'SOBRANTE'
        color_validacion = 'info'
        mensaje_validacion = f'Sobrante en caja de + C$ {diferencia:,.2f}'
    else:
        estado_validacion = 'FALTANTE'
        color_validacion = 'danger'
        mensaje_validacion = f'Faltante en caja de - C$ {abs(diferencia):,.2f}'

    total_ventas_monto = round(ventas_contado_monto + ventas_credito_monto, 2)
    total_devs_monto = sum(d['Subtotal'] for d in devoluciones_mermas)
    total_novedades = len(devoluciones_mermas) + len(cambios) + len(reclasificaciones)

    return {
        'asignacion': asignacion,
        'ventas': ventas,
        'abonos': abonos,
        'productos_vendidos': productos_vendidos,
        'carga_inicial_productos': carga_inicial_productos,
        'cargas_registradas': cargas_registradas,
        'inventario_restante': inventario_restante,
        'devoluciones_mermas': devoluciones_mermas,
        'cambios': cambios,
        'reclasificaciones': reclasificaciones,
        'gastos': gastos,
        'cargas_combustible': cargas_combustible,
        'movimientos_caja': movimientos_caja,
        'consolidado': consolidado,
        'resumen': {
            'total_facturas': len(ventas),
            'facturas_contado': len(ventas_contado),
            'facturas_credito': len(ventas_credito),
            'total_ventas': total_ventas_monto,
            'ventas_contado': ventas_contado_monto,
            'ventas_contado_efectivo': ventas_contado_efectivo,
            'ventas_contado_otros': ventas_contado_otros,
            'ventas_credito': ventas_credito_monto,
            'total_abonos_count': len(abonos),
            'abonos_monto': abonos_monto,
            'abonos_efectivo': abonos_efectivo,
            'abonos_otros': abonos_otros,
            'ingresos_totales_ruta': ingresos_totales_ruta,
            'apertura': apertura,
            'gastos_monto': gastos_monto,
            'gastos_count': len(gastos),
            'combustible_monto': total_combustible,
            'combustible_count': len(cargas_combustible),
            'efectivo_esperado': efectivo_esperado,
            'cierre': cierre,
            'caja_cerrada': caja_cerrada,
            'concepto_cierre': concepto_cierre,
            'diferencia': diferencia,
            'es_cuadrada': es_cuadrada,
            'es_sobrante': es_sobrante,
            'es_faltante': es_faltante,
            'estado_validacion': estado_validacion,
            'color_validacion': color_validacion,
            'mensaje_validacion': mensaje_validacion,
            'total_devs_monto': total_devs_monto,
            'total_novedades': total_novedades,
            'carga_productos_count': len(carga_inicial_productos),
            'carga_docs_count': len(cargas_registradas),
            'carga_total_monto': carga_total_monto,
        },
        'fecha_emision': datetime.now().strftime('%d/%m/%Y %H:%M'),
    }


@admin_bp.route('/admin/rutas/resumen-vendedor', methods=['GET'])
@admin_required
@bitacora_decorator("RESUMEN_RUTA_VENDEDOR")
def admin_resumen_ruta_vendedor():
    """Vista administrativa para consultar el resumen completo de la ruta anterior (o historial) de un vendedor."""
    try:
        id_empresa = get_empresa_id()
        vendedor_id = request.args.get('vendedor_id', type=int)
        asignacion_id = request.args.get('asignacion_id', type=int)

        with get_db_cursor(commit=False) as cursor:
            # Vendedores de la empresa
            cursor.execute("""
                SELECT u.ID_Usuario, u.NombreUsuario
                FROM usuarios u
                INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
                WHERE u.ID_Empresa = %s
                  AND LOWER(r.Nombre_Rol) = 'vendedor'
                  AND UPPER(u.Estado) = 'ACTIVO'
                ORDER BY u.NombreUsuario ASC
            """, (id_empresa,))
            vendedores = cursor.fetchall() or []

            # Si vino asignacion_id pero no vendedor_id, deducir vendedor_id
            if asignacion_id and not vendedor_id:
                cursor.execute("""
                    SELECT ID_Usuario
                    FROM asignacion_vendedores
                    WHERE ID_Asignacion = %s AND ID_Empresa = %s
                    LIMIT 1
                """, (asignacion_id, id_empresa))
                row_av = cursor.fetchone()
                if row_av:
                    vendedor_id = int(row_av['ID_Usuario'])

            historial_rutas = []
            ruta_anterior_id = None
            resumen_data = None
            ultimas_rutas_globales = []

            if vendedor_id:
                cursor.execute("""
                    SELECT
                        av.ID_Asignacion,
                        av.Fecha_Asignacion,
                        av.Fecha_Finalizacion,
                        av.Estado,
                        r.Nombre_Ruta,
                        v.Placa
                    FROM asignacion_vendedores av
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                    WHERE av.ID_Usuario = %s
                      AND av.ID_Empresa = %s
                    ORDER BY av.Fecha_Asignacion DESC, av.ID_Asignacion DESC
                    LIMIT 40
                """, (vendedor_id, id_empresa))
                historial_rutas = cursor.fetchall() or []

                for hr in historial_rutas:
                    fa = hr.get('Fecha_Asignacion')
                    ff = hr.get('Fecha_Finalizacion')
                    hr['Fecha_Asignacion_fmt'] = fa.strftime('%d/%m/%Y') if hasattr(fa, 'strftime') else (str(fa)[:10] if fa else '-')
                    hr['Fecha_Finalizacion_fmt'] = ff.strftime('%d/%m/%Y') if hasattr(ff, 'strftime') else (str(ff)[:10] if ff else None)
                    if ruta_anterior_id is None and hr.get('Estado') == 'Finalizada':
                        ruta_anterior_id = int(hr['ID_Asignacion'])

                # Si no eligió una asignación específica, abrir automáticamente su ruta anterior (última finalizada)
                # o en su defecto la más reciente disponible.
                if not asignacion_id and historial_rutas:
                    asignacion_id = ruta_anterior_id or int(historial_rutas[0]['ID_Asignacion'])

                if asignacion_id:
                    resumen_data = _obtener_resumen_completo_asignacion(cursor, asignacion_id, id_empresa)
            else:
                # Mostrar accesos rápidos a las últimas rutas finalizadas de todos los vendedores
                cursor.execute("""
                    SELECT
                        av.ID_Asignacion,
                        av.ID_Usuario,
                        u.NombreUsuario AS Vendedor,
                        r.Nombre_Ruta,
                        v.Placa,
                        av.Fecha_Asignacion,
                        av.Fecha_Finalizacion,
                        av.Estado
                    FROM asignacion_vendedores av
                    INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                    INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                    LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                    WHERE av.ID_Empresa = %s
                    ORDER BY CASE WHEN av.Estado = 'Finalizada' THEN 0 ELSE 1 END,
                             av.Fecha_Asignacion DESC, av.ID_Asignacion DESC
                    LIMIT 15
                """, (id_empresa,))
                ultimas_rutas_globales = cursor.fetchall() or []
                for ur in ultimas_rutas_globales:
                    fa = ur.get('Fecha_Asignacion')
                    ff = ur.get('Fecha_Finalizacion')
                    ur['Fecha_Asignacion_fmt'] = fa.strftime('%d/%m/%Y') if hasattr(fa, 'strftime') else (str(fa)[:10] if fa else '-')
                    ur['Fecha_Finalizacion_fmt'] = ff.strftime('%d/%m/%Y') if hasattr(ff, 'strftime') else (str(ff)[:10] if ff else None)

        return render_template(
            'admin/ventas/monitoreo/resumen_ruta_vendedor.html',
            vendedores=vendedores,
            vendedor_id=vendedor_id,
            asignacion_id=asignacion_id,
            ruta_anterior_id=ruta_anterior_id,
            historial_rutas=historial_rutas,
            ultimas_rutas_globales=ultimas_rutas_globales,
            data=resumen_data,
        )
    except Exception:
        logger.exception("Error en admin_resumen_ruta_vendedor")
        flash("Error al cargar el resumen de ruta del vendedor.", "danger")
        return redirect(url_for('admin.admin_monitoreo_vendedores'))


@admin_bp.route('/admin/rutas/resumen-asignacion/<int:id_asignacion>', methods=['GET'])
@admin_required
def admin_resumen_asignacion_ruta(id_asignacion):
    """Atajo directo para abrir el resumen completo de una asignación específica."""
    return redirect(url_for('admin.admin_resumen_ruta_vendedor', asignacion_id=id_asignacion))


@admin_bp.route('/admin/rutas/resumen-asignacion/<int:id_asignacion>/pdf', methods=['GET'])
@admin_required
@bitacora_decorator("RESUMEN_RUTA_VENDEDOR_PDF")
def admin_resumen_asignacion_ruta_pdf(id_asignacion):
    """Genera un PDF formal en hoja carta con el resumen completo de la jornada/ruta del vendedor."""
    try:
        import io
        import os
        from xml.sax.saxutils import escape
        from flask import make_response
        from reportlab.lib.pagesizes import letter
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            data = _obtener_resumen_completo_asignacion(cursor, id_asignacion, id_empresa)

        if not data:
            flash("Asignación de ruta no encontrada.", "danger")
            return redirect(url_for('admin.admin_resumen_ruta_vendedor'))

        asig = data['asignacion']
        res = data['resumen']
        ventas = data['ventas']
        abonos = data['abonos']
        carga_productos = data.get('carga_inicial_productos') or []
        productos = data['productos_vendidos']
        gastos = data['gastos']
        combustibles = data['cargas_combustible']
        devs = data['devoluciones_mermas']
        cambios = data['cambios']
        reclas = data['reclasificaciones']
        inv_rest = data['inventario_restante']

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=28, leftMargin=28, topMargin=26, bottomMargin=28)
        story = []
        styles = getSampleStyleSheet()

        def esc(val):
            return escape(str(val if val is not None else ''))

        def fmt_money(val):
            return f"C$ {float(val or 0):,.2f}"

        def fmt_dt(val):
            if not val:
                return "-"
            return val.strftime('%d/%m/%Y %H:%M') if hasattr(val, 'strftime') else str(val)[:16]

        meta_style = ParagraphStyle('RMeta', parent=styles['Normal'], fontName='Helvetica', fontSize=8, leading=11, textColor=colors.HexColor('#475569'))
        meta_right = ParagraphStyle('RMetaR', parent=meta_style, alignment=2)
        sec_style = ParagraphStyle('RSec', parent=styles['Heading2'], fontName='Helvetica-Bold', fontSize=10, leading=13, textColor=colors.HexColor('#0f172a'), spaceBefore=10, spaceAfter=4)
        th_l = ParagraphStyle('RTHL', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.4, leading=9.5, textColor=colors.whitesmoke, alignment=0)
        th_c = ParagraphStyle('RTHC', parent=th_l, alignment=1)
        th_r = ParagraphStyle('RTHR', parent=th_l, alignment=2)
        td_l = ParagraphStyle('RTDL', parent=styles['Normal'], fontName='Helvetica', fontSize=7.4, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=0)
        td_lb = ParagraphStyle('RTDLB', parent=td_l, fontName='Helvetica-Bold', textColor=colors.HexColor('#0f172a'))
        td_c = ParagraphStyle('RTDC', parent=td_l, alignment=1)
        td_r = ParagraphStyle('RTDR', parent=td_l, alignment=2)
        td_rb = ParagraphStyle('RTDRB', parent=td_r, fontName='Helvetica-Bold', textColor=colors.HexColor('#0f172a'))
        td_rs = ParagraphStyle('RTDRS', parent=td_r, fontName='Helvetica-Bold', textColor=colors.HexColor('#047857'))
        td_rd = ParagraphStyle('RTDRD', parent=td_r, fontName='Helvetica-Bold', textColor=colors.HexColor('#b91c1c'))

        # Encabezado
        nom_emp = asig.get('Nombre_Empresa') or 'FERDEL'
        logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'static', 'ferdel.png')
        emp_txt = f"<font size='11.5' color='#0f172a'><b>{esc(nom_emp)}</b></font><br/>Resumen Completo de Jornada / Ruta"
        if os.path.exists(logo_path):
            try:
                left_b = Table([[RLImage(logo_path, width=42, height=42), Paragraph(emp_txt, meta_style)]], colWidths=[48, doc.width * 0.52 - 48])
                left_b.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
            except Exception:
                left_b = Paragraph(emp_txt, meta_style)
        else:
            left_b = Paragraph(emp_txt, meta_style)

        right_b = Paragraph(
            f"<font size='12' color='#2c5e2e'><b>RESUMEN DE RUTA #{asig['ID_Asignacion']}</b></font><br/>"
            f"<b>Estado:</b> {esc(asig.get('Estado'))} &nbsp;|&nbsp; <b>Arqueo:</b> {esc(res['estado_validacion'])}<br/>"
            f"<b>Emitido:</b> {esc(data['fecha_emision'])}",
            meta_right
        )
        t_head = Table([[left_b, right_b]], colWidths=[doc.width * 0.54, doc.width * 0.46])
        t_head.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
        ]))
        story.append(t_head)
        story.append(Spacer(1, 8))

        # Ficha de la ruta
        veh_txt = f"{asig.get('Placa')} ({asig.get('Marca') or ''} {asig.get('Modelo') or ''})".strip() if asig.get('Placa') else "Sin vehículo"
        hor_txt = f"{asig.get('Hora_Inicio_fmt') or '-'} a {asig.get('Hora_Fin_fmt') or 'En curso'}"
        ficha_data = [
            [Paragraph(f"<b>Vendedor:</b> {esc(asig.get('Vendedor'))}", td_l), Paragraph(f"<b>Ruta:</b> {esc(asig.get('Ruta'))}", td_l)],
            [Paragraph(f"<b>Fecha Ruta:</b> {esc(asig.get('Fecha_Asignacion_fmt'))}" + (f" al {esc(asig.get('Fecha_Finalizacion_fmt'))}" if asig.get('Fecha_Finalizacion_fmt') else ""), td_l), Paragraph(f"<b>Horario:</b> {esc(hor_txt)}", td_l)],
            [Paragraph(f"<b>Vehículo:</b> {esc(veh_txt)}", td_l), Paragraph(f"<b>Asignado por:</b> {esc(asig.get('Asignado_Por') or 'Sistema')}", td_l)],
        ]
        t_ficha = Table(ficha_data, colWidths=[doc.width * 0.52, doc.width * 0.48])
        t_ficha.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
            ('BOX', (0, 0), (-1, -1), 0.7, colors.HexColor('#cbd5e1')),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 7), ('RIGHTPADDING', (0, 0), (-1, -1), 7),
        ]))
        story.append(t_ficha)
        story.append(Spacer(1, 8))

        # Cuadre de Caja y KPIs
        story.append(Paragraph("1. RESUMEN FINANCIERO Y ARQUEO DE CAJA (EFECTIVO)", sec_style))
        cuadre_rows = [
            [Paragraph("Concepto", th_l), Paragraph("Detalle", th_l), Paragraph("Monto", th_r)],
            [Paragraph("Fondo de Apertura", td_lb), Paragraph("Saldo inicial entregado en efectivo", td_l), Paragraph(fmt_money(res['apertura']), td_r)],
            [Paragraph("Ventas de Contado (Efectivo)", td_lb), Paragraph(f"{res['facturas_contado']} factura(s) contado (Otros métodos: {fmt_money(res['ventas_contado_otros'])})", td_l), Paragraph(f"+ {fmt_money(res['ventas_contado_efectivo'])}", td_rs)],
            [Paragraph("Abonos Cobrados (Efectivo)", td_lb), Paragraph(f"{res['total_abonos_count']} cobro(s) (Otros métodos: {fmt_money(res['abonos_otros'])})", td_l), Paragraph(f"+ {fmt_money(res['abonos_efectivo'])}", td_rs)],
            [Paragraph("Gastos Pagados en Efectivo", td_lb), Paragraph(f"{res['gastos_count']} gasto(s) de caja ruta" + (f" | Combustible convenio: {fmt_money(res['combustible_monto'])}" if res['combustible_monto'] > 0 else ""), td_l), Paragraph(f"- {fmt_money(res['gastos_monto'])}", td_rd)],
            [Paragraph("EFECTIVO ESPERADO EN CAJA", td_lb), Paragraph("Apertura + Contado Efec. + Abonos Efec. - Gastos Efec.", td_l), Paragraph(fmt_money(res['efectivo_esperado']), td_rb)],
            [Paragraph("EFECTIVO ENTREGADO / CIERRE", td_lb), Paragraph(esc(res['concepto_cierre'] or res['mensaje_validacion']), td_l), Paragraph(fmt_money(res['cierre']) if res['caja_cerrada'] else "Pendiente", td_rs if res['es_cuadrada'] else td_rd)],
            [Paragraph("DIFERENCIA DE ARQUEO", td_lb), Paragraph(esc(res['mensaje_validacion']), td_l), Paragraph(fmt_money(res['diferencia']) if res['caja_cerrada'] else "—", td_rs if res['es_cuadrada'] else td_rd)],
            [Paragraph("Ventas al Crédito (Referencia)", td_lb), Paragraph(f"{res['facturas_credito']} factura(s) al crédito (Total vendido en ruta: {fmt_money(res['total_ventas'])})", td_l), Paragraph(fmt_money(res['ventas_credito']), td_rb)],
        ]
        t_cuadre = Table(cuadre_rows, colWidths=[doc.width * 0.30, doc.width * 0.50, doc.width * 0.20], repeatRows=1)
        t_cuadre.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, 5), (-1, 7), colors.HexColor('#f1f5f9')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_cuadre)

        # 1b. Carga Inicial Registrada (Cargado vs Vendido vs Restante)
        if carga_productos:
            story.append(Paragraph(f"2. CARGA INICIAL REGISTRADA ({len(carga_productos)} producto(s) en {res.get('carga_docs_count', 0)} carga(s))", sec_style))
            c_rows = [[Paragraph("Código", th_l), Paragraph("Producto", th_l), Paragraph("Carga Inicial", th_r), Paragraph("Vendido", th_r), Paragraph("Restante", th_r), Paragraph("Valor Carga", th_r)]]
            for cp in carga_productos:
                c_rows.append([
                    Paragraph(esc(cp.get('COD_Producto') or '-'), td_l),
                    Paragraph(esc(cp.get('Producto')), td_lb),
                    Paragraph(esc(f"{cp.get('Cantidad_Cargada_Texto')} {cp.get('Unidad')}"), td_rb),
                    Paragraph(esc(f"{cp.get('Cantidad_Vendida_Texto')} {cp.get('Unidad')}"), td_rs),
                    Paragraph(esc(f"{cp.get('Cantidad_Restante_Texto')} {cp.get('Unidad')}"), td_r),
                    Paragraph(fmt_money(cp.get('Subtotal_Cargado')), td_r),
                ])
            c_rows.append([
                Paragraph("TOTAL VALOR CARGA", td_lb),
                Paragraph(f"{len(carga_productos)} producto(s)", td_l),
                Paragraph("", td_r), Paragraph("", td_r), Paragraph("", td_r),
                Paragraph(fmt_money(res.get('carga_total_monto', 0)), td_rb),
            ])
            t_carga = Table(c_rows, colWidths=[doc.width * 0.11, doc.width * 0.35, doc.width * 0.14, doc.width * 0.13, doc.width * 0.12, doc.width * 0.15], repeatRows=1)
            t_carga.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a5f')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
                ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_carga)

        # 2. Productos Vendidos
        if productos:
            story.append(Paragraph(f"PRODUCTOS VENDIDOS ({len(productos)})", sec_style))
            p_rows = [[Paragraph("Código", th_l), Paragraph("Producto", th_l), Paragraph("Cantidad", th_r), Paragraph("Unidad", th_c), Paragraph("Total Vendido", th_r)]]
            for pv in productos:
                p_rows.append([
                    Paragraph(esc(pv.get('COD_Producto') or '-'), td_l),
                    Paragraph(esc(pv.get('Producto')), td_lb),
                    Paragraph(esc(pv.get('Cantidad_Texto')), td_rb),
                    Paragraph(esc(pv.get('Unidad') or 'UND'), td_c),
                    Paragraph(fmt_money(pv.get('Monto_Vendido')), td_r),
                ])
            t_prod = Table(p_rows, colWidths=[doc.width * 0.14, doc.width * 0.44, doc.width * 0.14, doc.width * 0.10, doc.width * 0.18], repeatRows=1)
            t_prod.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_prod)

        # 3. Facturas / Ventas
        if ventas:
            story.append(Paragraph(f"3. FACTURAS EMITIDAS ({len(ventas)})", sec_style))
            v_rows = [[Paragraph("Factura", th_l), Paragraph("Fecha / Hora", th_c), Paragraph("Cliente", th_l), Paragraph("Tipo", th_c), Paragraph("Método", th_c), Paragraph("Total", th_r)]]
            for v in ventas:
                v_rows.append([
                    Paragraph(f"FAC-R{v['ID_FacturaRuta']}", td_lb),
                    Paragraph(fmt_dt(v.get('Fecha')), td_c),
                    Paragraph(esc(v.get('Cliente')), td_l),
                    Paragraph(esc(v.get('Tipo_Label')), td_c),
                    Paragraph(esc(v.get('MetodoPago')), td_c),
                    Paragraph(fmt_money(v.get('Total')), td_rb),
                ])
            v_rows.append([Paragraph("TOTAL VENTAS", td_lb), Paragraph("", td_c), Paragraph(f"Contado: {fmt_money(res['ventas_contado'])} | Crédito: {fmt_money(res['ventas_credito'])}", td_l), Paragraph("", td_c), Paragraph("", td_c), Paragraph(fmt_money(res['total_ventas']), td_rb)])
            t_ven = Table(v_rows, colWidths=[doc.width * 0.13, doc.width * 0.16, doc.width * 0.33, doc.width * 0.10, doc.width * 0.12, doc.width * 0.16], repeatRows=1)
            t_ven.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
                ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_ven)

        # 4. Abonos Cobrados
        if abonos:
            story.append(Paragraph(f"4. ABONOS COBRADOS EN RUTA ({len(abonos)})", sec_style))
            a_rows = [[Paragraph("Fecha / Hora", th_c), Paragraph("Cliente", th_l), Paragraph("Facturas Aplicadas", th_l), Paragraph("Método", th_c), Paragraph("Monto", th_r)]]
            for a in abonos:
                a_rows.append([
                    Paragraph(fmt_dt(a.get('Fecha')), td_c),
                    Paragraph(esc(a.get('Cliente')), td_lb),
                    Paragraph(esc(a.get('Num_Documento')), td_l),
                    Paragraph(esc(a.get('MetodoPago')), td_c),
                    Paragraph(fmt_money(a.get('Monto_Aplicado')), td_rs),
                ])
            a_rows.append([Paragraph("TOTAL ABONOS", td_lb), Paragraph(f"{len(abonos)} cobro(s)", td_l), Paragraph(f"Efectivo: {fmt_money(res['abonos_efectivo'])} | Otros: {fmt_money(res['abonos_otros'])}", td_l), Paragraph("", td_c), Paragraph(fmt_money(res['abonos_monto']), td_rs)])
            t_ab = Table(a_rows, colWidths=[doc.width * 0.16, doc.width * 0.28, doc.width * 0.28, doc.width * 0.12, doc.width * 0.16], repeatRows=1)
            t_ab.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
                ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_ab)

        # 5. Gastos y Combustible
        if gastos or combustibles:
            story.append(Paragraph("5. GASTOS DE RUTA Y COMBUSTIBLE", sec_style))
            g_rows = [[Paragraph("Fecha / Hora", th_c), Paragraph("Tipo", th_c), Paragraph("Concepto", th_l), Paragraph("Monto", th_r)]]
            for g in gastos:
                g_rows.append([Paragraph(fmt_dt(g.get('Fecha')), td_c), Paragraph("Caja Efectivo", td_c), Paragraph(esc(g.get('Concepto')), td_l), Paragraph(fmt_money(g.get('Monto')), td_rd)])
            for cc in combustibles:
                km = f" (Km {cc['Kilometraje']})" if cc.get('Kilometraje') else ""
                g_rows.append([Paragraph(fmt_dt(cc.get('Fecha_Registro') or cc.get('Fecha')), td_c), Paragraph("Convenio", td_c), Paragraph(esc(f"Combustible{km} - {cc.get('Gasolinera')}"), td_l), Paragraph(fmt_money(cc.get('Monto')), td_r)])
            t_g = Table(g_rows, colWidths=[doc.width * 0.17, doc.width * 0.15, doc.width * 0.52, doc.width * 0.16], repeatRows=1)
            t_g.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_g)

        # 6. Novedades e Inventario Restante
        if devs or cambios or reclas or inv_rest:
            story.append(Paragraph("6. NOVEDADES DE INVENTARIO (DEVOLUCIONES / CAMBIOS / RECLASIFICACIONES / SOBRANTE)", sec_style))
            nov_rows = [[Paragraph("Categoría", th_c), Paragraph("Detalle", th_l), Paragraph("Cantidad", th_r)]]
            for d in devs:
                nov_rows.append([Paragraph(esc(d.get('Tipo_Label')), td_c), Paragraph(esc(f"{d.get('Producto')} ({d.get('Documento_Numero') or '-'})"), td_l), Paragraph(esc(f"{d.get('Cantidad_Texto')} {d.get('Unidad')}"), td_r)])
            for ch in cambios:
                nov_rows.append([Paragraph("Cambio", td_c), Paragraph(esc(f"{ch.get('Producto')} — Cliente: {ch.get('Cliente')}"), td_l), Paragraph(esc(ch.get('Cantidad_Texto')), td_r)])
            for rc in reclas:
                nov_rows.append([Paragraph("Reclasificación", td_c), Paragraph(esc(f"{rc.get('Producto_Origen') or ''} -> {rc.get('Producto_Destino') or ''}"), td_l), Paragraph(esc(rc.get('Cantidad_Texto') or rc.get('Cantidad') or ''), td_r)])
            for inv in inv_rest:
                nov_rows.append([Paragraph("Sobrante Vehículo", td_c), Paragraph(esc(inv.get('Producto')), td_l), Paragraph(esc(f"{inv.get('Cantidad_Texto')} {inv.get('Unidad')}"), td_r)])
            t_nov = Table(nov_rows, colWidths=[doc.width * 0.20, doc.width * 0.60, doc.width * 0.20], repeatRows=1)
            t_nov.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
                ('TOPPADDING', (0, 0), (-1, -1), 3.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
            ]))
            story.append(t_nov)

        # Firmas
        story.append(Spacer(1, 22))
        t_firm = Table([[
            Paragraph("___________________________________<br/><b>Vendedor:</b> " + esc(asig.get('Vendedor')), td_c),
            Paragraph("___________________________________<br/><b>Revisión / Administración</b>", td_c),
        ]], colWidths=[doc.width * 0.5, doc.width * 0.5])
        story.append(t_firm)

        doc.build(story)
        buffer.seek(0)
        response = make_response(buffer.getvalue())
        response.headers['Content-Type'] = 'application/pdf'
        response.headers['Content-Disposition'] = f'attachment; filename=resumen_ruta_{id_asignacion}_{datetime.now().strftime("%Y%m%d_%H%M")}.pdf'
        return response
    except Exception:
        logger.exception("Error al generar PDF de resumen de ruta %s", id_asignacion)
        flash("Error al generar el PDF del resumen de ruta.", "danger")
        return redirect(url_for('admin.admin_resumen_ruta_vendedor', asignacion_id=id_asignacion))



