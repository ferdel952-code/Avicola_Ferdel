# -*- coding: utf-8 -*-
import logging
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from flask import json, render_template, redirect, session, url_for, request, flash, jsonify
from flask_login import current_user, login_required
from datetime import date, datetime, time, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required, admin_or_bodega_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp
from ..utils import get_empresa_id

logger = logging.getLogger(__name__)


def _normalizar_texto_metodo(text):
    texto = (text or '').upper().strip()
    return ''.join(
        c for c in unicodedata.normalize('NFD', texto)
        if unicodedata.category(c) != 'Mn'
    )


def _es_metodo_efectivo(nombre_metodo):
    norm = _normalizar_texto_metodo(nombre_metodo)
    return (
        norm in ('EFECTIVO', 'CASH', 'CONTADO', 'EFECTIVO/CONTADO', 'EFECTIVO CORDOBAS', 'EFECTIVO DOLARES')
        or 'EFECTIVO' in norm
        or 'CASH' in norm
    )


@admin_bp.route('/admin/ventas/cxcobrar/cuentas-por-cobrar')
@admin_required
@bitacora_decorator("CUENTAS-POR-COBRAR")
def admin_cuentascobrar():
    try:
        id_empresa = get_empresa_id()
        # Obtener parámetro de filtro
        filtro_estado = request.args.get('estado', 'pendientes')
        
        # Definir hoy al principio
        hoy = datetime.now().date()
        
        with get_db_cursor(commit=False) as cursor:
            # Construir la consulta base con ambos tipos de documentos
            query = """
                SELECT 
                    c.ID_Movimiento,
                    c.Fecha,
                    cl.Nombre as NombreCliente,
                    cl.Telefono as TelefonoCliente,
                    c.Observacion,
                    c.Fecha_Vencimiento,
                    c.Monto_Movimiento,
                    c.Saldo_Pendiente,
                    c.ID_Factura,
                    c.ID_FacturaRuta,
                    -- Número de documento según el tipo
                    CASE 
                        WHEN c.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(f.ID_Factura, 5, '0'))
                        WHEN c.ID_FacturaRuta IS NOT NULL THEN CONCAT('RUTA-', LPAD(fr.ID_FacturaRuta, 5, '0'))
                        WHEN c.Num_Documento IS NOT NULL AND c.Num_Documento != '' THEN c.Num_Documento
                        ELSE 'S/D'
                    END as NumeroDocumento,
                    -- Tipo de documento
                    CASE 
                        WHEN c.ID_Factura IS NOT NULL THEN 'Factura'
                        WHEN c.ID_FacturaRuta IS NOT NULL THEN 'Factura Ruta'
                        WHEN c.Num_Documento LIKE 'SALDO-%' THEN 'Saldo Manual'
                        ELSE 'Saldo / Ajuste'
                    END as TipoDocumento,
                    e.Nombre_Empresa,
                    c.Estado as EstadoDB,
                    -- Calcular estado actual basado en saldo y fecha
                    CASE 
                        WHEN c.Saldo_Pendiente = 0 THEN 'Pagado'
                        WHEN c.Fecha_Vencimiento < CURDATE() AND c.Saldo_Pendiente > 0 THEN 'Vencido'
                        WHEN c.Saldo_Pendiente > 0 THEN 'Pendiente'
                        ELSE 'Desconocido'
                    END as EstadoCalculado,
                    DATEDIFF(CURDATE(), c.Fecha_Vencimiento) as DiasVencido,
                    DATEDIFF(c.Fecha_Vencimiento, CURDATE()) as DiasRestantes,
                    -- Información adicional de factura de ruta
                    fr.Credito_Contado,
                    fr.Observacion as ObservacionRuta,
                    fr.Saldo_Anterior_Cliente
                FROM cuentas_por_cobrar c
                LEFT JOIN clientes cl ON c.ID_Cliente = cl.ID_Cliente
                LEFT JOIN facturacion f ON c.ID_Factura = f.ID_Factura
                LEFT JOIN facturacion_ruta fr ON c.ID_FacturaRuta = fr.ID_FacturaRuta
                LEFT JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.Estado != 'Anulada'  -- Excluir anuladas siempre
                  AND c.ID_Empresa = %s
            """
            
            params = [id_empresa]
            
            # === OBTENER TOTALES GLOBALES ===
            cursor.execute("""
                SELECT 
                    SUM(CASE WHEN Saldo_Pendiente = 0 THEN 1 ELSE 0 END) as total_pagadas,
                    SUM(CASE WHEN Saldo_Pendiente > 0 AND Fecha_Vencimiento < CURDATE() THEN 1 ELSE 0 END) as total_vencidas,
                    SUM(CASE WHEN Saldo_Pendiente > 0 AND (Fecha_Vencimiento >= CURDATE() OR Fecha_Vencimiento IS NULL) AND Estado != 'Pagada' THEN 1 ELSE 0 END) as total_pendientes
                FROM cuentas_por_cobrar
                WHERE Estado != 'Anulada'
                  AND ID_Empresa = %s
            """, (id_empresa,))
            stats = cursor.fetchone()
            global_pagadas = int(stats['total_pagadas'] or 0)
            global_vencidas = int(stats['total_vencidas'] or 0)
            global_pendientes = int(stats['total_pendientes'] or 0)
            
            # Aplicar filtros según el parámetro
            if filtro_estado == 'pagados':
                query += " AND c.Saldo_Pendiente = 0"
            elif filtro_estado in ('vencidos', 'vencidas'):
                filtro_estado = 'vencidos'
                query += " AND c.Fecha_Vencimiento < CURDATE() AND c.Saldo_Pendiente > 0"
            elif filtro_estado == 'pendientes':
                query += " AND c.Saldo_Pendiente > 0 AND c.Estado != 'Pagada'"
            # 'todos' no necesita filtro adicional
            
            # Ordenar según el filtro
            if filtro_estado == 'pendientes':
                query += """
                    ORDER BY 
                        CASE 
                            WHEN c.Fecha_Vencimiento >= CURDATE() THEN 1  -- Pendientes normales
                            WHEN c.Fecha_Vencimiento < CURDATE() THEN 2   -- Vencidas
                            ELSE 3
                        END,
                        c.Fecha_Vencimiento ASC,
                        c.Fecha DESC
                """
            elif filtro_estado == 'vencidos':
                query += """
                    ORDER BY 
                        c.Fecha_Vencimiento ASC,
                        DATEDIFF(CURDATE(), c.Fecha_Vencimiento) DESC
                """
            elif filtro_estado == 'pagados':
                query += """
                    ORDER BY 
                        c.Fecha DESC,
                        c.ID_Movimiento DESC
                """
            else:  # 'todos'
                query += """
                    ORDER BY 
                        CASE 
                            WHEN c.Saldo_Pendiente > 0 AND c.Fecha_Vencimiento >= CURDATE() THEN 1
                            WHEN c.Saldo_Pendiente > 0 AND c.Fecha_Vencimiento < CURDATE() THEN 2
                            WHEN c.Saldo_Pendiente = 0 THEN 3
                            ELSE 4
                        END,
                        c.Fecha_Vencimiento ASC,
                        c.Fecha DESC
                """
            
            cursor.execute(query, params)
            cuentas = cursor.fetchall()
            
            # Calcular totales del filtro usando TODAS las cuentas filtradas
            total_pendiente = sum(cuenta['Monto_Movimiento'] for cuenta in cuentas)
            total_saldo = sum(cuenta['Saldo_Pendiente'] for cuenta in cuentas)
            
            # Las estadísticas se obtuvieron al inicio con una consulta global.
            
            # Obtener clientes con saldo pendiente
            cursor.execute("""
                SELECT 
                    c.ID_Cliente, 
                    c.Nombre, 
                    SUM(cc.Saldo_Pendiente) as Saldo_Total 
                FROM clientes c
                JOIN cuentas_por_cobrar cc ON c.ID_Cliente = cc.ID_Cliente
                WHERE cc.Saldo_Pendiente > 0 
                  AND cc.Estado IN ('Pendiente', 'Vencida')
                  AND c.ID_Empresa = %s
                  AND cc.ID_Empresa = %s
                GROUP BY c.ID_Cliente, c.Nombre
                ORDER BY c.Nombre
            """, (id_empresa, id_empresa))
            clientes_pendientes = cursor.fetchall()
            
            return render_template('admin/ventas/cxcobrar/cuentas_cobrar.html',
                                 cuentas=cuentas,
                                 total_pendiente=total_pendiente,
                                 total_saldo=total_saldo,
                                 hoy=hoy,
                                 filtro_actual=filtro_estado,
                                 total_pagadas=global_pagadas,
                                 total_vencidas=global_vencidas,
                                 total_pendientes=global_pendientes,
                                 clientes_pendientes=clientes_pendientes)
    except Exception:
        logger.exception("Error al cargar cuentas por cobrar")
        flash("Error interno al cargar cuentas por cobrar", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/ventas/cxcobrar/registrar-pago/<int:id_movimiento>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("REGISTRAR-PAGO-CXC")
def admin_registrar_pago(id_movimiento):
    id_empresa = get_empresa_id()
    if request.method == 'POST':
        try:
            # Convertir el monto del formulario a Decimal
            monto_pago_str = (request.form.get('monto') or '').strip()
            try:
                monto_pago = Decimal(monto_pago_str)
            except (InvalidOperation, ValueError):
                flash("Error: El monto ingresado no es válido", "danger")
                return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
            
            id_metodo_pago = request.form.get('metodo_pago')
            comentarios = request.form.get('comentarios', '')
            detalles_metodo = request.form.get('detalles_metodo', '')
            
            if not id_metodo_pago:
                flash("Método de pago no válido", "danger")
                return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
            
            with get_db_cursor(commit=True) as cursor:
                # Obtener el nombre del método de pago desde BD para validaciones
                cursor.execute("SELECT Nombre FROM metodos_pago WHERE ID_MetodoPago = %s", (id_metodo_pago,))
                metodo_row = cursor.fetchone()
                if not metodo_row:
                    flash("Método de pago no válido", "danger")
                    return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                
                metodo_pago_nombre = metodo_row['Nombre']
                metodo_normalizado = _normalizar_texto_metodo(metodo_pago_nombre)
                es_efectivo = _es_metodo_efectivo(metodo_pago_nombre)
                
                # Validar detalles según el método de pago
                if es_efectivo:
                    if detalles_metodo:
                        try:
                            recibido_match = re.search(r'recibido:\s*([\d,]+(?:\.\d+)?)', detalles_metodo.lower())
                            if recibido_match:
                                recibido_str = recibido_match.group(1).replace(',', '')
                                recibido = Decimal(recibido_str)
                                if recibido < monto_pago:
                                    flash("La cantidad recibida no puede ser menor al monto del pago", "danger")
                                    return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                        except Exception:
                            logger.warning("No se pudo parsear detalles de efectivo en pago CxC %s", id_movimiento)
                elif metodo_normalizado in ['TRANSFERENCIA', 'DEPOSITO', 'TRANSFERENCIA BANCARIA', 'DEPOSITO BANCARIO', 'TRANSFERENCIA/DEPOSITO']:
                    if not detalles_metodo.strip():
                        flash("Para pagos por transferencia/depósito debe proporcionar el número de transacción o referencia", "danger")
                        return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                elif metodo_normalizado in ['CHEQUE', 'CHEQUES']:
                    if not detalles_metodo.strip():
                        flash("Para pagos con cheque debe proporcionar los detalles del cheque (número, banco, etc.)", "danger")
                        return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                elif 'TARJETA' in metodo_normalizado or metodo_normalizado in ['CREDITO', 'DEBITO', 'VISA', 'MASTERCARD']:
                    if not detalles_metodo.strip():
                        flash("Para pagos con tarjeta debe proporcionar los detalles de la transacción (autorización, últimos dígitos, etc.)", "danger")
                        return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))

                # Bloquear cuenta por cobrar perteneciente a la empresa
                cursor.execute("""
                    SELECT c.Saldo_Pendiente, c.ID_Cliente, c.Monto_Movimiento, 
                           c.Fecha_Vencimiento, c.Num_Documento,
                           c.ID_Factura, c.Estado
                    FROM cuentas_por_cobrar c
                    WHERE c.ID_Movimiento = %s AND c.ID_Empresa = %s
                    FOR UPDATE
                """, (id_movimiento, id_empresa))
                resultado = cursor.fetchone()
                
                if not resultado:
                    flash("Cuenta por cobrar no encontrada", "danger")
                    return redirect(url_for('admin.admin_cuentascobrar'))
                
                if resultado['Estado'] == 'Pagada':
                    flash("Esta cuenta ya ha sido pagada completamente", "warning")
                    return redirect(url_for('admin.admin_detalle_cuentacobrar', id_movimiento=id_movimiento))
                
                if resultado['Estado'] == 'Anulada':
                    flash("No se puede registrar pago en una cuenta anulada", "danger")
                    return redirect(url_for('admin.admin_detalle_cuentacobrar', id_movimiento=id_movimiento))
                
                # Bloquear fila del cliente
                id_cliente = resultado['ID_Cliente']
                cursor.execute("""
                    SELECT ID_Cliente, Nombre, Saldo_Pendiente_Total
                    FROM clientes
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_cliente, id_empresa))
                cliente_data = cursor.fetchone()
                nombre_cliente = cliente_data['Nombre'] if cliente_data else f'Cliente ID: {id_cliente}'
                
                saldo_actual = Decimal(str(resultado['Saldo_Pendiente'] or 0))
                
                if monto_pago <= Decimal('0'):
                    flash("El monto del pago debe ser mayor a cero", "danger")
                    return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                
                if monto_pago > saldo_actual:
                    flash(f"El monto del pago (C${monto_pago:,.2f}) no puede ser mayor al saldo pendiente (C${saldo_actual:,.2f})", "danger")
                    return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
                
                # Registrar pago
                cursor.execute("""
                    INSERT INTO pagos_cuentascobrar 
                    (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, Detalles_Metodo, ID_Usuario_Creacion)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (
                    id_movimiento,
                    float(monto_pago),
                    id_metodo_pago,
                    comentarios,
                    detalles_metodo,
                    current_user.id
                ))
                
                id_pago = cursor.lastrowid
                
                # Calcular nuevo saldo y estado
                nuevo_saldo = saldo_actual - monto_pago
                fecha_vencimiento = resultado.get('Fecha_Vencimiento')
                if isinstance(fecha_vencimiento, datetime):
                    fecha_vencimiento = fecha_vencimiento.date()
                hoy = date.today()
                
                if nuevo_saldo <= Decimal('0.01'):
                    nuevo_saldo = Decimal('0')
                    nuevo_estado = "Pagada"
                elif fecha_vencimiento and fecha_vencimiento < hoy:
                    nuevo_estado = "Vencida"
                else:
                    nuevo_estado = "Pendiente"
                
                cursor.execute("""
                    UPDATE cuentas_por_cobrar 
                    SET Saldo_Pendiente = %s,
                        Estado = %s
                    WHERE ID_Movimiento = %s AND ID_Empresa = %s
                """, (float(nuevo_saldo), nuevo_estado, id_movimiento, id_empresa))
                
                # Recalcular y sincronizar saldo pendiente consolidado del cliente desde CxC
                if cliente_data:
                    cursor.execute("""
                        SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS saldo_real
                        FROM cuentas_por_cobrar
                        WHERE ID_Cliente = %s
                          AND ID_Empresa = %s
                          AND Estado IN ('Pendiente', 'Vencida')
                    """, (id_cliente, id_empresa))
                    saldo_real_row = cursor.fetchone()
                    nuevo_saldo_cliente = Decimal(str(saldo_real_row['saldo_real'] if saldo_real_row else 0))
                    
                    cursor.execute("""
                        UPDATE clientes 
                        SET Saldo_Pendiente_Total = %s,
                            Fecha_Ultimo_Pago = NOW()
                        WHERE ID_Cliente = %s AND ID_Empresa = %s
                    """, (float(nuevo_saldo_cliente), id_cliente, id_empresa))
                    
                    if nuevo_saldo_cliente == Decimal('0'):
                        flash(f"🎉 ¡Excelente! El cliente {nombre_cliente} ha cancelado TODAS sus deudas pendientes.", "success")
                
                # Verificar si el método de pago es EFECTIVO y registrar en caja
                if es_efectivo:
                    num_documento = resultado['Num_Documento'] if resultado['Num_Documento'] else f'CXC-{id_movimiento:05d}'
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto, 
                            ID_Pagos_cxc, ID_Usuario, Estado, Referencia_Documento
                        )
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO', %s)
                    """, (
                        f'Pago CxC - {nombre_cliente} - Documento: {num_documento} - {comentarios if comentarios else "Pago registrado"}',
                        float(monto_pago),
                        id_pago,
                        current_user.id,
                        f'PAGO-CXC-{id_pago:05d}'
                    ))
                
                if detalles_metodo.strip():
                    cursor.execute("""
                        UPDATE pagos_cuentascobrar 
                        SET Comentarios = CONCAT(COALESCE(Comentarios, ''), 
                            CASE WHEN COALESCE(Comentarios, '') != '' THEN ' | ' ELSE '' END,
                            'Detalles: ', %s)
                        WHERE ID_Pago = %s
                    """, (detalles_metodo[:200], id_pago))
                
                if nuevo_estado == "Pagada":
                    flash(f"✅ PAGO COMPLETO REGISTRADO. La cuenta ha sido marcada como PAGADA. Monto: C${float(monto_pago):,.2f}", "success")
                    if detalles_metodo:
                        flash(f"📝 Detalles del pago: {detalles_metodo}", "info")
                else:
                    flash(f"✅ Pago de C${float(monto_pago):,.2f} registrado exitosamente. Saldo restante de esta cuenta: C${float(nuevo_saldo):,.2f} - Estado: {nuevo_estado}", "success")
                    if detalles_metodo:
                        flash(f"📝 Detalles del pago: {detalles_metodo}", "info")
                    
                return redirect(url_for('admin.admin_pago_recibo', id_pago=id_pago, autoPrint=1))
                
        except Exception:
            logger.exception("Error al registrar pago para CxC %s", id_movimiento)
            flash("Error interno al registrar pago", "danger")
            return redirect(url_for('admin.admin_registrar_pago', id_movimiento=id_movimiento))
    
    # GET: Cargar datos para el formulario
    try:
        with get_db_cursor(commit=False) as cursor:
            # Datos de la cuenta con estado calculado
            cursor.execute("""
                SELECT 
                    c.*, 
                    cl.Nombre as NombreCliente,
                    cl.Telefono as TelefonoCliente,
                    cl.Direccion as DireccionCliente,
                    cl.RUC_CEDULA,
                    cl.Saldo_Pendiente_Total as Saldo_Total_Cliente,
                    e.Nombre_Empresa
                FROM cuentas_por_cobrar c
                LEFT JOIN clientes cl ON c.ID_Cliente = cl.ID_Cliente
                LEFT JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE c.ID_Movimiento = %s AND c.ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            cuenta = cursor.fetchone()
            
            if not cuenta:
                flash("Cuenta por cobrar no encontrada", "danger")
                return redirect(url_for('admin.admin_cuentascobrar'))
            
            if cuenta['Estado'] == 'Pagada' and cuenta['Saldo_Pendiente'] == 0:
                flash("⚠️ Esta cuenta ya está completamente pagada", "warning")
                return redirect(url_for('admin.admin_detalle_cuentacobrar', id_movimiento=id_movimiento))
            
            if cuenta['Estado'] == 'Anulada':
                flash("⚠️ Esta cuenta está anulada, no se pueden registrar pagos", "warning")
                return redirect(url_for('admin.admin_detalle_cuentacobrar', id_movimiento=id_movimiento))
            
            if cuenta['Saldo_Pendiente']:
                cuenta['Saldo_Pendiente'] = float(cuenta['Saldo_Pendiente'])
            if cuenta['Monto_Movimiento']:
                cuenta['Monto_Movimiento'] = float(cuenta['Monto_Movimiento'])
            if cuenta.get('Saldo_Total_Cliente'):
                cuenta['Saldo_Total_Cliente'] = float(cuenta['Saldo_Total_Cliente'])
            
            cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY Nombre")
            metodos_pago = cursor.fetchall()
            
            today = datetime.now().date()
            
            return render_template('admin/ventas/cxcobrar/registrar_pago.html',
                                 cuenta=cuenta, 
                                 metodos_pago=metodos_pago,
                                 today=today)
                                 
    except Exception:
        logger.exception("Error al cargar formulario de pago para CxC %s", id_movimiento)
        flash("Error interno al cargar formulario de pago", "danger")
        return redirect(url_for('admin.admin_cuentascobrar'))


@admin_bp.route('/admin/ventas/cxcobrar/detalle/<int:id_movimiento>')
@admin_required
@bitacora_decorator("DETALLE-CUENTA-COBRAR")
def admin_detalle_cuentacobrar(id_movimiento):
    try:
        id_empresa = get_empresa_id()
        with get_db_cursor(commit=False) as cursor:
            # CONSULTA PRINCIPAL - TRAER FECHAS SIN FORMATEAR
            cursor.execute("""
                SELECT 
                    c.ID_Movimiento,
                    c.Fecha,  -- Fecha sin formatear
                    c.ID_Cliente,
                    c.Num_Documento,
                    c.Observacion,
                    c.Fecha_Vencimiento,  -- Fecha sin formatear
                    c.Tipo_Movimiento,
                    c.Monto_Movimiento,
                    c.ID_Empresa,
                    COALESCE(c.Saldo_Pendiente, 0) as Saldo_Pendiente,
                    c.ID_Factura,
                    c.ID_Usuario_Creacion,
                    COALESCE(cl.Nombre, 'Cliente no encontrado') as NombreCliente,
                    COALESCE(cl.RUC_CEDULA, 'N/A') as CedulaCliente,
                    COALESCE(cl.Telefono, 'N/A') as TelefonoCliente,
                    COALESCE(cl.Direccion, 'N/A') as DireccionCliente,
                    COALESCE(e.Nombre_Empresa, 'N/A') as Nombre_Empresa,
                    CASE 
                        WHEN f.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(f.ID_Factura, 5, '0'))
                        WHEN c.Num_Documento IS NOT NULL AND c.Num_Documento != '' THEN c.Num_Documento
                        ELSE 'N/A'
                    END as NumeroFactura,
                    f.Fecha as Fecha_Factura,  -- Fecha sin formatear
                    COALESCE(u.NombreUsuario, 'N/A') as UsuarioCreacion,
                    -- Estado de la cuenta
                    CASE 
                        WHEN COALESCE(c.Saldo_Pendiente, 0) = 0 THEN 'Cancelado'
                        WHEN c.Fecha_Vencimiento < CURDATE() AND COALESCE(c.Saldo_Pendiente, 0) > 0 THEN 'Vencido'
                        ELSE 'Pendiente'
                    END as Estado,
                    -- Días vencidos
                    CASE 
                        WHEN c.Fecha_Vencimiento IS NOT NULL 
                             AND c.Fecha_Vencimiento < CURDATE() 
                             AND COALESCE(c.Saldo_Pendiente, 0) > 0 
                        THEN DATEDIFF(CURDATE(), c.Fecha_Vencimiento)
                        ELSE 0
                    END as DiasVencido
                FROM cuentas_por_cobrar c
                LEFT JOIN clientes cl ON c.ID_Cliente = cl.ID_Cliente
                LEFT JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                LEFT JOIN facturacion f ON c.ID_Factura = f.ID_Factura
                LEFT JOIN usuarios u ON c.ID_Usuario_Creacion = u.ID_Usuario
                WHERE c.ID_Movimiento = %s AND c.ID_Empresa = %s
            """, (id_movimiento, id_empresa))
            
            cuenta_raw = cursor.fetchone()
            
            if not cuenta_raw:
                flash("Error: Cuenta por cobrar no encontrada", "danger")
                return redirect(url_for('admin.admin_cuentascobrar'))
            
            # FUNCIÓN PARA FORMATEAR FECHAS EN PYTHON (MÁS CONFIABLE)
            def formatear_fecha(fecha_input):
                if fecha_input is None:
                    return 'No especificada'
                
                try:
                    # Si es datetime de MySQL
                    if hasattr(fecha_input, 'strftime'):
                        return fecha_input.strftime('%d/%m/%Y')
                    
                    # Si es string
                    if isinstance(fecha_input, str):
                        # Intentar diferentes formatos
                        formatos = ['%Y-%m-%d', '%Y-%m-%d %H:%M:%S', '%d/%m/%Y', '%m/%d/%Y']
                        for formato in formatos:
                            try:
                                dt = datetime.strptime(fecha_input, formato)
                                return dt.strftime('%d/%m/%Y')
                            except ValueError:
                                continue
                    
                    # Si no se pudo formatear, devolver como string
                    return str(fecha_input)
                except Exception as e:
                    print(f"Error formateando fecha {fecha_input}: {e}")
                    return 'Formato inválido'
            
            # FUNCIÓN PARA FORMATEAR FECHAS EN FORMATO ISO (YYYY-MM-DD) PARA FORMULARIOS
            def formatear_fecha_iso(fecha_input):
                if fecha_input is None:
                    return ''
                
                try:
                    # Si es datetime de MySQL
                    if hasattr(fecha_input, 'strftime'):
                        return fecha_input.strftime('%Y-%m-%d')
                    
                    # Si es string
                    if isinstance(fecha_input, str):
                        # Intentar diferentes formatos
                        formatos = ['%Y-%m-%d', '%Y-%m-%d %H:%M:%S', '%d/%m/%Y', '%m/%d/%Y']
                        for formato in formatos:
                            try:
                                dt = datetime.strptime(fecha_input, formato)
                                return dt.strftime('%Y-%m-%d')
                            except ValueError:
                                continue
                    
                    # Si no se pudo formatear, devolver vacío
                    return ''
                except Exception as e:
                    print(f"Error formateando fecha ISO {fecha_input}: {e}")
                    return ''
            
            # CONVERTIR A DICCIONARIO Y AGREGAR FECHAS FORMATEADAS
            cuenta = dict(cuenta_raw)
            
            # Agregar campos formateados para display
            cuenta['Fecha_Formateada'] = formatear_fecha(cuenta['Fecha'])
            cuenta['Fecha_Vencimiento_Formateada'] = formatear_fecha(cuenta['Fecha_Vencimiento'])
            cuenta['FechaFactura_Formateada'] = formatear_fecha(cuenta['Fecha_Factura'])
            
            # Agregar campos ISO para formularios HTML (type="date")
            cuenta['Fecha_ISO'] = formatear_fecha_iso(cuenta['Fecha'])
            cuenta['Fecha_Vencimiento_ISO'] = formatear_fecha_iso(cuenta['Fecha_Vencimiento'])
            cuenta['FechaFactura_ISO'] = formatear_fecha_iso(cuenta['Fecha_Factura'])
            
            # DEBUG: Verificar datos
            
            # ==================================================
            # HISTORIAL UNIFICADO (PAGOS + ABONOS)
            # ==================================================
            cursor.execute("""
                SELECT 
                    'pago' as tipo_registro,
                    'pago' as origen_abono,
                    p.ID_Pago as id_registro,
                    p.ID_Movimiento,
                    p.Monto,
                    p.ID_MetodoPago,
                    p.Comentarios as Descripcion,
                    p.Detalles_Metodo,
                    p.ID_Usuario_Creacion,
                    p.Fecha,
                    COALESCE(mp.Nombre, 'Método no disponible') as MetodoPago,
                    COALESCE(u.NombreUsuario, 'Usuario no disponible') as UsuarioRegistro,
                    NULL as Saldo_Anterior,
                    NULL as Saldo_Nuevo,
                    NULL as ID_Movimiento_Caja,
                    NULL as ID_Asignacion,
                    NULL as ID_Cliente_Abono
                FROM pagos_cuentascobrar p
                LEFT JOIN metodos_pago mp ON p.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
                WHERE p.ID_Movimiento = %s
                
                UNION ALL
                
                SELECT 
                    'abono' as tipo_registro,
                    'abono_ruta' as origen_abono,
                    a.ID_Detalle as id_registro,
                    a.ID_CuentaCobrar as ID_Movimiento,
                    a.Monto_Aplicado as Monto,
                    NULL as ID_MetodoPago,
                    CONCAT('Abono registrado en caja/ruta. ID Mov Caja: ', COALESCE(a.ID_Movimiento_Caja, 0)) as Descripcion,
                    NULL as Detalles_Metodo,
                    a.ID_Usuario as ID_Usuario_Creacion,
                    a.Fecha,
                    'Abono en ruta' as MetodoPago,
                    COALESCE(u2.NombreUsuario, 'Usuario no disponible') as UsuarioRegistro,
                    a.Saldo_Anterior,
                    a.Saldo_Nuevo,
                    a.ID_Movimiento_Caja,
                    a.ID_Asignacion,
                    a.ID_Cliente
                FROM abonos_detalle a
                LEFT JOIN usuarios u2 ON a.ID_Usuario = u2.ID_Usuario
                WHERE a.ID_CuentaCobrar = %s
                
                UNION ALL
                
                SELECT 
                    'abono' as tipo_registro,
                    'abono_admin' as origen_abono,
                    ag.ID_Detalle as id_registro,
                    ag.ID_CuentaCobrar as ID_Movimiento,
                    ag.Monto_Aplicado as Monto,
                    ag.ID_MetodoPago,
                    CONCAT('Abono global admin. Mov Caja: ', COALESCE(ag.caja_movimientos, 'SIN CAJA')) as Descripcion,
                    NULL as Detalles_Metodo,
                    ag.ID_Usuario as ID_Usuario_Creacion,
                    ag.Fecha,
                    COALESCE(mp3.Nombre, 'Abono Admin') as MetodoPago,
                    COALESCE(u3.NombreUsuario, 'Usuario no disponible') as UsuarioRegistro,
                    ag.Saldo_Anterior,
                    ag.Saldo_Nuevo,
                    NULL as ID_Movimiento_Caja,
                    NULL as ID_Asignacion,
                    ag.ID_Cliente
                FROM abonos_general ag
                LEFT JOIN usuarios u3 ON ag.ID_Usuario = u3.ID_Usuario
                LEFT JOIN metodos_pago mp3 ON ag.ID_MetodoPago = mp3.ID_MetodoPago
                WHERE ag.ID_CuentaCobrar = %s
                
                ORDER BY Fecha DESC
            """, (id_movimiento, id_movimiento, id_movimiento))
            
            historial_raw = cursor.fetchall()
            
            # FORMATEAR FECHAS Y PROCESAR HISTORIAL UNIFICADO
            historial = []
            for registro in historial_raw:
                registro_dict = dict(registro)
                fecha_reg = registro_dict['Fecha']
                
                # Formatear fecha
                if fecha_reg:
                    if hasattr(fecha_reg, 'strftime'):
                        registro_dict['FechaFormateada'] = fecha_reg.strftime('%d/%m/%Y %H:%M')
                        registro_dict['FechaSolo'] = fecha_reg.strftime('%d/%m/%Y')
                    else:
                        registro_dict['FechaFormateada'] = formatear_fecha(fecha_reg) + ' 00:00'
                        registro_dict['FechaSolo'] = formatear_fecha(fecha_reg)
                else:
                    registro_dict['FechaFormateada'] = 'Fecha no disponible'
                    registro_dict['FechaSolo'] = 'N/A'
                
                # Configurar tipo de registro para mostrar en template
                if registro_dict['tipo_registro'] == 'abono':
                    if registro_dict.get('origen_abono') == 'abono_admin':
                        registro_dict['TipoDisplay'] = '💵 Abono administrativo'
                    else:
                        registro_dict['TipoDisplay'] = '💵 Abono en ruta'
                    registro_dict['MontoFormateado'] = f"{float(registro_dict['Monto']):,.2f}"
                    registro_dict['Icono'] = 'bi-cash-stack'
                    registro_dict['ColorBadge'] = 'success'
                else:
                    registro_dict['TipoDisplay'] = '💰 Pago registrado'
                    registro_dict['MontoFormateado'] = f"{float(registro_dict['Monto']):,.2f}"
                    registro_dict['Icono'] = 'bi-credit-card'
                    registro_dict['ColorBadge'] = 'primary'
                
                historial.append(registro_dict)
            
            # ==================================================
            # CÁLCULOS FINANCIEROS CON DATOS UNIFICADOS
            # ==================================================
            monto_movimiento = Decimal(str(cuenta['Monto_Movimiento'])) if cuenta['Monto_Movimiento'] else Decimal('0')
            saldo_pendiente = Decimal(str(cuenta['Saldo_Pendiente'])) if cuenta['Saldo_Pendiente'] else Decimal('0')
            
            # Sumar tanto pagos como abonos
            total_pagado = sum(Decimal(str(reg['Monto'])) for reg in historial) if historial else Decimal('0')
            
            # Validar consistencia
            saldo_teorico = monto_movimiento - total_pagado
            diferencia = abs(saldo_pendiente - saldo_teorico)
            tiene_inconsistencia = diferencia > Decimal('0.01')
            
            # Calcular estadísticas
            total_abonado = monto_movimiento - saldo_pendiente
            porcentaje_pagado = (total_abonado / monto_movimiento * 100) if monto_movimiento > 0 else 0
            
            # Obtener primer y último pago/abono
            primer_registro = historial[-1] if historial and len(historial) > 0 else None
            ultimo_registro = historial[0] if historial and len(historial) > 0 else None
            
            # Separar pagos y abonos para estadísticas específicas (opcional)
            solo_pagos = [reg for reg in historial if reg['tipo_registro'] == 'pago']
            solo_abonos = [reg for reg in historial if reg['tipo_registro'] == 'abono']
            
            total_pagos = sum(Decimal(str(reg['Monto'])) for reg in solo_pagos) if solo_pagos else Decimal('0')
            total_abonos = sum(Decimal(str(reg['Monto'])) for reg in solo_abonos) if solo_abonos else Decimal('0')
            
            # Preparar datos para template
            datos_template = {
                'cuenta': cuenta,
                'historial': historial,  # NUEVO: historial unificado
                'pagos': solo_pagos,  # Mantenido por compatibilidad
                'abonos': solo_abonos,  # NUEVO: solo abonos
                'total_pagado': float(total_pagado),
                'total_abonado': float(total_abonado),
                'total_pagos': float(total_pagos),
                'total_abonos': float(total_abonos),
                'porcentaje_pagado': round(float(porcentaje_pagado), 2),
                'tiene_inconsistencia': tiene_inconsistencia,
                'diferencia': float(diferencia),
                'primer_registro': primer_registro,
                'ultimo_registro': ultimo_registro,
                'primer_pago': primer_registro if primer_registro and primer_registro['tipo_registro'] == 'pago' else None,
                'ultimo_pago': ultimo_registro if ultimo_registro and ultimo_registro['tipo_registro'] == 'pago' else None,
                'monto_movimiento_formateado': float(monto_movimiento),
                'saldo_pendiente_formateado': float(saldo_pendiente),
                'saldo_teorico': float(saldo_teorico),
                'cantidad_pagos': len(solo_pagos),
                'cantidad_abonos': len(solo_abonos),
                'cantidad_total_movimientos': len(historial)
            }
            
            return render_template('admin/ventas/cxcobrar/detalle_cuenta.html', **datos_template)
                                 
    except Exception:
        logger.exception("Error al cargar detalle de cuenta por cobrar %s", id_movimiento)
        flash("Error interno al cargar detalle de cuenta", "danger")
        return redirect(url_for('admin.admin_cuentascobrar'))


@admin_bp.route('/api/facturas_pendientes_cliente/<int:id_cliente>', methods=['GET'])
@admin_or_bodega_required
def api_facturas_pendientes_cliente(id_cliente):
    """API para obtener las facturas pendientes de un cliente"""
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    cxc.Num_Documento as documento,
                    DATE_FORMAT(cxc.Fecha, '%d/%m/%Y') as fecha,
                    DATE_FORMAT(cxc.Fecha_Vencimiento, '%d/%m/%Y') as vencimiento,
                    cxc.Monto_Movimiento as monto_original,
                    cxc.Saldo_Pendiente as saldo,
                    DATEDIFF(CURDATE(), cxc.Fecha_Vencimiento) as dias_vencido
                FROM cuentas_por_cobrar cxc
                INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                WHERE cxc.ID_Cliente = %s 
                AND c.ID_Empresa = %s
                AND cxc.ID_Empresa = %s
                AND cxc.Estado IN ('Pendiente', 'Vencida')
                AND cxc.Saldo_Pendiente > 0.01
                ORDER BY cxc.Fecha_Vencimiento ASC, cxc.Fecha ASC
            """, (id_cliente, id_empresa, id_empresa))
            
            facturas = cursor.fetchall()
            
            facturas_list = []
            for f in facturas:
                facturas_list.append({
                    'documento': f['documento'],
                    'fecha': f['fecha'],
                    'vencimiento': f['vencimiento'],
                    'monto_original': float(f['monto_original']),
                    'saldo': float(f['saldo']),
                    'dias_vencido': f['dias_vencido'] if f['dias_vencido'] else 0
                })
            
            return jsonify({
                'success': True,
                'facturas': facturas_list
            })
            
    except Exception:
        logger.exception("Error obteniendo facturas pendientes del cliente %s", id_cliente)
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500


@admin_bp.route('/api/ventas/productos/cliente/<int:cliente_id>', methods=['GET'])
@admin_or_bodega_required
def api_productos_por_cliente(cliente_id):
    """API para obtener productos visibles para un cliente específico con los 3 tipos de precio"""
    
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            # 1. Obtener tipo y perfil del cliente de la empresa actual
            cursor.execute("""
                SELECT tipo_cliente, perfil_cliente, Nombre 
                FROM clientes 
                WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado = 'ACTIVO'
            """, (cliente_id, id_empresa))
            
            cliente = cursor.fetchone()
            if not cliente:
                return jsonify({'success': False, 'error': 'Cliente no encontrado'}), 404
            
            tipo_cliente = cliente['tipo_cliente']
            perfil_cliente = cliente['perfil_cliente']
            
            # 2. Obtener productos visibles para ese tipo de cliente con los 3 precios
            cursor.execute("""
                SELECT 
                    p.ID_Producto, 
                    p.COD_Producto, 
                    p.Descripcion, 
                    COALESCE(ib.Existencias, 0) as Existencias,
                    p.Precio_Mercado,
                    p.Precio_Mayorista,
                    p.Precio_Ruta,
                    p.ID_Categoria,
                    c.Descripcion as Categoria,
                    um.Descripcion as Unidad_Medida,
                    b.ID_Bodega,
                    b.Nombre as BodegaNombre
                FROM productos p
                INNER JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                INNER JOIN config_visibilidad_categorias cfg 
                    ON c.ID_Categoria = cfg.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                INNER JOIN config_visibilidad_bodegas cfgbod
                    ON b.ID_Bodega = cfgbod.ID_Bodega
                LEFT JOIN unidades_medida um ON p.Unidad_Medida = um.ID_Unidad
                WHERE p.Estado = 'activo' 
                AND cfg.tipo_cliente = %s
                AND cfg.visible = 1
                AND cfgbod.tipo_cliente = %s
                AND cfgbod.visible = 1
                AND p.ID_Empresa = %s
                AND b.ID_Empresa = %s
                AND LOWER(b.Estado) = 'activa'
                AND COALESCE(ib.Existencias, 0) > 0
                ORDER BY c.Descripcion, p.Descripcion, b.Nombre
            """, (tipo_cliente, tipo_cliente, id_empresa, id_empresa))
            
            productos = cursor.fetchall()
            
            # Contar productos por categoría
            cursor.execute("""
                SELECT c.Descripcion as categoria, COUNT(p.ID_Producto) as cantidad
                FROM productos p
                INNER JOIN categorias_producto c ON p.ID_Categoria = c.ID_Categoria
                INNER JOIN config_visibilidad_categorias cfg 
                    ON c.ID_Categoria = cfg.ID_Categoria
                INNER JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto 
                INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                INNER JOIN config_visibilidad_bodegas cfgbod
                    ON b.ID_Bodega = cfgbod.ID_Bodega
                WHERE cfg.tipo_cliente = %s
                  AND cfg.visible = 1
                  AND cfgbod.tipo_cliente = %s
                  AND cfgbod.visible = 1
                  AND p.Estado = 'activo' 
                  AND p.ID_Empresa = %s
                  AND b.ID_Empresa = %s
                  AND LOWER(b.Estado) = 'activa'
                  AND COALESCE(ib.Existencias, 0) > 0
                GROUP BY c.ID_Categoria, c.Descripcion
            """, (tipo_cliente, tipo_cliente, id_empresa, id_empresa))
            
            categorias_count = cursor.fetchall()
            
            productos_con_precio_segun_perfil = []
            for producto in productos:
                producto_dict = dict(producto)
                if perfil_cliente == 'Ruta':
                    precio_aplicado = producto['Precio_Ruta'] or 0
                elif perfil_cliente == 'Mayorista':
                    precio_aplicado = producto['Precio_Mayorista'] or 0
                elif perfil_cliente == 'Mercado':
                    precio_aplicado = producto['Precio_Mercado'] or 0
                else:
                    precio_aplicado = producto['Precio_Mercado'] or 0
                
                producto_dict['Precio_Aplicado'] = float(precio_aplicado)
                producto_dict['Perfil_Aplicado'] = perfil_cliente
                producto_dict['ID_Bodega'] = producto['ID_Bodega']
                producto_dict['BodegaNombre'] = producto['BodegaNombre']
                productos_con_precio_segun_perfil.append(producto_dict)
            
            return jsonify({
                'success': True,
                'tipo_cliente': tipo_cliente,
                'perfil_cliente': perfil_cliente,
                'productos': productos_con_precio_segun_perfil,
                'categorias': categorias_count,
                'total': len(productos)
            })
            
    except Exception:
        logger.exception("Error en API productos por cliente %s", cliente_id)
        return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500


@admin_bp.route('/admin/ventas/cxcobrar/abono', methods=['GET', 'POST'])
@admin_required
def admin_crear_abono():
    """Renderiza y procesa el formulario para crear un registro en abonos_general."""
    id_empresa = get_empresa_id()
    if request.method == 'POST':
        try:
            id_usuario = current_user.id
            id_cliente_raw = request.form.get('id_cliente')
            monto_raw = request.form.get('monto_aplicado')
            id_metodo_pago_raw = request.form.get('id_metodo_pago') or None

            if not id_cliente_raw:
                return jsonify({'success': False, 'error': 'Debe seleccionar un cliente'}), 400
            try:
                id_cliente = int(id_cliente_raw)
                monto_aplicado = Decimal(str(monto_raw))
            except (ValueError, InvalidOperation, TypeError):
                return jsonify({'success': False, 'error': 'Datos numéricos inválidos'}), 400

            if monto_aplicado <= Decimal('0'):
                return jsonify({'success': False, 'error': 'El monto del abono debe ser mayor a 0'}), 400

            if id_metodo_pago_raw is None:
                return jsonify({'success': False, 'error': 'Método de pago requerido'}), 400
            try:
                id_metodo_pago = int(id_metodo_pago_raw)
            except (ValueError, TypeError):
                return jsonify({'success': False, 'error': 'Método de pago no válido'}), 400

            id_movimiento_caja = None
            nuevo_saldo = None
            es_efectivo = False

            with get_db_cursor(commit=True) as cursor:
                cursor.execute("""
                    SELECT ID_MetodoPago, Nombre
                    FROM metodos_pago
                    WHERE ID_MetodoPago = %s
                """, (id_metodo_pago,))
                metodo = cursor.fetchone()

                if not metodo:
                    return jsonify({'success': False, 'error': 'Método de pago no válido'}), 400

                nombre_metodo = metodo['Nombre']
                es_efectivo = _es_metodo_efectivo(nombre_metodo)

                # Bloquear cliente y validar empresa
                cursor.execute("""
                    SELECT ID_Cliente, Nombre, Saldo_Pendiente_Total
                    FROM clientes
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                    FOR UPDATE
                """, (id_cliente, id_empresa))
                cliente_row = cursor.fetchone()
                if not cliente_row:
                    return jsonify({'success': False, 'error': 'Cliente no encontrado'}), 404
                nombre_cliente = cliente_row['Nombre']

                # Bloquear facturas pendientes del cliente
                cursor.execute("""
                    SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente,
                        Fecha_Vencimiento,
                        CASE
                            WHEN Fecha_Vencimiento < CURDATE() THEN 1
                            ELSE 2
                        END as Prioridad
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s
                        AND ID_Empresa = %s
                        AND Estado IN ('Pendiente', 'Vencida')
                        AND Saldo_Pendiente > 0
                    ORDER BY Prioridad ASC, Fecha_Vencimiento ASC, ID_Movimiento ASC
                    FOR UPDATE
                """, (id_cliente, id_empresa))

                facturas = list(cursor.fetchall())
                saldo_cxc_real = sum(
                    (Decimal(str(f['Saldo_Pendiente'] or 0)) for f in facturas),
                    Decimal('0')
                )
                saldo_cliente_tabla = Decimal(str(cliente_row['Saldo_Pendiente_Total'] or 0))
                saldo_manual = max(Decimal('0'), saldo_cliente_tabla - saldo_cxc_real)
                saldo_total_cliente = saldo_cxc_real + saldo_manual

                if saldo_total_cliente <= Decimal('0'):
                    return jsonify({
                        'success': False,
                        'error': 'El cliente no tiene saldo pendiente ni cuentas por cobrar activas'
                    }), 400

                if monto_aplicado > saldo_total_cliente + Decimal('0.01'):
                    return jsonify({
                        'success': False,
                        'error': f'El monto del abono (C${monto_aplicado:,.2f}) excede el saldo pendiente total del cliente (C${saldo_total_cliente:,.2f})'
                    }), 400

                # Ajustar si excede por <= 0.01 de redondeo
                if monto_aplicado > saldo_total_cliente:
                    monto_aplicado = saldo_total_cliente

                # Si existe saldo pendiente manual (ingresado en clientes sin documento en CxC),
                # regularizarlo en cuentas_por_cobrar dentro de la misma transacción para mantener
                # integridad referencial con abonos_general, trazabilidad y recibo.
                saldo_manual_regularizado = Decimal('0')
                if saldo_manual > Decimal('0.01'):
                    num_doc_manual = f"SALDO-MAN-{id_cliente}-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                    cursor.execute("""
                        INSERT INTO cuentas_por_cobrar (
                            Fecha, ID_Cliente, Num_Documento, Observacion,
                            Fecha_Vencimiento, Tipo_Movimiento, Monto_Movimiento,
                            ID_Empresa, Saldo_Pendiente, ID_Factura, ID_FacturaRuta,
                            ID_Usuario_Creacion, Estado
                        )
                        VALUES (CURDATE(), %s, %s, %s, CURDATE(), 1, %s, %s, %s, NULL, NULL, %s, 'Pendiente')
                    """, (
                        id_cliente,
                        num_doc_manual,
                        "Saldo pendiente ingresado manualmente (regularizado automáticamente al registrar abono)",
                        float(saldo_manual),
                        id_empresa,
                        float(saldo_manual),
                        id_usuario
                    ))
                    id_cxc_manual = cursor.lastrowid
                    facturas.append({
                        'ID_Movimiento': id_cxc_manual,
                        'Num_Documento': num_doc_manual,
                        'Saldo_Pendiente': saldo_manual,
                        'Fecha_Vencimiento': date.today(),
                        'Prioridad': 2
                    })
                    saldo_manual_regularizado = saldo_manual

                caja_mov_ref = "SIN_CAJA"
                if es_efectivo:
                    cursor.execute("""
                        SELECT COALESCE(SUM(CASE
                            WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto
                            ELSE -Monto
                        END), 0) as Saldo_Actual
                        FROM caja_movimientos
                        WHERE DATE(Fecha) = CURDATE()
                        AND Estado = 'ACTIVO'
                    """)

                    saldo_actual_caja = cursor.fetchone()
                    saldo_actual = Decimal(str(saldo_actual_caja['Saldo_Actual'] if saldo_actual_caja else 0))
                    nuevo_saldo = saldo_actual + monto_aplicado

                    concepto_caja = f"Abono de Cliente: {nombre_cliente} - {nombre_metodo} - Monto: C${monto_aplicado:.2f}"

                    cursor.execute("""
                        INSERT INTO caja_movimientos 
                        (Fecha, Tipo_Movimiento, Descripcion, Monto, ID_Usuario, Estado, Referencia_Documento)
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, 'ACTIVO', %s)
                    """, (
                        concepto_caja,
                        float(monto_aplicado),
                        id_usuario,
                        f"Abono Cxc - {nombre_cliente}"
                    ))

                    id_movimiento_caja = cursor.lastrowid
                    caja_mov_ref = f"ADMIN-{id_movimiento_caja}" if id_movimiento_caja else "SIN_CAJA"

                # Distribución del abono en cascada entre las facturas y/o saldo manual regularizado
                monto_restante = monto_aplicado
                detalle_abono = []
                monto_aplicado_total = Decimal('0')
                ultimo_id_abono = None
                facturas_canceladas = []
                hoy = date.today()

                for factura in facturas:
                    if monto_restante <= Decimal('0'):
                        break

                    saldo_factura = Decimal(str(factura['Saldo_Pendiente']))
                    monto_aplicar = min(monto_restante, saldo_factura)
                    nuevo_saldo_factura = saldo_factura - monto_aplicar
                    fecha_venc = factura.get('Fecha_Vencimiento')
                    if isinstance(fecha_venc, datetime):
                        fecha_venc = fecha_venc.date()

                    if nuevo_saldo_factura <= Decimal('0.01'):
                        nuevo_saldo_factura = Decimal('0')
                        nuevo_estado = 'Pagada'
                    elif fecha_venc and fecha_venc < hoy:
                        nuevo_estado = 'Vencida'
                    else:
                        nuevo_estado = 'Pendiente'

                    if nuevo_estado == 'Pagada':
                        facturas_canceladas.append({
                            'id_movimiento': factura['ID_Movimiento'],
                            'num_documento': factura['Num_Documento'],
                            'monto_pagado': float(monto_aplicar)
                        })

                    cursor.execute("""
                        UPDATE cuentas_por_cobrar
                        SET Saldo_Pendiente = %s,
                            Estado = %s
                        WHERE ID_Movimiento = %s AND ID_Empresa = %s
                    """, (float(nuevo_saldo_factura), nuevo_estado, factura['ID_Movimiento'], id_empresa))

                    saldo_anterior = saldo_factura
                    saldo_nuevo = nuevo_saldo_factura

                    cursor.execute("""
                        INSERT INTO abonos_general
                        (ID_Usuario, ID_Cliente, ID_CuentaCobrar, Monto_Aplicado, 
                        Saldo_Anterior, Saldo_Nuevo, Fecha, ID_MetodoPago, caja_movimientos)
                        VALUES (%s, %s, %s, %s, %s, %s, NOW(), %s, %s)
                    """, (
                        id_usuario,
                        id_cliente,
                        factura['ID_Movimiento'],
                        float(monto_aplicar),
                        float(saldo_anterior),
                        float(saldo_nuevo),
                        id_metodo_pago,
                        caja_mov_ref
                    ))

                    detalle_abono.append({
                        'factura_id': factura['ID_Movimiento'],
                        'num_documento': factura['Num_Documento'],
                        'monto_aplicado': float(monto_aplicar),
                        'saldo_anterior': float(saldo_anterior),
                        'saldo_nuevo': float(saldo_nuevo)
                    })

                    monto_restante -= monto_aplicar
                    monto_aplicado_total += monto_aplicar
                    ultimo_id_abono = cursor.lastrowid

                # Recalcular saldo del cliente exactamente desde SUM(cuentas_por_cobrar.Saldo_Pendiente)
                cursor.execute("""
                    SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS saldo_real
                    FROM cuentas_por_cobrar
                    WHERE ID_Cliente = %s
                      AND ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Vencida')
                """, (id_cliente, id_empresa))
                saldo_real_row = cursor.fetchone()
                saldo_real_cliente = Decimal(str(saldo_real_row['saldo_real'] if saldo_real_row else 0))

                cursor.execute("""
                    UPDATE clientes
                    SET Saldo_Pendiente_Total = %s,
                        Fecha_Ultimo_Pago = NOW(),
                        Fecha_Ultimo_Movimiento = NOW()
                    WHERE ID_Cliente = %s AND ID_Empresa = %s
                """, (float(saldo_real_cliente), id_cliente, id_empresa))

            id_abono_para_recibo = ultimo_id_abono if ultimo_id_abono else (id_movimiento_caja if id_movimiento_caja else 0)

            respuesta = {
                'success': True,
                'mensaje': f'Abono de C${float(monto_aplicado_total):,.2f} registrado correctamente',
                'id_abono': id_abono_para_recibo,
                'monto_aplicado': float(monto_aplicado_total),
                'nuevo_saldo_cliente': float(saldo_real_cliente),
                'saldo_manual_regularizado': float(saldo_manual_regularizado),
                'detalle': detalle_abono,
                'facturas_canceladas': facturas_canceladas
            }

            if es_efectivo and nuevo_saldo is not None:
                respuesta['nuevo_saldo_caja'] = float(nuevo_saldo)

            return jsonify(respuesta)

        except Exception:
            logger.exception("Error al insertar abono en abonos_general")
            return jsonify({'success': False, 'error': 'Error interno del servidor'}), 500
            
    # Respuesta por si el método es GET
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT
                    c.ID_Cliente,
                    c.Nombre,
                    COALESCE(cxc.Saldo_CxC, 0) AS Saldo_CxC,
                    GREATEST(COALESCE(c.Saldo_Pendiente_Total, 0), COALESCE(cxc.Saldo_CxC, 0)) AS Saldo_Pendiente,
                    GREATEST(0, COALESCE(c.Saldo_Pendiente_Total, 0) - COALESCE(cxc.Saldo_CxC, 0)) AS Saldo_Manual
                FROM clientes c
                LEFT JOIN (
                    SELECT ID_Cliente, SUM(Saldo_Pendiente) AS Saldo_CxC
                    FROM cuentas_por_cobrar
                    WHERE ID_Empresa = %s
                      AND Estado IN ('Pendiente', 'Vencida')
                      AND Saldo_Pendiente > 0
                    GROUP BY ID_Cliente
                ) cxc ON c.ID_Cliente = cxc.ID_Cliente
                WHERE c.Estado = 'ACTIVO'
                  AND c.ID_Empresa = %s
                  AND GREATEST(COALESCE(c.Saldo_Pendiente_Total, 0), COALESCE(cxc.Saldo_CxC, 0)) > 0
                ORDER BY c.Nombre
            """, (id_empresa, id_empresa))
            clientes = cursor.fetchall()
            
            cursor.execute("SELECT ID_MetodoPago, Nombre FROM metodos_pago ORDER BY Nombre")
            metodos_pago = cursor.fetchall()
            
            today = datetime.now().strftime('%Y-%m-%d')
            
            return render_template('admin/ventas/cxcobrar/cxcobrar_abono.html',
                                 clientes=clientes,
                                 metodos_pago=metodos_pago,
                                 today=today)
    except Exception:
        logger.exception("Error al cargar formulario de abono")
        flash('Error al cargar el formulario', 'danger')
        return redirect(url_for('admin.admin_cuentascobrar'))


@admin_bp.route('/admin/ventas/cxcobrar/abono/recibo/<int:id_abono>')
@admin_required
def admin_abono_recibo(id_abono):
    """Genera el recibo del abono global seleccionado usando saldos históricos."""
    try:
        id_empresa = get_empresa_id()
        auto_print = request.args.get('autoPrint', '0') == '1'
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    ag.ID_Detalle as id_abono,
                    ag.Monto_Aplicado,
                    ag.Saldo_Anterior,
                    ag.Saldo_Nuevo,
                    ag.Fecha,
                    ag.caja_movimientos,
                    ag.ID_Cliente,
                    ag.ID_Usuario,
                    ag.ID_MetodoPago,
                    c.Nombre as cliente_nombre,
                    c.RUC_CEDULA as cliente_ruc,
                    c.Saldo_Pendiente_Total as saldo_actual_cliente,
                    u.NombreUsuario as usuario_nombre,
                    mp.Nombre as metodo_pago_nombre,
                    e.Nombre_Empresa as empresa_nombre,
                    e.RUC as empresa_ruc,
                    e.Direccion as empresa_direccion,
                    e.Telefono as empresa_telefono
                FROM abonos_general ag
                INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
                INNER JOIN usuarios u ON ag.ID_Usuario = u.ID_Usuario
                LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN empresa e ON c.ID_Empresa = e.ID_Empresa
                WHERE ag.ID_Detalle = %s AND c.ID_Empresa = %s
            """, (id_abono, id_empresa))
            
            abono = cursor.fetchone()
            
            if not abono:
                flash('Abono no encontrado', 'danger')
                return redirect(url_for('admin.admin_cuentascobrar'))
                
            # Agrupar las filas del mismo movimiento de abono y sumar sus saldos históricos
            if abono['caja_movimientos'] and abono['caja_movimientos'] != 'SIN_CAJA':
                cursor.execute("""
                    SELECT
                        COALESCE(SUM(Monto_Aplicado), 0) as total_abonado,
                        COALESCE(SUM(Saldo_Anterior), 0) as total_saldo_anterior,
                        COALESCE(SUM(Saldo_Nuevo), 0) as total_saldo_nuevo
                    FROM abonos_general
                    WHERE caja_movimientos = %s AND ID_Cliente = %s
                """, (abono['caja_movimientos'], abono['ID_Cliente']))
            else:
                cursor.execute("""
                    SELECT
                        COALESCE(SUM(Monto_Aplicado), 0) as total_abonado,
                        COALESCE(SUM(Saldo_Anterior), 0) as total_saldo_anterior,
                        COALESCE(SUM(Saldo_Nuevo), 0) as total_saldo_nuevo
                    FROM abonos_general
                    WHERE ID_Cliente = %s
                      AND ID_Usuario = %s
                      AND Fecha = %s
                """, (abono['ID_Cliente'], abono['ID_Usuario'], abono['Fecha']))
                
            total_result = cursor.fetchone() or {}
            monto_total = float(total_result.get('total_abonado') or abono['Monto_Aplicado'] or 0)
            
            # Usar Saldo_Anterior y Saldo_Nuevo históricos guardados en abonos_general
            if total_result.get('total_saldo_anterior') is not None:
                saldo_anterior = float(total_result['total_saldo_anterior'])
                saldo_actual = float(total_result.get('total_saldo_nuevo') or 0)
            else:
                saldo_anterior = float(abono.get('Saldo_Anterior') or 0)
                saldo_actual = float(abono.get('Saldo_Nuevo') or 0)
            
            metodo_pago = abono['metodo_pago_nombre'] or 'NO ESPECIFICADO'
            
            fecha_abono = abono['Fecha']
            if isinstance(fecha_abono, str):
                try:
                    fecha_abono = datetime.strptime(fecha_abono, '%Y-%m-%d %H:%M:%S')
                except Exception:
                    fecha_abono = datetime.now()
            
            numero_recibo = f"REC-ADM-{fecha_abono.strftime('%Y%m%d')}-{abono['id_abono']:05d}"
            
            ticket_data = {
                'numero_recibo': numero_recibo,
                'id_abono': abono['id_abono'],
                'fecha': fecha_abono.strftime('%d/%m/%Y %H:%M:%S'),
                'cliente': abono['cliente_nombre'],
                'cliente_ruc': abono['cliente_ruc'] or 'N/A',
                'vendedor': abono['usuario_nombre'],
                'ruta': 'Administración (Pago Global)',
                'metodo_pago': metodo_pago,
                'saldo_anterior_formateado': f"C${saldo_anterior:,.2f}",
                'monto_total_formateado': f"C${monto_total:,.2f}",
                'nuevo_saldo_formateado': f"C${saldo_actual:,.2f}",
                'nuevo_saldo': saldo_actual,
                'empresa': {
                    'nombre': abono['empresa_nombre'] or 'FERDEL',
                    'ruc': abono['empresa_ruc'] or 'N/A',
                    'direccion': abono['empresa_direccion'] or '',
                    'telefono': abono['empresa_telefono'] or '',
                    'logo': '/static/ferdel.png'
                },
                'auto_print': auto_print
            }
            
            return render_template('admin/ventas/cxcobrar/recibo_abono.html', ticket=ticket_data)
            
    except Exception:
        logger.exception("Error al generar recibo de abono %s", id_abono)
        flash('Error interno al generar recibo', 'danger')
        return redirect(url_for('admin.admin_cuentascobrar'))


@admin_bp.route('/admin/ventas/cxcobrar/pago/recibo/<int:id_pago>')
@admin_required
def admin_pago_recibo(id_pago):
    """Genera el recibo del pago a factura específica usando saldos históricos."""
    try:
        id_empresa = get_empresa_id()
        auto_print = request.args.get('autoPrint', '0') == '1'
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    p.ID_Pago as id_pago,
                    p.Monto as monto_pago,
                    p.Fecha,
                    p.Comentarios,
                    p.Detalles_Metodo,
                    p.ID_Movimiento as id_movimiento,
                    mp.Nombre as metodo_pago_nombre,
                    u.NombreUsuario as usuario_nombre,
                    cxc.Num_Documento as factura_documento,
                    cxc.Monto_Movimiento as factura_monto_original,
                    cxc.Saldo_Pendiente as factura_saldo_actual,
                    cxc.Estado as factura_estado,
                    c.Nombre as cliente_nombre,
                    c.RUC_CEDULA as cliente_ruc,
                    e.Nombre_Empresa as empresa_nombre,
                    e.RUC as empresa_ruc,
                    e.Direccion as empresa_direccion,
                    e.Telefono as empresa_telefono
                FROM pagos_cuentascobrar p
                INNER JOIN cuentas_por_cobrar cxc ON p.ID_Movimiento = cxc.ID_Movimiento
                INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                INNER JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN metodos_pago mp ON p.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN empresa e ON cxc.ID_Empresa = e.ID_Empresa
                WHERE p.ID_Pago = %s AND cxc.ID_Empresa = %s
            """, (id_pago, id_empresa))
            
            pago = cursor.fetchone()
            
            if not pago:
                flash('Pago no encontrado', 'danger')
                return redirect(url_for('admin.admin_cuentascobrar'))
            
            metodo_pago = pago['metodo_pago_nombre'] or 'NO ESPECIFICADO'
            monto_pago = float(pago['monto_pago'] or 0)
            monto_original = float(pago['factura_monto_original'] or 0)
            
            # Calcular saldo histórico de la factura al momento exacto de este pago
            if monto_original > 0:
                cursor.execute("""
                    SELECT
                        (SELECT COALESCE(SUM(p2.Monto), 0)
                         FROM pagos_cuentascobrar p2
                         WHERE p2.ID_Movimiento = %s
                           AND (p2.Fecha < %s OR (p2.Fecha = %s AND p2.ID_Pago < %s)))
                        +
                        (SELECT COALESCE(SUM(ad.Monto_Aplicado), 0)
                         FROM abonos_detalle ad
                         WHERE ad.ID_CuentaCobrar = %s AND ad.Fecha < %s)
                        +
                        (SELECT COALESCE(SUM(ag.Monto_Aplicado), 0)
                         FROM abonos_general ag
                         WHERE ag.ID_CuentaCobrar = %s AND ag.Fecha < %s) AS pagado_antes
                """, (
                    pago['id_movimiento'], pago['Fecha'], pago['Fecha'], pago['id_pago'],
                    pago['id_movimiento'], pago['Fecha'],
                    pago['id_movimiento'], pago['Fecha']
                ))
                hist_row = cursor.fetchone() or {}
                pagado_antes = float(hist_row.get('pagado_antes') or 0)
                saldo_anterior = max(0.0, monto_original - pagado_antes)
                saldo_actual = max(0.0, saldo_anterior - monto_pago)
            else:
                saldo_actual = float(pago['factura_saldo_actual'] or 0)
                saldo_anterior = saldo_actual + monto_pago
            
            fecha_pago = pago['Fecha']
            if isinstance(fecha_pago, str):
                try:
                    fecha_pago = datetime.strptime(fecha_pago, '%Y-%m-%d %H:%M:%S')
                except Exception:
                    fecha_pago = datetime.now()
            
            ticket_data = {
                'id_pago': pago['id_pago'],
                'fecha': fecha_pago.strftime('%d/%m/%Y %H:%M:%S'),
                'cliente': pago['cliente_nombre'],
                'cliente_ruc': pago['cliente_ruc'] or 'N/A',
                'documento': pago['factura_documento'],
                'vendedor': pago['usuario_nombre'],
                'metodo_pago': metodo_pago,
                'comentarios': pago['Comentarios'] or pago['Detalles_Metodo'] or '',
                'saldo_anterior_formateado': f"C${saldo_anterior:,.2f}",
                'monto_pago_formateado': f"C${monto_pago:,.2f}",
                'nuevo_saldo_formateado': f"C${saldo_actual:,.2f}",
                'nuevo_saldo': saldo_actual,
                'id_movimiento': pago['id_movimiento'],
                'empresa': {
                    'nombre': pago['empresa_nombre'] or 'FERDEL',
                    'ruc': pago['empresa_ruc'] or 'N/A',
                    'direccion': pago['empresa_direccion'] or '',
                    'telefono': pago['empresa_telefono'] or '',
                    'logo': '/static/ferdel.png'
                },
                'auto_print': auto_print
            }
            
            return render_template('admin/ventas/cxcobrar/recibo_pago_factura.html', ticket=ticket_data)
            
    except Exception:
        logger.exception("Error al generar recibo de pago %s", id_pago)
        flash('Error interno al generar recibo', 'danger')
        return redirect(url_for('admin.admin_cuentascobrar'))


@admin_bp.route('/admin/ventas/cxcobrar/historial-abonos')
@admin_required
def admin_historial_abonos():
    """Muestra el historial de todos los pagos y abonos del día con filtros de fecha y cliente."""
    try:
        id_empresa = get_empresa_id()
        
        hoy = date.today().strftime('%Y-%m-%d')
        fecha_inicio = request.args.get('fecha_inicio', hoy)
        fecha_fin = request.args.get('fecha_fin', hoy)
        id_cliente = request.args.get('id_cliente', '')
        
        if id_cliente == 'todos' or id_cliente == '':
            id_cliente = None
            
        with get_db_cursor(commit=False) as cursor:
            cursor.execute(
                "SELECT ID_Cliente, Nombre FROM clientes WHERE Estado = 'ACTIVO' AND ID_Empresa = %s ORDER BY Nombre",
                (id_empresa,)
            )
            clientes = cursor.fetchall()
            
            query = """
                SELECT 
                    'pago' as tipo_registro,
                    p.ID_Pago as id_registro,
                    p.Monto as monto,
                    p.Fecha,
                    p.Comentarios as descripcion,
                    COALESCE(mp.Nombre, 'No especificado') as metodo_pago,
                    u.NombreUsuario as usuario_registro,
                    c.Nombre as cliente_nombre,
                    cxc.Num_Documento as documento_afectado,
                    c.ID_Cliente
                FROM pagos_cuentascobrar p
                INNER JOIN cuentas_por_cobrar cxc ON p.ID_Movimiento = cxc.ID_Movimiento
                INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                INNER JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
                LEFT JOIN metodos_pago mp ON p.ID_MetodoPago = mp.ID_MetodoPago
                WHERE cxc.ID_Empresa = %s
            """
            params_pago = [id_empresa]
            
            if fecha_inicio:
                query += " AND DATE(p.Fecha) >= %s"
                params_pago.append(fecha_inicio)
            if fecha_fin:
                query += " AND DATE(p.Fecha) <= %s"
                params_pago.append(fecha_fin)
            if id_cliente:
                query += " AND c.ID_Cliente = %s"
                params_pago.append(id_cliente)
                
            query += """
                UNION ALL
                
                SELECT 
                    'abono' as tipo_registro,
                    ag.ID_Detalle as id_registro,
                    ag.Monto_Aplicado as monto,
                    ag.Fecha,
                    CASE 
                        WHEN ag.ID_CuentaCobrar IS NULL THEN 'Abono libre / Saldo a cuenta'
                        ELSE CONCAT('Abono en cascada a Doc: ', cxc2.Num_Documento)
                    END as descripcion,
                    COALESCE(mp2.Nombre, 'No especificado') as metodo_pago,
                    u2.NombreUsuario as usuario_registro,
                    c2.Nombre as cliente_nombre,
                    COALESCE(cxc2.Num_Documento, 'Saldo a favor') as documento_afectado,
                    c2.ID_Cliente
                FROM abonos_general ag
                INNER JOIN clientes c2 ON ag.ID_Cliente = c2.ID_Cliente
                INNER JOIN usuarios u2 ON ag.ID_Usuario = u2.ID_Usuario
                LEFT JOIN metodos_pago mp2 ON ag.ID_MetodoPago = mp2.ID_MetodoPago
                LEFT JOIN cuentas_por_cobrar cxc2 ON ag.ID_CuentaCobrar = cxc2.ID_Movimiento
                WHERE c2.ID_Empresa = %s
            """
            params_abono = [id_empresa]
            
            if fecha_inicio:
                query += " AND DATE(ag.Fecha) >= %s"
                params_abono.append(fecha_inicio)
            if fecha_fin:
                query += " AND DATE(ag.Fecha) <= %s"
                params_abono.append(fecha_fin)
            if id_cliente:
                query += " AND c2.ID_Cliente = %s"
                params_abono.append(id_cliente)
                
            query += " ORDER BY Fecha DESC"
            
            all_params = params_pago + params_abono
            cursor.execute(query, all_params)
            registros_raw = cursor.fetchall()
            
            # Formatear datos para el template
            registros = []
            total_recaudado = Decimal('0')
            total_cash = Decimal('0')
            total_transfer = Decimal('0')
            total_other = Decimal('0')
            
            for reg in registros_raw:
                reg_dict = dict(reg)
                monto = Decimal(str(reg_dict['monto']))
                total_recaudado += monto
                
                # Clasificar por método de pago para resúmenes
                mp_upper = reg_dict['metodo_pago'].upper()
                if 'EFECTIVO' in mp_upper or 'CASH' in mp_upper:
                    total_cash += monto
                elif 'TRANSFERENCIA' in mp_upper or 'DEPOSITO' in mp_upper:
                    total_transfer += monto
                else:
                    total_other += monto
                
                # Formatear fecha
                if reg_dict['Fecha'] and hasattr(reg_dict['Fecha'], 'strftime'):
                    reg_dict['FechaFormateada'] = reg_dict['Fecha'].strftime('%d/%m/%Y %H:%M:%S')
                else:
                    reg_dict['FechaFormateada'] = str(reg_dict['Fecha'])
                    
                registros.append(reg_dict)
                
            return render_template('admin/ventas/cxcobrar/historial_abonos.html',
                                 registros=registros,
                                 clientes=clientes,
                                 fecha_inicio=fecha_inicio,
                                 fecha_fin=fecha_fin,
                                 id_cliente_sel=id_cliente or 'todos',
                                 total_recaudado=float(total_recaudado),
                                 total_cash=float(total_cash),
                                 total_transfer=float(total_transfer),
                                 total_other=float(total_other),
                                 hoy=hoy)
                                 
    except Exception:
        logger.exception("Error al cargar historial de abonos")
        flash("Error interno al cargar historial de abonos", "danger")
        return redirect(url_for('admin.admin_cuentascobrar'))