import logging
from datetime import date, datetime
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator, registrar_bitacora
from helpers.cruce_cuentas import (
    CruceValidationError,
    procesar_compensacion_vinculada,
    auto_compensar_saldos_mutuos,
    listar_cruces_contraparte,
    anular_cruce_cuentas,
    anular_cruce_historico,
)
from . import admin_bp
from .utils import get_empresa_id

logger = logging.getLogger(__name__)
_COL_CACHE = {}


def _has_column(cursor, table_name, column_name):
    key = (table_name.lower(), column_name.lower())
    if key in _COL_CACHE:
        return _COL_CACHE[key]
    try:
        cursor.execute("""
            SELECT 1
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = %s
              AND COLUMN_NAME = %s
            LIMIT 1
        """, (table_name, column_name))
        exists = cursor.fetchone() is not None
    except Exception:
        exists = False
    _COL_CACHE[key] = exists
    return exists

@admin_bp.route('/admin/cruce-cuentas', methods=['GET'])
@admin_required
@bitacora_decorator("ADMIN-CRUCE-CUENTAS-LISTADO")
def admin_cruce_cuentas():
    """
    Vista principal de Cruce de Cuentas / Contrapartes vinculadas.
    Muestra únicamente los Clientes y Proveedores que tienen la opción activa de
    vinculación bilateral (Cruce de Cuentas / Contraparte).
    
    OPTIMIZADO PARA RENDIMIENTO:
    - Ejecuta únicamente consultas agrupadas por lote (Batch) en vez de N+1 queries.
    - Carga perezosa (Lazy load) de movimientos vía AJAX al abrir el modal.
    - No ejecuta escrituras pesadas de compensación en la petición GET inicial.
    """
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            # 1. Obtener todas las parejas de clientes y proveedores vinculados
            cursor.execute("""
                SELECT DISTINCT
                    c.ID_Cliente,
                    c.Nombre as Cliente_Nombre,
                    c.RUC_CEDULA as Cliente_RUC,
                    c.Telefono as Cliente_Telefono,
                    c.Direccion as Cliente_Direccion,
                    c.Saldo_Pendiente_Total as Saldo_Cliente,
                    c.Estado as Cliente_Estado,
                    c.ID_Proveedor_Vinculado,
                    p.ID_Proveedor,
                    p.Nombre as Proveedor_Nombre,
                    p.RUC_CEDULA as Proveedor_RUC,
                    p.Telefono as Proveedor_Telefono,
                    p.Direccion as Proveedor_Direccion,
                    p.Saldo_Pendiente as Saldo_Proveedor,
                    p.Estado as Proveedor_Estado,
                    p.ID_Cliente_Vinculado
                FROM clientes c
                INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE (c.ID_Proveedor_Vinculado IS NOT NULL OR p.ID_Cliente_Vinculado IS NOT NULL)
                  AND c.ID_Empresa = %s
                  AND p.ID_Empresa = %s
                ORDER BY c.Nombre ASC
            """, (id_empresa, id_empresa))
            parejas_raw = cursor.fetchall() or []

            if not parejas_raw:
                resumen_vacio = {
                    'total_contrapartes': 0,
                    'total_saldo_cxc': 0.0,
                    'total_saldo_cxp': 0.0,
                    'total_compensable': 0.0,
                    'saldo_neto_global': 0.0,
                    'diferencia_global': 0.0
                }
                return render_template(
                    'admin/finanzas/cruce_cuentas.html',
                    contrapartes=[],
                    resumen=resumen_vacio
                )

            # Recolectar listas de IDs únicos
            client_ids = list({par['ID_Cliente'] for par in parejas_raw if par.get('ID_Cliente')})
            prov_ids = list({par['ID_Proveedor'] for par in parejas_raw if par.get('ID_Proveedor')})

            ventas_map = {}
            abonos_map = {}
            compras_map = {}
            pagos_map = {}

            # 2. Métricas de Ventas en BATCH (neto tras descuento: facturacion + facturacion_ruta)
            has_desc_fac = _has_column(cursor, 'facturacion', 'Descuento')
            has_desc_fac_ruta = _has_column(cursor, 'facturacion_ruta', 'Descuento')
            has_desc_mov = _has_column(cursor, 'movimientos_inventario', 'Descuento')
            has_fv_mov = _has_column(cursor, 'movimientos_inventario', 'ID_Factura_venta')

            if client_ids:
                fmt_c = ','.join(['%s'] * len(client_ids))
                desc_f_expr = "COALESCE(f.Descuento, 0)" if has_desc_fac else "0"
                cursor.execute(f"""
                    SELECT
                        t.IDCliente,
                        COUNT(*) AS total_ventas,
                        COALESCE(SUM(t.neto), 0) AS monto_ventas
                    FROM (
                        SELECT
                            f.ID_Factura,
                            f.IDCliente,
                            GREATEST(0, COALESCE(SUM(df.Total), 0) - {desc_f_expr}) AS neto
                        FROM facturacion f
                        INNER JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                        WHERE f.IDCliente IN ({fmt_c}) AND f.Estado = 'Activa' AND f.ID_Empresa = %s
                        GROUP BY f.ID_Factura, f.IDCliente{', f.Descuento' if has_desc_fac else ''}
                    ) t
                    GROUP BY t.IDCliente
                """, tuple(client_ids) + (id_empresa,))
                for row in cursor.fetchall():
                    ventas_map[row['IDCliente']] = {
                        'total_ventas': int(row.get('total_ventas') or 0),
                        'monto_ventas': float(row.get('monto_ventas') or 0.0)
                    }

                # Incluir también ventas de ruta (facturacion_ruta) para consistencia total
                try:
                    desc_fr_expr = "COALESCE(fr.Descuento, 0)" if has_desc_fac_ruta else "0"
                    cursor.execute(f"""
                        SELECT
                            t.ID_Cliente,
                            COUNT(*) AS total_ventas,
                            COALESCE(SUM(t.neto), 0) AS monto_ventas
                        FROM (
                            SELECT
                                fr.ID_FacturaRuta,
                                fr.ID_Cliente,
                                GREATEST(0, COALESCE(SUM(dfr.Total), 0) - {desc_fr_expr}) AS neto
                            FROM facturacion_ruta fr
                            INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                            WHERE fr.ID_Cliente IN ({fmt_c}) AND fr.Estado = 'Activa' AND fr.ID_Empresa = %s
                            GROUP BY fr.ID_FacturaRuta, fr.ID_Cliente{', fr.Descuento' if has_desc_fac_ruta else ''}
                        ) t
                        GROUP BY t.ID_Cliente
                    """, tuple(client_ids) + (id_empresa,))
                    for row in cursor.fetchall():
                        cid = row['ID_Cliente']
                        prev = ventas_map.get(cid, {'total_ventas': 0, 'monto_ventas': 0.0})
                        ventas_map[cid] = {
                            'total_ventas': prev['total_ventas'] + int(row.get('total_ventas') or 0),
                            'monto_ventas': prev['monto_ventas'] + float(row.get('monto_ventas') or 0.0)
                        }
                except Exception as e_ruta:
                    logger.debug("No se pudieron agregar ventas de ruta en cruce_cuentas: %s", e_ruta)

            # 3. Métricas de Compras en BATCH (neto tras descuento, excluyendo reingresos de venta)
            if prov_ids:
                fmt_p = ','.join(['%s'] * len(prov_ids))
                desc_m_expr = "COALESCE(mi.Descuento, 0)" if has_desc_mov else "0"
                fv_filter = "AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')" if has_fv_mov else ""
                cursor.execute(f"""
                    SELECT
                        t.ID_Proveedor,
                        COUNT(*) AS total_compras,
                        COALESCE(SUM(t.neto), 0) AS monto_compras
                    FROM (
                        SELECT
                            mi.ID_Movimiento,
                            mi.ID_Proveedor,
                            GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - {desc_m_expr}) AS neto
                        FROM movimientos_inventario mi
                        INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                        WHERE mi.ID_Proveedor IN ({fmt_p})
                          AND mi.ID_TipoMovimiento = 1
                          AND mi.Estado = 'Activa'
                          AND mi.ID_Empresa = %s
                          {fv_filter}
                        GROUP BY mi.ID_Movimiento, mi.ID_Proveedor{', mi.Descuento' if has_desc_mov else ''}
                    ) t
                    GROUP BY t.ID_Proveedor
                """, tuple(prov_ids) + (id_empresa,))
                for row in cursor.fetchall():
                    compras_map[row['ID_Proveedor']] = row

            # 4. Abonos y Cruces de CxC en BATCH (abonos_general + abonos_detalle + pagos_cuentascobrar sin duplicar cruces)
            if client_ids:
                fmt_c = ','.join(['%s'] * len(client_ids))
                cursor.execute(f"""
                    SELECT 
                        ag.ID_Cliente,
                        COUNT(*) as total_abonos,
                        COALESCE(SUM(ag.Monto_Aplicado), 0) as monto_abonos,
                        COUNT(CASE WHEN (ag.caja_movimientos = 'Cruce de Cuentas' OR ag.caja_movimientos LIKE '%%Cruce%%') THEN 1 END) as total_cruces,
                        COALESCE(SUM(CASE WHEN (ag.caja_movimientos = 'Cruce de Cuentas' OR ag.caja_movimientos LIKE '%%Cruce%%') THEN ag.Monto_Aplicado ELSE 0 END), 0) as monto_cruzado
                    FROM abonos_general ag
                    WHERE ag.ID_Cliente IN ({fmt_c})
                      AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                    GROUP BY ag.ID_Cliente
                """, tuple(client_ids))
                for row in cursor.fetchall():
                    abonos_map[row['ID_Cliente']] = {
                        'total_abonos': int(row.get('total_abonos') or 0),
                        'monto_abonos': float(row.get('monto_abonos') or 0.0),
                        'total_cruces': int(row.get('total_cruces') or 0),
                        'monto_cruzado': float(row.get('monto_cruzado') or 0.0)
                    }

                # Sumar abonos de ruta (abonos_detalle)
                try:
                    cursor.execute(f"""
                        SELECT ad.ID_Cliente, COUNT(*) AS cnt, COALESCE(SUM(ad.Monto_Aplicado), 0) AS monto
                        FROM abonos_detalle ad
                        WHERE ad.ID_Cliente IN ({fmt_c})
                        GROUP BY ad.ID_Cliente
                    """, tuple(client_ids))
                    for row in cursor.fetchall():
                        cid = row['ID_Cliente']
                        prev = abonos_map.get(cid, {'total_abonos': 0, 'monto_abonos': 0.0, 'total_cruces': 0, 'monto_cruzado': 0.0})
                        prev['total_abonos'] += int(row.get('cnt') or 0)
                        prev['monto_abonos'] += float(row.get('monto') or 0.0)
                        abonos_map[cid] = prev
                except Exception as e_ad:
                    logger.debug("No se pudieron agregar abonos_detalle en batch: %s", e_ad)

                # Sumar pagos directos a CxC (excluyendo duplicados de cruce ya contados en abonos_general)
                try:
                    cursor.execute(f"""
                        SELECT cxc.ID_Cliente, COUNT(*) AS cnt, COALESCE(SUM(pcc.Monto), 0) AS monto
                        FROM pagos_cuentascobrar pcc
                        INNER JOIN cuentas_por_cobrar cxc ON pcc.ID_Movimiento = cxc.ID_Movimiento
                        WHERE cxc.ID_Cliente IN ({fmt_c})
                          AND cxc.ID_Empresa = %s
                          AND COALESCE(pcc.Estado, 'Activo') = 'Activo'
                          AND COALESCE(pcc.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
                          AND COALESCE(pcc.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
                        GROUP BY cxc.ID_Cliente
                    """, tuple(client_ids) + (id_empresa,))
                    for row in cursor.fetchall():
                        cid = row['ID_Cliente']
                        prev = abonos_map.get(cid, {'total_abonos': 0, 'monto_abonos': 0.0, 'total_cruces': 0, 'monto_cruzado': 0.0})
                        prev['total_abonos'] += int(row.get('cnt') or 0)
                        prev['monto_abonos'] += float(row.get('monto') or 0.0)
                        abonos_map[cid] = prev
                except Exception as e_pcc:
                    logger.debug("No se pudieron agregar pagos_cuentascobrar en batch: %s", e_pcc)

            # 5. Pagos a Proveedores CxP en BATCH (abonos_proveedores_detalle + pagos_cuentaspagar sin duplicar cruces)
            if prov_ids:
                fmt_p = ','.join(['%s'] * len(prov_ids))
                cursor.execute(f"""
                    SELECT 
                        apd.ID_Proveedor,
                        COUNT(*) as total_pagos,
                        COALESCE(SUM(apd.Monto_Aplicado), 0) as monto_pagos
                    FROM abonos_proveedores_detalle apd
                    WHERE apd.ID_Proveedor IN ({fmt_p})
                      AND COALESCE(apd.Estado, 'Activo') = 'Activo'
                    GROUP BY apd.ID_Proveedor
                """, tuple(prov_ids))
                for row in cursor.fetchall():
                    pagos_map[row['ID_Proveedor']] = {
                        'total_pagos': int(row.get('total_pagos') or 0),
                        'monto_pagos': float(row.get('monto_pagos') or 0.0)
                    }

                try:
                    cursor.execute(f"""
                        SELECT cpp.ID_Proveedor, COUNT(*) AS cnt, COALESCE(SUM(pcp.Monto), 0) AS monto
                        FROM pagos_cuentaspagar pcp
                        INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
                        WHERE cpp.ID_Proveedor IN ({fmt_p})
                          AND cpp.ID_Empresa = %s
                          AND COALESCE(pcp.Estado, 'Activo') = 'Activo'
                          AND COALESCE(pcp.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
                          AND COALESCE(pcp.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
                        GROUP BY cpp.ID_Proveedor
                    """, tuple(prov_ids) + (id_empresa,))
                    for row in cursor.fetchall():
                        pid = row['ID_Proveedor']
                        prev = pagos_map.get(pid, {'total_pagos': 0, 'monto_pagos': 0.0})
                        prev['total_pagos'] += int(row.get('cnt') or 0)
                        prev['monto_pagos'] += float(row.get('monto') or 0.0)
                        pagos_map[pid] = prev
                except Exception as e_pcp:
                    logger.debug("No se pudieron agregar pagos_cuentaspagar en batch: %s", e_pcp)

            # 6. Consolidación de datos en memoria (instantáneo, O(N))
            contrapartes = []
            total_saldo_cxc_global = 0.0
            total_saldo_cxp_global = 0.0
            total_compensable_global = 0.0
            seen_clientes = set()
            seen_proveedores = set()

            for par in parejas_raw:
                id_cli = par['ID_Cliente']
                id_prov = par['ID_Proveedor']

                saldo_cxc = float(par.get('Saldo_Cliente') or 0.0)
                saldo_cxp = float(par.get('Saldo_Proveedor') or 0.0)
                diferencia = saldo_cxc - saldo_cxp
                saldo_neto = abs(diferencia)
                monto_compensable = min(saldo_cxc, saldo_cxp) if saldo_cxc > 0.001 and saldo_cxp > 0.001 else 0.0

                if id_cli not in seen_clientes:
                    total_saldo_cxc_global += saldo_cxc
                    seen_clientes.add(id_cli)
                if id_prov not in seen_proveedores:
                    total_saldo_cxp_global += saldo_cxp
                    seen_proveedores.add(id_prov)
                total_compensable_global += monto_compensable

                if monto_compensable > 0.001:
                    estado_balance = 'COMPENSABLE'
                    estado_label = 'Compensable Inmediato'
                    color_balance = 'warning'
                elif saldo_cxc > 0.001 and saldo_cxp <= 0.001:
                    estado_balance = 'FAVOR_EMPRESA'
                    estado_label = 'Saldo a Favor de FerDel'
                    color_balance = 'primary'
                elif saldo_cxp > 0.001 and saldo_cxc <= 0.001:
                    estado_balance = 'FAVOR_CONTRAPARTE'
                    estado_label = 'Saldo a Favor de Contraparte'
                    color_balance = 'danger'
                else:
                    estado_balance = 'SALDADO'
                    estado_label = 'Al Día / Compensado'
                    color_balance = 'success'

                v_info = ventas_map.get(id_cli, {})
                c_info = compras_map.get(id_prov, {})
                a_info = abonos_map.get(id_cli, {})
                p_info = pagos_map.get(id_prov, {})

                contrapartes.append({
                    'cliente': {
                        'id': id_cli,
                        'nombre': par['Cliente_Nombre'],
                        'ruc': par['Cliente_RUC'],
                        'telefono': par['Cliente_Telefono'],
                        'estado': par['Cliente_Estado'],
                        'saldo_cxc': saldo_cxc,
                        'total_ventas_count': v_info.get('total_ventas', 0),
                        'total_ventas_monto': float(v_info.get('monto_ventas') or 0.0),
                        'total_abonos_monto': float(a_info.get('monto_abonos') or 0.0)
                    },
                    'proveedor': {
                        'id': id_prov,
                        'nombre': par['Proveedor_Nombre'],
                        'ruc': par['Proveedor_RUC'],
                        'telefono': par['Proveedor_Telefono'],
                        'estado': par['Proveedor_Estado'],
                        'saldo_cxp': saldo_cxp,
                        'total_compras_count': c_info.get('total_compras', 0),
                        'total_compras_monto': float(c_info.get('monto_compras') or 0.0),
                        'total_pagos_monto': float(p_info.get('monto_pagos') or 0.0)
                    },
                    'balance': {
                        'saldo_cxc': saldo_cxc,
                        'saldo_cxp': saldo_cxp,
                        'saldo_neto': saldo_neto,
                        'diferencia': diferencia,
                        'monto_compensable': monto_compensable,
                        'estado': estado_balance,
                        'label': estado_label,
                        'color': color_balance,
                        'total_cruzado_historico': float(a_info.get('monto_cruzado') or 0.0),
                        'total_cruces_count': a_info.get('total_cruces', 0)
                    }
                })

            total_compensable_global = min(
                total_compensable_global,
                total_saldo_cxc_global,
                total_saldo_cxp_global
            )

            resumen_global = {
                'total_contrapartes': len(contrapartes),
                'total_saldo_cxc': total_saldo_cxc_global,
                'total_saldo_cxp': total_saldo_cxp_global,
                'total_compensable': total_compensable_global,
                'saldo_neto_global': abs(total_saldo_cxc_global - total_saldo_cxp_global),
                'diferencia_global': total_saldo_cxc_global - total_saldo_cxp_global
            }

            return render_template(
                'admin/finanzas/cruce_cuentas.html',
                contrapartes=contrapartes,
                resumen=resumen_global
            )

    except Exception:
        logger.exception("Error en admin_cruce_cuentas")
        flash("Error al cargar el panel de Cruce de Cuentas.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


def _parse_date_param(val):
    if not val:
        return None
    try:
        return datetime.strptime(val.strip(), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _to_date_obj(val):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return date(1900, 1, 1)


@admin_bp.route('/admin/cruce-cuentas/movimientos/<int:id_cliente>/<int:id_proveedor>', methods=['GET'])
@admin_required
def admin_cruce_cuentas_movimientos(id_cliente, id_proveedor):
    """
    Retorna en JSON los movimientos (ventas, compras, abonos, pagos)
    y el comparativo detallado y mensual entre Ventas realizadas al cliente
    y Compras realizadas al proveedor, con soporte de filtro opcional por fechas.
    """
    try:
        id_empresa = get_empresa_id()
        fecha_inicio = _parse_date_param(request.args.get('fecha_inicio'))
        fecha_fin = _parse_date_param(request.args.get('fecha_fin'))

        meses_es = {
            1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril',
            5: 'Mayo', 6: 'Junio', 7: 'Julio', 8: 'Agosto',
            9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
        }

        with get_db_cursor(commit=False) as cursor:
            # Verificar vinculación y obtener saldos actuales reales
            cursor.execute("""
                SELECT
                    c.ID_Cliente,
                    c.Saldo_Pendiente_Total AS Saldo_CxC,
                    p.ID_Proveedor,
                    p.Saldo_Pendiente AS Saldo_CxP
                FROM clientes c
                INNER JOIN proveedores p
                    ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE c.ID_Cliente = %s
                  AND p.ID_Proveedor = %s
                  AND c.ID_Empresa = %s
                  AND p.ID_Empresa = %s
                LIMIT 1
            """, (id_cliente, id_proveedor, id_empresa, id_empresa))
            par_actual = cursor.fetchone()
            if not par_actual:
                return jsonify({
                    'success': False,
                    'error': 'Contraparte vinculada no encontrada o no autorizada.'
                }), 404

            saldo_cxc_actual = float(par_actual.get('Saldo_CxC') or 0.0)
            saldo_cxp_actual = float(par_actual.get('Saldo_CxP') or 0.0)

            has_desc_fac = _has_column(cursor, 'facturacion', 'Descuento')
            has_desc_fac_ruta = _has_column(cursor, 'facturacion_ruta', 'Descuento')
            has_desc_mov = _has_column(cursor, 'movimientos_inventario', 'Descuento')
            has_fv_mov = _has_column(cursor, 'movimientos_inventario', 'ID_Factura_venta')

            # Mapas de saldo pendiente por documento (CxC y CxP)
            cxc_by_factura = {}
            cxc_by_ruta = {}
            try:
                cursor.execute("""
                    SELECT ID_Factura, ID_FacturaRuta, Saldo_Pendiente, Estado
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado != 'Anulada'
                """, (id_cliente, id_empresa))
                for row in cursor.fetchall() or []:
                    info = {
                        'saldo': float(row.get('Saldo_Pendiente') or 0.0),
                        'estado': row.get('Estado') or 'Pendiente'
                    }
                    if row.get('ID_Factura'):
                        cxc_by_factura[row['ID_Factura']] = info
                    if row.get('ID_FacturaRuta'):
                        cxc_by_ruta[row['ID_FacturaRuta']] = info
            except Exception as e_cxc_map:
                logger.debug("No se pudo mapear CxC por factura: %s", e_cxc_map)

            cxp_by_mov = {}
            try:
                cursor.execute("""
                    SELECT ID_Movimiento, Saldo_Pendiente, Estado
                    FROM cuentas_por_pagar
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s AND Estado != 'Anulada' AND ID_Movimiento IS NOT NULL
                """, (id_proveedor, id_empresa))
                for row in cursor.fetchall() or []:
                    cxp_by_mov[row['ID_Movimiento']] = {
                        'saldo': float(row.get('Saldo_Pendiente') or 0.0),
                        'estado': row.get('Estado') or 'Pendiente'
                    }
            except Exception as e_cxp_map:
                logger.debug("No se pudo mapear CxP por movimiento: %s", e_cxp_map)

            # Filtros de fecha parametrizados
            filtro_v_sql = ""
            params_v = [id_cliente, id_empresa]
            if fecha_inicio:
                filtro_v_sql += " AND DATE(COALESCE(f.Fecha, f.Fecha_Creacion)) >= %s"
                params_v.append(fecha_inicio)
            if fecha_fin:
                filtro_v_sql += " AND DATE(COALESCE(f.Fecha, f.Fecha_Creacion)) <= %s"
                params_v.append(fecha_fin)

            # 1A. Ventas Normales (facturacion, neto tras descuento)
            desc_f_expr = "COALESCE(f.Descuento, 0)" if has_desc_fac else "0"
            cursor.execute(f"""
                SELECT
                    f.ID_Factura AS id,
                    COALESCE(f.Fecha, DATE(f.Fecha_Creacion)) AS Fecha,
                    GREATEST(0, COALESCE(SUM(df.Total), 0) - {desc_f_expr}) AS Total,
                    COUNT(df.ID_Detalle) AS items_count,
                    f.Credito_Contado,
                    f.Estado,
                    COALESCE(f.Observacion, '') AS Observacion
                FROM facturacion f
                LEFT JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                WHERE f.IDCliente = %s AND f.ID_Empresa = %s
                {filtro_v_sql}
                GROUP BY f.ID_Factura, f.Fecha, f.Fecha_Creacion, f.Credito_Contado, f.Estado, f.Observacion{', f.Descuento' if has_desc_fac else ''}
                ORDER BY COALESCE(f.Fecha, DATE(f.Fecha_Creacion)) DESC, f.ID_Factura DESC
                LIMIT 200
            """, tuple(params_v))
            raw_ventas_norm = cursor.fetchall() or []

            # 1B. Ventas en Ruta (facturacion_ruta, neto tras descuento)
            raw_ventas_ruta = []
            try:
                filtro_vr_sql = ""
                params_vr = [id_cliente, id_empresa]
                if fecha_inicio:
                    filtro_vr_sql += " AND DATE(COALESCE(fr.Fecha, fr.Fecha_Creacion)) >= %s"
                    params_vr.append(fecha_inicio)
                if fecha_fin:
                    filtro_vr_sql += " AND DATE(COALESCE(fr.Fecha, fr.Fecha_Creacion)) <= %s"
                    params_vr.append(fecha_fin)

                desc_fr_expr = "COALESCE(fr.Descuento, 0)" if has_desc_fac_ruta else "0"
                cursor.execute(f"""
                    SELECT
                        fr.ID_FacturaRuta AS id,
                        COALESCE(fr.Fecha, DATE(fr.Fecha_Creacion)) AS Fecha,
                        GREATEST(0, COALESCE(SUM(dfr.Total), 0) - {desc_fr_expr}) AS Total,
                        COUNT(dfr.ID_DetalleRuta) AS items_count,
                        fr.Credito_Contado,
                        fr.Estado,
                        COALESCE(fr.Observacion, '') AS Observacion
                    FROM facturacion_ruta fr
                    LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.ID_Cliente = %s AND fr.ID_Empresa = %s
                    {filtro_vr_sql}
                    GROUP BY fr.ID_FacturaRuta, fr.Fecha, fr.Fecha_Creacion, fr.Credito_Contado, fr.Estado, fr.Observacion{', fr.Descuento' if has_desc_fac_ruta else ''}
                    ORDER BY COALESCE(fr.Fecha, DATE(fr.Fecha_Creacion)) DESC, fr.ID_FacturaRuta DESC
                    LIMIT 200
                """, tuple(params_vr))
                raw_ventas_ruta = cursor.fetchall() or []
            except Exception as e_vr:
                logger.debug("No se pudieron consultar ventas de ruta en movimientos cruce: %s", e_vr)

            ultimas_ventas = []
            for v in raw_ventas_norm:
                f_obj = _to_date_obj(v.get('Fecha'))
                tipo_pago = 'Contado' if v.get('Credito_Contado') == 0 else 'Crédito'
                cxc_doc = cxc_by_factura.get(v['id'])
                if (v.get('Estado') or '').lower() != 'activa':
                    saldo_doc, est_pago = 0.0, 'Anulada'
                elif cxc_doc:
                    saldo_doc = cxc_doc['saldo']
                    est_pago = 'Saldada' if saldo_doc <= 0.001 else cxc_doc['estado']
                elif tipo_pago == 'Contado':
                    saldo_doc, est_pago = 0.0, 'Contado'
                else:
                    saldo_doc, est_pago = 0.0, 'Saldada'

                ultimas_ventas.append({
                    'id': v['id'],
                    'origen': 'Oficina',
                    'documento': f"Factura #{v['id']}",
                    'fecha': f_obj.strftime('%d/%m/%Y') if v.get('Fecha') else 'N/A',
                    'fecha_iso': f_obj.strftime('%Y-%m-%d') if v.get('Fecha') else '',
                    '_sort_date': f_obj,
                    'tipo': tipo_pago,
                    'total': float(v.get('Total') or 0.0),
                    'saldo_pendiente': round(saldo_doc, 2),
                    'estado_pago': est_pago,
                    'items_count': int(v.get('items_count') or 0),
                    'observacion': (v.get('Observacion') or '').strip(),
                    'estado': v.get('Estado') or 'Activa',
                    'url_detalle': ''
                })

            for v in raw_ventas_ruta:
                f_obj = _to_date_obj(v.get('Fecha'))
                tipo_pago = 'Contado' if v.get('Credito_Contado') == 1 else 'Crédito'
                cxc_doc = cxc_by_ruta.get(v['id'])
                if (v.get('Estado') or '').lower() != 'activa':
                    saldo_doc, est_pago = 0.0, 'Anulada'
                elif cxc_doc:
                    saldo_doc = cxc_doc['saldo']
                    est_pago = 'Saldada' if saldo_doc <= 0.001 else cxc_doc['estado']
                elif tipo_pago == 'Contado':
                    saldo_doc, est_pago = 0.0, 'Contado'
                else:
                    saldo_doc, est_pago = 0.0, 'Saldada'

                ultimas_ventas.append({
                    'id': v['id'],
                    'origen': 'Ruta',
                    'documento': f"Fact. Ruta #{v['id']}",
                    'fecha': f_obj.strftime('%d/%m/%Y') if v.get('Fecha') else 'N/A',
                    'fecha_iso': f_obj.strftime('%Y-%m-%d') if v.get('Fecha') else '',
                    '_sort_date': f_obj,
                    'tipo': tipo_pago,
                    'total': float(v.get('Total') or 0.0),
                    'saldo_pendiente': round(saldo_doc, 2),
                    'estado_pago': est_pago,
                    'items_count': int(v.get('items_count') or 0),
                    'observacion': (v.get('Observacion') or '').strip(),
                    'estado': v.get('Estado') or 'Activa',
                    'url_detalle': ''
                })

            ultimas_ventas.sort(key=lambda x: (x['_sort_date'], x['id']), reverse=True)

            # 2. Compras al Proveedor (neto tras descuento, excluyendo reingresos de venta)
            filtro_c_sql = ""
            params_c = [id_proveedor, id_empresa]
            if fecha_inicio:
                filtro_c_sql += " AND DATE(mi.Fecha) >= %s"
                params_c.append(fecha_inicio)
            if fecha_fin:
                filtro_c_sql += " AND DATE(mi.Fecha) <= %s"
                params_c.append(fecha_fin)

            desc_m_expr = "COALESCE(mi.Descuento, 0)" if has_desc_mov else "0"
            fv_filter = "AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')" if has_fv_mov else ""
            cursor.execute(f"""
                SELECT
                    mi.ID_Movimiento AS id,
                    mi.Fecha,
                    COALESCE(mi.N_Factura_Externa, '') AS N_Factura_Externa,
                    GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - {desc_m_expr}) AS Total,
                    COUNT(dmi.ID_Detalle_Movimiento) AS items_count,
                    mi.Tipo_Compra,
                    mi.Estado,
                    COALESCE(mi.Observacion, '') AS Observacion
                FROM movimientos_inventario mi
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.ID_Proveedor = %s
                  AND mi.ID_TipoMovimiento = 1
                  AND mi.ID_Empresa = %s
                  {fv_filter}
                  {filtro_c_sql}
                GROUP BY mi.ID_Movimiento, mi.Fecha, mi.N_Factura_Externa, mi.Tipo_Compra, mi.Estado, mi.Observacion{', mi.Descuento' if has_desc_mov else ''}
                ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC
                LIMIT 200
            """, tuple(params_c))
            raw_compras = cursor.fetchall() or []

            ultimas_compras = []
            for c in raw_compras:
                f_obj = _to_date_obj(c.get('Fecha'))
                tipo_raw = (c.get('Tipo_Compra') or 'Compra').strip()
                tipo_upper = tipo_raw.upper()
                if 'CONTADO' in tipo_upper:
                    tipo_fmt = 'Contado'
                elif 'CREDITO' in tipo_upper or 'CRÉDITO' in tipo_upper:
                    tipo_fmt = 'Crédito'
                else:
                    tipo_fmt = tipo_raw.title()
                n_ext = (c.get('N_Factura_Externa') or '').strip()
                doc_label = f"Compra #{c['id']}" + (f" (Fact. {n_ext})" if n_ext else "")
                cxp_doc = cxp_by_mov.get(c['id'])
                if (c.get('Estado') or '').lower() != 'activa':
                    saldo_doc, est_pago = 0.0, 'Anulada'
                elif cxp_doc:
                    saldo_doc = cxp_doc['saldo']
                    est_pago = 'Saldada' if saldo_doc <= 0.001 else cxp_doc['estado']
                elif tipo_fmt == 'Contado':
                    saldo_doc, est_pago = 0.0, 'Contado'
                else:
                    saldo_doc, est_pago = 0.0, 'Saldada'

                ultimas_compras.append({
                    'id': c['id'],
                    'documento': doc_label,
                    'n_factura_externa': n_ext,
                    'fecha': f_obj.strftime('%d/%m/%Y') if c.get('Fecha') else 'N/A',
                    'fecha_iso': f_obj.strftime('%Y-%m-%d') if c.get('Fecha') else '',
                    '_sort_date': f_obj,
                    'tipo': tipo_fmt,
                    'total': float(c.get('Total') or 0.0),
                    'saldo_pendiente': round(saldo_doc, 2),
                    'estado_pago': est_pago,
                    'items_count': int(c.get('items_count') or 0),
                    'observacion': (c.get('Observacion') or '').strip(),
                    'estado': c.get('Estado') or 'Activa',
                    'url_detalle': ''
                })

            # 3. TODOS los Abonos y Cobros del Cliente (abonos_general + abonos_detalle + pagos_cuentascobrar sin duplicar cruces)
            ultimos_abonos = []

            filtro_ag_sql = ""
            params_ag = [id_cliente]
            if fecha_inicio:
                filtro_ag_sql += " AND DATE(ag.Fecha) >= %s"
                params_ag.append(fecha_inicio)
            if fecha_fin:
                filtro_ag_sql += " AND DATE(ag.Fecha) <= %s"
                params_ag.append(fecha_fin)

            cursor.execute(f"""
                SELECT
                    ag.ID_Detalle AS id,
                    ag.Fecha,
                    ag.Monto_Aplicado AS Monto,
                    ag.Saldo_Anterior,
                    ag.Saldo_Nuevo,
                    ag.caja_movimientos,
                    COALESCE(mp.Nombre, '') AS Metodo,
                    COALESCE(cxc.Num_Documento, '') AS Num_Documento
                FROM abonos_general ag
                LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN cuentas_por_cobrar cxc ON ag.ID_CuentaCobrar = cxc.ID_Movimiento
                WHERE ag.ID_Cliente = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                {filtro_ag_sql}
                ORDER BY ag.Fecha DESC, ag.ID_Detalle DESC
                LIMIT 200
            """, tuple(params_ag))
            for a in cursor.fetchall() or []:
                f_obj = _to_date_obj(a.get('Fecha'))
                caja_mov = (a.get('caja_movimientos') or '').strip()
                metodo = (a.get('Metodo') or '').strip()
                es_cruce = (
                    caja_mov == 'Cruce de Cuentas'
                    or 'cruce' in caja_mov.lower()
                    or 'cruce' in metodo.lower()
                    or 'compensaci' in caja_mov.lower()
                    or 'compensaci' in metodo.lower()
                )
                ultimos_abonos.append({
                    'id': a['id'],
                    'origen': 'Cruce' if es_cruce else 'Oficina',
                    'fecha': f_obj.strftime('%d/%m/%Y') if a.get('Fecha') else 'N/A',
                    'fecha_iso': f_obj.strftime('%Y-%m-%d') if a.get('Fecha') else '',
                    '_sort_date': f_obj,
                    'documento_afectado': (a.get('Num_Documento') or '').strip(),
                    'metodo': 'Cruce de Cuentas' if es_cruce else (metodo or caja_mov or 'Abono Oficina'),
                    'es_cruce': es_cruce,
                    'monto': float(a.get('Monto') or 0.0),
                    'saldo_nuevo': float(a['Saldo_Nuevo']) if a.get('Saldo_Nuevo') is not None else None,
                    'observacion': caja_mov if caja_mov and not es_cruce else ''
                })

            # 3B. Abonos en Ruta (abonos_detalle)
            try:
                filtro_ad_sql = ""
                params_ad = [id_cliente]
                if fecha_inicio:
                    filtro_ad_sql += " AND DATE(ad.Fecha) >= %s"
                    params_ad.append(fecha_inicio)
                if fecha_fin:
                    filtro_ad_sql += " AND DATE(ad.Fecha) <= %s"
                    params_ad.append(fecha_fin)

                cursor.execute(f"""
                    SELECT
                        ad.ID_Detalle AS id,
                        ad.Fecha,
                        ad.Monto_Aplicado AS Monto,
                        ad.Saldo_Nuevo,
                        COALESCE(mp.Nombre, 'Abono en Ruta') AS Metodo,
                        COALESCE(cxc.Num_Documento, '') AS Num_Documento
                    FROM abonos_detalle ad
                    LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
                    LEFT JOIN cuentas_por_cobrar cxc ON ad.ID_CuentaCobrar = cxc.ID_Movimiento
                    WHERE ad.ID_Cliente = %s
                    {filtro_ad_sql}
                    ORDER BY ad.Fecha DESC, ad.ID_Detalle DESC
                    LIMIT 200
                """, tuple(params_ad))
                for a in cursor.fetchall() or []:
                    f_obj = _to_date_obj(a.get('Fecha'))
                    ultimos_abonos.append({
                        'id': a['id'],
                        'origen': 'Ruta',
                        'fecha': f_obj.strftime('%d/%m/%Y') if a.get('Fecha') else 'N/A',
                        'fecha_iso': f_obj.strftime('%Y-%m-%d') if a.get('Fecha') else '',
                        '_sort_date': f_obj,
                        'documento_afectado': (a.get('Num_Documento') or '').strip(),
                        'metodo': (a.get('Metodo') or 'Abono en Ruta').strip(),
                        'es_cruce': False,
                        'monto': float(a.get('Monto') or 0.0),
                        'saldo_nuevo': float(a['Saldo_Nuevo']) if a.get('Saldo_Nuevo') is not None else None,
                        'observacion': 'Cobro en ruta'
                    })
            except Exception as e_ad:
                logger.debug("No se pudieron consultar abonos_detalle: %s", e_ad)

            # 3C. Pagos directos a CxC (pagos_cuentascobrar excluyendo cruces ya contados en abonos_general)
            try:
                filtro_pcc_sql = ""
                params_pcc = [id_cliente, id_empresa]
                if fecha_inicio:
                    filtro_pcc_sql += " AND DATE(pcc.Fecha) >= %s"
                    params_pcc.append(fecha_inicio)
                if fecha_fin:
                    filtro_pcc_sql += " AND DATE(pcc.Fecha) <= %s"
                    params_pcc.append(fecha_fin)

                cursor.execute(f"""
                    SELECT
                        pcc.ID_Pago AS id,
                        pcc.Fecha,
                        pcc.Monto,
                        COALESCE(mp.Nombre, 'Pago Directo') AS Metodo,
                        COALESCE(pcc.Detalles_Metodo, '') AS Detalles_Metodo,
                        COALESCE(pcc.Comentarios, '') AS Comentarios,
                        COALESCE(cxc.Num_Documento, '') AS Num_Documento
                    FROM pagos_cuentascobrar pcc
                    INNER JOIN cuentas_por_cobrar cxc ON pcc.ID_Movimiento = cxc.ID_Movimiento
                    LEFT JOIN metodos_pago mp ON pcc.ID_MetodoPago = mp.ID_MetodoPago
                    WHERE cxc.ID_Cliente = %s
                      AND cxc.ID_Empresa = %s
                      AND COALESCE(pcc.Estado, 'Activo') = 'Activo'
                      AND COALESCE(pcc.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
                      AND COALESCE(pcc.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
                      {filtro_pcc_sql}
                    ORDER BY pcc.Fecha DESC, pcc.ID_Pago DESC
                    LIMIT 200
                """, tuple(params_pcc))
                for a in cursor.fetchall() or []:
                    f_obj = _to_date_obj(a.get('Fecha'))
                    ultimos_abonos.append({
                        'id': a['id'],
                        'origen': 'Directo CxC',
                        'fecha': f_obj.strftime('%d/%m/%Y') if a.get('Fecha') else 'N/A',
                        'fecha_iso': f_obj.strftime('%Y-%m-%d') if a.get('Fecha') else '',
                        '_sort_date': f_obj,
                        'documento_afectado': (a.get('Num_Documento') or '').strip(),
                        'metodo': (a.get('Metodo') or 'Pago Directo').strip(),
                        'es_cruce': False,
                        'monto': float(a.get('Monto') or 0.0),
                        'saldo_nuevo': None,
                        'observacion': (a.get('Comentarios') or a.get('Detalles_Metodo') or '').strip()
                    })
            except Exception as e_pcc:
                logger.debug("No se pudieron consultar pagos_cuentascobrar: %s", e_pcc)

            ultimos_abonos.sort(key=lambda x: (x['_sort_date'], x['id']), reverse=True)

            # 4. TODOS los Pagos al Proveedor (abonos_proveedores_detalle + pagos_cuentaspagar sin duplicar cruces)
            ultimos_pagos = []

            filtro_apd_sql = ""
            params_apd = [id_proveedor]
            if fecha_inicio:
                filtro_apd_sql += " AND DATE(apd.Fecha) >= %s"
                params_apd.append(fecha_inicio)
            if fecha_fin:
                filtro_apd_sql += " AND DATE(apd.Fecha) <= %s"
                params_apd.append(fecha_fin)

            cursor.execute(f"""
                SELECT
                    apd.ID_Detalle AS id,
                    apd.Fecha,
                    apd.Monto_Aplicado AS Monto,
                    apd.Saldo_Nuevo,
                    COALESCE(apd.Detalles_Metodo, '') AS Detalles_Metodo,
                    COALESCE(apd.Comentarios, '') AS Comentarios,
                    COALESCE(mp.Nombre, '') AS Metodo,
                    COALESCE(cpp.Num_Documento, '') AS Num_Documento
                FROM abonos_proveedores_detalle apd
                LEFT JOIN metodos_pago mp ON apd.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN cuentas_por_pagar cpp ON apd.ID_CuentaPagar = cpp.ID_Cuenta
                WHERE apd.ID_Proveedor = %s
                  AND COALESCE(apd.Estado, 'Activo') = 'Activo'
                {filtro_apd_sql}
                ORDER BY apd.Fecha DESC, apd.ID_Detalle DESC
                LIMIT 200
            """, tuple(params_apd))
            for p in cursor.fetchall() or []:
                f_obj = _to_date_obj(p.get('Fecha'))
                det_txt = (p.get('Detalles_Metodo') or '') + ' ' + (p.get('Comentarios') or '') + ' ' + (p.get('Metodo') or '')
                es_cruce = 'cruce' in det_txt.lower() or 'compensaci' in det_txt.lower()
                ultimos_pagos.append({
                    'id': p['id'],
                    'origen': 'Cruce' if es_cruce else 'Abono Global',
                    'fecha': f_obj.strftime('%d/%m/%Y') if p.get('Fecha') else 'N/A',
                    'fecha_iso': f_obj.strftime('%Y-%m-%d') if p.get('Fecha') else '',
                    '_sort_date': f_obj,
                    'documento_afectado': (p.get('Num_Documento') or '').strip(),
                    'metodo': 'Cruce de Cuentas' if es_cruce else (p.get('Metodo') or p.get('Detalles_Metodo') or 'Pago').strip(),
                    'es_cruce': es_cruce,
                    'monto': float(p.get('Monto') or 0.0),
                    'saldo_nuevo': float(p['Saldo_Nuevo']) if p.get('Saldo_Nuevo') is not None else None,
                    'observacion': '' if es_cruce else (p.get('Comentarios') or p.get('Detalles_Metodo') or '').strip()
                })

            # 4B. Pagos directos a CxP (pagos_cuentaspagar excluyendo cruces ya contados)
            try:
                filtro_pcp_sql = ""
                params_pcp = [id_proveedor, id_empresa]
                if fecha_inicio:
                    filtro_pcp_sql += " AND DATE(pcp.Fecha) >= %s"
                    params_pcp.append(fecha_inicio)
                if fecha_fin:
                    filtro_pcp_sql += " AND DATE(pcp.Fecha) <= %s"
                    params_pcp.append(fecha_fin)

                cursor.execute(f"""
                    SELECT
                        pcp.ID_Pago AS id,
                        pcp.Fecha,
                        pcp.Monto,
                        COALESCE(mp.Nombre, 'Pago Directo') AS Metodo,
                        COALESCE(pcp.Detalles_Metodo, '') AS Detalles_Metodo,
                        COALESCE(pcp.Comentarios, '') AS Comentarios,
                        COALESCE(cpp.Num_Documento, '') AS Num_Documento
                    FROM pagos_cuentaspagar pcp
                    INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
                    LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
                    WHERE cpp.ID_Proveedor = %s
                      AND cpp.ID_Empresa = %s
                      AND COALESCE(pcp.Estado, 'Activo') = 'Activo'
                      AND COALESCE(pcp.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
                      AND COALESCE(pcp.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
                      {filtro_pcp_sql}
                    ORDER BY pcp.Fecha DESC, pcp.ID_Pago DESC
                    LIMIT 200
                """, tuple(params_pcp))
                for p in cursor.fetchall() or []:
                    f_obj = _to_date_obj(p.get('Fecha'))
                    ultimos_pagos.append({
                        'id': p['id'],
                        'origen': 'Directo CxP',
                        'fecha': f_obj.strftime('%d/%m/%Y') if p.get('Fecha') else 'N/A',
                        'fecha_iso': f_obj.strftime('%Y-%m-%d') if p.get('Fecha') else '',
                        '_sort_date': f_obj,
                        'documento_afectado': (p.get('Num_Documento') or '').strip(),
                        'metodo': (p.get('Metodo') or 'Pago Directo').strip(),
                        'es_cruce': False,
                        'monto': float(p.get('Monto') or 0.0),
                        'saldo_nuevo': None,
                        'observacion': (p.get('Comentarios') or p.get('Detalles_Metodo') or '').strip()
                    })
            except Exception as e_pcp:
                logger.debug("No se pudieron consultar pagos_cuentaspagar: %s", e_pcp)

            ultimos_pagos.sort(key=lambda x: (x['_sort_date'], x['id']), reverse=True)

            # 5. Consolidar Estado de Cuenta Comparativo (Ventas + Abonos Cliente + Compras + Pagos Proveedor) y Mensual
            comparativo_movimientos = []
            mensual_map = {}

            def _ensure_month(ym_key, dt_obj):
                if ym_key not in mensual_map:
                    mensual_map[ym_key] = {
                        'periodo': ym_key,
                        'mes_label': f"{meses_es.get(dt_obj.month, str(dt_obj.month))} {dt_obj.year}",
                        'ventas_count': 0,
                        'ventas_monto': 0.0,
                        'abonos_count': 0,
                        'abonos_monto': 0.0,
                        'compras_count': 0,
                        'compras_monto': 0.0,
                        'pagos_count': 0,
                        'pagos_monto': 0.0
                    }

            total_ventas_monto = 0.0
            total_ventas_count = 0
            total_ventas_contado = 0.0
            total_ventas_credito = 0.0

            for v in ultimas_ventas:
                es_activa = (v['estado'] or '').lower() == 'activa'
                if es_activa:
                    total_ventas_monto += v['total']
                    total_ventas_count += 1
                    if v['tipo'] == 'Contado':
                        total_ventas_contado += v['total']
                    else:
                        total_ventas_credito += v['total']

                    if v['fecha_iso']:
                        ym = v['fecha_iso'][:7]
                        _ensure_month(ym, v['_sort_date'])
                        mensual_map[ym]['ventas_count'] += 1
                        mensual_map[ym]['ventas_monto'] += v['total']

                comparativo_movimientos.append({
                    'tipo_operacion': 'VENTA',
                    'id': v['id'],
                    'documento': v['documento'],
                    'origen': v['origen'],
                    'fecha': v['fecha'],
                    'fecha_iso': v['fecha_iso'],
                    '_sort_date': v['_sort_date'],
                    'modalidad': v['tipo'],
                    'es_cruce': False,
                    'items_count': v['items_count'],
                    'observacion': v['observacion'],
                    'estado': v['estado'],
                    'saldo_pendiente_doc': v['saldo_pendiente'],
                    'estado_pago_doc': v['estado_pago'],
                    'monto_venta': v['total'],
                    'monto_abono_cliente': 0.0,
                    'monto_compra': 0.0,
                    'monto_pago_proveedor': 0.0,
                    'url_detalle': v['url_detalle']
                })

            total_compras_monto = 0.0
            total_compras_count = 0
            total_compras_contado = 0.0
            total_compras_credito = 0.0

            for c in ultimas_compras:
                es_activa = (c['estado'] or '').lower() == 'activa'
                if es_activa:
                    total_compras_monto += c['total']
                    total_compras_count += 1
                    if c['tipo'] == 'Contado':
                        total_compras_contado += c['total']
                    else:
                        total_compras_credito += c['total']

                    if c['fecha_iso']:
                        ym = c['fecha_iso'][:7]
                        _ensure_month(ym, c['_sort_date'])
                        mensual_map[ym]['compras_count'] += 1
                        mensual_map[ym]['compras_monto'] += c['total']

                comparativo_movimientos.append({
                    'tipo_operacion': 'COMPRA',
                    'id': c['id'],
                    'documento': c['documento'],
                    'origen': 'Proveedor',
                    'fecha': c['fecha'],
                    'fecha_iso': c['fecha_iso'],
                    '_sort_date': c['_sort_date'],
                    'modalidad': c['tipo'],
                    'es_cruce': False,
                    'items_count': c['items_count'],
                    'observacion': c['observacion'],
                    'estado': c['estado'],
                    'saldo_pendiente_doc': c['saldo_pendiente'],
                    'estado_pago_doc': c['estado_pago'],
                    'monto_venta': 0.0,
                    'monto_abono_cliente': 0.0,
                    'monto_compra': c['total'],
                    'monto_pago_proveedor': 0.0,
                    'url_detalle': c['url_detalle']
                })

            total_abonos_cliente = 0.0
            abonos_cliente_count = 0
            abonos_cliente_directos = 0.0
            abonos_cliente_cruces = 0.0

            for a in ultimos_abonos:
                if a['es_cruce']:
                    abonos_cliente_cruces += a['monto']
                    continue

                total_abonos_cliente += a['monto']
                abonos_cliente_count += 1
                abonos_cliente_directos += a['monto']

                if a['fecha_iso']:
                    ym = a['fecha_iso'][:7]
                    _ensure_month(ym, a['_sort_date'])
                    mensual_map[ym]['abonos_count'] += 1
                    mensual_map[ym]['abonos_monto'] += a['monto']

                doc_ref = f"Abono a {a['documento_afectado']}" if a['documento_afectado'] else f"Abono #{a['id']}"

                comparativo_movimientos.append({
                    'tipo_operacion': 'ABONO_CLIENTE',
                    'id': a['id'],
                    'documento': doc_ref,
                    'origen': a['origen'],
                    'fecha': a['fecha'],
                    'fecha_iso': a['fecha_iso'],
                    '_sort_date': a['_sort_date'],
                    'modalidad': a['metodo'],
                    'es_cruce': False,
                    'items_count': 0,
                    'observacion': a['observacion'],
                    'estado': 'Activa',
                    'saldo_pendiente_doc': a['saldo_nuevo'],
                    'estado_pago_doc': 'Aplicado',
                    'monto_venta': 0.0,
                    'monto_abono_cliente': a['monto'],
                    'monto_compra': 0.0,
                    'monto_pago_proveedor': 0.0,
                    'url_detalle': ''
                })

            total_pagos_proveedor = 0.0
            pagos_proveedor_count = 0
            pagos_proveedor_directos = 0.0
            pagos_proveedor_cruces = 0.0

            for p in ultimos_pagos:
                if p['es_cruce']:
                    pagos_proveedor_cruces += p['monto']
                    continue

                total_pagos_proveedor += p['monto']
                pagos_proveedor_count += 1
                pagos_proveedor_directos += p['monto']

                if p['fecha_iso']:
                    ym = p['fecha_iso'][:7]
                    _ensure_month(ym, p['_sort_date'])
                    mensual_map[ym]['pagos_count'] += 1
                    mensual_map[ym]['pagos_monto'] += p['monto']

                doc_ref = f"Pago a {p['documento_afectado']}" if p['documento_afectado'] else f"Pago #{p['id']}"

                comparativo_movimientos.append({
                    'tipo_operacion': 'PAGO_PROVEEDOR',
                    'id': p['id'],
                    'documento': doc_ref,
                    'origen': p['origen'],
                    'fecha': p['fecha'],
                    'fecha_iso': p['fecha_iso'],
                    '_sort_date': p['_sort_date'],
                    'modalidad': p['metodo'],
                    'es_cruce': False,
                    'items_count': 0,
                    'observacion': p['observacion'],
                    'estado': 'Activa',
                    'saldo_pendiente_doc': p['saldo_nuevo'],
                    'estado_pago_doc': 'Aplicado',
                    'monto_venta': 0.0,
                    'monto_abono_cliente': 0.0,
                    'monto_compra': 0.0,
                    'monto_pago_proveedor': p['monto'],
                    'url_detalle': ''
                })

            comparativo_movimientos.sort(key=lambda x: (x['_sort_date'], x['id']), reverse=True)

            # Limpiar campo interno _sort_date antes de serializar a JSON
            for lst in (comparativo_movimientos, ultimas_ventas, ultimas_compras, ultimos_abonos, ultimos_pagos):
                for item in lst:
                    item.pop('_sort_date', None)

            comparativo_mensual = sorted(mensual_map.values(), key=lambda x: x['periodo'], reverse=True)
            for m in comparativo_mensual:
                m['diferencia'] = round(m['ventas_monto'] - m['compras_monto'], 2)

            volumen_total = total_ventas_monto + total_compras_monto
            pct_ventas = round((total_ventas_monto / volumen_total) * 100, 1) if volumen_total > 0 else 0.0
            pct_compras = round((total_compras_monto / volumen_total) * 100, 1) if volumen_total > 0 else 0.0
            monto_compensable_actual = min(saldo_cxc_actual, saldo_cxp_actual) if (saldo_cxc_actual > 0.001 and saldo_cxp_actual > 0.001) else 0.0

            resumen_comparativo = {
                'total_ventas_monto': round(total_ventas_monto, 2),
                'total_ventas_count': total_ventas_count,
                'total_ventas_contado': round(total_ventas_contado, 2),
                'total_ventas_credito': round(total_ventas_credito, 2),
                'total_compras_monto': round(total_compras_monto, 2),
                'total_compras_count': total_compras_count,
                'total_compras_contado': round(total_compras_contado, 2),
                'total_compras_credito': round(total_compras_credito, 2),
                'total_abonos_cliente': round(total_abonos_cliente, 2),
                'abonos_cliente_count': abonos_cliente_count,
                'abonos_cliente_directos': round(abonos_cliente_directos, 2),
                'abonos_cliente_cruces': round(abonos_cliente_cruces, 2),
                'total_pagos_proveedor': round(total_pagos_proveedor, 2),
                'pagos_proveedor_count': pagos_proveedor_count,
                'pagos_proveedor_directos': round(pagos_proveedor_directos, 2),
                'pagos_proveedor_cruces': round(pagos_proveedor_cruces, 2),
                'saldo_cxc_actual': round(saldo_cxc_actual, 2),
                'saldo_cxp_actual': round(saldo_cxp_actual, 2),
                'saldo_neto_real': round(saldo_cxc_actual - saldo_cxp_actual, 2),
                'monto_compensable_actual': round(monto_compensable_actual, 2),
                'diferencia_consumo': round(total_ventas_monto - total_compras_monto, 2),
                'volumen_total': round(volumen_total, 2),
                'pct_ventas': pct_ventas,
                'pct_compras': pct_compras
            }

            cruces_registrados = listar_cruces_contraparte(cursor, id_cliente, id_proveedor, id_empresa)

            return jsonify({
                'success': True,
                'resumen_comparativo': resumen_comparativo,
                'comparativo_movimientos': comparativo_movimientos,
                'comparativo_mensual': comparativo_mensual,
                'cruces_registrados': cruces_registrados,
                'ventas': ultimas_ventas,
                'compras': ultimas_compras,
                'abonos': ultimos_abonos,
                'pagos': ultimos_pagos
            })

    except Exception:
        logger.exception("Error al obtener movimientos de contraparte cliente=%s proveedor=%s", id_cliente, id_proveedor)
        return jsonify({'success': False, 'error': 'Error interno al consultar los movimientos de la contraparte.'}), 500


@admin_bp.route('/admin/cruce-cuentas/aplicar', methods=['POST'])
@admin_required
@bitacora_decorator("ADMIN-CRUCE-CUENTAS-APLICAR")
def admin_cruce_cuentas_aplicar():
    """
    Ejecuta una compensación / cruce de cuentas directo entre un cliente y un proveedor vinculados.
    Permite cruzar todo el monto compensable o un monto específico ingresado por el usuario.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        id_cliente = request.form.get('id_cliente', type=int)
        id_proveedor = request.form.get('id_proveedor', type=int)
        monto_str = request.form.get('monto_cruce', '').strip()
        observacion = request.form.get('observacion', 'Cruce manual desde panel de Cruce de Cuentas').strip()

        if not id_cliente or not id_proveedor:
            flash("Debe especificar cliente y proveedor vinculados para aplicar el cruce.", "danger")
            return redirect(url_for('admin.admin_cruce_cuentas'))

        monto_especifico = None
        if monto_str:
            try:
                monto_val = float(monto_str)
            except (ValueError, TypeError):
                flash("El monto de cruce especificado no es válido.", "danger")
                return redirect(url_for('admin.admin_cruce_cuentas'))
            if monto_val <= 0:
                flash("El monto de cruce debe ser mayor a cero.", "danger")
                return redirect(url_for('admin.admin_cruce_cuentas'))
            monto_especifico = monto_val

        with get_db_cursor(commit=True) as cursor:
            # Bloquear filas de cliente y proveedor antes de compensar para evitar condiciones de carrera
            cursor.execute("""
                SELECT ID_Cliente FROM clientes
                WHERE ID_Cliente = %s AND ID_Empresa = %s
                FOR UPDATE
            """, (id_cliente, id_empresa))
            cli_locked = cursor.fetchone()

            cursor.execute("""
                SELECT ID_Proveedor FROM proveedores
                WHERE ID_Proveedor = %s AND ID_Empresa = %s
                FOR UPDATE
            """, (id_proveedor, id_empresa))
            prov_locked = cursor.fetchone()

            if not cli_locked or not prov_locked:
                flash("Cliente o proveedor no encontrado o no pertenece a su empresa.", "danger")
                return redirect(url_for('admin.admin_cruce_cuentas'))

            res = procesar_compensacion_vinculada(
                cursor,
                id_cliente=id_cliente,
                id_proveedor=id_proveedor,
                id_empresa=id_empresa,
                id_usuario=id_usuario,
                monto_especifico=monto_especifico,
                observacion=observacion
            )

            if res.get('success') and res.get('monto_compensado', 0) > 0:
                flash(f"✅ ¡Cruce aplicado exitosamente! {res.get('mensaje')}", "success")
            else:
                flash(res.get('mensaje', 'No se pudo realizar la compensación. Verifique los saldos pendientes.'), "info")

    except Exception:
        logger.exception("Error al procesar cruce de cuentas directo")
        flash("Error al aplicar el cruce de cuentas.", "danger")

    return redirect(url_for('admin.admin_cruce_cuentas'))


@admin_bp.route('/admin/cruce-cuentas/compensar-todos', methods=['POST'])
@admin_required
@bitacora_decorator("ADMIN-CRUCE-CUENTAS-COMPENSAR-TODOS")
def admin_cruce_cuentas_compensar_todos():
    """
    Aplica auto-compensación a todas las contrapartes con saldos mutuos compensables.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        with get_db_cursor(commit=True) as cursor:
            total_compensados = auto_compensar_saldos_mutuos(cursor, id_empresa=id_empresa, id_usuario=id_usuario)

            if total_compensados > 0:
                flash(f"✅ ¡Se compensaron automáticamente {total_compensados} cuenta(s) vinculada(s) con saldos mutuos!", "success")
            else:
                flash("Todos los balances entre contrapartes vinculadas ya se encuentran al día o no presentan saldos mutuos compensables.", "info")

    except Exception:
        logger.exception("Error al auto-compensar todos")
        flash("Error al procesar compensaciones automáticas.", "danger")

    return redirect(url_for('admin.admin_cruce_cuentas'))


@admin_bp.route('/admin/cruce-cuentas/anular', methods=['POST'])
@admin_required
@bitacora_decorator("ADMIN-CRUCE-CUENTAS-ANULAR")
def admin_cruce_cuentas_anular():
    """
    Anula lógicamente un Cruce de Cuentas (tanto nuevo con ID_Cruce como histórico sin ID_Cruce),
    restaurando atómicamente los saldos de CxC del cliente y CxP del proveedor sin borrar registros.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        data = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(data, dict):
            data = {}

        motivo = (data.get('motivo') or request.form.get('motivo') or '').strip()
        if len(motivo) < 10:
            return jsonify({
                'success': False,
                'error': 'Debe ingresar un motivo de al menos 10 caracteres para anular el cruce de cuentas.'
            }), 400

        id_cruce_raw = data.get('id_cruce') if 'id_cruce' in data else request.form.get('id_cruce')
        id_cruce = int(id_cruce_raw) if str(id_cruce_raw or '').strip().isdigit() else None

        with get_db_cursor(commit=True) as cursor:
            if id_cruce:
                res = anular_cruce_cuentas(
                    cursor=cursor,
                    id_cruce=id_cruce,
                    id_empresa=id_empresa,
                    id_usuario=id_usuario,
                    motivo=motivo,
                )
            else:
                id_cliente_raw = data.get('id_cliente') if 'id_cliente' in data else request.form.get('id_cliente')
                id_proveedor_raw = data.get('id_proveedor') if 'id_proveedor' in data else request.form.get('id_proveedor')
                id_cliente = int(id_cliente_raw) if str(id_cliente_raw or '').strip().isdigit() else None
                id_proveedor = int(id_proveedor_raw) if str(id_proveedor_raw or '').strip().isdigit() else None
                comentario_ref = (data.get('comentario_ref') or request.form.get('comentario_ref') or '').strip() or None
                fecha_minuto = (data.get('fecha_minuto') or request.form.get('fecha_minuto') or '').strip() or None

                if not id_proveedor:
                    return jsonify({'success': False, 'error': 'Faltan datos del proveedor para ubicar el cruce histórico.'}), 400

                res = anular_cruce_historico(
                    cursor=cursor,
                    id_empresa=id_empresa,
                    id_usuario=id_usuario,
                    motivo=motivo,
                    id_cliente=id_cliente,
                    id_proveedor=id_proveedor,
                    comentario_ref=comentario_ref,
                    fecha_minuto=fecha_minuto,
                )

        try:
            registrar_bitacora(
                id_usuario=id_usuario,
                modulo="ADMIN-CRUCE-CUENTAS-ANULAR",
                accion=(
                    f"ANULACIÓN CRUCE #{res['id_cruce']} ({'HISTÓRICO' if res.get('es_historico') else 'REGISTRADO'}) | "
                    f"Cliente: {res.get('cliente_nombre')} | Proveedor: {res.get('proveedor_nombre')} | "
                    f"Monto: C${res.get('monto_revertido', 0):,.2f} | Motivo: {motivo[:150]}"
                ),
            )
        except Exception:
            logger.warning("No se pudo registrar detalle adicional en bitácora para cruce #%s", res.get('id_cruce'))

        return jsonify({
            'success': True,
            'message': (
                f"Cruce #{res['id_cruce']} anulado correctamente (C$ {res['monto_revertido']:,.2f}). "
                f"Se restauraron {len(res.get('cxc_restauradas') or [])} cuenta(s) por cobrar y "
                f"{len(res.get('cxp_restauradas') or [])} cuenta(s) por pagar."
            ),
            'resultado': res,
        })

    except CruceValidationError as ve:
        return jsonify({'success': False, 'error': str(ve)}), 400
    except Exception:
        logger.exception("Error al anular cruce de cuentas")
        return jsonify({'success': False, 'error': 'Ocurrió un error interno al anular el cruce de cuentas.'}), 500
