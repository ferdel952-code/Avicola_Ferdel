"""
Módulo de Caja Diaria - Gestión de movimientos y flujo de dinero
"""
import io
import logging
from datetime import datetime
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

from flask import render_template, redirect, url_for, request, flash, make_response
from flask_login import current_user
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.formatters import format_hora
from . import admin_bp

logger = logging.getLogger(__name__)


def _obtener_estado_y_resumen_caja(cursor, fecha_objetivo):
    """Calcula estado real (ABIERTA/CERRADA) y totales excluyendo el registro de CIERRE."""
    cursor.execute("""
        SELECT
            CASE
                WHEN EXISTS (
                    SELECT 1 FROM caja_movimientos
                    WHERE Tipo_Movimiento = 'ENTRADA'
                      AND (Referencia_Documento = 'APERTURA' OR Descripcion LIKE '%%Apertura%%')
                      AND Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                      AND Estado = 'ACTIVO'
                ) AND NOT EXISTS (
                    SELECT 1 FROM caja_movimientos
                    WHERE Referencia_Documento = 'CIERRE'
                      AND Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                      AND Estado = 'ACTIVO'
                ) THEN 'ABIERTA'
                ELSE 'CERRADA'
            END AS estado,
            COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto ELSE 0 END), 0) AS entradas,
            COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'SALIDA' AND COALESCE(Referencia_Documento, '') != 'CIERRE' THEN Monto ELSE 0 END), 0) AS salidas,
            COALESCE(SUM(CASE
                WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto
                WHEN Tipo_Movimiento = 'SALIDA' AND COALESCE(Referencia_Documento, '') != 'CIERRE' THEN -Monto
                ELSE 0
            END), 0) AS saldo_dia
        FROM caja_movimientos
        WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
          AND Estado = 'ACTIVO'
    """, (fecha_objetivo, fecha_objetivo, fecha_objetivo, fecha_objetivo, fecha_objetivo, fecha_objetivo))
    return cursor.fetchone() or {'estado': 'CERRADA', 'entradas': 0, 'salidas': 0, 'saldo_dia': 0}


@admin_bp.route('/admin/caja')
@admin_required
def admin_caja():
    """Vista principal de caja - Muestra estado actual"""
    fecha_actual = datetime.now().date()
    
    with get_db_cursor(commit=False) as cursor:
        resumen = _obtener_estado_y_resumen_caja(cursor, fecha_actual)
        estado = resumen['estado']
        
        # Movimientos del día
        cursor.execute("""
            SELECT 
                ID_Movimiento,
                Fecha,
                Tipo_Movimiento,
                Descripcion,
                Monto,
                Referencia_Documento,
                Estado
            FROM caja_movimientos
            WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
            ORDER BY Fecha DESC
        """, (fecha_actual, fecha_actual))
        
        lista_movimientos = list(cursor.fetchall())
    
    entradas_totales = float(resumen['entradas'] or 0)
    saldo_dia_total = float(resumen['saldo_dia'] or 0)
    
    datos = {
        'fecha': fecha_actual.strftime('%d/%m/%Y'),
        'estado': estado,
        'entradas': entradas_totales,
        'salidas': float(resumen['salidas'] or 0),
        'saldo_dia': saldo_dia_total,
        'movimientos': lista_movimientos
    }
    
    return render_template('admin/caja/caja.html', caja=datos)

@admin_bp.route('/admin/caja/aperturar', methods=['POST'])
@admin_required
def admin_caja_aperturar():
    """Abre la caja con un monto inicial"""
    try:
        monto = float(request.form.get('monto_inicial', 0))
        
        if monto < 0:
            flash('El monto debe ser mayor o igual a 0', 'danger')
            return redirect(url_for('admin.admin_caja'))
        
        fecha_actual = datetime.now().date()
        
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("SELECT GET_LOCK('ferdel_caja_diaria_lock', 5) AS lck")
            lock_row = cursor.fetchone()
            if not lock_row or lock_row.get('lck') != 1:
                flash('La caja está siendo procesada en este momento. Intente nuevamente.', 'warning')
                return redirect(url_for('admin.admin_caja'))
            try:
                # Verificar si ya hay apertura hoy
                cursor.execute("""
                    SELECT 1 FROM caja_movimientos 
                    WHERE Tipo_Movimiento = 'ENTRADA' 
                    AND (Referencia_Documento = 'APERTURA' OR Descripcion LIKE '%%Apertura%%')
                    AND Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND Estado = 'ACTIVO'
                    LIMIT 1
                """, (fecha_actual, fecha_actual))
                
                if cursor.fetchone():
                    flash('La caja ya está aperturada hoy', 'warning')
                    return redirect(url_for('admin.admin_caja'))
                
                # Registrar apertura
                cursor.execute("""
                    INSERT INTO caja_movimientos 
                    (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                    VALUES (NOW(), 'ENTRADA', %s, %s, 'APERTURA', %s, 'ACTIVO')
                """, ("Apertura de caja", monto, current_user.id))
            finally:
                try:
                    cursor.execute("SELECT RELEASE_LOCK('ferdel_caja_diaria_lock')")
                    cursor.fetchone()
                except Exception:
                    pass
            
            flash(f'Caja aperturada con C${monto:.2f}', 'success')
            return redirect(url_for('admin.admin_caja'))
            
    except ValueError:
        flash('Monto inválido', 'danger')
        return redirect(url_for('admin.admin_caja'))
    except Exception:
        logger.exception("Error al aperturar caja")
        flash('Error al aperturar la caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))

@admin_bp.route('/admin/caja/movimiento', methods=['POST'])
@admin_required
def admin_caja_movimiento():
    """Registra un movimiento manual de entrada o salida"""
    try:
        tipo = request.form.get('tipo_movimiento')
        descripcion = request.form.get('descripcion', '').strip()
        monto = float(request.form.get('monto', 0))
        referencia = request.form.get('referencia_documento', '').strip()
        
        # Validaciones básicas
        if tipo not in ['ENTRADA', 'SALIDA']:
            flash('Tipo de movimiento inválido', 'danger')
            return redirect(url_for('admin.admin_caja'))
        
        if monto <= 0:
            flash('El monto debe ser mayor a 0', 'danger')
            return redirect(url_for('admin.admin_caja'))
        
        if not descripcion:
            flash('Descripción requerida', 'danger')
            return redirect(url_for('admin.admin_caja'))
        
        fecha_actual = datetime.now().date()
        with get_db_cursor(commit=True) as cursor:
            # Verificar que la caja esté abierta (aperturada y no cerrada hoy)
            resumen = _obtener_estado_y_resumen_caja(cursor, fecha_actual)
            if resumen['estado'] != 'ABIERTA':
                flash('La caja debe estar abierta (y sin cierre) para registrar movimientos.', 'danger')
                return redirect(url_for('admin.admin_caja'))

            # Prevenir inserción duplicada por doble clic rápido (últimos 4 segundos)
            cursor.execute("""
                SELECT 1 FROM caja_movimientos 
                WHERE ID_Usuario = %s 
                  AND Tipo_Movimiento = %s 
                  AND Descripcion = %s 
                  AND Monto = %s 
                  AND Fecha >= NOW() - INTERVAL 4 SECOND
                LIMIT 1
            """, (current_user.id, tipo, descripcion, monto))
            
            if cursor.fetchone():
                flash('Este movimiento ya fue registrado hace un momento.', 'warning')
                return redirect(url_for('admin.admin_caja'))
            
            # Registrar movimiento
            cursor.execute("""
                INSERT INTO caja_movimientos 
                (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                VALUES (NOW(), %s, %s, %s, %s, %s, 'ACTIVO')
            """, (tipo, descripcion, monto, referencia, current_user.id))
            
            flash(f'Movimiento registrado: {descripcion}', 'success')
            return redirect(url_for('admin.admin_caja'))
            
    except ValueError:
        flash('Monto inválido', 'danger')
        return redirect(url_for('admin.admin_caja'))
    except Exception:
        logger.exception("Error al registrar movimiento de caja")
        flash('Error al registrar movimiento de caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))

@admin_bp.route('/admin/caja/cerrar', methods=['POST'])
@admin_required
def admin_caja_cerrar():
    """Cierra la caja del día"""
    try:
        with get_db_cursor(commit=True) as cursor:
            fecha_actual = datetime.now().date()
            cursor.execute("SELECT GET_LOCK('ferdel_caja_diaria_lock', 5) AS lck")
            lock_row = cursor.fetchone()
            if not lock_row or lock_row.get('lck') != 1:
                flash('La caja está siendo procesada en este momento. Intente nuevamente.', 'warning')
                return redirect(url_for('admin.admin_caja'))
            try:
                resumen = _obtener_estado_y_resumen_caja(cursor, fecha_actual)

                # Verificar si ya fue cerrada hoy
                cursor.execute("""
                    SELECT 1 FROM caja_movimientos 
                    WHERE Referencia_Documento = 'CIERRE'
                    AND Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND Estado = 'ACTIVO'
                    LIMIT 1
                """, (fecha_actual, fecha_actual))
                if cursor.fetchone():
                    flash('La caja ya fue cerrada hoy', 'warning')
                    return redirect(url_for('admin.admin_caja'))

                if resumen['estado'] != 'ABIERTA':
                    flash('No se puede cerrar la caja porque no existe una apertura activa hoy.', 'warning')
                    return redirect(url_for('admin.admin_caja'))

                saldo = float(resumen['saldo_dia'] or 0)
                if saldo < 0:
                    flash(f'No se puede cerrar la caja con saldo negativo (C${saldo:,.2f}). Revise los movimientos.', 'danger')
                    return redirect(url_for('admin.admin_caja'))
                
                # Registrar cierre
                cursor.execute("""
                    INSERT INTO caja_movimientos 
                    (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                    VALUES (NOW(), 'SALIDA', %s, %s, 'CIERRE', %s, 'ACTIVO')
                """, ("Cierre de caja", saldo, current_user.id))
            finally:
                try:
                    cursor.execute("SELECT RELEASE_LOCK('ferdel_caja_diaria_lock')")
                    cursor.fetchone()
                except Exception:
                    pass
            
            flash(f'Caja cerrada. Saldo final: C${saldo:.2f}', 'success')
            return redirect(url_for('admin.admin_caja'))
            
    except Exception:
        logger.exception("Error al cerrar caja")
        flash('Error al cerrar la caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))

@admin_bp.route('/admin/caja/anular/<int:id_movimiento>', methods=['POST'])
@admin_required
def admin_caja_anular(id_movimiento):
    """Anula un movimiento de caja"""
    try:
        motivo = request.form.get('motivo', '').strip()
        if not motivo:
            motivo = "Anulación directa por administrador"
            
        with get_db_cursor(commit=True) as cursor:
            # Obtener movimiento bloqueado
            cursor.execute("""
                SELECT ID_Movimiento, Monto, Tipo_Movimiento, Descripcion, Referencia_Documento, Estado 
                FROM caja_movimientos
                WHERE ID_Movimiento = %s
                FOR UPDATE
            """, (id_movimiento,))
            
            movimiento = cursor.fetchone()
            if not movimiento:
                flash('Movimiento no encontrado', 'danger')
                return redirect(url_for('admin.admin_caja'))
                
            if movimiento['Estado'] == 'ANULADO':
                flash('Este movimiento ya se encuentra anulado', 'warning')
                return redirect(url_for('admin.admin_caja'))
            
            # Validar que no sea Apertura o Cierre
            ref = str(movimiento.get('Referencia_Documento') or '').upper()
            desc = str(movimiento.get('Descripcion') or '').lower()
            if 'APERTURA' in ref or 'apertura' in desc:
                flash('No se puede anular la apertura de caja directamente', 'danger')
                return redirect(url_for('admin.admin_caja'))
                
            if 'CIERRE' in ref or 'cierre' in desc:
                flash('No se puede anular el cierre de caja directamente', 'danger')
                return redirect(url_for('admin.admin_caja'))
            
            # Marcar como anulado con fecha, usuario y motivo
            cursor.execute("""
                UPDATE caja_movimientos
                SET Estado = 'ANULADO',
                    Fecha_Anulacion = NOW(),
                    ID_Usuario_Anula = %s,
                    Comentario_Ajuste = CONCAT(
                        COALESCE(Comentario_Ajuste, ''), 
                        CASE WHEN Comentario_Ajuste IS NOT NULL AND Comentario_Ajuste != '' THEN ' | ' ELSE '' END,
                        'Motivo Anulación: ', %s
                    )
                WHERE ID_Movimiento = %s AND Estado = 'ACTIVO'
            """, (current_user.id, motivo, id_movimiento))
            
            flash(f'Movimiento #{id_movimiento} anulado correctamente', 'success')
            
            referrer = request.referrer
            if referrer:
                parsed = urlparse(referrer)
                if (not parsed.netloc or parsed.netloc == request.host) and ('/caja' in parsed.path):
                    return redirect(parsed.path + (f'?{parsed.query}' if parsed.query else ''))
            return redirect(url_for('admin.admin_caja'))
            
    except Exception:
        logger.exception("Error al anular movimiento de caja %s", id_movimiento)
        flash('Error al anular movimiento de caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))

@admin_bp.route('/admin/caja/historial')
@admin_required
def admin_caja_historial():
    """Muestra historial de movimientos de caja con filtro por fecha (hoy por defecto)"""
    try:
        fecha_param = request.args.get('fecha', '').strip()
        fecha_max_obj = datetime.now().date()
        fecha_maxima = fecha_max_obj.strftime('%Y-%m-%d')

        if fecha_param:
            try:
                fecha_obj = datetime.strptime(fecha_param, '%Y-%m-%d').date()
            except ValueError:
                fecha_obj = fecha_max_obj
        else:
            fecha_obj = fecha_max_obj

        if fecha_obj > fecha_max_obj:
            fecha_obj = fecha_max_obj

        fecha_param = fecha_obj.strftime('%Y-%m-%d')
        fecha_formateada = fecha_obj.strftime('%d/%m/%Y')
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener movimientos de la fecha seleccionada
            cursor.execute("""
                SELECT 
                    ID_Movimiento,
                    Fecha,
                    Tipo_Movimiento,
                    Descripcion,
                    Monto,
                    Estado,
                    Referencia_Documento,
                    ID_Factura,
                    ID_Pagos_cxc
                FROM caja_movimientos
                WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                ORDER BY Fecha ASC
            """, (fecha_obj, fecha_obj))
            
            movimientos = cursor.fetchall()
            
            # Calcular totales excluyendo ANULADO y CIERRE
            entradas = sum(
                float(m['Monto'] or 0) for m in movimientos
                if m['Tipo_Movimiento'] == 'ENTRADA' and m['Estado'] == 'ACTIVO'
            )
            salidas = sum(
                float(m['Monto'] or 0) for m in movimientos
                if m['Tipo_Movimiento'] == 'SALIDA'
                and m['Estado'] == 'ACTIVO'
                and (m.get('Referencia_Documento') or '') != 'CIERRE'
            )
            saldo_dia = entradas - salidas
            
            # Contar movimientos
            total = len([m for m in movimientos if m['Estado'] == 'ACTIVO'])
            total_anulados = len([m for m in movimientos if m['Estado'] == 'ANULADO'])
            
            # Obtener fechas disponibles para el selector (últimos 30 días con movimientos)
            cursor.execute("""
                SELECT DISTINCT DATE(Fecha) as fecha
                FROM caja_movimientos
                ORDER BY fecha DESC
                LIMIT 30
            """)
            fechas_disponibles = cursor.fetchall()
            
            # Determinar estado de la caja solo sobre movimientos ACTIVOS
            tiene_apertura = any(
                m['Estado'] == 'ACTIVO' and (
                    m.get('Referencia_Documento') == 'APERTURA'
                    or 'apertura' in (m.get('Descripcion') or '').lower()
                )
                for m in movimientos
            )
            tiene_cierre = any(
                m['Estado'] == 'ACTIVO' and m.get('Referencia_Documento') == 'CIERRE'
                for m in movimientos
            )
            
            if tiene_apertura and not tiene_cierre:
                estado = 'ABIERTA'
            elif tiene_apertura and tiene_cierre:
                estado = 'CERRADA'
            else:
                estado = 'SIN APERTURA'
        
        return render_template('admin/caja/historial.html',
                             movimientos=movimientos,
                             fecha=fecha_param,
                             fecha_formateada=fecha_formateada,
                             fecha_maxima=fecha_maxima,
                             fechas_disponibles=fechas_disponibles,
                             entradas=entradas,
                             salidas=salidas,
                             saldo_dia=saldo_dia,
                             total=total,
                             total_anulados=total_anulados,
                             estado=estado)
        
    except Exception:
        logger.exception("Error al cargar historial de caja")
        flash('Error al cargar historial de caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))

@admin_bp.route('/admin/caja/reporte')
@admin_required
def admin_caja_reporte():
    """Reporte de caja por rango de fechas"""
    try:
        fecha_inicio_str = request.args.get('fecha_inicio')
        fecha_fin_str = request.args.get('fecha_fin')
        
        if fecha_inicio_str and fecha_fin_str:
            fecha_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d').date()
            fecha_fin = datetime.strptime(fecha_fin_str, '%Y-%m-%d').date()
            
            if fecha_inicio > fecha_fin:
                fecha_inicio, fecha_fin = fecha_fin, fecha_inicio
            
            with get_db_cursor(commit=False) as cursor:
                # Reporte agrupado por día (excluyendo CIERRE de salidas)
                cursor.execute("""
                    SELECT 
                        DATE(Fecha) as fecha,
                        COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto ELSE 0 END), 0) as entradas,
                        COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'SALIDA' AND COALESCE(Referencia_Documento, '') != 'CIERRE' THEN Monto ELSE 0 END), 0) as salidas,
                        COUNT(*) as movimientos
                    FROM caja_movimientos
                    WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND Estado = 'ACTIVO'
                    GROUP BY DATE(Fecha)
                    ORDER BY fecha DESC
                """, (fecha_inicio, fecha_fin))
                
                reporte = cursor.fetchall()
                
                # Totales generales del período
                cursor.execute("""
                    SELECT 
                        COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto ELSE 0 END), 0) as entradas_total,
                        COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'SALIDA' AND COALESCE(Referencia_Documento, '') != 'CIERRE' THEN Monto ELSE 0 END), 0) as salidas_total,
                        COUNT(*) as total_movimientos
                    FROM caja_movimientos
                    WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND Estado = 'ACTIVO'
                """, (fecha_inicio, fecha_fin))
                
                totales = cursor.fetchone()
            
            return render_template('admin/caja/reporte.html',
                                 fecha_inicio=fecha_inicio.strftime('%Y-%m-%d'),
                                 fecha_fin=fecha_fin.strftime('%Y-%m-%d'),
                                 reporte=reporte,
                                 entradas_total=float(totales['entradas_total'] or 0),
                                 salidas_total=float(totales['salidas_total'] or 0),
                                 movimientos_total=totales['total_movimientos'] or 0)
        
        return render_template('admin/caja/reporte.html')
            
    except ValueError:
        flash('Fechas inválidas', 'danger')
        return redirect(url_for('admin.admin_caja_reporte'))
    except Exception:
        logger.exception("Error al generar reporte de caja")
        flash('Error al generar el reporte de caja.', 'danger')
        return redirect(url_for('admin.admin_caja'))


@admin_bp.route('/admin/caja/exportar/excel')
@admin_required
def admin_caja_exportar_excel():
    try:
        fecha_str = request.args.get('fecha')
        if fecha_str:
            fecha_actual = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        else:
            fecha_actual = datetime.now().date()
            
        with get_db_cursor(commit=False) as cursor:
            resumen = _obtener_estado_y_resumen_caja(cursor, fecha_actual)
            estado = resumen['estado']
            
            # Movimientos alineados con el resumen
            cursor.execute("""
                SELECT 
                    Fecha,
                    Tipo_Movimiento,
                    Descripcion,
                    Monto,
                    Referencia_Documento
                FROM caja_movimientos
                WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                AND Estado = 'ACTIVO'
                AND COALESCE(Referencia_Documento, '') != 'CIERRE'
                ORDER BY Fecha ASC
            """, (fecha_actual, fecha_actual))
            movimientos = cursor.fetchall()
            
            lista_movimientos = [{
                'Fecha': m['Fecha'],
                'Tipo_Movimiento': m['Tipo_Movimiento'],
                'Descripcion': m['Descripcion'],
                'Monto': float(m['Monto'] or 0),
                'Referencia_Documento': m['Referencia_Documento']
            } for m in movimientos]
            
            resumen_entradas = float(resumen['entradas'] or 0)
            resumen_salidas = float(resumen['salidas'] or 0)
            resumen_saldo_dia = float(resumen['saldo_dia'] or 0)
            
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Flujo de Caja"
        
        ws.views.sheetView[0].showGridLines = True
        
        font_family = "Segoe UI"
        
        fill_header = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid")
        fill_zebra = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
        fill_entrada = PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid")
        fill_salida = PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid")
        fill_total = PatternFill(start_color="E8F0FE", end_color="E8F0FE", fill_type="solid")
        
        font_title = Font(name=font_family, size=16, bold=True, color="2C5E2E")
        font_header = Font(name=font_family, size=11, bold=True, color="FFFFFF")
        font_bold = Font(name=font_family, size=11, bold=True)
        font_regular = Font(name=font_family, size=11)
        font_small = Font(name=font_family, size=9, italic=True, color="555555")
        
        thin_border = Border(
            left=Side(style='thin', color='CBD5E1'),
            right=Side(style='thin', color='CBD5E1'),
            top=Side(style='thin', color='CBD5E1'),
            bottom=Side(style='thin', color='CBD5E1')
        )
        
        ws["A1"] = "REPORTE DIARIO DE FLUJO DE CAJA"
        ws["A1"].font = font_title
        ws["A2"] = f"Fecha: {fecha_actual.strftime('%d/%m/%Y')} | Estado de Caja: {estado}"
        ws["A2"].font = font_small
        
        ws["A4"] = "RESUMEN"
        ws["A4"].font = font_bold
        ws.merge_cells("A4:B4")
        
        ws["A5"] = "Total Entradas"
        ws["B5"] = resumen_entradas
        ws["B5"].number_format = '"C$"#,##0.00'
        ws["A5"].fill = fill_entrada
        ws["B5"].fill = fill_entrada
        ws["A5"].font = font_regular
        ws["B5"].font = font_bold
        
        ws["A6"] = "Total Salidas"
        ws["B6"] = resumen_salidas
        ws["B6"].number_format = '"C$"#,##0.00'
        ws["A6"].fill = fill_salida
        ws["B6"].fill = fill_salida
        ws["A6"].font = font_regular
        ws["B6"].font = font_bold
        
        ws["A7"] = "Saldo Neto"
        ws["B7"] = resumen_saldo_dia
        ws["B7"].number_format = '"C$"#,##0.00'
        ws["A7"].fill = fill_total
        ws["B7"].fill = fill_total
        ws["A7"].font = font_bold
        ws["B7"].font = font_bold
        
        for r in range(5, 8):
            ws.cell(row=r, column=1).border = thin_border
            ws.cell(row=r, column=2).border = thin_border
            
        headers = ["Hora", "Tipo", "Descripción", "Referencia", "Monto"]
        start_row = 10
        
        ws.cell(row=start_row - 1, column=1, value="DETALLE DE MOVIMIENTOS").font = font_bold
        
        for col_idx, h in enumerate(headers, 1):
            cell = ws.cell(row=start_row, column=col_idx, value=h)
            cell.font = font_header
            cell.fill = fill_header
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = thin_border
            
        current_row = start_row + 1
        for idx, mov in enumerate(lista_movimientos):
            hora_str = format_hora(mov['Fecha'])
            c_hora = ws.cell(row=current_row, column=1, value=hora_str)
            c_hora.alignment = Alignment(horizontal="center")
            
            c_tipo = ws.cell(row=current_row, column=2, value=mov['Tipo_Movimiento'])
            c_tipo.alignment = Alignment(horizontal="center")
            if mov['Tipo_Movimiento'] == 'ENTRADA':
                c_tipo.font = Font(name=font_family, size=11, bold=True, color="1B5E20")
            else:
                c_tipo.font = Font(name=font_family, size=11, bold=True, color="B71C1C")
                
            ws.cell(row=current_row, column=3, value=mov['Descripcion'])
            
            c_ref = ws.cell(row=current_row, column=4, value=mov['Referencia_Documento'] or "")
            c_ref.alignment = Alignment(horizontal="center")
            
            c_monto = ws.cell(row=current_row, column=5, value=float(mov['Monto'] or 0))
            c_monto.number_format = '"C$"#,##0.00'
            c_monto.alignment = Alignment(horizontal="right")
            
            for col_idx in range(1, 6):
                cell = ws.cell(row=current_row, column=col_idx)
                cell.border = thin_border
                cell.font = font_regular if col_idx != 2 else cell.font
                if idx % 2 == 1:
                    cell.fill = fill_zebra
                    
            current_row += 1
            
        ws.column_dimensions['A'].width = 15
        ws.column_dimensions['B'].width = 15
        ws.column_dimensions['C'].width = 45
        ws.column_dimensions['D'].width = 25
        ws.column_dimensions['E'].width = 20
        
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        
        response = make_response(output.getvalue())
        response.headers['Content-Disposition'] = f'attachment; filename=flujo_caja_{fecha_actual.strftime("%Y%m%d")}.xlsx'
        response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return response
    except Exception:
        logger.exception("Error al exportar caja a Excel")
        flash("Error al exportar flujo de caja a Excel.", "danger")
        return redirect(url_for('admin.admin_caja'))


@admin_bp.route('/admin/caja/exportar/pdf')
@admin_required
def admin_caja_exportar_pdf():
    try:
        fecha_str = request.args.get('fecha')
        if fecha_str:
            fecha_actual = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        else:
            fecha_actual = datetime.now().date()
            
        with get_db_cursor(commit=False) as cursor:
            resumen = _obtener_estado_y_resumen_caja(cursor, fecha_actual)
            estado = resumen['estado']
            
            # Movimientos alineados con el resumen
            cursor.execute("""
                SELECT 
                    Fecha,
                    Tipo_Movimiento,
                    Descripcion,
                    Monto,
                    Referencia_Documento
                FROM caja_movimientos
                WHERE Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                AND Estado = 'ACTIVO'
                AND COALESCE(Referencia_Documento, '') != 'CIERRE'
                ORDER BY ID_Movimiento ASC
            """, (fecha_actual, fecha_actual))
            movimientos = cursor.fetchall()
            
            lista_movimientos = [{
                'Fecha': m['Fecha'],
                'Tipo_Movimiento': m['Tipo_Movimiento'],
                'Descripcion': m['Descripcion'],
                'Monto': float(m['Monto'] or 0),
                'Referencia_Documento': m['Referencia_Documento']
            } for m in movimientos]
            
            resumen_entradas = float(resumen['entradas'] or 0)
            resumen_salidas = float(resumen['salidas'] or 0)
            resumen_saldo_dia = float(resumen['saldo_dia'] or 0)
        
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer, 
            pagesize=letter,
            rightMargin=36, 
            leftMargin=36, 
            topMargin=36, 
            bottomMargin=36
        )
        
        story = []
        styles = getSampleStyleSheet()
        
        title_style = ParagraphStyle(
            'PdfTitle',
            parent=styles['Heading1'],
            fontName='Helvetica-Bold',
            fontSize=18,
            textColor=colors.HexColor('#2c5e2e'),
            spaceAfter=5
        )
        subtitle_style = ParagraphStyle(
            'PdfSubTitle',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=10,
            textColor=colors.HexColor('#475569'),
            spaceAfter=15
        )
        section_style = ParagraphStyle(
            'PdfSection',
            parent=styles['Heading2'],
            fontName='Helvetica-Bold',
            fontSize=12,
            textColor=colors.HexColor('#1e293b'),
            spaceBefore=12,
            spaceAfter=6
        )
        cell_style = ParagraphStyle(
            'PdfCell',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=9,
            leading=11
        )
        cell_bold_style = ParagraphStyle(
            'PdfCellBold',
            parent=cell_style,
            fontName='Helvetica-Bold'
        )
        cell_right_style = ParagraphStyle(
            'PdfCellRight',
            parent=cell_style,
            alignment=2
        )
        cell_center_style = ParagraphStyle(
            'PdfCellCenter',
            parent=cell_style,
            alignment=1
        )
        
        story.append(Paragraph("REPORTE DIARIO DE FLUJO DE CAJA - FERDEL", title_style))
        story.append(Paragraph(f"Fecha de Reporte: {fecha_actual.strftime('%d/%m/%Y')} | Estado de Caja: {xml_escape(str(estado))}", subtitle_style))
        
        story.append(Paragraph("RESUMEN DE CAJA", section_style))
        resumen_data = [
            [Paragraph("Concepto", cell_bold_style), Paragraph("Monto (C$)", cell_bold_style)],
            [Paragraph("Total Entradas", cell_style), Paragraph(f"C$ {resumen_entradas:,.2f}", cell_style)],
            [Paragraph("Total Salidas", cell_style), Paragraph(f"C$ {resumen_salidas:,.2f}", cell_style)],
            [Paragraph("Saldo Neto", cell_bold_style), Paragraph(f"C$ {resumen_saldo_dia:,.2f}", cell_bold_style)]
        ]
        
        t_resumen = Table(resumen_data, colWidths=[200, 150])
        t_resumen.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (1,0), colors.HexColor('#e2e8f0')),
            ('ALIGN', (0,0), (-1,-1), 'LEFT'),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('BACKGROUND', (0,1), (1,1), colors.HexColor('#E6F4EA')),
            ('BACKGROUND', (0,2), (1,2), colors.HexColor('#FCE8E6')),
            ('BACKGROUND', (0,3), (1,3), colors.HexColor('#E8F0FE')),
            ('PADDING', (0,0), (-1,-1), 6),
        ]))
        story.append(t_resumen)
        story.append(Spacer(1, 15))
        
        story.append(Paragraph("DETALLE DE MOVIMIENTOS", section_style))
        
        mov_headers = ["Hora", "Tipo", "Descripción", "Referencia", "Monto"]
        header_style = ParagraphStyle('PdfHeaderCell', parent=cell_bold_style, textColor=colors.white)
        table_data = [[Paragraph(h, header_style) for h in mov_headers]]
        
        for mov in lista_movimientos:
            hora_str = format_hora(mov['Fecha'])
            tipo = str(mov['Tipo_Movimiento'] or '')
            monto_val = f"C$ {float(mov['Monto'] or 0):,.2f}"
            
            row = [
                Paragraph(xml_escape(str(hora_str)), cell_center_style),
                Paragraph(xml_escape(tipo), ParagraphStyle('tipo_st', parent=cell_center_style, textColor=colors.HexColor('#1B5E20') if tipo == 'ENTRADA' else colors.HexColor('#B71C1C'), fontName='Helvetica-Bold')),
                Paragraph(xml_escape(str(mov['Descripcion'] or '')), cell_style),
                Paragraph(xml_escape(str(mov['Referencia_Documento'] or '')), cell_center_style),
                Paragraph(monto_val, cell_right_style)
            ]
            table_data.append(row)
            
        t_mov = Table(table_data, colWidths=[65, 75, 200, 110, 90])
        
        row_styles = [
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#2c5e2e')),
            ('TEXTCOLOR', (0,0), (-1,0), colors.white),
            ('ALIGN', (0,0), (-1,-1), 'LEFT'),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('PADDING', (0,0), (-1,-1), 6),
        ]
            
        for i in range(1, len(table_data)):
            if i % 2 == 0:
                row_styles.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor('#f8fafc')))
                
        t_mov.setStyle(TableStyle(row_styles))
        story.append(t_mov)
        
        doc.build(story)
        buffer.seek(0)
        
        response = make_response(buffer.getvalue())
        response.headers['Content-Disposition'] = f'attachment; filename=flujo_caja_{fecha_actual.strftime("%Y%m%d")}.pdf'
        response.headers['Content-type'] = 'application/pdf'
        return response
    except Exception:
        logger.exception("Error al exportar caja a PDF")
        flash("Error al exportar flujo de caja a PDF.", "danger")
        return redirect(url_for('admin.admin_caja'))