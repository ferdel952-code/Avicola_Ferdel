import logging
from decimal import Decimal, InvalidOperation
from flask import render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from datetime import date, datetime
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from .utils import get_empresa_id
from helpers.bitacora import bitacora_decorator, registrar_bitacora
from helpers.cruce_cuentas import (
    CruceValidationError,
    crear_registro_cruce,
    recalcular_estado_cuenta_pagar,
    recalcular_saldo_proveedor,
    anular_cruce_cuentas,
    anular_cruce_historico,
)

logger = logging.getLogger(__name__)


def _parse_fecha_str(valor):
    """Valida una cadena YYYY-MM-DD y la devuelve normalizada o None si es inválida."""
    if not valor:
        return None
    try:
        return datetime.strptime(valor.strip(), '%Y-%m-%d').strftime('%Y-%m-%d')
    except (ValueError, TypeError):
        return None


def _parse_decimal_opt(valor):
    """Convierte un valor opcional a Decimal o None si está vacío o es inválido."""
    if valor is None:
        return None
    val_str = str(valor).strip()
    if not val_str:
        return None
    try:
        return Decimal(val_str)
    except (InvalidOperation, ValueError, TypeError):
        return None

# ==========================================
# CUENTAS POR PAGAR (CxP) Y ABONOS
# ==========================================

@admin_bp.route('/admin/compras/cxpagar/cuentas-por-pagar', methods=['GET'])
@admin_required
@bitacora_decorator("COMPRAS-CUENTAS-POR-PAGAR")
def admin_cuentas_por_pagar():
    try:
        id_empresa = get_empresa_id()

        # Obtener todos los parámetros de filtro
        filtro_estado = request.args.get('estado', 'Pendiente')
        filtro_proveedor = request.args.get('proveedor', '').strip()
        filtro_fecha_desde = request.args.get('fecha_desde', '').strip()
        filtro_fecha_hasta = request.args.get('fecha_hasta', '').strip()
        filtro_rango_dias = request.args.get('rango_dias', '').strip()  # Vencidas, Proximas, etc.
        filtro_monto_min = request.args.get('monto_min', '').strip()
        filtro_monto_max = request.args.get('monto_max', '').strip()
        filtro_num_documento = request.args.get('num_documento', '').strip()

        fecha_desde_valida = _parse_fecha_str(filtro_fecha_desde)
        fecha_hasta_valida = _parse_fecha_str(filtro_fecha_hasta)
        monto_min_val = _parse_decimal_opt(filtro_monto_min)
        monto_max_val = _parse_decimal_opt(filtro_monto_max)
        
        with get_db_cursor(commit=False) as cursor:
            # Construir consulta dinámica (solo lectura, acotada por empresa)
            query = """
                SELECT 
                    cpp.ID_Cuenta,
                    cpp.Fecha,
                    cpp.ID_Proveedor,
                    p.Nombre as Proveedor,
                    cpp.Num_Documento,
                    cpp.Observacion,
                    cpp.Fecha_Vencimiento,
                    cpp.Monto_Movimiento,
                    cpp.Saldo_Pendiente,
                    cpp.Estado,
                    u.NombreUsuario as Usuario_Creacion,
                    DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) as dias_vencimiento,
                    c.ID_Cliente as ID_Cliente_Vinculado,
                    c.Nombre as Cliente_Vinculado,
                    COALESCE(c.Saldo_Pendiente_Total, 0) as Saldo_Cliente_Vinculado
                FROM cuentas_por_pagar cpp
                LEFT JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor AND p.ID_Empresa = cpp.ID_Empresa
                LEFT JOIN (
                    SELECT ID_Proveedor_Vinculado, ID_Empresa, MIN(ID_Cliente) AS ID_Cliente
                    FROM clientes
                    WHERE ID_Proveedor_Vinculado IS NOT NULL
                    GROUP BY ID_Proveedor_Vinculado, ID_Empresa
                ) c_rev ON c_rev.ID_Proveedor_Vinculado = p.ID_Proveedor AND c_rev.ID_Empresa = cpp.ID_Empresa
                LEFT JOIN clientes c ON c.ID_Cliente = COALESCE(p.ID_Cliente_Vinculado, c_rev.ID_Cliente)
                    AND c.ID_Empresa = cpp.ID_Empresa
                LEFT JOIN usuarios u ON cpp.ID_Usuario_Creacion = u.ID_Usuario
                WHERE cpp.ID_Empresa = %s
            """
            
            params = [id_empresa]
            
            # Filtro por estado
            if filtro_estado == 'Pendiente':
                query += " AND cpp.Estado IN ('Pendiente', 'Parcial', 'Vencida') AND cpp.Saldo_Pendiente > 0"
            elif filtro_estado == 'Parcial':
                query += " AND cpp.Estado = 'Parcial' AND cpp.Saldo_Pendiente > 0"
            elif filtro_estado == 'Vencida':
                query += " AND cpp.Estado = 'Vencida' AND cpp.Saldo_Pendiente > 0"
            elif filtro_estado == 'Pagada':
                query += " AND cpp.Estado = 'Pagada'"
            elif filtro_estado == 'Anulada':
                query += " AND cpp.Estado = 'Anulada'"
            elif filtro_estado == 'Todas':
                pass
                
            # Filtro por proveedor
            if filtro_proveedor and filtro_proveedor.isdigit():
                query += " AND cpp.ID_Proveedor = %s"
                params.append(int(filtro_proveedor))
            
            # Filtro por rango de fechas
            if fecha_desde_valida:
                query += " AND cpp.Fecha_Vencimiento >= %s"
                params.append(fecha_desde_valida)
            
            if fecha_hasta_valida:
                query += " AND cpp.Fecha_Vencimiento <= %s"
                params.append(fecha_hasta_valida)
            
            # Filtro por rango de días (vencidas, próximas, etc.)
            if filtro_rango_dias == 'vencidas':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) < 0"
            elif filtro_rango_dias == 'hoy':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) = 0"
            elif filtro_rango_dias == 'proximas_7':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) BETWEEN 1 AND 7"
            elif filtro_rango_dias == 'proximas_15':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) BETWEEN 8 AND 15"
            elif filtro_rango_dias == 'proximas_30':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) BETWEEN 16 AND 30"
            elif filtro_rango_dias == 'futuras':
                query += " AND DATEDIFF(cpp.Fecha_Vencimiento, CURDATE()) > 30"
            
            # Filtro por monto (parseado seguro)
            if monto_min_val is not None:
                query += " AND cpp.Saldo_Pendiente >= %s"
                params.append(float(monto_min_val))
            
            if monto_max_val is not None:
                query += " AND cpp.Saldo_Pendiente <= %s"
                params.append(float(monto_max_val))
            
            # Filtro por número de documento
            if filtro_num_documento:
                query += " AND cpp.Num_Documento LIKE %s"
                params.append(f"%{filtro_num_documento}%")
                
            query += " ORDER BY cpp.Fecha_Vencimiento ASC"
            
            cursor.execute(query, params)
            cuentas = cursor.fetchall()
            
            # Obtener lista de proveedores de la empresa para el filtro
            cursor.execute(
                "SELECT ID_Proveedor, Nombre FROM proveedores WHERE ID_Empresa = %s ORDER BY Nombre",
                (id_empresa,)
            )
            proveedores = cursor.fetchall()
            
            # Calcular estadísticas (incluye Pendiente, Parcial y Vencida con saldo > 0)
            cuentas_pendientes = [
                c for c in cuentas
                if c.get('Estado') in ('Pendiente', 'Parcial', 'Vencida')
                and Decimal(str(c.get('Saldo_Pendiente') or '0')) > Decimal('0')
            ]
            total_pendiente = sum(
                (Decimal(str(cuenta['Saldo_Pendiente'])) for cuenta in cuentas_pendientes if cuenta.get('Saldo_Pendiente')),
                Decimal('0')
            )
            cuentas_vencidas = sum(
                1 for cuenta in cuentas_pendientes
                if cuenta.get('dias_vencimiento') is not None and cuenta['dias_vencimiento'] < 0
            )
            
            total_monto = sum(
                (Decimal(str(cuenta['Monto_Movimiento'])) for cuenta in cuentas if cuenta.get('Monto_Movimiento')),
                Decimal('0')
            )
            total_saldo = sum(
                (Decimal(str(cuenta['Saldo_Pendiente'])) for cuenta in cuentas if cuenta.get('Saldo_Pendiente')),
                Decimal('0')
            )
            
            hoy = datetime.now()
            
            return render_template('admin/compras/cxpagar/cuentas_por_pagar.html', 
                                 cuentas=cuentas,
                                 proveedores=proveedores,
                                 total_pendiente=total_pendiente,
                                 cuentas_vencidas=cuentas_vencidas,
                                 filtro_estado=filtro_estado,
                                 filtro_proveedor=filtro_proveedor,
                                 filtro_fecha_desde=filtro_fecha_desde,
                                 filtro_fecha_hasta=filtro_fecha_hasta,
                                 filtro_rango_dias=filtro_rango_dias,
                                 filtro_monto_min=filtro_monto_min,
                                 filtro_monto_max=filtro_monto_max,
                                 filtro_num_documento=filtro_num_documento,
                                 total_cuentas=len(cuentas),
                                 total_monto=total_monto,
                                 total_saldo=total_saldo,
                                 hoy=hoy)
    except Exception:
        logger.exception("Error al cargar cuentas por pagar")
        flash('Error al cargar cuentas por pagar.', 'danger')
        return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/admin/compras/cuentas-por-pagar/pagar', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-REGISTRAR-PAGO")
def registrar_pago_cuenta():
    try:
        id_empresa = get_empresa_id()

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY Nombre")
                metodos_pago = cursor.fetchall()
                
                id_cuenta = request.args.get('id_cuenta', type=int)
                if not id_cuenta:
                    flash('Debe seleccionar una cuenta por pagar.', 'warning')
                    return redirect(url_for('admin.admin_cuentas_por_pagar'))

                cursor.execute("""
                    SELECT 
                        cpp.ID_Cuenta,
                        cpp.Saldo_Pendiente,
                        cpp.ID_Proveedor,
                        p.Nombre as Proveedor,
                        cpp.Num_Documento,
                        cpp.Monto_Movimiento,
                        cpp.Estado
                    FROM cuentas_por_pagar cpp
                    LEFT JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
                    WHERE cpp.ID_Cuenta = %s
                      AND cpp.ID_Empresa = %s
                      AND cpp.Estado IN ('Pendiente', 'Parcial', 'Vencida')
                      AND cpp.Saldo_Pendiente > 0
                """, (id_cuenta, id_empresa))
                cuenta_info = cursor.fetchone()

                if not cuenta_info:
                    flash('Cuenta no encontrada o ya está pagada/anulada.', 'danger')
                    return redirect(url_for('admin.admin_cuentas_por_pagar'))

                today = datetime.now().strftime('%Y-%m-%d')
                return render_template('admin/compras/cxpagar/registrar_pago.html',
                                     metodos_pago=metodos_pago,
                                     cuenta_info=cuenta_info,
                                     today=today)
        
        elif request.method == 'POST':
            id_usuario = current_user.id

            try:
                id_cuenta = int(request.form.get('id_cuenta', ''))
            except (ValueError, TypeError):
                flash('Cuenta por pagar no válida.', 'danger')
                return redirect(url_for('admin.admin_cuentas_por_pagar'))

            try:
                monto_pago = Decimal(str(request.form.get('monto_pago', '')).strip())
            except (InvalidOperation, ValueError, TypeError):
                flash('El monto a pagar no es un número válido.', 'danger')
                return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))

            if monto_pago <= Decimal('0'):
                flash('El monto a pagar debe ser mayor a cero.', 'danger')
                return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))

            fecha_pago_raw = (request.form.get('fecha_pago') or '').strip()
            fecha_pago = _parse_fecha_str(fecha_pago_raw)
            if not fecha_pago:
                flash('La fecha de pago no tiene un formato válido (YYYY-MM-DD).', 'danger')
                return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))

            try:
                id_metodo_pago = int(request.form.get('id_metodo_pago', ''))
            except (ValueError, TypeError):
                flash('Debe seleccionar un método de pago válido.', 'danger')
                return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))

            detalles_metodo = (request.form.get('detalles_metodo') or '').strip()
            comentarios = (request.form.get('comentarios_pago') or '').strip()
            
            with get_db_cursor(commit=True) as cursor:
                # Validar que el método de pago exista en catálogo (no asumir EFECTIVO por defecto)
                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago WHERE ID_MetodoPago = %s", (id_metodo_pago,))
                mp_data = cursor.fetchone()
                if not mp_data:
                    flash('El método de pago seleccionado no existe.', 'danger')
                    return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))
                nombre_mp = (mp_data['Nombre'] or '').upper()
                es_efectivo = (id_metodo_pago == 1 or 'EFECTIVO' in nombre_mp or 'CASH' in nombre_mp)
                es_cruce = 'CRUCE' in nombre_mp

                # Bloquear la cuenta por pagar y verificar pertenencia a la empresa
                cursor.execute("""
                    SELECT 
                        cpp.Saldo_Pendiente,
                        cpp.ID_Proveedor,
                        p.Nombre as Proveedor,
                        cpp.Num_Documento,
                        cpp.Monto_Movimiento,
                        cpp.Estado,
                        cpp.ID_Movimiento
                    FROM cuentas_por_pagar cpp
                    INNER JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor AND p.ID_Empresa = %s
                    WHERE cpp.ID_Cuenta = %s
                      AND cpp.ID_Empresa = %s
                    FOR UPDATE
                """, (id_empresa, id_cuenta, id_empresa))
                
                cuenta = cursor.fetchone()
                
                if not cuenta:
                    flash('Cuenta no encontrada o no pertenece a su empresa.', 'danger')
                    return redirect(url_for('admin.admin_cuentas_por_pagar'))
                
                if cuenta['Estado'] not in ('Pendiente', 'Parcial', 'Vencida'):
                    flash(f'Esta cuenta ya está {cuenta["Estado"].lower()}. No se pueden registrar más pagos.', 'danger')
                    return redirect(url_for('admin.admin_cuentas_por_pagar'))
                
                saldo_actual = Decimal(str(cuenta['Saldo_Pendiente'] or '0'))
                if saldo_actual <= Decimal('0'):
                    flash('Esta cuenta no tiene saldo pendiente por pagar.', 'danger')
                    return redirect(url_for('admin.admin_cuentas_por_pagar'))

                proveedor = cuenta['Proveedor']
                num_documento = cuenta['Num_Documento']
                
                if monto_pago > saldo_actual + Decimal('0.005'):
                    flash(
                        f'El monto a pagar (C${monto_pago:,.2f}) no puede ser mayor al saldo pendiente (C${saldo_actual:,.2f}).',
                        'danger'
                    )
                    return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))

                if monto_pago > saldo_actual:
                    monto_pago = saldo_actual

                # Si el método es CRUCE, validar cliente vinculado y saldo CxC ANTES de mutar
                cli_vinc = None
                saldo_cli = Decimal('0')
                if es_cruce:
                    cursor.execute("""
                        SELECT c.ID_Cliente, c.Nombre as Nombre_Cliente, COALESCE(c.Saldo_Pendiente_Total, 0) as Saldo_Pendiente_Total
                        FROM clientes c
                        INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                        WHERE p.ID_Proveedor = %s
                          AND p.ID_Empresa = %s
                          AND c.ID_Empresa = %s
                        LIMIT 1
                        FOR UPDATE
                    """, (cuenta['ID_Proveedor'], id_empresa, id_empresa))
                    cli_vinc = cursor.fetchone()
                    if not cli_vinc:
                        flash('Este proveedor no tiene un cliente vinculado para aplicar Cruce de Cuentas.', 'danger')
                        return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))
                    saldo_cli = Decimal(str(cli_vinc['Saldo_Pendiente_Total'] or '0'))
                    if saldo_cli + Decimal('0.005') < monto_pago:
                        flash(
                            f"Saldo insuficiente en el cliente vinculado ({cli_vinc['Nombre_Cliente']}). "
                            f"Disponible: C${saldo_cli:,.2f}, requerido: C${monto_pago:,.2f}.",
                            'danger'
                        )
                        return redirect(url_for('admin.registrar_pago_cuenta', id_cuenta=id_cuenta))
                
                # Calcular nuevo saldo con Decimal
                nuevo_saldo = saldo_actual - monto_pago
                if nuevo_saldo <= Decimal('0.005'):
                    nuevo_saldo = Decimal('0.00')
                    nuevo_estado = 'Pagada'
                else:
                    nuevo_estado = 'Parcial'
                
                id_cruce_pago = None
                if es_cruce:
                    id_cruce_pago = crear_registro_cruce(
                        cursor=cursor,
                        id_empresa=id_empresa,
                        id_cliente=cli_vinc['ID_Cliente'],
                        id_proveedor=cuenta['ID_Proveedor'],
                        monto_total=float(monto_pago),
                        origen='PAGO_CXP',
                        id_origen=id_cuenta,
                        observacion=f"Pago CxP #{id_cuenta} (Doc: {num_documento or 'S/D'}) - {comentarios or 'Cruce de Cuentas'}",
                        id_usuario=id_usuario,
                    )

                # Registrar el pago en pagos_cuentaspagar
                cursor.execute("""
                    INSERT INTO pagos_cuentaspagar 
                    (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion, Estado, ID_Cruce)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                """, (id_cuenta, f"{fecha_pago} 00:00:00", float(monto_pago), id_metodo_pago, 
                      detalles_metodo, comentarios, id_usuario, id_cruce_pago))
                
                id_pago = cursor.lastrowid
                
                # Actualizar saldo pendiente y estado en la cuenta
                cursor.execute("""
                    UPDATE cuentas_por_pagar 
                    SET Saldo_Pendiente = %s,
                        Estado = %s
                    WHERE ID_Cuenta = %s AND ID_Empresa = %s
                """, (float(nuevo_saldo), nuevo_estado, id_cuenta, id_empresa))

                # Actualizar saldo pendiente del proveedor
                cursor.execute("""
                    UPDATE proveedores 
                    SET Saldo_Pendiente = GREATEST(0, COALESCE(Saldo_Pendiente, 0) - %s)
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (float(monto_pago), cuenta['ID_Proveedor'], id_empresa))
                
                if es_efectivo:
                    desc_caja = f"Pago CxP #{id_cuenta} - Proveedor: {proveedor} - Doc: {num_documento or 'S/D'} - {comentarios or 'Pago de factura'}"
                    cursor.execute("""
                        INSERT INTO caja_movimientos 
                        (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                        VALUES (NOW(), 'SALIDA', %s, %s, %s, %s, 'ACTIVO')
                    """, (
                        desc_caja,
                        float(monto_pago),
                        f"PAGO-CXP-{id_pago}",
                        id_usuario
                    ))
                elif es_cruce:
                    # Amortizar en CxC dentro de la misma transacción atómica (sin tragar excepciones)
                    id_cli = cli_vinc['ID_Cliente']
                    cursor.execute("""
                        SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente
                        FROM cuentas_por_cobrar
                        WHERE ID_Cliente = %s AND Estado IN ('Pendiente', 'Vencida') AND Saldo_Pendiente > 0
                        ORDER BY Fecha_Vencimiento ASC, ID_Movimiento ASC
                        FOR UPDATE
                    """, (id_cli,))
                    cuentas_cxc = cursor.fetchall()
                    rem_cxc = monto_pago
                    nota_cxc = f"Cruce automático por Pago CxP #{id_cuenta} (Doc: {num_documento or 'S/D'}) a {proveedor}"
                    for cxc in cuentas_cxc:
                        if rem_cxc <= Decimal('0.005'):
                            break
                        s_inv = Decimal(str(cxc['Saldo_Pendiente'] or '0'))
                        abono_cxc = min(rem_cxc, s_inv)
                        nuevo_s_inv = s_inv - abono_cxc
                        if nuevo_s_inv <= Decimal('0.005'):
                            nuevo_s_inv = Decimal('0.00')
                            nuevo_est_inv = 'Pagada'
                        else:
                            nuevo_est_inv = 'Pendiente'
                        cursor.execute("""
                            INSERT INTO pagos_cuentascobrar 
                            (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, Detalles_Metodo, ID_Usuario_Creacion, Estado, ID_Cruce)
                            VALUES (%s, %s, %s, %s, %s, %s, 'Activo', %s)
                        """, (cxc['ID_Movimiento'], float(abono_cxc), id_metodo_pago, nota_cxc, 'Cruce de Cuentas Contable', id_usuario, id_cruce_pago))
                        cursor.execute("""
                            INSERT INTO abonos_general 
                            (ID_Usuario, ID_Cliente, ID_CuentaCobrar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, caja_movimientos, Estado, ID_Cruce)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                        """, (id_usuario, id_cli, cxc['ID_Movimiento'], float(abono_cxc), float(s_inv), float(nuevo_s_inv), id_metodo_pago, 'Cruce de Cuentas', id_cruce_pago))
                        cursor.execute("""
                            UPDATE cuentas_por_cobrar
                            SET Saldo_Pendiente = %s, Estado = %s
                            WHERE ID_Movimiento = %s
                        """, (float(nuevo_s_inv), nuevo_est_inv, cxc['ID_Movimiento']))
                        rem_cxc -= abono_cxc

                    nuevo_saldo_cli = max(Decimal('0.00'), saldo_cli - monto_pago)
                    cursor.execute("""
                        UPDATE clientes
                        SET Saldo_Pendiente_Total = %s, Fecha_Ultimo_Pago = NOW(), Fecha_Ultimo_Movimiento = NOW()
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (float(nuevo_saldo_cli), id_cli, id_empresa))
                
                if nuevo_saldo == Decimal('0.00'):
                    mensaje = f'¡Cuenta completamente pagada! Se registró pago de C${monto_pago:,.2f} para {proveedor}.'
                else:
                    mensaje = f'Pago de C${monto_pago:,.2f} registrado correctamente para {proveedor}. Saldo restante: C${nuevo_saldo:,.2f}'
                
                flash(mensaje, 'success')
                return redirect(url_for('admin.admin_cuentas_por_pagar'))
                
    except Exception:
        logger.exception("Error al registrar pago de cuenta por pagar")
        flash('Error al registrar el pago de la cuenta por pagar.', 'danger')
        return redirect(url_for('admin.admin_cuentas_por_pagar'))

@admin_bp.route('/admin/compras/cuentas-por-pagar/<int:id_cuenta>/pagos', methods=['GET'])
@admin_required
def historial_pagos_cuenta(id_cuenta):
    """Muestra el historial de pagos de una cuenta específica"""
    try:
        id_empresa = get_empresa_id()

        with get_db_cursor(commit=False) as cursor:
            # 1. Obtener información básica de la cuenta (acotada por empresa)
            cursor.execute("""
                SELECT 
                    cpp.ID_Cuenta,
                    cpp.ID_Proveedor,
                    cpp.ID_Movimiento,
                    DATE(cpp.Fecha) as Fecha,
                    p.Nombre as Proveedor,
                    cpp.Num_Documento,
                    cpp.Observacion,
                    DATE(cpp.Fecha_Vencimiento) as Fecha_Vencimiento,
                    cpp.Monto_Movimiento,
                    cpp.Saldo_Pendiente,
                    cpp.Estado
                FROM cuentas_por_pagar cpp
                LEFT JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
                WHERE cpp.ID_Cuenta = %s AND cpp.ID_Empresa = %s
            """, (id_cuenta, id_empresa))
            
            cuenta = cursor.fetchone()
            
            if not cuenta:
                flash('Cuenta no encontrada o no pertenece a su empresa.', 'danger')
                return redirect(url_for('admin.admin_cuentas_por_pagar'))
            
            # 2. Obtener historial de pagos (excluye duplicados de Cruce de Cuentas ya registrados en abonos_proveedores_detalle)
            cursor.execute("""
                SELECT 
                    'directo' as Tipo_Pago_Origen,
                    pcp.ID_Pago,
                    DATE(pcp.Fecha) as Fecha_Pago,
                    TIME(pcp.Fecha) as Hora_Pago,
                    pcp.Monto,
                    mp.Nombre as Metodo_Pago,
                    pcp.Detalles_Metodo,
                    pcp.Comentarios,
                    u.NombreUsuario as Usuario_Registro,
                    pcp.Fecha as Fecha_Orden,
                    COALESCE(pcp.Estado, 'Activo') as Estado_Pago,
                    pcp.ID_Cruce,
                    pcp.Fecha_Anulacion,
                    pcp.Motivo_Anulacion,
                    u_an.NombreUsuario as Usuario_Anulacion,
                    (pcp.ID_Cruce IS NOT NULL OR COALESCE(pcp.Detalles_Metodo, '') LIKE %s OR COALESCE(pcp.Comentarios, '') LIKE %s) as Es_Cruce
                FROM pagos_cuentaspagar pcp
                LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN usuarios u ON pcp.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN usuarios u_an ON pcp.ID_Usuario_Anula = u_an.ID_Usuario
                WHERE pcp.ID_Cuenta = %s
                  AND NOT (
                      (pcp.ID_Cruce IS NOT NULL OR COALESCE(pcp.Detalles_Metodo, '') LIKE %s)
                      AND EXISTS (
                          SELECT 1 FROM abonos_proveedores_detalle apd_dup
                          WHERE apd_dup.ID_CuentaPagar = pcp.ID_Cuenta
                            AND (
                                (pcp.ID_Cruce IS NOT NULL AND apd_dup.ID_Cruce = pcp.ID_Cruce)
                                OR (pcp.ID_Cruce IS NULL AND COALESCE(apd_dup.Detalles_Metodo, '') LIKE %s)
                            )
                      )
                  )
                
                UNION ALL
                
                SELECT 
                    'abono_global' as Tipo_Pago_Origen,
                    apd.ID_Detalle as ID_Pago,
                    DATE(apd.Fecha) as Fecha_Pago,
                    TIME(apd.Fecha) as Hora_Pago,
                    apd.Monto_Aplicado as Monto,
                    mp.Nombre as Metodo_Pago,
                    CONCAT('Saldo anterior: C$', FORMAT(apd.Saldo_Anterior, 2), ' | Saldo nuevo: C$', FORMAT(apd.Saldo_Nuevo, 2)) as Detalles_Metodo,
                    COALESCE(NULLIF(apd.Comentarios, ''), 'Abono global aplicado en cascada') as Comentarios,
                    u.NombreUsuario as Usuario_Registro,
                    apd.Fecha as Fecha_Orden,
                    COALESCE(apd.Estado, 'Activo') as Estado_Pago,
                    apd.ID_Cruce,
                    apd.Fecha_Anulacion,
                    apd.Motivo_Anulacion,
                    u_an.NombreUsuario as Usuario_Anulacion,
                    (apd.ID_Cruce IS NOT NULL OR COALESCE(apd.Detalles_Metodo, '') LIKE %s OR COALESCE(apd.Comentarios, '') LIKE %s) as Es_Cruce
                FROM abonos_proveedores_detalle apd
                LEFT JOIN metodos_pago mp ON apd.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN usuarios u ON apd.ID_Usuario = u.ID_Usuario
                LEFT JOIN usuarios u_an ON apd.ID_Usuario_Anula = u_an.ID_Usuario
                WHERE apd.ID_CuentaPagar = %s
                
                ORDER BY Fecha_Orden DESC
            """, (
                '%Cruce de Cuentas%', '%Cruce de Cuentas%', id_cuenta, '%Cruce de Cuentas%', '%Cruce de Cuentas%',
                '%Cruce de Cuentas%', '%Cruce de Cuentas%', id_cuenta,
            ))
            
            pagos = cursor.fetchall()
            
            # 3. Calcular total pagado (únicamente pagos con Estado = 'Activo')
            total_pagado = sum(
                (Decimal(str(p['Monto'])) for p in pagos if p.get('Monto') and (p.get('Estado_Pago') or 'Activo') == 'Activo'),
                Decimal('0')
            )
            pagos_activos_count = sum(1 for p in pagos if (p.get('Estado_Pago') or 'Activo') == 'Activo')
            
            # 4. Renderizar template
            return render_template('admin/compras/cxpagar/historial_pagos.html', 
                                cuenta=cuenta,
                                pagos=pagos,
                                pagos_activos_count=pagos_activos_count,
                                total_pagado=float(total_pagado),
                                total_cuenta=float(cuenta['Monto_Movimiento']) if cuenta['Monto_Movimiento'] else 0.0)
            
    except Exception:
        logger.exception("Error al cargar historial de pagos de cuenta #%s", id_cuenta)
        flash('Error al cargar el historial de pagos.', 'danger')
        return redirect(url_for('admin.admin_cuentas_por_pagar'))

@admin_bp.route('/admin/compras/cxpagar/abono-global', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("COMPRAS-REGISTRAR-ABONO-GLOBAL")
def registrar_abono_proveedor_global():
    try:
        id_empresa = get_empresa_id()
        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, COALESCE(Saldo_Pendiente, 0) as Saldo_Pendiente
                    FROM proveedores
                    WHERE ID_Empresa = %s AND Estado = 'ACTIVO'
                    ORDER BY Nombre
                """, (id_empresa,))
                proveedores = cursor.fetchall()
                
                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY Nombre")
                metodos_pago = cursor.fetchall()
                
                today = datetime.now().strftime('%Y-%m-%d')
                
                return render_template('admin/compras/cxpagar/registrar_abono_global.html',
                                     proveedores=proveedores,
                                     metodos_pago=metodos_pago,
                                     today=today)
                                     
        elif request.method == 'POST':
            id_usuario = current_user.id

            try:
                id_proveedor = int(request.form.get('id_proveedor', ''))
            except (ValueError, TypeError):
                flash('Debe seleccionar un proveedor válido.', 'danger')
                return redirect(url_for('admin.registrar_abono_proveedor_global'))

            try:
                monto_abono = Decimal(str(request.form.get('monto_abono', '')).strip())
            except (InvalidOperation, ValueError, TypeError):
                flash('El monto del abono no es un número válido.', 'danger')
                return redirect(url_for('admin.registrar_abono_proveedor_global'))

            if monto_abono <= Decimal('0'):
                flash('El monto del abono debe ser mayor a cero.', 'danger')
                return redirect(url_for('admin.registrar_abono_proveedor_global'))

            fecha_pago_raw = (request.form.get('fecha_pago') or '').strip()
            fecha_pago = _parse_fecha_str(fecha_pago_raw)
            if not fecha_pago:
                flash('La fecha de pago no tiene un formato válido (YYYY-MM-DD).', 'danger')
                return redirect(url_for('admin.registrar_abono_proveedor_global'))

            try:
                id_metodo_pago = int(request.form.get('id_metodo_pago', ''))
            except (ValueError, TypeError):
                flash('Debe seleccionar un método de pago válido.', 'danger')
                return redirect(url_for('admin.registrar_abono_proveedor_global'))

            detalles_metodo = (request.form.get('detalles_metodo') or '').strip()
            comentarios = (request.form.get('comentarios_pago') or '').strip()
                
            with get_db_cursor(commit=True) as cursor:
                # 0. Validar método de pago ANTES de cualquier escritura
                cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago WHERE ID_MetodoPago = %s", (id_metodo_pago,))
                mp_data = cursor.fetchone()
                if not mp_data:
                    flash('El método de pago seleccionado no existe.', 'danger')
                    return redirect(url_for('admin.registrar_abono_proveedor_global'))
                nombre_mp = (mp_data['Nombre'] or '').upper()
                es_efectivo = (id_metodo_pago == 1 or 'EFECTIVO' in nombre_mp or 'CASH' in nombre_mp)
                es_cruce = 'CRUCE' in nombre_mp

                # Validar y bloquear proveedor de la empresa ANTES de cualquier escritura
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre, COALESCE(Saldo_Pendiente, 0) as Saldo_Pendiente
                    FROM proveedores
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_proveedor, id_empresa))
                prov_row = cursor.fetchone()
                if not prov_row:
                    flash('Proveedor no encontrado o no pertenece a su empresa.', 'danger')
                    return redirect(url_for('admin.registrar_abono_proveedor_global'))
                prov_nombre = prov_row['Nombre']

                # Si es CRUCE, validar cliente vinculado y saldo disponible ANTES de mutar
                cli_vinc = None
                saldo_cli = Decimal('0')
                if es_cruce:
                    cursor.execute("""
                        SELECT c.ID_Cliente, c.Nombre as Nombre_Cliente, COALESCE(c.Saldo_Pendiente_Total, 0) as Saldo_Pendiente_Total
                        FROM clientes c
                        INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                        WHERE p.ID_Proveedor = %s
                          AND p.ID_Empresa = %s
                          AND c.ID_Empresa = %s
                        LIMIT 1
                        FOR UPDATE
                    """, (id_proveedor, id_empresa, id_empresa))
                    cli_vinc = cursor.fetchone()
                    if not cli_vinc:
                        flash('Este proveedor no tiene un cliente vinculado para aplicar Cruce de Cuentas.', 'danger')
                        return redirect(url_for('admin.registrar_abono_proveedor_global'))
                    saldo_cli = Decimal(str(cli_vinc['Saldo_Pendiente_Total'] or '0'))
                    if saldo_cli + Decimal('0.005') < monto_abono:
                        flash(
                            f"Saldo insuficiente en el cliente vinculado ({cli_vinc['Nombre_Cliente']}). "
                            f"Disponible: C${saldo_cli:,.2f}, requerido: C${monto_abono:,.2f}.",
                            'danger'
                        )
                        return redirect(url_for('admin.registrar_abono_proveedor_global'))

                # Obtener y bloquear cuentas por pagar pendientes de la empresa
                cursor.execute("""
                    SELECT ID_Cuenta, Saldo_Pendiente, Num_Documento
                    FROM cuentas_por_pagar
                    WHERE ID_Proveedor = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
                      AND Saldo_Pendiente > 0
                    ORDER BY Fecha_Vencimiento ASC, Fecha ASC
                    FOR UPDATE
                """, (id_proveedor, id_empresa))
                cuentas = cursor.fetchall()
                
                saldo_disponible = monto_abono
                detalles_aplicados = []
                ref_caja_global = (
                    f"ABONO-GLOBAL-PROV-{id_proveedor}-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                    if es_efectivo else None
                )
                id_cruce_abono = None
                if es_cruce:
                    id_cruce_abono = crear_registro_cruce(
                        cursor=cursor,
                        id_empresa=id_empresa,
                        id_cliente=cli_vinc['ID_Cliente'],
                        id_proveedor=id_proveedor,
                        monto_total=float(monto_abono),
                        origen='ABONO_PROV',
                        id_origen=id_proveedor,
                        observacion=f"Abono Global a Proveedor #{id_proveedor} ({prov_nombre}) - {comentarios or 'Cruce de Cuentas'}",
                        id_usuario=id_usuario,
                    )
                
                # 1. Aplicar en cascada a facturas existentes
                for cuenta in cuentas:
                    if saldo_disponible <= Decimal('0.005'):
                        break
                        
                    id_cuenta = cuenta['ID_Cuenta']
                    saldo_pendiente = Decimal(str(cuenta['Saldo_Pendiente']))
                    
                    monto_aplicado = min(saldo_disponible, saldo_pendiente)
                    saldo_nuevo = saldo_pendiente - monto_aplicado
                    if saldo_nuevo <= Decimal('0.005'):
                        saldo_nuevo = Decimal('0.00')
                        estado_nuevo = 'Pagada'
                    else:
                        estado_nuevo = 'Parcial'
                    
                    cursor.execute("""
                        INSERT INTO abonos_proveedores_detalle 
                        (ID_Usuario, ID_Proveedor, ID_CuentaPagar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, Fecha, ID_MetodoPago, Detalles_Metodo, Comentarios, Estado, ID_Cruce, Referencia_Caja)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s, %s)
                    """, (id_usuario, id_proveedor, id_cuenta, float(monto_aplicado), float(saldo_pendiente), float(saldo_nuevo), f"{fecha_pago} 00:00:00", id_metodo_pago, detalles_metodo, comentarios, id_cruce_abono, ref_caja_global))
                    
                    cursor.execute("""
                        UPDATE cuentas_por_pagar 
                        SET Saldo_Pendiente = %s, Estado = %s
                        WHERE ID_Cuenta = %s AND ID_Empresa = %s
                    """, (float(saldo_nuevo), estado_nuevo, id_cuenta, id_empresa))
                    
                    saldo_disponible -= monto_aplicado
                    detalles_aplicados.append(f"Doc #{cuenta['Num_Documento'] or id_cuenta}: C${monto_aplicado:,.2f}")
                
                # 2. Si queda excedente
                if saldo_disponible > Decimal('0.005'):
                    cursor.execute("""
                        INSERT INTO cuentas_por_pagar (
                            Fecha, ID_Proveedor, Num_Documento, Observacion, Fecha_Vencimiento,
                            Tipo_Movimiento, Monto_Movimiento, ID_Empresa, Saldo_Pendiente,
                            ID_Usuario_Creacion, Estado
                        ) VALUES (%s, %s, 'ABONO-GLOBAL', %s, %s, 1, 0.00, %s, 0.00, %s, 'Pagada')
                    """, (
                        fecha_pago,
                        id_proveedor,
                        f"Excedente de abono global: C${saldo_disponible:,.2f}",
                        fecha_pago,
                        id_empresa,
                        id_usuario
                    ))
                    
                    id_cuenta_comodin = cursor.lastrowid
                    
                    cursor.execute("""
                        INSERT INTO abonos_proveedores_detalle 
                        (ID_Usuario, ID_Proveedor, ID_CuentaPagar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, Fecha, ID_MetodoPago, Detalles_Metodo, Comentarios, Estado, ID_Cruce, Referencia_Caja)
                        VALUES (%s, %s, %s, %s, 0.00, 0.00, %s, %s, %s, %s, 'Activo', %s, %s)
                    """, (id_usuario, id_proveedor, id_cuenta_comodin, float(saldo_disponible), f"{fecha_pago} 00:00:00", id_metodo_pago, detalles_metodo, comentarios, id_cruce_abono, ref_caja_global))
                    
                    detalles_aplicados.append(f"Abono directo / Excedente: C${saldo_disponible:,.2f}")
                
                # 3. Actualizar el saldo pendiente total del proveedor
                cursor.execute("""
                    UPDATE proveedores 
                    SET Saldo_Pendiente = GREATEST(0, COALESCE(Saldo_Pendiente, 0) - %s)
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (float(monto_abono), id_proveedor, id_empresa))
                
                if es_efectivo:
                    desc_caja = f"Abono Global a Proveedor: {prov_nombre} - {comentarios or 'Abono en cascada'}"
                    cursor.execute("""
                        INSERT INTO caja_movimientos 
                        (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                        VALUES (NOW(), 'SALIDA', %s, %s, %s, %s, 'ACTIVO')
                    """, (
                        desc_caja,
                        float(monto_abono),
                        ref_caja_global,
                        id_usuario
                    ))
                elif es_cruce:
                    # Amortizar CxC atómicamente en la misma transacción (sin tragar excepciones)
                    id_cli = cli_vinc['ID_Cliente']
                    cursor.execute("""
                        SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente
                        FROM cuentas_por_cobrar
                        WHERE ID_Cliente = %s AND Estado IN ('Pendiente', 'Vencida') AND Saldo_Pendiente > 0
                        ORDER BY Fecha_Vencimiento ASC, ID_Movimiento ASC
                        FOR UPDATE
                    """, (id_cli,))
                    cuentas_cxc = cursor.fetchall()
                    rem_cxc = monto_abono
                    nota_cxc = f"Cruce automático por Abono Global a Proveedor #{id_proveedor} ({prov_nombre})"
                    for cxc in cuentas_cxc:
                        if rem_cxc <= Decimal('0.005'):
                            break
                        s_inv = Decimal(str(cxc['Saldo_Pendiente'] or '0'))
                        abono_cxc = min(rem_cxc, s_inv)
                        nuevo_s_inv = s_inv - abono_cxc
                        if nuevo_s_inv <= Decimal('0.005'):
                            nuevo_s_inv = Decimal('0.00')
                            nuevo_est_inv = 'Pagada'
                        else:
                            nuevo_est_inv = 'Pendiente'
                        cursor.execute("""
                            INSERT INTO pagos_cuentascobrar 
                            (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, Detalles_Metodo, ID_Usuario_Creacion, Estado, ID_Cruce)
                            VALUES (%s, %s, %s, %s, %s, %s, 'Activo', %s)
                        """, (cxc['ID_Movimiento'], float(abono_cxc), id_metodo_pago, nota_cxc, 'Cruce de Cuentas Contable', id_usuario, id_cruce_abono))
                        cursor.execute("""
                            INSERT INTO abonos_general 
                            (ID_Usuario, ID_Cliente, ID_CuentaCobrar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, caja_movimientos, Estado, ID_Cruce)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                        """, (id_usuario, id_cli, cxc['ID_Movimiento'], float(abono_cxc), float(s_inv), float(nuevo_s_inv), id_metodo_pago, 'Cruce de Cuentas', id_cruce_abono))
                        cursor.execute("""
                            UPDATE cuentas_por_cobrar
                            SET Saldo_Pendiente = %s, Estado = %s
                            WHERE ID_Movimiento = %s
                        """, (float(nuevo_s_inv), nuevo_est_inv, cxc['ID_Movimiento']))
                        rem_cxc -= abono_cxc

                    nuevo_saldo_cli = max(Decimal('0.00'), saldo_cli - monto_abono)
                    cursor.execute("""
                        UPDATE clientes
                        SET Saldo_Pendiente_Total = %s, Fecha_Ultimo_Pago = NOW(), Fecha_Ultimo_Movimiento = NOW()
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (float(nuevo_saldo_cli), id_cli, id_empresa))
                
                detalle_msg = ", ".join(detalles_aplicados)
                flash(f'¡Abono global a {prov_nombre} registrado correctamente! Monto total: C${monto_abono:,.2f}. Aplicado a: {detalle_msg}', 'success')
                return redirect(url_for('admin.admin_cuentas_por_pagar'))
                
    except Exception:
        logger.exception("Error al registrar abono global a proveedor")
        flash('Error al registrar el abono global.', 'danger')
        return redirect(url_for('admin.admin_cuentas_por_pagar'))


@admin_bp.route('/admin/compras/cxpagar/historial-abonos')
@admin_required
def admin_historial_abonos_proveedores():
    """Muestra el historial de pagos y abonos realizados a proveedores del día con filtros."""
    try:
        # Filtros de fecha (por defecto: HOY)
        hoy = date.today().strftime('%Y-%m-%d')
        fecha_inicio = _parse_fecha_str(request.args.get('fecha_inicio', hoy)) or hoy
        fecha_fin = _parse_fecha_str(request.args.get('fecha_fin', hoy)) or hoy
        if fecha_inicio > fecha_fin:
            fecha_inicio, fecha_fin = fecha_fin, fecha_inicio
        id_proveedor_raw = (request.args.get('id_proveedor') or '').strip()
        
        id_proveedor = None
        if id_proveedor_raw and id_proveedor_raw != 'todos' and id_proveedor_raw.isdigit():
            id_proveedor = int(id_proveedor_raw)
            
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            # 1. Obtener lista de proveedores para el filtro dropdown
            cursor.execute("""
                SELECT ID_Proveedor, Nombre 
                FROM proveedores 
                WHERE ID_Empresa = %s AND Estado = 'ACTIVO' 
                ORDER BY Nombre
            """, (id_empresa,))
            proveedores = cursor.fetchall()
            
            # 2. Armar consulta unificada excluyendo duplicados de Cruce de Cuentas en pagos_cuentaspagar
            query = """
                SELECT 
                    'pago' as tipo_registro,
                    pcp.ID_Pago as id_registro,
                    pcp.ID_Cuenta as id_cuenta,
                    pcp.Monto as monto,
                    pcp.Fecha,
                    pcp.Comentarios as descripcion,
                    COALESCE(mp.Nombre, 'No especificado') as metodo_pago,
                    u.NombreUsuario as usuario_registro,
                    prov.Nombre as proveedor_nombre,
                    cpp.Num_Documento as documento_afectado,
                    prov.ID_Proveedor,
                    COALESCE(pcp.Estado, 'Activo') as estado_pago,
                    pcp.ID_Cruce as id_cruce,
                    pcp.Motivo_Anulacion as motivo_anulacion,
                    pcp.Fecha_Anulacion as fecha_anulacion,
                    (pcp.ID_Cruce IS NOT NULL OR COALESCE(pcp.Detalles_Metodo, '') LIKE %s OR COALESCE(pcp.Comentarios, '') LIKE %s) as es_cruce
                FROM pagos_cuentaspagar pcp
                INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
                INNER JOIN proveedores prov ON cpp.ID_Proveedor = prov.ID_Proveedor
                INNER JOIN usuarios u ON pcp.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN metodos_pago mp ON pcp.ID_MetodoPago = mp.ID_MetodoPago
                WHERE cpp.ID_Empresa = %s
                  AND NOT (
                      (pcp.ID_Cruce IS NOT NULL OR COALESCE(pcp.Detalles_Metodo, '') LIKE %s)
                      AND EXISTS (
                          SELECT 1 FROM abonos_proveedores_detalle apd_dup
                          WHERE apd_dup.ID_CuentaPagar = pcp.ID_Cuenta
                            AND (
                                (pcp.ID_Cruce IS NOT NULL AND apd_dup.ID_Cruce = pcp.ID_Cruce)
                                OR (pcp.ID_Cruce IS NULL AND COALESCE(apd_dup.Detalles_Metodo, '') LIKE %s)
                            )
                      )
                  )
            """
            params_pago = ['%Cruce de Cuentas%', '%Cruce de Cuentas%', id_empresa, '%Cruce de Cuentas%', '%Cruce de Cuentas%']
            
            if fecha_inicio:
                query += " AND DATE(pcp.Fecha) >= %s"
                params_pago.append(fecha_inicio)
            if fecha_fin:
                query += " AND DATE(pcp.Fecha) <= %s"
                params_pago.append(fecha_fin)
            if id_proveedor:
                query += " AND prov.ID_Proveedor = %s"
                params_pago.append(id_proveedor)
                
            query += """
                UNION ALL
                
                SELECT 
                    'abono' as tipo_registro,
                    apd.ID_Detalle as id_registro,
                    apd.ID_CuentaPagar as id_cuenta,
                    apd.Monto_Aplicado as monto,
                    apd.Fecha,
                    CASE 
                        WHEN COALESCE(apd.Detalles_Metodo, '') LIKE %s THEN COALESCE(NULLIF(apd.Comentarios, ''), 'Cruce de Cuentas')
                        WHEN cpp2.Num_Documento = 'ABONO-GLOBAL' THEN 'Abono directo / Excedente a cuenta'
                        ELSE CONCAT('Abono en cascada a Doc: ', COALESCE(cpp2.Num_Documento, apd.ID_CuentaPagar))
                    END as descripcion,
                    COALESCE(mp2.Nombre, 'No especificado') as metodo_pago,
                    u2.NombreUsuario as usuario_registro,
                    prov2.Nombre as proveedor_nombre,
                    cpp2.Num_Documento as documento_afectado,
                    prov2.ID_Proveedor,
                    COALESCE(apd.Estado, 'Activo') as estado_pago,
                    apd.ID_Cruce as id_cruce,
                    apd.Motivo_Anulacion as motivo_anulacion,
                    apd.Fecha_Anulacion as fecha_anulacion,
                    (apd.ID_Cruce IS NOT NULL OR COALESCE(apd.Detalles_Metodo, '') LIKE %s OR COALESCE(apd.Comentarios, '') LIKE %s) as es_cruce
                FROM abonos_proveedores_detalle apd
                INNER JOIN proveedores prov2 ON apd.ID_Proveedor = prov2.ID_Proveedor
                INNER JOIN usuarios u2 ON apd.ID_Usuario = u2.ID_Usuario
                LEFT JOIN metodos_pago mp2 ON apd.ID_MetodoPago = mp2.ID_MetodoPago
                LEFT JOIN cuentas_por_pagar cpp2 ON apd.ID_CuentaPagar = cpp2.ID_Cuenta
                WHERE prov2.ID_Empresa = %s
            """
            params_abono = ['%Cruce de Cuentas%', '%Cruce de Cuentas%', '%Cruce de Cuentas%', id_empresa]
            
            if fecha_inicio:
                query += " AND DATE(apd.Fecha) >= %s"
                params_abono.append(fecha_inicio)
            if fecha_fin:
                query += " AND DATE(apd.Fecha) <= %s"
                params_abono.append(fecha_fin)
            if id_proveedor:
                query += " AND prov2.ID_Proveedor = %s"
                params_abono.append(id_proveedor)
                
            query += " ORDER BY Fecha DESC"
            
            all_params = params_pago + params_abono
            cursor.execute(query, all_params)
            registros_raw = cursor.fetchall()
            
            # Formatear datos para el template
            registros = []
            total_egresado = Decimal('0')
            total_cash = Decimal('0')
            total_transfer = Decimal('0')
            total_other = Decimal('0')
            
            for reg in registros_raw:
                reg_dict = dict(reg)
                monto = Decimal(str(reg_dict['monto']))
                if (reg_dict.get('estado_pago') or 'Activo') == 'Activo':
                    total_egresado += monto
                    
                    mp_upper = reg_dict['metodo_pago'].upper()
                    if 'EFECTIVO' in mp_upper or 'CASH' in mp_upper:
                        total_cash += monto
                    elif 'TRANSFERENCIA' in mp_upper or 'DEPOSITO' in mp_upper:
                        total_transfer += monto
                    else:
                        total_other += monto
                
                if reg_dict['Fecha'] and hasattr(reg_dict['Fecha'], 'strftime'):
                    reg_dict['FechaFormateada'] = reg_dict['Fecha'].strftime('%d/%m/%Y %H:%M:%S')
                else:
                    reg_dict['FechaFormateada'] = str(reg_dict['Fecha'])
                    
                registros.append(reg_dict)
                
            return render_template('admin/compras/cxpagar/historial_abonos.html',
                                 registros=registros,
                                 proveedores=proveedores,
                                 fecha_inicio=fecha_inicio,
                                 fecha_fin=fecha_fin,
                                 id_proveedor_sel=id_proveedor or 'todos',
                                 total_egresado=float(total_egresado),
                                 total_cash=float(total_cash),
                                 total_transfer=float(total_transfer),
                                 total_other=float(total_other),
                                 hoy=hoy)
                                 
    except Exception:
        logger.exception("Error al cargar historial de pagos a proveedores")
        flash("Error al cargar el historial de pagos a proveedores.", "danger")
        return redirect(url_for('admin.admin_cuentas_por_pagar'))


@admin_bp.route('/admin/compras/cxpagar/cruce-cuenta/<int:id_cuenta>', methods=['POST'])
@admin_required
@bitacora_decorator("COMPRAS-CXP-CRUCE-CUENTA")
def admin_cruce_cuenta_pagar(id_cuenta):
    """
    Permite cancelar o amortizar directamente una Cuenta por Pagar
    cruzándola contra el saldo que adeuda el cliente vinculado.
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT cpp.ID_Cuenta, cpp.ID_Proveedor, cpp.Saldo_Pendiente, cpp.Num_Documento,
                       p.Nombre as Nombre_Proveedor
                FROM cuentas_por_pagar cpp
                INNER JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor AND p.ID_Empresa = %s
                WHERE cpp.ID_Cuenta = %s
                  AND cpp.ID_Empresa = %s
                  AND cpp.Estado IN ('Pendiente', 'Vencida', 'Parcial')
                  AND cpp.Saldo_Pendiente > 0
                FOR UPDATE
            """, (id_empresa, id_cuenta, id_empresa))
            cuenta = cursor.fetchone()
            if not cuenta:
                flash("Cuenta por pagar no válida o ya está pagada.", "warning")
                return redirect(url_for('admin.admin_cuentas_por_pagar'))
            
            saldo_a_cruzar = float(cuenta['Saldo_Pendiente'])
            from helpers.cruce_cuentas import procesar_compensacion_vinculada
            res = procesar_compensacion_vinculada(
                cursor,
                id_proveedor=cuenta['ID_Proveedor'],
                id_empresa=id_empresa,
                id_usuario=id_usuario,
                monto_especifico=saldo_a_cruzar,
                observacion=f"Cruce directo desde Cuenta por Pagar #{id_cuenta} (Doc: {cuenta['Num_Documento'] or 'S/D'})",
                id_cuenta_pagar=id_cuenta
            )
            
            if res.get('success') and res.get('monto_compensado', 0) > 0:
                flash(f"✅ ¡Cruce aplicado con éxito! Se cancelaron C$ {res['monto_compensado']:,.2f} en Cuentas por Pagar amortizando también la cuenta por cobrar del cliente vinculado.", "success")
            else:
                flash(res.get('mensaje', 'No se pudo aplicar la compensación. Verifique si el cliente vinculado tiene saldo pendiente.'), "info")
                
    except Exception:
        logger.exception("Error en cruce directo cuenta pagar #%s", id_cuenta)
        flash("Error al procesar el cruce de cuenta.", "danger")
        
    return redirect(url_for('admin.admin_cuentas_por_pagar'))


@admin_bp.route('/compras/cuentas-por-pagar/anular/<int:id_cuenta>', methods=['POST'])
@admin_bp.route('/admin/compras/cuentas-por-pagar/anular/<int:id_cuenta>', methods=['POST'])
@admin_required
@bitacora_decorator("COMPRAS-CXP-ANULAR")
def anular_cuenta_por_pagar(id_cuenta):
    """Anula una cuenta por pagar sin pagos previos y recalcula el saldo pendiente del proveedor."""
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        data = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(data, dict):
            data = {}
        motivo = (data.get('motivo') or request.form.get('motivo') or '').strip()
        if not motivo:
            return jsonify({'success': False, 'message': 'Debe ingresar un motivo para la anulación.'}), 400

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT
                    cpp.ID_Cuenta,
                    cpp.ID_Proveedor,
                    cpp.ID_Movimiento,
                    cpp.Saldo_Pendiente,
                    cpp.Estado,
                    cpp.Observacion,
                    mi.Estado AS Estado_Movimiento
                FROM cuentas_por_pagar cpp
                LEFT JOIN movimientos_inventario mi
                    ON cpp.ID_Movimiento = mi.ID_Movimiento AND mi.ID_Empresa = cpp.ID_Empresa
                WHERE cpp.ID_Cuenta = %s
                  AND cpp.ID_Empresa = %s
                FOR UPDATE
            """, (id_cuenta, id_empresa))
            cuenta = cursor.fetchone()

            if not cuenta:
                return jsonify({'success': False, 'message': 'Cuenta por pagar no encontrada.'}), 404

            if cuenta['Estado'] not in ('Pendiente', 'Parcial', 'Vencida'):
                return jsonify({
                    'success': False,
                    'message': f"Esta cuenta ya está {cuenta['Estado'].lower()} y no puede anularse."
                }), 400

            if cuenta.get('ID_Movimiento') and cuenta.get('Estado_Movimiento') == 'Activa':
                return jsonify({
                    'success': False,
                    'message': (
                        f"Esta cuenta está vinculada a la compra activa #{cuenta['ID_Movimiento']}. "
                        "Anule la compra desde Gestión de Compras para revertir correctamente el inventario y el saldo."
                    )
                }), 400

            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM pagos_cuentaspagar WHERE ID_Cuenta = %s AND COALESCE(Estado, 'Activo') = 'Activo'",
                (id_cuenta,)
            )
            pagos_cnt = int((cursor.fetchone() or {}).get('cnt') or 0)
            cursor.execute(
                "SELECT COUNT(*) AS cnt FROM abonos_proveedores_detalle WHERE ID_CuentaPagar = %s AND COALESCE(Estado, 'Activo') = 'Activo'",
                (id_cuenta,)
            )
            abonos_cnt = int((cursor.fetchone() or {}).get('cnt') or 0)

            if pagos_cnt > 0 or abonos_cnt > 0:
                return jsonify({
                    'success': False,
                    'message': 'No se puede anular una cuenta por pagar que tiene pagos o abonos activos. Anule primero los pagos desde el historial de esta cuenta.'
                }), 400

            nota_anulacion = (
                f"{cuenta.get('Observacion') or ''}\n"
                f"[ANULADA {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} por usuario #{id_usuario}: {motivo}]"
            ).strip()

            cursor.execute("""
                UPDATE cuentas_por_pagar
                SET Estado = 'Anulada',
                    Saldo_Pendiente = 0.00,
                    Observacion = %s
                WHERE ID_Cuenta = %s AND ID_Empresa = %s
            """, (nota_anulacion, id_cuenta, id_empresa))

            if cuenta.get('ID_Proveedor'):
                cursor.execute("""
                    SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Real
                    FROM cuentas_por_pagar
                    WHERE ID_Proveedor = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
                """, (cuenta['ID_Proveedor'], id_empresa))
                saldo_real = float((cursor.fetchone() or {}).get('Saldo_Real') or 0.0)
                cursor.execute("""
                    UPDATE proveedores
                    SET Saldo_Pendiente = %s
                    WHERE ID_Proveedor = %s AND ID_Empresa = %s
                """, (saldo_real, cuenta['ID_Proveedor'], id_empresa))

        return jsonify({'success': True, 'message': 'La cuenta por pagar ha sido anulada exitosamente.'})

    except Exception:
        logger.exception("Error al anular cuenta por pagar #%s", id_cuenta)
        return jsonify({'success': False, 'message': 'Error interno al anular la cuenta por pagar.'}), 500


@admin_bp.route('/admin/compras/cuentas-por-pagar/anular-pago', methods=['POST'])
@admin_required
@bitacora_decorator("COMPRAS-ANULAR-PAGO-CXP")
def anular_pago_cuenta_por_pagar():
    """
    Anula lógicamente un pago directo (`pagos_cuentaspagar`) o un abono global (`abonos_proveedores_detalle`)
    sin borrar registros históricos. Revierte caja, restaura el saldo de la CxP y del proveedor, y si
    el pago pertenece a un Cruce de Cuentas, revierte atómicamente ambos lados (CxP y CxC).
    """
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        data = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(data, dict):
            data = {}

        tipo = (data.get('tipo') or request.form.get('tipo') or '').strip().lower()
        id_pago_raw = data.get('id_pago') if 'id_pago' in data else request.form.get('id_pago')
        motivo = (data.get('motivo') or request.form.get('motivo') or '').strip()

        if tipo not in ('directo', 'abono_global', 'pago', 'abono'):
            return jsonify({'success': False, 'error': 'Tipo de pago no válido.'}), 400
        if not str(id_pago_raw or '').strip().isdigit():
            return jsonify({'success': False, 'error': 'ID de pago inválido.'}), 400
        if len(motivo) < 10:
            return jsonify({'success': False, 'error': 'Debe ingresar un motivo de al menos 10 caracteres.'}), 400

        id_pago = int(id_pago_raw)
        es_directo = tipo in ('directo', 'pago')

        with get_db_cursor(commit=True) as cursor:
            if es_directo:
                cursor.execute("""
                    SELECT
                        pcp.ID_Pago, pcp.ID_Cuenta, pcp.Fecha, pcp.Monto,
                        pcp.Detalles_Metodo, pcp.Comentarios,
                        COALESCE(pcp.Estado, 'Activo') AS Estado_Pago,
                        pcp.ID_Cruce,
                        cpp.ID_Proveedor, cpp.ID_Empresa, cpp.Num_Documento,
                        p.Nombre AS Proveedor_Nombre
                    FROM pagos_cuentaspagar pcp
                    INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
                    LEFT JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
                    WHERE pcp.ID_Pago = %s AND cpp.ID_Empresa = %s
                    FOR UPDATE
                """, (id_pago, id_empresa))
                reg = cursor.fetchone()
                if not reg:
                    return jsonify({'success': False, 'error': 'Pago no encontrado o no pertenece a su empresa.'}), 404
                if reg['Estado_Pago'] != 'Activo':
                    return jsonify({'success': False, 'error': 'Este pago ya se encuentra anulado.'}), 400

                det_txt = f"{reg.get('Detalles_Metodo') or ''} {reg.get('Comentarios') or ''}".lower()
                es_cruce = bool(reg.get('ID_Cruce')) or ('cruce de cuentas' in det_txt)

                if es_cruce:
                    if reg.get('ID_Cruce'):
                        res_c = anular_cruce_cuentas(cursor, reg['ID_Cruce'], id_empresa, id_usuario, motivo)
                    else:
                        f_min = reg['Fecha'].strftime('%Y-%m-%d %H:%M') if reg.get('Fecha') else None
                        res_c = anular_cruce_historico(
                            cursor=cursor,
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            motivo=motivo,
                            id_proveedor=reg['ID_Proveedor'],
                            comentario_ref=reg.get('Comentarios'),
                            fecha_minuto=f_min,
                            cxp_ids_filtro=[reg['ID_Cuenta']],
                        )
                    msg_exito = (
                        f"Pago por Cruce de Cuentas #{res_c['id_cruce']} anulado correctamente (C$ {res_c['monto_revertido']:,.2f}). "
                        f"Se restauraron los saldos de {res_c['proveedor_nombre']} y {res_c['cliente_nombre']}."
                    )
                    nuevo_saldo_prov = res_c['nuevo_saldo_proveedor']
                else:
                    monto = Decimal(str(reg['Monto'] or '0'))
                    cursor.execute("""
                        UPDATE pagos_cuentaspagar
                        SET Estado = 'Anulado',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Motivo_Anulacion = %s
                        WHERE ID_Pago = %s
                    """, (id_usuario, motivo[:500], id_pago))

                    cursor.execute("""
                        UPDATE caja_movimientos
                        SET Estado = 'ANULADO',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Comentario_Ajuste = %s
                        WHERE Referencia_Documento = %s AND Estado = 'ACTIVO'
                    """, (id_usuario, f"Anulación de pago CxP #{id_pago}: {motivo[:200]}", f"PAGO-CXP-{id_pago}"))

                    recalcular_estado_cuenta_pagar(cursor, reg['ID_Cuenta'], id_empresa, delta_restaurar=monto)
                    nuevo_saldo_prov = recalcular_saldo_proveedor(cursor, reg['ID_Proveedor'], id_empresa)
                    msg_exito = (
                        f"Pago #{id_pago} por C$ {monto:,.2f} anulado lógicamente. "
                        f"Saldo pendiente actual de {reg.get('Proveedor_Nombre') or 'Proveedor'}: C$ {nuevo_saldo_prov:,.2f}."
                    )
            else:
                cursor.execute("""
                    SELECT
                        apd.ID_Detalle, apd.ID_Proveedor, apd.ID_CuentaPagar,
                        apd.Monto_Aplicado, apd.Fecha, apd.Detalles_Metodo,
                        apd.Comentarios, apd.Referencia_Caja,
                        COALESCE(apd.Estado, 'Activo') AS Estado_Pago,
                        apd.ID_Cruce,
                        p.Nombre AS Proveedor_Nombre, p.ID_Empresa
                    FROM abonos_proveedores_detalle apd
                    INNER JOIN proveedores p ON apd.ID_Proveedor = p.ID_Proveedor
                    WHERE apd.ID_Detalle = %s AND p.ID_Empresa = %s
                    FOR UPDATE
                """, (id_pago, id_empresa))
                reg = cursor.fetchone()
                if not reg:
                    return jsonify({'success': False, 'error': 'Abono no encontrado o no pertenece a su empresa.'}), 404
                if reg['Estado_Pago'] != 'Activo':
                    return jsonify({'success': False, 'error': 'Este abono ya se encuentra anulado.'}), 400

                det_txt = f"{reg.get('Detalles_Metodo') or ''} {reg.get('Comentarios') or ''}".lower()
                es_cruce = bool(reg.get('ID_Cruce')) or ('cruce de cuentas' in det_txt)

                if es_cruce:
                    if reg.get('ID_Cruce'):
                        res_c = anular_cruce_cuentas(cursor, reg['ID_Cruce'], id_empresa, id_usuario, motivo)
                    else:
                        f_min = reg['Fecha'].strftime('%Y-%m-%d %H:%M') if reg.get('Fecha') else None
                        res_c = anular_cruce_historico(
                            cursor=cursor,
                            id_empresa=id_empresa,
                            id_usuario=id_usuario,
                            motivo=motivo,
                            id_proveedor=reg['ID_Proveedor'],
                            comentario_ref=reg.get('Comentarios'),
                            fecha_minuto=f_min,
                        )
                    msg_exito = (
                        f"Cruce de Cuentas #{res_c['id_cruce']} anulado correctamente (C$ {res_c['monto_revertido']:,.2f}). "
                        f"Se restauraron {len(res_c.get('cxp_restauradas') or [])} CxP y {len(res_c.get('cxc_restauradas') or [])} CxC."
                    )
                    nuevo_saldo_prov = res_c['nuevo_saldo_proveedor']
                else:
                    ref_caja = (reg.get('Referencia_Caja') or '').strip()
                    if ref_caja:
                        cursor.execute("""
                            SELECT ID_Detalle, ID_CuentaPagar, Monto_Aplicado
                            FROM abonos_proveedores_detalle
                            WHERE Referencia_Caja = %s AND COALESCE(Estado, 'Activo') = 'Activo'
                            FOR UPDATE
                        """, (ref_caja,))
                        filas_lote = cursor.fetchall() or []
                    else:
                        filas_lote = [{
                            'ID_Detalle': reg['ID_Detalle'],
                            'ID_CuentaPagar': reg['ID_CuentaPagar'],
                            'Monto_Aplicado': reg['Monto_Aplicado'],
                        }]

                    lote_ids = [f['ID_Detalle'] for f in filas_lote]
                    ph = ','.join(['%s'] * len(lote_ids))
                    cursor.execute(
                        f"""
                        UPDATE abonos_proveedores_detalle
                        SET Estado = 'Anulado',
                            Fecha_Anulacion = NOW(),
                            ID_Usuario_Anula = %s,
                            Motivo_Anulacion = %s
                        WHERE ID_Detalle IN ({ph})
                        """,
                        (id_usuario, motivo[:500]) + tuple(lote_ids),
                    )

                    if ref_caja:
                        cursor.execute("""
                            UPDATE caja_movimientos
                            SET Estado = 'ANULADO',
                                Fecha_Anulacion = NOW(),
                                ID_Usuario_Anula = %s,
                                Comentario_Ajuste = %s
                            WHERE Referencia_Documento = %s AND Estado = 'ACTIVO'
                        """, (id_usuario, f"Anulación de abono global ({ref_caja}): {motivo[:200]}", ref_caja))

                    monto_total_rev = Decimal('0.00')
                    for fila in filas_lote:
                        m_f = Decimal(str(fila['Monto_Aplicado'] or '0'))
                        monto_total_rev += m_f
                        cid = fila['ID_CuentaPagar']
                        cursor.execute(
                            "SELECT Num_Documento, Monto_Movimiento FROM cuentas_por_pagar WHERE ID_Cuenta = %s AND ID_Empresa = %s",
                            (cid, id_empresa)
                        )
                        c_info = cursor.fetchone()
                        if c_info and c_info.get('Num_Documento') == 'ABONO-GLOBAL' and float(c_info.get('Monto_Movimiento') or 0) == 0.0:
                            cursor.execute(
                                "UPDATE cuentas_por_pagar SET Estado = 'Anulada', Saldo_Pendiente = 0.00 WHERE ID_Cuenta = %s AND ID_Empresa = %s",
                                (cid, id_empresa)
                            )
                        else:
                            recalcular_estado_cuenta_pagar(cursor, cid, id_empresa, delta_restaurar=m_f)

                    nuevo_saldo_prov = recalcular_saldo_proveedor(cursor, reg['ID_Proveedor'], id_empresa)
                    msg_exito = (
                        f"Abono global anulado lógicamente por C$ {monto_total_rev:,.2f} ({len(filas_lote)} aplicación(es)). "
                        f"Saldo pendiente actual de {reg.get('Proveedor_Nombre') or 'Proveedor'}: C$ {nuevo_saldo_prov:,.2f}."
                    )

        try:
            registrar_bitacora(
                id_usuario=id_usuario,
                modulo="COMPRAS-ANULAR-PAGO-CXP",
                accion=f"ANULACIÓN PAGO CXP ({tipo.upper()}) #{id_pago} | {msg_exito} | Motivo: {motivo[:150]}",
            )
        except Exception:
            logger.warning("No se pudo registrar bitácora detallada de anulación de pago #%s", id_pago)

        return jsonify({
            'success': True,
            'message': msg_exito,
            'nuevo_saldo_proveedor': nuevo_saldo_prov,
        })

    except CruceValidationError as ve:
        return jsonify({'success': False, 'error': str(ve)}), 400
    except Exception:
        logger.exception("Error al anular pago de cuenta por pagar")
        return jsonify({'success': False, 'error': 'Ocurrió un error interno al anular el pago.'}), 500
