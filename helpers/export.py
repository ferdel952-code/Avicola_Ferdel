import csv
import io
import json
from datetime import datetime
from flask import Response, make_response

def exportar_csv(datos, nombre_archivo):
    """Exportar datos a CSV"""
    if not datos:
        return "No hay datos para exportar", 400
    
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Escribir encabezados
    writer.writerow(datos[0].keys())
    
    # Escribir datos
    for row in datos:
        writer.writerow(row.values())
    
    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
    response.headers['Content-type'] = 'text/csv'
    return response

def exportar_json(datos, nombre_archivo):
    """Exportar datos a JSON"""
    return Response(
        json.dumps(datos, default=str, indent=2),
        mimetype='application/json',
        headers={'Content-Disposition': f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'}
    )

def exportar_excel(datos, nombre_archivo):
    """Exportar datos a Excel (.xlsx) de manera estructurada"""
    if not datos:
        return "No hay datos para exportar", 400
        
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill
    
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Reporte"
    
    # Encabezados
    headers = list(datos[0].keys())
    ws.append(headers)
    
    # Estilo de cabeceras
    header_fill = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid") # primary-color de Ferdel
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    center_align = Alignment(horizontal="center", vertical="center")
    
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center_align
    
    # Filas de datos
    for row_data in datos:
        row_values = [str(val) if val is not None else "" for val in row_data.values()]
        ws.append(row_values)
        
    # Auto-ajustar el ancho de las columnas
    for col in ws.columns:
        max_len = 0
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)
        
    # Guardar en memoria
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    
    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response



def exportar_pdf_general_consolidado(context, nombre_archivo="Reporte_General_Consolidado"):
    """Genera un único PDF multi-sección con el resumen general del sistema."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    story = []
    styles = getSampleStyleSheet()

    titulo_style = ParagraphStyle(
        'GenTitulo', parent=styles['Heading1'],
        fontName='Helvetica-Bold', fontSize=15,
        textColor=colors.HexColor('#1e293b'), spaceAfter=3
    )
    subtitulo_style = ParagraphStyle(
        'GenSub', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10.5,
        textColor=colors.HexColor('#0f766e'), spaceBefore=12, spaceAfter=5
    )
    meta_style = ParagraphStyle(
        'GenMeta', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8.5,
        textColor=colors.HexColor('#475569'), spaceAfter=10
    )
    body_style = ParagraphStyle(
        'GenBody', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5
    )
    body_bold = ParagraphStyle(
        'GenBodyBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5
    )
    body_right = ParagraphStyle(
        'GenBodyRight', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5, alignment=2
    )
    body_right_bold = ParagraphStyle(
        'GenBodyRightBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5, alignment=2
    )

    def fmt_money(val):
        try:
            return f"C${float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#1e293b', right_cols=None):
        if not data_rows:
            return Paragraph("No hay registros para mostrar en esta sección.", body_style)
        right_cols = set(right_cols or [])
        table_data = []
        header_cells = [
            Paragraph(
                f"<b>{h}</b>",
                ParagraphStyle(
                    f'GH_{idx}', parent=styles['Normal'],
                    fontName='Helvetica-Bold', fontSize=7.5,
                    textColor=colors.whitesmoke,
                    alignment=2 if idx in right_cols else 0
                )
            )
            for idx, h in enumerate(headers)
        ]
        table_data.append(header_cells)

        for r_idx, row in enumerate(data_rows):
            is_total = str(row[0] if row else '').upper().startswith('TOTAL')
            row_cells = []
            for c_idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    txt = str(val if val is not None else '')
                    if c_idx in right_cols:
                        row_cells.append(Paragraph(txt, body_right_bold if is_total else body_right))
                    else:
                        row_cells.append(Paragraph(txt, body_bold if is_total else body_style))
            table_data.append(row_cells)

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
        ]
        for idx in range(1, len(table_data)):
            if idx % 2 == 0:
                style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f8fafc')))
        if str(data_rows[-1][0] if data_rows[-1] else '').upper().startswith('TOTAL'):
            style_cmds.append(('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')))
        t.setStyle(TableStyle(style_cmds))
        return t

    empresa_nombre = context.get('empresa_nombre') or 'FerDel'
    periodo_txt = context.get('periodo_texto') or 'Histórico completo'
    secciones = context.get('secciones') or {}

    story.append(Paragraph(f"{empresa_nombre} - REPORTE GENERAL CONSOLIDADO", titulo_style))
    story.append(Paragraph(
        f"Período: {periodo_txt}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        meta_style
    ))

    # 1. Resumen Ejecutivo
    if secciones.get('resumen', True):
        res = context.get('resumen') or {}
        story.append(Paragraph("1. Resumen Ejecutivo", subtitulo_style))
        res_rows = [
            ["Total Ventas del Período (Oficina + Ruta)", fmt_money(res.get('total_ventas', 0))],
            ["  - Ventas de Contado", fmt_money(res.get('ventas_contado', 0))],
            ["  - Ventas al Crédito", fmt_money(res.get('ventas_credito', 0))],
            ["Total Cobros y Abonos Recibidos (CxC)", fmt_money(res.get('total_cobros', 0))],
            ["Total Gastos Operativos (Oficina + Ruta)", fmt_money(res.get('total_gastos', 0))],
            ["Cartera Pendiente por Cobrar (Clientes)", fmt_money(res.get('saldo_cxc_total', 0))],
            ["Deuda Pendiente por Pagar (Proveedores)", fmt_money(res.get('saldo_cxp_total', 0))],
            ["Cruces de Cuentas Activos en el Período", fmt_money(res.get('total_cruces', 0))],
        ]
        story.append(crear_tabla(
            ["Indicador Clave", "Monto"],
            res_rows,
            col_widths=[390, 165],
            header_bg='#0f172a',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 2. Clientes con sus Saldos Actualizados
    if secciones.get('clientes', True):
        story.append(Paragraph("2. Clientes con Saldos Actualizados", subtitulo_style))
        clientes = context.get('clientes') or []
        cli_rows = []
        tot_saldo = 0.0
        tot_vencido = 0.0
        for c in clientes:
            s = float(c.get('Saldo_Actual') or 0)
            v = float(c.get('Monto_Vencido') or 0)
            tot_saldo += s
            tot_vencido += v
            cli_rows.append([
                c.get('Nombre') or 'N/A',
                c.get('Telefono') or 'N/A',
                c.get('Perfil') or 'General',
                str(c.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if cli_rows:
            cli_rows.append([f"TOTAL ({len(clientes)} clientes)", "", "", "", fmt_money(tot_vencido), fmt_money(tot_saldo)])
        story.append(crear_tabla(
            ["Cliente", "Teléfono", "Perfil", "Docs.", "Vencido", "Saldo Actual"],
            cli_rows,
            col_widths=[165, 75, 75, 40, 100, 100],
            header_bg='#1e3a8a',
            right_cols={3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 3. Resumen de Ventas
    if secciones.get('ventas', True):
        story.append(Paragraph("3. Detalle de Ventas del Período", subtitulo_style))
        ventas = context.get('ventas') or []
        v_rows = []
        tot_v = 0.0
        for v in ventas:
            m = float(v.get('Total_Venta') or 0)
            tot_v += m
            f_val = v.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            v_rows.append([
                f_str,
                v.get('Origen') or 'OFICINA',
                v.get('Factura_Numero') or '',
                v.get('Cliente') or '',
                v.get('Vendedor') or '',
                v.get('Tipo_Venta') or '',
                fmt_money(m),
            ])
        if v_rows:
            v_rows.append([f"TOTAL ({len(ventas)} facturas)", "", "", "", "", "", fmt_money(tot_v)])
        story.append(crear_tabla(
            ["Fecha", "Origen", "Factura", "Cliente", "Vendedor", "Tipo", "Total"],
            v_rows,
            col_widths=[60, 52, 62, 138, 88, 60, 95],
            header_bg='#065f46',
            right_cols={6}
        ))
        story.append(Spacer(1, 6))

    # 4. Desempeño de Vendedores
    if secciones.get('vendedores', True):
        story.append(Paragraph("4. Desempeño por Vendedor", subtitulo_style))
        vendedores = context.get('vendedores') or []
        vend_rows = []
        t_fac = 0
        t_vend = 0.0
        t_cont = 0.0
        t_cred = 0.0
        t_cobr = 0.0
        for vd in vendedores:
            facs = int(vd.get('Facturas') or 0)
            tv = float(vd.get('Total_Vendido') or 0)
            tc = float(vd.get('Contado') or 0)
            tcr = float(vd.get('Credito') or 0)
            tcb = float(vd.get('Total_Cobrado') or 0)
            t_fac += facs
            t_vend += tv
            t_cont += tc
            t_cred += tcr
            t_cobr += tcb
            vend_rows.append([
                vd.get('Vendedor') or 'N/A',
                str(facs),
                fmt_money(tc),
                fmt_money(tcr),
                fmt_money(tv),
                fmt_money(tcb),
            ])
        if vend_rows:
            vend_rows.append([
                f"TOTAL ({len(vendedores)} vendedores)",
                str(t_fac),
                fmt_money(t_cont),
                fmt_money(t_cred),
                fmt_money(t_vend),
                fmt_money(t_cobr),
            ])
        story.append(crear_tabla(
            ["Vendedor", "Fact.", "Contado", "Crédito", "Total Vendido", "Cobros/Abonos"],
            vend_rows,
            col_widths=[145, 40, 90, 90, 95, 95],
            header_bg='#4338ca',
            right_cols={1, 2, 3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 5. Proveedores (CxP) y Flujo de Caja
    if secciones.get('proveedores_caja', True):
        story.append(Paragraph("5. Proveedores (CxP) y Flujo de Caja", subtitulo_style))
        proveedores = context.get('proveedores') or []
        prov_rows = []
        tot_cxp = 0.0
        tot_cxp_v = 0.0
        for p in proveedores:
            s = float(p.get('Saldo_Pendiente') or 0)
            v = float(p.get('Monto_Vencido') or 0)
            tot_cxp += s
            tot_cxp_v += v
            prov_rows.append([
                p.get('Nombre') or 'N/A',
                str(p.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if prov_rows:
            prov_rows.append([f"TOTAL ({len(proveedores)} proveedores)", "", fmt_money(tot_cxp_v), fmt_money(tot_cxp)])
        story.append(crear_tabla(
            ["Proveedor", "Docs. Pend.", "Vencido", "Saldo por Pagar"],
            prov_rows,
            col_widths=[255, 70, 115, 115],
            header_bg='#9a3412',
            right_cols={1, 2, 3}
        ))
        story.append(Spacer(1, 6))

        caja = context.get('caja') or {}
        caja_rows = [
            ["Total Entradas en Caja (Oficina)", fmt_money(caja.get('entradas', 0))],
            ["Total Salidas en Caja (Oficina)", fmt_money(caja.get('salidas', 0))],
            ["TOTAL FLUJO NETO DE CAJA", fmt_money(caja.get('neto', 0))],
        ]
        story.append(crear_tabla(
            ["Flujo de Caja Oficina (Período)", "Monto"],
            caja_rows,
            col_widths=[390, 165],
            header_bg='#334155',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 6. Cruces de Cuentas
    if secciones.get('cruces', True):
        story.append(Paragraph("6. Cruces de Cuentas del Período", subtitulo_style))
        cruces = context.get('cruces') or []
        cr_rows = []
        tot_cr = 0.0
        for cr in cruces:
            m = float(cr.get('Monto_Total') or 0)
            if (cr.get('Estado') or 'Activo') == 'Activo':
                tot_cr += m
            f_val = cr.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            cr_rows.append([
                f"#{cr.get('ID_Cruce')}",
                f_str,
                cr.get('Cliente') or 'N/A',
                cr.get('Proveedor') or 'N/A',
                cr.get('Origen') or 'MANUAL',
                cr.get('Estado') or 'Activo',
                fmt_money(m),
            ])
        if cr_rows:
            cr_rows.append([f"TOTAL ACTIVOS ({len(cruces)} cruces)", "", "", "", "", "", fmt_money(tot_cr)])
        story.append(crear_tabla(
            ["ID", "Fecha", "Cliente", "Proveedor", "Origen", "Estado", "Monto"],
            cr_rows,
            col_widths=[38, 60, 130, 130, 62, 50, 85],
            header_bg='#0f766e',
            right_cols={6}
        ))

    doc.build(story)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_pdf(datos, nombre_archivo):
    """Exportar datos a PDF de manera estructurada y limpia"""
    if not datos:
        return "No hay datos para exportar", 400
        
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    
    # Usar landscape (apaisado) si hay muchas columnas (> 6) para que quepa bien
    headers = list(datos[0].keys())
    use_landscape = len(headers) > 6
    pagesize = landscape(letter) if use_landscape else letter
    
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, 
        pagesize=pagesize,
        rightMargin=36, 
        leftMargin=36, 
        topMargin=36, 
        bottomMargin=36
    )
    
    story = []
    styles = getSampleStyleSheet()
    
    # Título del reporte
    titulo_style = ParagraphStyle(
        'TituloReporte',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#2c5e2e'),
        spaceAfter=15
    )
    
    fecha_style = ParagraphStyle(
        'FechaReporte',
        parent=styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=9,
        textColor=colors.HexColor('#64748b'),
        spaceAfter=20
    )
    
    # Formatear el nombre del archivo para el título
    titulo_limpio = nombre_archivo.replace('_', ' ').replace('-', ' ').title()
    story.append(Paragraph(f"Reporte de {titulo_limpio}", titulo_style))
    story.append(Paragraph(f"Generado el: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fecha_style))
    
    # Preparar tabla
    table_data = [headers]
    
    body_style = ParagraphStyle(
        'TableBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10
    )
    
    for row in datos:
        row_cells = []
        for val in row.values():
            val_str = str(val) if val is not None else ""
            row_cells.append(Paragraph(val_str, body_style))
        table_data.append(row_cells)
    
    # Ajustar ancho de las columnas proporcionalmente
    col_width = (doc.width) / len(headers)
    t = Table(table_data, colWidths=[col_width] * len(headers))
    
    # Estilo de tabla
    t_style = TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#2c5e2e')),
        ('TEXTCOLOR', (0,0), (-1,0), colors.whitesmoke),
        ('ALIGN', (0,0), (-1,-1), 'LEFT'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('BOTTOMPADDING', (0,0), (-1,0), 8),
        ('TOPPADDING', (0,0), (-1,0), 8),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#e2e8f0')),
        ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor('#f8fafc')]),
        ('TOPPADDING', (0,1), (-1,-1), 6),
        ('BOTTOMPADDING', (0,1), (-1,-1), 6),
    ])
    t.setStyle(t_style)
    story.append(t)
    
    doc.build(story)
    buffer.seek(0)
    
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response



def exportar_pdf_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta formal del cliente (facturas pendientes, abonos y saldo) a PDF usando ReportLab."""
    import os
    from xml.sax.saxutils import escape
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage, PageBreak
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=30,
        leftMargin=30,
        topMargin=28,
        bottomMargin=32
    )

    story = []
    styles = getSampleStyleSheet()

    def esc(val):
        return escape(str(val if val is not None else ''))

    def fmt_money(val):
        try:
            return f"C$ {float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$ 0.00"

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    # Estilos tipográficos
    empresa_style = ParagraphStyle(
        'EmpresaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=13, leading=16, textColor=colors.HexColor('#0f172a')
    )
    empresa_meta_style = ParagraphStyle(
        'EmpresaMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569')
    )
    doc_title_style = ParagraphStyle(
        'DocTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=14, leading=17, textColor=colors.HexColor('#2c5e2e'), alignment=2
    )
    doc_meta_style = ParagraphStyle(
        'DocMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569'), alignment=2
    )
    section_style = ParagraphStyle(
        'SectionTitle', parent=styles['Heading2'], fontName='Helvetica-Bold',
        fontSize=10.5, leading=13, textColor=colors.HexColor('#0f172a'),
        spaceBefore=12, spaceAfter=5
    )
    th_left = ParagraphStyle(
        'THLeft', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=0
    )
    th_right = ParagraphStyle(
        'THRight', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=2
    )
    th_center = ParagraphStyle(
        'THCenter', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=1
    )
    td_left = ParagraphStyle(
        'TDLeft', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=0
    )
    td_left_bold = ParagraphStyle(
        'TDLeftBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=0
    )
    td_right = ParagraphStyle(
        'TDRight', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=2
    )
    td_right_bold = ParagraphStyle(
        'TDRightBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=2
    )
    td_right_danger = ParagraphStyle(
        'TDRightDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#b91c1c'), alignment=2
    )
    td_right_success = ParagraphStyle(
        'TDRightSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#047857'), alignment=2
    )
    td_center = ParagraphStyle(
        'TDCenter', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=1
    )
    kpi_label_style = ParagraphStyle(
        'KPILabel', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7, leading=9, textColor=colors.HexColor('#475569'), alignment=1
    )
    kpi_val_style = ParagraphStyle(
        'KPIVal', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#0f172a'), alignment=1
    )
    kpi_val_danger = ParagraphStyle(
        'KPIValDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#b91c1c'), alignment=1
    )
    kpi_val_success = ParagraphStyle(
        'KPIValSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#047857'), alignment=1
    )
    nota_style = ParagraphStyle(
        'NotaFooter', parent=styles['Normal'], fontName='Helvetica-Oblique',
        fontSize=7.5, leading=10, textColor=colors.HexColor('#475569')
    )

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    incluir_guia = context.get('incluir_guia', True)
    agrupar_abonos = (context.get('agrupar_abonos') or 'fecha').strip().lower()
    if agrupar_abonos not in ('fecha', 'factura', 'lista'):
        agrupar_abonos = 'fecha'
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

    # Respaldo por si llaman al exportador sin abonos_por_fecha / abonos_por_factura precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_key': _fk, 'fecha_label': _fl, 'total_abonado': 0.0,
                    'cantidad': 0, 'documentos': [], 'facturas_unicas': {},
                    'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            _g['cantidad_facturas'] = len(_g['facturas_unicas'])
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({
                'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0),
                'metodo': _ab.get('Metodo_Pago') or 'Efectivo', 'vendedor': _ab.get('Vendedor') or 'Sistema'
            })
        abonos_por_factura = list(_gfac_map.values())

    # 1. Encabezado corporativo
    nombre_empresa = empresa.get('Nombre_Empresa') or 'FERDEL'
    emp_lines = [f"<b>{esc(nombre_empresa)}</b>"]
    if empresa.get('RUC'):
        emp_lines.append(f"RUC: {esc(empresa.get('RUC'))}")
    if empresa.get('Telefono'):
        emp_lines.append(f"Tel: {esc(empresa.get('Telefono'))}")
    if empresa.get('Direccion'):
        emp_lines.append(esc(empresa.get('Direccion')))

    logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'ferdel.png')
    left_block = Paragraph("<br/>".join(emp_lines), empresa_meta_style)
    if os.path.exists(logo_path):
        try:
            logo_img = RLImage(logo_path, width=48, height=48)
            left_block = Table(
                [[logo_img, Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)]],
                colWidths=[54, doc.width * 0.50 - 54]
            )
            left_block.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
        except Exception:
            left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)
    else:
        left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)

    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {esc(fecha_inicio)} al {esc(fecha_fin)}"
    elif fecha_inicio:
        periodo_txt = f"Desde {esc(fecha_inicio)}"
    elif fecha_fin:
        periodo_txt = f"Hasta {esc(fecha_fin)}"

    estado_lbl_map = {
        'AL DÍA': 'Cuenta al día',
        'EN MORA / VENCIDO': 'Tiene saldo vencido',
        'PENDIENTE AL CORRIENTE': 'Saldo pendiente (al día)',
        'SIN DEUDA': 'Sin deuda',
    }
    estado_raw = resumen.get('estado_crediticio', 'N/A')
    estado_amigable = estado_lbl_map.get(estado_raw, estado_raw)

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período pagos:</b> {periodo_txt}<br/>"
        f"<b>Estado:</b> {esc(estado_amigable)}",
        doc_meta_style
    )

    header_table = Table([[left_block, right_block]], colWidths=[doc.width * 0.52, doc.width * 0.48])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    # Variables de resumen reutilizadas tanto en la Guía (Pág. 1) como en el Estado de Cuenta (Pág. 2)
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_facturado_pend = float(resumen.get('total_facturado_pendiente') or 0)
    total_abonado_pend = float(resumen.get('total_abonado_a_pendientes') or 0)
    total_abonado_hist = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)
    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)

    # --- PÁGINA 1 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA EXPLICATIVA PARA EL CLIENTE ---
    if incluir_guia:
        guia_title_style = ParagraphStyle(
            'GuiaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=13, leading=16, textColor=colors.HexColor('#0f172a'), spaceAfter=4
        )
        guia_intro_style = ParagraphStyle(
            'GuiaIntro', parent=styles['Normal'], fontName='Helvetica',
            fontSize=9, leading=13, textColor=colors.HexColor('#334155')
        )
        guia_card_title = ParagraphStyle(
            'GuiaCardTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=9.2, leading=12.5, textColor=colors.HexColor('#0f172a'), spaceAfter=3
        )
        guia_card_body = ParagraphStyle(
            'GuiaCardBody', parent=styles['Normal'], fontName='Helvetica',
            fontSize=8.4, leading=12, textColor=colors.HexColor('#334155')
        )
        guia_right = Paragraph(
            f"<font size='12.5' color='#2c5e2e'><b>GUÍA DE LECTURA</b></font><br/>"
            f"<font size='8.5' color='#0f172a'><b>Estado de Cuenta del Cliente</b></font><br/>"
            f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
            f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}",
            doc_meta_style
        )
        guia_header = Table([[left_block, guia_right]], colWidths=[doc.width * 0.52, doc.width * 0.48])
        guia_header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(guia_header)
        story.append(Spacer(1, 14))

        nombre_cli = esc(cliente.get('Nombre') or 'Estimado cliente')
        story.append(Paragraph(f"Estimado/a {nombre_cli},", guia_title_style))
        story.append(Paragraph(
            f"Le compartimos su <b>Estado de Cuenta</b> emitido por <b>{esc(nombre_empresa)}</b> al <b>{esc(fecha_emision)}</b>. "
            "Para que pueda revisar sus saldos e historial con total claridad, esta primera página le explica de forma sencilla "
            "cómo está organizada cada sección del documento que encontrará a partir de la siguiente hoja.",
            guia_intro_style
        ))
        story.append(Spacer(1, 12))

        # Recuadro de resumen rápido personalizado
        if saldo_total <= 0.01:
            linea_saldo = f"<b>Total a Pagar Hoy:</b> <font color='#047857'><b>{fmt_money(0)}</b></font> — Su cuenta se encuentra al día sin saldo pendiente."
        else:
            extra_sin_doc = f" (incluye {fmt_money(saldo_sin_doc)} de saldo anterior sin factura)" if saldo_sin_doc > 0.01 else ""
            estado_mora_txt = (
                f" De ese total, <font color='#b91c1c'><b>{fmt_money(monto_vencido)}</b></font> corresponden a {cant_venc} factura(s) vencida(s)."
                if monto_vencido > 0.01 else " Todas sus facturas pendientes están dentro de plazo."
            )
            linea_saldo = (
                f"<b>Total a Pagar Hoy:</b> <font color='#b91c1c'><b>{fmt_money(saldo_total)}</b></font> "
                f"en <b>{cant_pend}</b> factura(s) pendiente(s){extra_sin_doc}.{estado_mora_txt}"
            )

        if ultimo_abono:
            u_doc_txt = f" (aplicado a {esc(ultimo_abono.get('Documento'))})" if ultimo_abono.get('Documento') else ""
            linea_ult = (
                f"<b>Último Pago Recibido:</b> <font color='#047857'><b>{fmt_money(ultimo_abono.get('Monto_Aplicado') or 0)}</b></font> "
                f"el <b>{fmt_date(ultimo_abono.get('Fecha'))}</b>{u_doc_txt}."
            )
        else:
            linea_ult = "<b>Último Pago Recibido:</b> No se registran abonos en el período consultado."

        resumen_rapido_box = Table([[
            Paragraph(
                "<font size='9' color='#2c5e2e'><b>RESUMEN RÁPIDO DE SU CUENTA HOY</b></font><br/><br/>"
                f"&bull; {linea_saldo}<br/>"
                f"&bull; {linea_ult}<br/>"
                f"&bull; <b>Estado actual:</b> {esc(estado_amigable)}",
                ParagraphStyle('GuiaResumen', parent=guia_card_body, leading=13)
            )
        ]], colWidths=[doc.width])
        resumen_rapido_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f0fdf4')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#86efac')),
            ('LINEBEFORE', (0, 0), (0, -1), 4, colors.HexColor('#2c5e2e')),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('LEFTPADDING', (0, 0), (-1, -1), 12),
            ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ]))
        story.append(resumen_rapido_box)
        story.append(Spacer(1, 14))

        story.append(Paragraph("¿CÓMO LEER SU ESTADO DE CUENTA?", ParagraphStyle(
            'GuiaSubH', parent=section_style, fontSize=10, spaceBefore=0, spaceAfter=8, textColor=colors.HexColor('#2c5e2e')
        )))

        if agrupar_abonos == 'factura':
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por número de factura</b>: por cada factura verá "
                "el total facturado, cuánto se ha abonado acumulado, las <b>fechas exactas en que se registró cada abono</b> "
                "con su monto, y el saldo actual de esa factura."
            )
        elif agrupar_abonos == 'lista':
            txt_pagos_modo = (
                "En la Sección 2 encontrará el <b>detalle individual de cada pago</b> registrado en orden cronológico, "
                "indicando la fecha, el número de factura al que se aplicó, el total de esa factura, el monto abonado "
                "y la forma de pago."
            )
        else:
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por fecha de registro</b>: cada fila muestra el día del pago, "
                "el <b>monto total entregado esa fecha</b> y el detalle exacto de a qué número(s) de factura se aplicó ese dinero."
            )

        tel_emp = (empresa.get('Telefono') or '').strip()
        contacto_txt = f" al teléfono <b>{esc(tel_emp)}</b>" if tel_emp else " con nuestra área de administración"

        guia_bloques = [
            (
                "1. Facturas Pendientes de Pago (Sección 1)",
                "Esta tabla muestra <b>únicamente las facturas que aún están vigentes con saldo por pagar</b> al día de hoy. "
                "Las facturas que ya quedaron canceladas en C$ 0.00 no se muestran aquí para mantener su saldo claro. "
                "En cada fila verá el <b>N° de Factura</b>, su fecha de <b>Vencimiento</b>, lo <b>Facturado</b>, lo <b>Abonado</b> "
                "(con las fechas de sus abonos) y lo que queda <b>Por Pagar</b> (<i>Facturado menos Abonado = Por Pagar</i>).",
                '#f8fafc', '#cbd5e1', '#0f172a'
            ),
            (
                "2. ¿Por qué «Abonado en Pendientes» puede ser menor que su último pago?",
                "Este es un punto muy importante: cuando usted entrega un pago que <b>cancela por completo una factura anterior</b> "
                "y queda un sobrante, el sistema primero liquida esa factura anterior (la cual sale de pendientes porque ya está pagada) "
                "y aplica el <b>restante como abono parcial a la siguiente factura vigente</b>. Por eso, en <i>Facturado y Abonado (Pendientes)</i> "
                "solo se refleja la parte aplicada a facturas que aún debe hoy, mientras que en <b>Último Pago Recibido</b> y en "
                "<b>Pagos Recibidos (Sección 2)</b> siempre verá el <b>monto completo</b> que usted entregó.",
                '#fffbeb', '#fcd34d', '#d97706'
            ),
            (
                "3. Pagos Recibidos y Fechas de Registro (Sección 2)",
                txt_pagos_modo,
                '#f8fafc', '#cbd5e1', '#2c5e2e'
            ),
            (
                "4. Consultas, Aclaraciones y Comprobantes Recientes",
                f"Si usted realizó un pago muy reciente que todavía no aparece reflejado en este estado de cuenta, "
                f"por favor compártanos su comprobante o recibo{contacto_txt} para verificarlo y actualizar su cuenta de inmediato.",
                '#f8fafc', '#cbd5e1', '#2563eb'
            ),
        ]

        for b_titulo, b_cuerpo, bg_hex, border_hex, accent_hex in guia_bloques:
            card = Table([[
                Paragraph(b_titulo, guia_card_title),
            ], [
                Paragraph(b_cuerpo, guia_card_body),
            ]], colWidths=[doc.width])
            card.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                ('BOX', (0, 0), (-1, -1), 0.65, colors.HexColor(border_hex)),
                ('LINEBEFORE', (0, 0), (0, -1), 3.5, colors.HexColor(accent_hex)),
                ('TOPPADDING', (0, 0), (-1, 0), 7),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 1),
                ('TOPPADDING', (0, 1), (-1, 1), 1),
                ('BOTTOMPADDING', (0, 1), (-1, 1), 7),
                ('LEFTPADDING', (0, 0), (-1, -1), 10),
                ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ]))
            story.append(card)
            story.append(Spacer(1, 8))

        story.append(Spacer(1, 8))
        story.append(Paragraph(
            "<i>&rarr; A continuación, en la siguiente página encontrará el Estado de Cuenta completo con el detalle de sus facturas y pagos.</i>",
            ParagraphStyle('GuiaNext', parent=nota_style, fontSize=8.2, alignment=1, textColor=colors.HexColor('#2c5e2e'))
        ))
        story.append(PageBreak())

    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>Código:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'N/A')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}  |  <b>Ruta:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.52, doc.width * 0.48])
    t_cliente.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
    ]))
    story.append(t_cliente)
    story.append(Spacer(1, 10))

    # 3. Resumen Ejecutivo (3 bloques claros)

    ks_style = ParagraphStyle('KpiSub', parent=kpi_label_style, fontName='Helvetica', fontSize=6.8, leading=9)
    ks_left = ParagraphStyle('KpiSubL', parent=td_left, fontSize=7.2, leading=10)

    bloque_1_sub = f"En {cant_pend} factura(s) pendiente(s)" if cant_pend > 0 else ("Sin saldo pendiente" if saldo_total <= 0.01 else "Saldo anterior sin factura")
    if saldo_sin_doc > 0.01 and cant_pend > 0:
        bloque_1_sub += f"<br/>(+ {fmt_money(saldo_sin_doc)} sin factura)"

    bloque_2_body = (
        f"<b>Facturado:</b> {fmt_money(total_facturado_pend)}<br/>"
        f"<b>Abonado:</b> <font color='#047857'>{fmt_money(total_abonado_pend)}</font><br/>"
        + (f"<b>Vencido ({cant_venc}):</b> <font color='#b91c1c'>{fmt_money(monto_vencido)}</font>"
           if monto_vencido > 0.01 else "<font color='#047857'>Sin facturas vencidas</font>")
    )

    if ultimo_abono:
        ult_doc = f" · {esc(ultimo_abono.get('Documento'))}" if ultimo_abono.get('Documento') else ""
        bloque_3_val = Paragraph(fmt_money(ultimo_abono.get('Monto_Aplicado') or 0), kpi_val_success)
        bloque_3_sub = Paragraph(
            f"{fmt_date(ultimo_abono.get('Fecha'))} · {esc(ultimo_abono.get('Metodo_Pago') or 'Efectivo')}{ult_doc}<br/>"
            f"Historial: <b>{fmt_money(total_abonado_hist)}</b> ({cant_abonos} pagos)",
            ks_style
        )
    else:
        bloque_3_val = Paragraph("—", kpi_val_style)
        bloque_3_sub = Paragraph("Sin pagos registrados en el período", ks_style)

    kpi_table = Table([
        [
            Paragraph("TOTAL A PAGAR HOY", kpi_label_style),
            Paragraph("FACTURADO Y ABONADO (PENDIENTES)", kpi_label_style),
            Paragraph("ÚLTIMO PAGO RECIBIDO", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(bloque_2_body, ks_left),
            bloque_3_val,
        ],
        [
            Paragraph(bloque_1_sub, ks_style),
            Paragraph("", ks_style),
            bloque_3_sub,
        ]
    ], colWidths=[doc.width * 0.32, doc.width * 0.34, doc.width * 0.34])
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('SPAN', (1, 1), (1, 2)),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes or saldo_sin_doc > 0.01:
        pend_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Vencimiento / Estado", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Por Pagar", th_right),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            dias_mora = int(c.get('Dias_Vencido') or 0)
            dias_para_vencer = c.get('Dias_Para_Vencer')
            if c.get('Esta_Vencida'):
                estado_tag = f"<font color='#b91c1c'><b>Vencida ({dias_mora} d)</b></font>" if dias_mora > 0 else "<font color='#b91c1c'><b>Vencida</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer == 0:
                estado_tag = "<font color='#b45309'><b>Vence hoy</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer <= 7:
                estado_tag = f"<font color='#b45309'><b>Vence en {dias_para_vencer} d</b></font>"
            else:
                estado_tag = "<font color='#047857'>Al día</font>"

            ab_fechas = c.get('Abonos_Fechas') or []
            fechas_str = ""
            if ab_fechas:
                f_list = [af.get('fecha', '') for af in ab_fechas[:3] if af.get('fecha')]
                extra_f = f" (+{len(ab_fechas) - 3})" if len(ab_fechas) > 3 else ""
                fechas_str = f"<br/><font size='6.3' color='#64748b'>{esc(', '.join(f_list))}{extra_f}</font>"

            num_doc = esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}")
            pend_rows.append([
                Paragraph(f"<b>{num_doc}</b><br/><font size='6.5' color='#64748b'>Emitida: {fmt_date(c.get('Fecha'))}</font>", td_left),
                Paragraph(f"{fmt_date(c.get('Fecha_Vencimiento'))}<br/><font size='6.8'>{estado_tag}</font>", td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(f"{fmt_money(abon)}{fechas_str}", td_right_success if abon > 0.01 else td_right),
                Paragraph(fmt_money(pend), td_right_danger if c.get('Esta_Vencida') else td_right_bold),
            ])

        if saldo_sin_doc > 0.01:
            pend_rows.append([
                Paragraph("<b>Saldo anterior / ajuste</b><br/><font size='6.5' color='#64748b'>Sin número de factura asignado</font>", td_left),
                Paragraph("—", td_center),
                Paragraph("—", td_right),
                Paragraph("—", td_right),
                Paragraph(fmt_money(saldo_sin_doc), td_right_bold),
            ])

        pend_rows.append([
            Paragraph(f"TOTAL PENDIENTE ({len(cuentas_pendientes)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_orig) if cuentas_pendientes else "—", td_right_bold),
            Paragraph(fmt_money(sum_abon) if sum_abon > 0.01 else "C$ 0.00", td_right_success),
            Paragraph(fmt_money(saldo_total), td_right_danger),
        ])

        w_pend = [doc.width * 0.27, doc.width * 0.21, doc.width * 0.17, doc.width * 0.18, doc.width * 0.17]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>¡Todo al día!</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
            ParagraphStyle('OKBox', parent=td_left, textColor=colors.HexColor('#065f46'))
        )]], colWidths=[doc.width])
        ok_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ecfdf5')),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#10b981')),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(ok_box)

    # 5. Sección 2: Pagos Recibidos (agrupados por fecha, por factura o individual)
    if agrupar_abonos == 'factura' and abonos_por_factura:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FACTURA)", section_style))
        ab_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Facturado", th_right),
            Paragraph("Total Abonado", th_right),
            Paragraph("Fechas en que se Registraron los Abonos", th_left),
            Paragraph("Saldo", th_right),
        ]]
        sum_abonos = 0.0
        for gfac in abonos_por_factura:
            tot_ab = float(gfac.get('total_abonado') or 0)
            sum_abonos += tot_ab
            m_fact = gfac.get('monto_facturado')
            s_pend = gfac.get('saldo_pendiente')
            fechas_txt = ", ".join(
                f"<b>{esc(f.get('fecha', ''))}</b> ({fmt_money(f.get('monto') or 0)})"
                for f in (gfac.get('fechas') or [])
            )
            if s_pend is None:
                saldo_cell = Paragraph("—", td_right)
            elif float(s_pend) <= 0.01:
                saldo_cell = Paragraph("<font color='#047857'><b>Pagada</b></font>", td_right)
            else:
                saldo_cell = Paragraph(fmt_money(s_pend), td_right_danger)
            ab_rows.append([
                Paragraph(f"<b>{esc(gfac.get('documento') or 'Abono a cuenta')}</b><br/><font size='6.5' color='#64748b'>{gfac.get('cantidad', 0)} abono(s)</font>", td_left),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(tot_ab), td_right_success),
                Paragraph(fechas_txt or "—", td_left),
                saldo_cell,
            ])
        ab_rows.append([
            Paragraph(f"TOTAL ABONADO ({len(abonos_por_factura)} factura(s))", td_left_bold),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph(f"{len(historial_abonos)} abono(s) en total", td_left),
            Paragraph("", td_right),
        ])
        w_ab = [doc.width * 0.17, doc.width * 0.14, doc.width * 0.15, doc.width * 0.40, doc.width * 0.14]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_ab)
    elif agrupar_abonos == 'lista' and historial_abonos:
        story.append(Paragraph("2. PAGOS RECIBIDOS (DETALLE INDIVIDUAL)", section_style))
        ab_rows = [[
            Paragraph("Fecha", th_center),
            Paragraph("N° Factura", th_left),
            Paragraph("Total Factura", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            m_fact = ab.get('Monto_Facturado')
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or 'Abono a cuenta'), td_left_bold),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.19, doc.width * 0.16, doc.width * 0.16, doc.width * 0.16, doc.width * 0.17]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_ab)
    elif abonos_por_fecha:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FECHA)", section_style))
        ab_rows = [[
            Paragraph("Fecha Registro", th_center),
            Paragraph("N° Factura(s) / Detalle", th_left),
            Paragraph("Total Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for gf in abonos_por_fecha:
            tot_dia = float(gf.get('total_abonado') or 0)
            sum_abonos += tot_dia
            items_dia = gf.get('items') or []
            if len(items_dia) > 1:
                docs_detalle = "<br/>".join(
                    f"<b>{esc(it.get('Documento') or 'Abono a cuenta')}</b>: {fmt_money(it.get('Monto_Aplicado') or 0)}"
                    for it in items_dia
                )
            else:
                docs_detalle = f"<b>{esc(', '.join(gf.get('documentos') or ['Abono a cuenta']))}</b>"

            ab_rows.append([
                Paragraph(f"<b>{esc(gf.get('fecha_label', ''))}</b><br/><font size='6.5' color='#64748b'>{gf.get('cantidad', 0)} abono(s)</font>", td_center),
                Paragraph(docs_detalle, td_left),
                Paragraph(fmt_money(tot_dia), td_right_success),
                Paragraph(esc(', '.join(gf.get('metodos') or ['Efectivo'])), td_left),
                Paragraph(esc(', '.join(gf.get('vendedores') or ['Sistema'])), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s) en {len(abonos_por_fecha)} fecha(s)", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.36, doc.width * 0.17, doc.width * 0.155, doc.width * 0.155]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 4.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4.5),
        ]))
        story.append(t_ab)
    else:
        story.append(Paragraph("2. PAGOS RECIBIDOS", section_style))
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Facturas Ya Pagadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS YA PAGADAS", section_style))
        sald_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Fecha Emisión", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_sald = 0.0
        sum_sald_ab = 0.0
        for cs in cuentas_saldadas:
            m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
            m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
            sum_sald += m_f
            sum_sald_ab += m_a
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_money(m_f), td_right),
                Paragraph(fmt_money(m_a), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
            ])
        sald_rows.append([
            Paragraph(f"TOTAL PAGADO ({len(cuentas_saldadas)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_sald), td_right_bold),
            Paragraph(fmt_money(sum_sald_ab), td_right_success),
            Paragraph("", td_center),
        ])
        w_sald = [doc.width * 0.28, doc.width * 0.18, doc.width * 0.20, doc.width * 0.20, doc.width * 0.14]
        t_sald = Table(sald_rows, colWidths=w_sald, repeatRows=1)
        t_sald.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_sald)

    # 7. Resumen Final Destacado de Saldo Pendiente
    story.append(Spacer(1, 14))
    resumen_final = Table([[
        Paragraph(
            f"<b>SALDO TOTAL PENDIENTE A PAGAR AL {esc(fecha_emision)}:</b><br/>"
            f"<font size='7.5' color='#475569'>Agradecemos confirmar este estado de cuenta y programar el pago de las facturas vencidas o por vencer.</font>",
            ParagraphStyle('FinL', parent=td_left, fontSize=9, leading=12)
        ),
        Paragraph(
            f"<b>{fmt_money(saldo_total)}</b>",
            ParagraphStyle('FinR', parent=td_right, fontSize=14, leading=16,
                           textColor=colors.HexColor('#b91c1c') if saldo_total > 0 else colors.HexColor('#047857'))
        )
    ]], colWidths=[doc.width * 0.70, doc.width * 0.30])
    resumen_final.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fef2f2') if saldo_total > 0 else colors.HexColor('#ecfdf5')),
        ('BOX', (0, 0), (-1, -1), 1.2, colors.HexColor('#dc2626') if saldo_total > 0 else colors.HexColor('#10b981')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(resumen_final)

    story.append(Spacer(1, 10))
    story.append(Paragraph(
        f"Documento emitido electrónicamente por {esc(nombre_empresa)}. "
        "Si ya realizó un pago reciente que no figura en este reporte, por favor comparta su comprobante para su pronta verificación.",
        nota_style
    ))

    doc.build(story)
    buffer.seek(0)

    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_excel_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta del cliente a un libro Excel (.xlsx) multi-hoja."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = openpyxl.Workbook()

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_guia = context.get('incluir_guia', True)
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

    # Respaldo si abonos_por_fecha / abonos_por_factura no vienen precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_label': _fl, 'total_abonado': 0.0, 'cantidad': 0,
                    'documentos': [], 'facturas_unicas': {}, 'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0)})
        abonos_por_factura = list(_gfac_map.values())

    primary_fill = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid")
    dark_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    light_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )
    font_title = Font(name="Calibri", size=14, bold=True, color="2C5E2E")
    font_sec = Font(name="Calibri", size=11, bold=True, color="0F172A")
    font_header = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_regular = Font(name="Calibri", size=10, color="1E293B")
    font_danger = Font(name="Calibri", size=10, bold=True, color="B91C1C")
    font_success = Font(name="Calibri", size=10, bold=True, color="047857")
    money_fmt = '"C$" #,##0.00'

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    def auto_width(ws):
        for col in ws.columns:
            max_len = 0
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or "")
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)

    # --- HOJA 0 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA DE LECTURA ---
    if incluir_guia:
        ws_guia = wb.active
        ws_guia.title = "Guía de Lectura"
        ws_res = wb.create_sheet("Resumen")

        ws_guia['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - GUÍA DE LECTURA DEL ESTADO DE CUENTA"
        ws_guia['A1'].font = font_title
        ws_guia.merge_cells('A1:B1')
        ws_guia['A2'] = f"Cliente: {cliente.get('Nombre') or 'N/A'}  |  Fecha de emisión: {fecha_emision}"
        ws_guia['A2'].font = Font(name="Calibri", size=10, italic=True, color="475569")
        ws_guia.merge_cells('A2:B2')

        ult_txt_g = "No se registran pagos en el período consultado."
        if ultimo_abono:
            u_doc_g = f" (aplicado a {ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
            ult_txt_g = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{u_doc_g}."

        tel_emp_g = (empresa.get('Telefono') or '').strip()
        contacto_g = f" al teléfono {tel_emp_g}" if tel_emp_g else " con administración"

        guia_rows = [
            ("RESUMEN RÁPIDO DE SU CUENTA", ""),
            ("Total a Pagar Hoy", f"C$ {float(resumen.get('saldo_total') or 0):,.2f} en {int(resumen.get('total_facturas_pendientes') or 0)} factura(s) pendiente(s)."),
            ("Último Pago Recibido", ult_txt_g),
            ("", ""),
            ("¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?", ""),
            (
                "1. Hoja «Resumen»",
                "Presenta los datos generales del cliente y los totales consolidados de su saldo actual, lo facturado y abonado en facturas pendientes, y su historial de pagos."
            ),
            (
                "2. Hoja «Facturas Pendientes»",
                "Muestra únicamente las facturas que todavía tienen saldo por cancelar hoy. Por cada factura indica el N° de Factura, vencimiento, monto Facturado, lo Abonado (con sus fechas) y lo que queda Por Pagar (Facturado - Abonado = Por Pagar)."
            ),
            (
                "3. ¿Por qué «Abonado en Pendientes» puede ser menor al último pago?",
                "Cuando usted realiza un pago que liquida por completo una factura anterior y sobra dinero, el sistema primero cancela esa factura (la cual sale de pendientes porque ya quedó en C$ 0.00) y aplica el restante como abono parcial a la siguiente factura vigente. Por eso, en Facturas Pendientes solo figura la parte aplicada a facturas aún abiertas, mientras que en las hojas de Abonos siempre aparece el monto completo que usted entregó."
            ),
            (
                "4. Hoja «Abonos por Fecha»",
                "Agrupa todos sus pagos por fecha de registro, mostrando el monto total entregado cada día y a qué número(s) de factura se aplicó."
            ),
            (
                "5. Hoja «Abonos por Factura»",
                "Agrupa sus pagos por N° de Factura, mostrando el monto Facturado, el Total Abonado, el Saldo Actual y todas las fechas en que se registraron sus abonos."
            ),
            (
                "6. Hojas «Detalle de Abonos» y «Facturas Pagadas»",
                "Contienen el listado movimiento por movimiento de cada pago recibido y el historial de las facturas que usted ya canceló por completo."
            ),
            (
                "7. Comprobantes y Aclaraciones",
                f"Si realizó un pago reciente que aún no aparece reflejado, por favor compártanos su comprobante{contacto_g} para actualizar su cuenta de inmediato."
            ),
        ]

        amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
        g_row = 4
        for sec_title, sec_desc in guia_rows:
            c1 = ws_guia.cell(row=g_row, column=1, value=sec_title)
            c2 = ws_guia.cell(row=g_row, column=2, value=sec_desc)
            if sec_title in ("RESUMEN RÁPIDO DE SU CUENTA", "¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?"):
                c1.font = font_header
                c1.fill = primary_fill
                c2.fill = primary_fill
                ws_guia.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=2)
                ws_guia.row_dimensions[g_row].height = 22
            elif sec_title:
                es_alerta = sec_title.startswith("3.")
                c1.font = font_bold
                c1.fill = amber_fill if es_alerta else light_fill
                c1.border = thin_border
                c1.alignment = Alignment(vertical="top", wrap_text=True)
                c2.font = font_regular
                if es_alerta:
                    c2.fill = amber_fill
                c2.border = thin_border
                c2.alignment = Alignment(vertical="top", wrap_text=True)
                lineas_est = max(2, (len(sec_desc) // 78) + 1)
                ws_guia.row_dimensions[g_row].height = max(24, lineas_est * 15)
            g_row += 1

        ws_guia.column_dimensions['A'].width = 36
        ws_guia.column_dimensions['B'].width = 88
    else:
        ws_res = wb.active
        ws_res.title = "Resumen"

    # --- HOJA 1: RESUMEN ---
    ws_res['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - ESTADO DE CUENTA DE CLIENTE"
    ws_res['A1'].font = font_title
    ws_res['A2'] = f"Fecha de emisión: {fecha_emision}"
    ws_res['A2'].font = Font(name="Calibri", size=9, italic=True, color="64748B")
    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {fecha_inicio} al {fecha_fin}"
    elif fecha_inicio:
        periodo_txt = f"Desde {fecha_inicio}"
    elif fecha_fin:
        periodo_txt = f"Hasta {fecha_fin}"
    ws_res['A3'] = f"Período de abonos: {periodo_txt}"
    ws_res['A3'].font = Font(name="Calibri", size=9, italic=True, color="64748B")

    ult_abono_txt = "Sin pagos registrados"
    if ultimo_abono:
        ult_doc = f" ({ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
        ult_abono_txt = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{ult_doc}"

    info_rows = [
        ("DATOS DEL CLIENTE", ""),
        ("Cliente", cliente.get('Nombre') or 'N/A'),
        ("Código", f"#{cliente.get('ID_Cliente', '')}"),
        ("RUC / Cédula", cliente.get('RUC_CEDULA') or 'No registrado'),
        ("Teléfono", cliente.get('Telefono') or 'No registrado'),
        ("Ruta Asignada", cliente.get('Nombre_Ruta') or 'Sin ruta'),
        ("Dirección", cliente.get('Direccion') or 'No registrada'),
        ("Estado Crediticio", resumen.get('estado_crediticio') or 'N/A'),
        ("", ""),
        ("RESUMEN DE SALDOS Y ABONOS", ""),
        ("Total a Pagar Hoy", float(resumen.get('saldo_total') or 0)),
        ("Total Facturado (Pendientes)", float(resumen.get('total_facturado_pendiente') or 0)),
        ("Total Abonado (Pendientes)", float(resumen.get('total_abonado_a_pendientes') or 0)),
        ("Saldo Sin Factura (Anterior/Manual)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Último Pago Recibido", ult_abono_txt),
        ("Total Abonado (Historial / Período)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
        ("Fechas con Abonos Registrados", len(abonos_por_fecha)),
    ]
    money_labels = {
        "Total a Pagar Hoy", "Total Facturado (Pendientes)", "Total Abonado (Pendientes)",
        "Saldo Sin Factura (Anterior/Manual)", "Monto Vencido",
        "Total Abonado (Historial / Período)"
    }
    row_idx = 5
    for label, val in info_rows:
        c1 = ws_res.cell(row=row_idx, column=1, value=label)
        c2 = ws_res.cell(row=row_idx, column=2, value=val)
        if label in ("DATOS DEL CLIENTE", "RESUMEN DE SALDOS Y ABONOS"):
            c1.font = font_header
            c1.fill = primary_fill
            c2.fill = primary_fill
        elif label:
            c1.font = font_bold
            c1.fill = light_fill
            c1.border = thin_border
            c2.border = thin_border
            c2.font = font_regular
            if label in money_labels:
                c2.number_format = money_fmt
                if label in ("Total a Pagar Hoy", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label in ("Total Abonado (Pendientes)", "Total Abonado (Historial / Período)"):
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Facturado", "Abonado", "Fechas de Abonos", "Por Pagar", "Estado", "Observación"
    ]
    ws_pend.append(headers_pend)
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_orig = 0.0
    sum_abon = 0.0
    sum_pend = 0.0
    for c in cuentas_pendientes:
        orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        fechas_ab_str = ", ".join(
            f"{af.get('fecha', '')} (C$ {float(af.get('monto') or 0):,.2f})"
            for af in (c.get('Abonos_Fechas') or [])
        )
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            fechas_ab_str or "-",
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=6).font = font_success if abon > 0.01 else font_regular
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        sum_pend += saldo_sin_doc
        ws_pend.append(["Saldo anterior / ajuste", "-", "-", 0, None, None, "-", saldo_sin_doc, "Pendiente", "Sin número de factura asignado"])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, "", sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).font = font_success
    ws_pend.cell(row=r_tot, column=8).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=8).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: ABONOS AGRUPADOS POR FECHA ---
    ws_af = wb.create_sheet("Abonos por Fecha")
    headers_af = [
        "Fecha de Registro", "Cant. Abonos", "N° Factura(s) Abonadas",
        "Total Abonado", "Forma de Pago", "Recibido por"
    ]
    ws_af.append(headers_af)
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_af = 0.0
    for gf in abonos_por_fecha:
        tot_dia = float(gf.get('total_abonado') or 0)
        sum_af += tot_dia
        items_dia = gf.get('items') or []
        if len(items_dia) > 1:
            docs_txt = ", ".join(
                f"{it.get('Documento') or 'Abono a cuenta'} (C$ {float(it.get('Monto_Aplicado') or 0):,.2f})"
                for it in items_dia
            )
        else:
            docs_txt = ", ".join(gf.get('documentos') or ['Abono a cuenta'])
        ws_af.append([
            gf.get('fecha_label') or '-',
            int(gf.get('cantidad') or 0),
            docs_txt,
            tot_dia,
            ", ".join(gf.get('metodos') or ['Efectivo']),
            ", ".join(gf.get('vendedores') or ['Sistema']),
        ])
        r = ws_af.max_row
        for col_i in range(1, len(headers_af) + 1):
            ws_af.cell(row=r, column=col_i).border = thin_border
        ws_af.cell(row=r, column=4).number_format = money_fmt
        ws_af.cell(row=r, column=4).font = font_success

    ws_af.append(["TOTAL ABONADO", len(historial_abonos), f"{len(abonos_por_fecha)} fecha(s)", sum_af, "", ""])
    r_tot_af = ws_af.max_row
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=r_tot_af, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_af.cell(row=r_tot_af, column=4).number_format = money_fmt
    ws_af.cell(row=r_tot_af, column=4).font = font_success
    auto_width(ws_af)

    # --- HOJA 4: ABONOS AGRUPADOS POR FACTURA ---
    ws_agf = wb.create_sheet("Abonos por Factura")
    headers_agf = [
        "N° Factura", "Cant. Abonos", "Facturado", "Total Abonado",
        "Saldo Actual", "Fechas de Abonos Registrados"
    ]
    ws_agf.append(headers_agf)
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_agf = 0.0
    for gfac in abonos_por_factura:
        tot_ab = float(gfac.get('total_abonado') or 0)
        sum_agf += tot_ab
        m_fact = gfac.get('monto_facturado')
        s_pend = gfac.get('saldo_pendiente')
        fechas_txt = ", ".join(
            f"{f.get('fecha', '')} (C$ {float(f.get('monto') or 0):,.2f})"
            for f in (gfac.get('fechas') or [])
        )
        ws_agf.append([
            gfac.get('documento') or 'Abono a cuenta',
            int(gfac.get('cantidad') or 0),
            float(m_fact) if m_fact is not None else None,
            tot_ab,
            float(s_pend) if s_pend is not None else None,
            fechas_txt or "-"
        ])
        r = ws_agf.max_row
        for col_i in range(1, len(headers_agf) + 1):
            ws_agf.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_agf.cell(row=r, column=3).number_format = money_fmt
        ws_agf.cell(row=r, column=4).number_format = money_fmt
        ws_agf.cell(row=r, column=4).font = font_success
        if s_pend is not None:
            ws_agf.cell(row=r, column=5).number_format = money_fmt
            if float(s_pend) > 0.01:
                ws_agf.cell(row=r, column=5).font = font_danger

    ws_agf.append(["TOTAL ABONADO", len(historial_abonos), "", sum_agf, "", f"{len(abonos_por_factura)} factura(s)"])
    r_tot_agf = ws_agf.max_row
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=r_tot_agf, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_agf.cell(row=r_tot_agf, column=4).number_format = money_fmt
    ws_agf.cell(row=r_tot_agf, column=4).font = font_success
    auto_width(ws_agf)

    # --- HOJA 5: DETALLE INDIVIDUAL DE ABONOS ---
    ws_ab = wb.create_sheet("Detalle de Abonos")
    headers_ab = [
        "Fecha / Hora", "N° Factura", "Total de la Factura", "Abonado",
        "Forma de Pago", "Origen", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        m_fact = float(ab['Monto_Facturado']) if ab.get('Monto_Facturado') is not None else None
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or 'Abono a cuenta',
            m_fact,
            monto,
            ab.get('Metodo_Pago') or 'Efectivo',
            ab.get('Origen') or 'General',
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_ab.cell(row=r, column=3).number_format = money_fmt
        ws_ab.cell(row=r, column=4).number_format = money_fmt
        ws_ab.cell(row=r, column=4).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=8).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", sum_ab, "", "", "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=4).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=4).font = font_success
    auto_width(ws_ab)

    # --- HOJA 6: FACTURAS PAGADAS ---
    ws_sald = wb.create_sheet("Facturas Pagadas")
    headers_sald = ["N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Facturado", "Abonado", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    sum_sald_ab = 0.0
    for cs in cuentas_saldadas:
        m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
        m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
        sum_sald += m_f
        sum_sald_ab += m_a
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m_f,
            m_a,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt
        ws_sald.cell(row=r, column=5).number_format = money_fmt
        ws_sald.cell(row=r, column=5).font = font_success

    ws_sald.append(["TOTAL PAGADO", "", f"{len(cuentas_saldadas)} factura(s)", sum_sald, sum_sald_ab, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).font = font_success
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response



def exportar_pdf_general_consolidado(context, nombre_archivo="Reporte_General_Consolidado"):
    """Genera un único PDF multi-sección con el resumen general del sistema."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    story = []
    styles = getSampleStyleSheet()

    titulo_style = ParagraphStyle(
        'GenTitulo', parent=styles['Heading1'],
        fontName='Helvetica-Bold', fontSize=15,
        textColor=colors.HexColor('#1e293b'), spaceAfter=3
    )
    subtitulo_style = ParagraphStyle(
        'GenSub', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10.5,
        textColor=colors.HexColor('#0f766e'), spaceBefore=12, spaceAfter=5
    )
    meta_style = ParagraphStyle(
        'GenMeta', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8.5,
        textColor=colors.HexColor('#475569'), spaceAfter=10
    )
    body_style = ParagraphStyle(
        'GenBody', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5
    )
    body_bold = ParagraphStyle(
        'GenBodyBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5
    )
    body_right = ParagraphStyle(
        'GenBodyRight', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5, alignment=2
    )
    body_right_bold = ParagraphStyle(
        'GenBodyRightBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5, alignment=2
    )

    def fmt_money(val):
        try:
            return f"C${float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#1e293b', right_cols=None):
        if not data_rows:
            return Paragraph("No hay registros para mostrar en esta sección.", body_style)
        right_cols = set(right_cols or [])
        table_data = []
        header_cells = [
            Paragraph(
                f"<b>{h}</b>",
                ParagraphStyle(
                    f'GH_{idx}', parent=styles['Normal'],
                    fontName='Helvetica-Bold', fontSize=7.5,
                    textColor=colors.whitesmoke,
                    alignment=2 if idx in right_cols else 0
                )
            )
            for idx, h in enumerate(headers)
        ]
        table_data.append(header_cells)

        for r_idx, row in enumerate(data_rows):
            is_total = str(row[0] if row else '').upper().startswith('TOTAL')
            row_cells = []
            for c_idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    txt = str(val if val is not None else '')
                    if c_idx in right_cols:
                        row_cells.append(Paragraph(txt, body_right_bold if is_total else body_right))
                    else:
                        row_cells.append(Paragraph(txt, body_bold if is_total else body_style))
            table_data.append(row_cells)

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
        ]
        for idx in range(1, len(table_data)):
            if idx % 2 == 0:
                style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f8fafc')))
        if str(data_rows[-1][0] if data_rows[-1] else '').upper().startswith('TOTAL'):
            style_cmds.append(('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')))
        t.setStyle(TableStyle(style_cmds))
        return t

    empresa_nombre = context.get('empresa_nombre') or 'FerDel'
    periodo_txt = context.get('periodo_texto') or 'Histórico completo'
    secciones = context.get('secciones') or {}

    story.append(Paragraph(f"{empresa_nombre} - REPORTE GENERAL CONSOLIDADO", titulo_style))
    story.append(Paragraph(
        f"Período: {periodo_txt}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        meta_style
    ))

    # 1. Resumen Ejecutivo
    if secciones.get('resumen', True):
        res = context.get('resumen') or {}
        story.append(Paragraph("1. Resumen Ejecutivo", subtitulo_style))
        res_rows = [
            ["Total Ventas del Período (Oficina + Ruta)", fmt_money(res.get('total_ventas', 0))],
            ["  - Ventas de Contado", fmt_money(res.get('ventas_contado', 0))],
            ["  - Ventas al Crédito", fmt_money(res.get('ventas_credito', 0))],
            ["Total Cobros y Abonos Recibidos (CxC)", fmt_money(res.get('total_cobros', 0))],
            ["Total Gastos Operativos (Oficina + Ruta)", fmt_money(res.get('total_gastos', 0))],
            ["Cartera Pendiente por Cobrar (Clientes)", fmt_money(res.get('saldo_cxc_total', 0))],
            ["Deuda Pendiente por Pagar (Proveedores)", fmt_money(res.get('saldo_cxp_total', 0))],
            ["Cruces de Cuentas Activos en el Período", fmt_money(res.get('total_cruces', 0))],
        ]
        story.append(crear_tabla(
            ["Indicador Clave", "Monto"],
            res_rows,
            col_widths=[390, 165],
            header_bg='#0f172a',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 2. Clientes con sus Saldos Actualizados
    if secciones.get('clientes', True):
        story.append(Paragraph("2. Clientes con Saldos Actualizados", subtitulo_style))
        clientes = context.get('clientes') or []
        cli_rows = []
        tot_saldo = 0.0
        tot_vencido = 0.0
        for c in clientes:
            s = float(c.get('Saldo_Actual') or 0)
            v = float(c.get('Monto_Vencido') or 0)
            tot_saldo += s
            tot_vencido += v
            cli_rows.append([
                c.get('Nombre') or 'N/A',
                c.get('Telefono') or 'N/A',
                c.get('Perfil') or 'General',
                str(c.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if cli_rows:
            cli_rows.append([f"TOTAL ({len(clientes)} clientes)", "", "", "", fmt_money(tot_vencido), fmt_money(tot_saldo)])
        story.append(crear_tabla(
            ["Cliente", "Teléfono", "Perfil", "Docs.", "Vencido", "Saldo Actual"],
            cli_rows,
            col_widths=[165, 75, 75, 40, 100, 100],
            header_bg='#1e3a8a',
            right_cols={3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 3. Resumen de Ventas
    if secciones.get('ventas', True):
        story.append(Paragraph("3. Detalle de Ventas del Período", subtitulo_style))
        ventas = context.get('ventas') or []
        v_rows = []
        tot_v = 0.0
        for v in ventas:
            m = float(v.get('Total_Venta') or 0)
            tot_v += m
            f_val = v.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            v_rows.append([
                f_str,
                v.get('Origen') or 'OFICINA',
                v.get('Factura_Numero') or '',
                v.get('Cliente') or '',
                v.get('Vendedor') or '',
                v.get('Tipo_Venta') or '',
                fmt_money(m),
            ])
        if v_rows:
            v_rows.append([f"TOTAL ({len(ventas)} facturas)", "", "", "", "", "", fmt_money(tot_v)])
        story.append(crear_tabla(
            ["Fecha", "Origen", "Factura", "Cliente", "Vendedor", "Tipo", "Total"],
            v_rows,
            col_widths=[60, 52, 62, 138, 88, 60, 95],
            header_bg='#065f46',
            right_cols={6}
        ))
        story.append(Spacer(1, 6))

    # 4. Desempeño de Vendedores
    if secciones.get('vendedores', True):
        story.append(Paragraph("4. Desempeño por Vendedor", subtitulo_style))
        vendedores = context.get('vendedores') or []
        vend_rows = []
        t_fac = 0
        t_vend = 0.0
        t_cont = 0.0
        t_cred = 0.0
        t_cobr = 0.0
        for vd in vendedores:
            facs = int(vd.get('Facturas') or 0)
            tv = float(vd.get('Total_Vendido') or 0)
            tc = float(vd.get('Contado') or 0)
            tcr = float(vd.get('Credito') or 0)
            tcb = float(vd.get('Total_Cobrado') or 0)
            t_fac += facs
            t_vend += tv
            t_cont += tc
            t_cred += tcr
            t_cobr += tcb
            vend_rows.append([
                vd.get('Vendedor') or 'N/A',
                str(facs),
                fmt_money(tc),
                fmt_money(tcr),
                fmt_money(tv),
                fmt_money(tcb),
            ])
        if vend_rows:
            vend_rows.append([
                f"TOTAL ({len(vendedores)} vendedores)",
                str(t_fac),
                fmt_money(t_cont),
                fmt_money(t_cred),
                fmt_money(t_vend),
                fmt_money(t_cobr),
            ])
        story.append(crear_tabla(
            ["Vendedor", "Fact.", "Contado", "Crédito", "Total Vendido", "Cobros/Abonos"],
            vend_rows,
            col_widths=[145, 40, 90, 90, 95, 95],
            header_bg='#4338ca',
            right_cols={1, 2, 3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 5. Proveedores (CxP) y Flujo de Caja
    if secciones.get('proveedores_caja', True):
        story.append(Paragraph("5. Proveedores (CxP) y Flujo de Caja", subtitulo_style))
        proveedores = context.get('proveedores') or []
        prov_rows = []
        tot_cxp = 0.0
        tot_cxp_v = 0.0
        for p in proveedores:
            s = float(p.get('Saldo_Pendiente') or 0)
            v = float(p.get('Monto_Vencido') or 0)
            tot_cxp += s
            tot_cxp_v += v
            prov_rows.append([
                p.get('Nombre') or 'N/A',
                str(p.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if prov_rows:
            prov_rows.append([f"TOTAL ({len(proveedores)} proveedores)", "", fmt_money(tot_cxp_v), fmt_money(tot_cxp)])
        story.append(crear_tabla(
            ["Proveedor", "Docs. Pend.", "Vencido", "Saldo por Pagar"],
            prov_rows,
            col_widths=[255, 70, 115, 115],
            header_bg='#9a3412',
            right_cols={1, 2, 3}
        ))
        story.append(Spacer(1, 6))

        caja = context.get('caja') or {}
        caja_rows = [
            ["Total Entradas en Caja (Oficina)", fmt_money(caja.get('entradas', 0))],
            ["Total Salidas en Caja (Oficina)", fmt_money(caja.get('salidas', 0))],
            ["TOTAL FLUJO NETO DE CAJA", fmt_money(caja.get('neto', 0))],
        ]
        story.append(crear_tabla(
            ["Flujo de Caja Oficina (Período)", "Monto"],
            caja_rows,
            col_widths=[390, 165],
            header_bg='#334155',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 6. Cruces de Cuentas
    if secciones.get('cruces', True):
        story.append(Paragraph("6. Cruces de Cuentas del Período", subtitulo_style))
        cruces = context.get('cruces') or []
        cr_rows = []
        tot_cr = 0.0
        for cr in cruces:
            m = float(cr.get('Monto_Total') or 0)
            if (cr.get('Estado') or 'Activo') == 'Activo':
                tot_cr += m
            f_val = cr.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            cr_rows.append([
                f"#{cr.get('ID_Cruce')}",
                f_str,
                cr.get('Cliente') or 'N/A',
                cr.get('Proveedor') or 'N/A',
                cr.get('Origen') or 'MANUAL',
                cr.get('Estado') or 'Activo',
                fmt_money(m),
            ])
        if cr_rows:
            cr_rows.append([f"TOTAL ACTIVOS ({len(cruces)} cruces)", "", "", "", "", "", fmt_money(tot_cr)])
        story.append(crear_tabla(
            ["ID", "Fecha", "Cliente", "Proveedor", "Origen", "Estado", "Monto"],
            cr_rows,
            col_widths=[38, 60, 130, 130, 62, 50, 85],
            header_bg='#0f766e',
            right_cols={6}
        ))

    doc.build(story)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response



def exportar_pdf_diario(context, nombre_archivo):
    """Exportar el Finiquito y Reporte Diario detallado a PDF usando ReportLab"""
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, KeepTogether
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, 
        pagesize=letter,
        rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30
    )
    
    story = []
    styles = getSampleStyleSheet()
    
    titulo_style = ParagraphStyle('Titulo', parent=styles['Heading1'], fontName='Helvetica-Bold', fontSize=15, textColor=colors.HexColor('#2c5e2e'), spaceAfter=4)
    subtitulo_style = ParagraphStyle('Sub', parent=styles['Heading2'], fontName='Helvetica-Bold', fontSize=11, textColor=colors.HexColor('#1e293b'), spaceAfter=6, spaceBefore=12)
    meta_style = ParagraphStyle('Meta', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9, textColor=colors.HexColor('#475569'), spaceAfter=12)
    body_style = ParagraphStyle('Body', parent=styles['Normal'], fontName='Helvetica', fontSize=7.5, leading=9)
    body_bold = ParagraphStyle('BodyBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9)
    body_right = ParagraphStyle('BodyRight', parent=styles['Normal'], fontName='Helvetica', fontSize=7.5, leading=9, alignment=2)
    body_right_bold = ParagraphStyle('BodyRightBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, alignment=2)
    
    def format_money(val):
        try:
            return f"C${float(val):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    story.append(Paragraph("FERDEL - FINIQUITO Y REPORTE DIARIO CONSOLIDADO", titulo_style))
    story.append(Paragraph(f"Fecha de Operación: {context.get('fecha_formatted', '')}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}", meta_style))
    story.append(Spacer(1, 4))
    
    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#2c5e2e'):
        if not data_rows:
            return Paragraph("No hay registros en esta sección.", body_style)
        
        table_data = []
        header_cells = [Paragraph(f"<b>{h}</b>", ParagraphStyle('H', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, textColor=colors.whitesmoke, alignment=1 if 'Monto' in h or 'Total' in h or 'Saldo' in h else 0)) for h in headers]
        table_data.append(header_cells)
        
        for row in data_rows:
            row_cells = []
            for idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    val_str = str(val if val is not None else '')
                    if val_str.startswith('C$') or any(k in headers[idx] for k in ['Monto', 'Total', 'Saldo', 'Crédito', 'Abono', 'Inicial', 'Final']):
                        row_cells.append(Paragraph(val_str, body_right_bold if 'TOTAL' in str(row[0]) else body_right))
                    else:
                        row_cells.append(Paragraph(val_str, body_style))
            table_data.append(row_cells)
            
        t = Table(table_data, colWidths=col_widths)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor(header_bg)),
            ('ALIGN', (0,0), (-1,-1), 'LEFT'),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
            ('BOTTOMPADDING', (0,0), (-1,0), 4),
            ('TOPPADDING', (0,0), (-1,0), 4),
            ('BOTTOMPADDING', (0,1), (-1,-1), 3),
            ('TOPPADDING', (0,1), (-1,-1), 3),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor('#f8fafc')]),
        ]))
        return t

    # 1. RESUMEN EJECUTIVO (MÓDULOS PRINCIPALES)
    story.append(Paragraph("1. Resumen Ejecutivo de Operaciones del Día (Enfoque en Efectivo Real)", subtitulo_style))
    resumen_datos = [
        ["Ventas en Efectivo (Contado)", format_money(context.get('ventas_contado', 0)), f"Efectivo de contado (Oficina: {format_money(context.get('ventas_normal', 0))} / Ruta: {format_money(context.get('ventas_ruta', 0))}) | Facturado Total: {format_money(context.get('ventas_total', 0))} (Crédito: {format_money(context.get('ventas_credito', 0))})"],
        ["Cobranza en Efectivo (Abonos)", format_money(context.get('cobros_efectivo', 0)), f"Efectivo recaudado en mano | Bancos/Transf: {format_money(context.get('cobros_bancos', 0))} (Total Cobrado: {format_money(context.get('cobros_total', 0))})"],
        ["Cierre de Caja (Efectivo Neto)", format_money(context.get('caja_saldo_neto', 0)), f"Apertura: {format_money(context.get('caja_apertura', 0))} | Entradas Efec: {format_money(context.get('caja_total_entradas', 0))} | Salidas Efec: {format_money(context.get('caja_total_salidas', 0))}"],
        ["Cartera Global (CxC)", format_money(context.get('cxc_saldo_total', 0)), f"Nuevos Créditos Hoy: {format_money(context.get('cxc_nuevos_creditos_hoy', 0))} | Abonos Recuperados: {format_money(context.get('cxc_abonos_recuperados_hoy', 0))}"],
        ["Compras a Proveedores", format_money(context.get('compras_total', 0)), f"Contado: {format_money(context.get('compras_contado', 0))} | Crédito: {format_money(context.get('compras_credito', 0))}"],
        ["Gastos Operativos", format_money(context.get('gastos_total', 0)), f"Oficina: {format_money(context.get('gastos_oficina_total', 0))} | Rutas: {format_money(context.get('gastos_ruta_total', 0))}"],
        ["Inventario Bodega", f"{context.get('inventario_total_productos', 0)} Items", f"Items con Stock Crítico: {len(context.get('bajo_stock', []))}"]
    ]
    story.append(crear_tabla(["Módulo / Concepto", "Monto / Valor", "Desglose Operativo"], resumen_datos, [135, 110, 305]))
    story.append(Spacer(1, 8))

    # 2. CONCILIACIÓN Y FLUJO DE EFECTIVO EN CAJA
    story.append(Paragraph(f"2. Arqueo y Conciliación de Efectivo (Saldo Esperado: {format_money(context.get('caja_saldo_neto', 0))})", subtitulo_style))
    conciliacion_datos = [
        ["Apertura de Caja", "INICIAL", format_money(context.get('caja_apertura', 0))],
        ["(+) Ventas de Contado (Efectivo Oficina + Rutas)", "VENTAS-CONT", format_money(context.get('ventas_contado', 0))],
        ["(+) Abonos de Clientes Cobrados en Efectivo", "ABONOS-EFECT", format_money(context.get('cobros_efectivo', 0))],
        ["(-) Gastos Operativos Totales (Oficina y Rutas)", "GASTOS-OP", f"- {format_money(context.get('gastos_total', 0))}"],
        ["(-) Compras a Proveedores de Contado", "COMPRAS-CONT", f"- {format_money(context.get('compras_contado', 0))}"]
    ]
    story.append(crear_tabla(["Concepto de Flujo", "Referencia", "Monto"], conciliacion_datos, [260, 140, 150], header_bg='#059669'))
    story.append(Spacer(1, 8))

    # 3. CARTERA DE CLIENTES: SALDOS Y VARIACIÓN DEL DÍA
    story.append(Paragraph(f"3. Cartera de Clientes: Saldos y Variación del Día ({len(context.get('clientes_cartera', []))} clientes)", subtitulo_style))
    clientes_datos = []
    for c in context.get('clientes_cartera', [])[:30]:  # Top 30 clientes con movimiento o saldo
        cred_txt = format_money(c.get('credito_hoy', 0)) if c.get('credito_hoy', 0) > 0 else "-"
        abono_txt = format_money(c.get('abono_hoy', 0)) if c.get('abono_hoy', 0) > 0 else "-"
        clientes_datos.append([
            c.get('nombre', '')[:25],
            format_money(c.get('saldo_inicial', 0)),
            cred_txt,
            abono_txt,
            format_money(c.get('saldo_actual', 0)),
            c.get('tipo_variacion', 'SIN CAMBIO'),
            c.get('estado_deuda', '')
        ])
    story.append(crear_tabla(["Cliente", "Saldo Inicial", "(+) Crédito", "(-) Abono", "Saldo Final", "Variación", "Estado"], clientes_datos, [140, 70, 65, 65, 70, 70, 70], header_bg='#1e293b'))
    story.append(Spacer(1, 8))

    # 4. FACTURACIÓN Y VENTAS DEL DÍA
    story.append(Paragraph(f"4. Detalle de Facturas Emitidas Hoy ({len(context.get('ventas_detalle', []))} facturas)", subtitulo_style))
    ventas_rows = []
    for v in context.get('ventas_detalle', []):
        ventas_rows.append([
            v.get('id_factura', ''),
            v.get('origen', ''),
            v.get('cliente', '')[:22],
            v.get('vendedor', '')[:16],
            v.get('tipo_venta', ''),
            format_money(v.get('total', 0))
        ])
    story.append(crear_tabla(["Factura", "Origen", "Cliente", "Vendedor", "Condición", "Total"], ventas_rows, [70, 95, 145, 95, 65, 80], header_bg='#4338ca'))
    story.append(Spacer(1, 8))

    # 5. RECAUDACIÓN Y ABONOS DETALLADOS
    story.append(Paragraph(f"5. Cobros y Abonos Recibidos ({len(context.get('cobros_list', []))} recibos)", subtitulo_style))
    cobros_rows = []
    for ab in context.get('cobros_list', []):
        cobros_rows.append([
            ab.get('cliente', '')[:25],
            ab.get('cobrador', '')[:18],
            ab.get('factura', '')[:16],
            ab.get('metodo', ''),
            format_money(ab.get('monto', 0))
        ])
    story.append(crear_tabla(["Cliente", "Cobrador / Vendedor", "Factura Aplicada", "Método de Pago", "Monto"], cobros_rows, [160, 110, 100, 90, 90], header_bg='#d97706'))
    story.append(Spacer(1, 8))

    # 6. RENDIMIENTO DE VENDEDORES EN RUTA
    if context.get('vendedores'):
        story.append(Paragraph("6. Liquidación y Rendimiento de Vendedores en Ruta", subtitulo_style))
        vend_rows = []
        for vend in context.get('vendedores', []):
            g_ruta = vend.get('gastos_ruta', 0)
            g_ruta_str = f"-{format_money(g_ruta)}" if g_ruta > 0 else "C$0.00"
            vend_rows.append([
                vend.get('vendedor', ''),
                str(vend.get('facturas', 0)),
                format_money(vend.get('ventas_contado', 0)),
                format_money(vend.get('abonos_efectivo', 0)),
                g_ruta_str,
                format_money(vend.get('efectivo_neto', 0))
            ])
        story.append(crear_tabla(["Vendedor", "Facturas", "Vtas Contado", "Abonos Efec.", "Gastos Ruta", "Efec. Neto Liquidar"], vend_rows, [120, 55, 90, 90, 85, 100], header_bg='#0f172a'))
        story.append(Spacer(1, 8))

    # 7. EGRESOS: COMPRAS Y GASTOS OPERATIVOS
    story.append(Paragraph("7. Egresos del Día (Compras a Proveedores y Gastos)", subtitulo_style))
    egresos_rows = []
    for c in context.get('compras', []):
        egresos_rows.append([
            "COMPRA PROV.",
            c.get('proveedor', '')[:25],
            f"Fact: {c.get('factura', 'N/A')} ({c.get('tipo_compra', 'CONTADO')})",
            format_money(c.get('total', 0))
        ])
    for g in context.get('gastos', []):
        orig_tag = "[OFICINA]" if 'Oficina' in g.get('origen', '') else "[RUTA]"
        desc_det = g.get('concepto') or g.get('subcategoria', '')
        egresos_rows.append([
            f"{orig_tag} {g.get('tipo_gasto', '')[:14]}",
            g.get('proveedor', 'N/A')[:22],
            f"{desc_det[:25]}",
            format_money(g.get('monto', 0))
        ])
    story.append(crear_tabla(["Tipo de Egreso", "Proveedor / Beneficiario", "Referencia / Detalle", "Monto"], egresos_rows, [140, 150, 160, 100], header_bg='#dc2626'))
    story.append(Spacer(1, 8))

    # 8. TOP PRODUCTOS VENDIDOS E INVENTARIO
    story.append(Paragraph("8. Top Productos Vendidos Hoy", subtitulo_style))
    prod_datos = []
    for p in context.get('productos_vendidos', [])[:15]:
        prod_datos.append([
            p.get('codigo', ''),
            p.get('producto', '')[:35],
            str(p.get('cantidad', 0)),
            format_money(p.get('total', 0))
        ])
    story.append(crear_tabla(["Código", "Producto", "Cantidad Vendida", "Total"], prod_datos, [80, 260, 110, 100], header_bg='#2c5e2e'))

    doc.build(story)
    buffer.seek(0)
    
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_pdf_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta formal del cliente (facturas pendientes, abonos y saldo) a PDF usando ReportLab."""
    import os
    from xml.sax.saxutils import escape
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage, PageBreak
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=30,
        leftMargin=30,
        topMargin=28,
        bottomMargin=32
    )

    story = []
    styles = getSampleStyleSheet()

    def esc(val):
        return escape(str(val if val is not None else ''))

    def fmt_money(val):
        try:
            return f"C$ {float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$ 0.00"

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    # Estilos tipográficos
    empresa_style = ParagraphStyle(
        'EmpresaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=13, leading=16, textColor=colors.HexColor('#0f172a')
    )
    empresa_meta_style = ParagraphStyle(
        'EmpresaMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569')
    )
    doc_title_style = ParagraphStyle(
        'DocTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=14, leading=17, textColor=colors.HexColor('#2c5e2e'), alignment=2
    )
    doc_meta_style = ParagraphStyle(
        'DocMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569'), alignment=2
    )
    section_style = ParagraphStyle(
        'SectionTitle', parent=styles['Heading2'], fontName='Helvetica-Bold',
        fontSize=10.5, leading=13, textColor=colors.HexColor('#0f172a'),
        spaceBefore=12, spaceAfter=5
    )
    th_left = ParagraphStyle(
        'THLeft', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=0
    )
    th_right = ParagraphStyle(
        'THRight', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=2
    )
    th_center = ParagraphStyle(
        'THCenter', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=1
    )
    td_left = ParagraphStyle(
        'TDLeft', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=0
    )
    td_left_bold = ParagraphStyle(
        'TDLeftBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=0
    )
    td_right = ParagraphStyle(
        'TDRight', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=2
    )
    td_right_bold = ParagraphStyle(
        'TDRightBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=2
    )
    td_right_danger = ParagraphStyle(
        'TDRightDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#b91c1c'), alignment=2
    )
    td_right_success = ParagraphStyle(
        'TDRightSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#047857'), alignment=2
    )
    td_center = ParagraphStyle(
        'TDCenter', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=1
    )
    kpi_label_style = ParagraphStyle(
        'KPILabel', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7, leading=9, textColor=colors.HexColor('#475569'), alignment=1
    )
    kpi_val_style = ParagraphStyle(
        'KPIVal', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#0f172a'), alignment=1
    )
    kpi_val_danger = ParagraphStyle(
        'KPIValDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#b91c1c'), alignment=1
    )
    kpi_val_success = ParagraphStyle(
        'KPIValSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#047857'), alignment=1
    )
    nota_style = ParagraphStyle(
        'NotaFooter', parent=styles['Normal'], fontName='Helvetica-Oblique',
        fontSize=7.5, leading=10, textColor=colors.HexColor('#475569')
    )

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    incluir_guia = context.get('incluir_guia', True)
    agrupar_abonos = (context.get('agrupar_abonos') or 'fecha').strip().lower()
    if agrupar_abonos not in ('fecha', 'factura', 'lista'):
        agrupar_abonos = 'fecha'
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

    # Respaldo por si llaman al exportador sin abonos_por_fecha / abonos_por_factura precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_key': _fk, 'fecha_label': _fl, 'total_abonado': 0.0,
                    'cantidad': 0, 'documentos': [], 'facturas_unicas': {},
                    'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            _g['cantidad_facturas'] = len(_g['facturas_unicas'])
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({
                'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0),
                'metodo': _ab.get('Metodo_Pago') or 'Efectivo', 'vendedor': _ab.get('Vendedor') or 'Sistema'
            })
        abonos_por_factura = list(_gfac_map.values())

    # 1. Encabezado corporativo
    nombre_empresa = empresa.get('Nombre_Empresa') or 'FERDEL'
    emp_lines = [f"<b>{esc(nombre_empresa)}</b>"]
    if empresa.get('RUC'):
        emp_lines.append(f"RUC: {esc(empresa.get('RUC'))}")
    if empresa.get('Telefono'):
        emp_lines.append(f"Tel: {esc(empresa.get('Telefono'))}")
    if empresa.get('Direccion'):
        emp_lines.append(esc(empresa.get('Direccion')))

    logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'ferdel.png')
    left_block = Paragraph("<br/>".join(emp_lines), empresa_meta_style)
    if os.path.exists(logo_path):
        try:
            logo_img = RLImage(logo_path, width=48, height=48)
            left_block = Table(
                [[logo_img, Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)]],
                colWidths=[54, doc.width * 0.50 - 54]
            )
            left_block.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
        except Exception:
            left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)
    else:
        left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)

    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {esc(fecha_inicio)} al {esc(fecha_fin)}"
    elif fecha_inicio:
        periodo_txt = f"Desde {esc(fecha_inicio)}"
    elif fecha_fin:
        periodo_txt = f"Hasta {esc(fecha_fin)}"

    estado_lbl_map = {
        'AL DÍA': 'Cuenta al día',
        'EN MORA / VENCIDO': 'Tiene saldo vencido',
        'PENDIENTE AL CORRIENTE': 'Saldo pendiente (al día)',
        'SIN DEUDA': 'Sin deuda',
    }
    estado_raw = resumen.get('estado_crediticio', 'N/A')
    estado_amigable = estado_lbl_map.get(estado_raw, estado_raw)

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período pagos:</b> {periodo_txt}<br/>"
        f"<b>Estado:</b> {esc(estado_amigable)}",
        doc_meta_style
    )

    header_table = Table([[left_block, right_block]], colWidths=[doc.width * 0.52, doc.width * 0.48])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    # Variables de resumen reutilizadas tanto en la Guía (Pág. 1) como en el Estado de Cuenta (Pág. 2)
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_facturado_pend = float(resumen.get('total_facturado_pendiente') or 0)
    total_abonado_pend = float(resumen.get('total_abonado_a_pendientes') or 0)
    total_abonado_hist = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)
    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)

    # --- PÁGINA 1 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA EXPLICATIVA PARA EL CLIENTE ---
    if incluir_guia:
        guia_title_style = ParagraphStyle(
            'GuiaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=13, leading=16, textColor=colors.HexColor('#0f172a'), spaceAfter=4
        )
        guia_intro_style = ParagraphStyle(
            'GuiaIntro', parent=styles['Normal'], fontName='Helvetica',
            fontSize=9, leading=13, textColor=colors.HexColor('#334155')
        )
        guia_card_title = ParagraphStyle(
            'GuiaCardTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=9.2, leading=12.5, textColor=colors.HexColor('#0f172a'), spaceAfter=3
        )
        guia_card_body = ParagraphStyle(
            'GuiaCardBody', parent=styles['Normal'], fontName='Helvetica',
            fontSize=8.4, leading=12, textColor=colors.HexColor('#334155')
        )
        guia_right = Paragraph(
            f"<font size='12.5' color='#2c5e2e'><b>GUÍA DE LECTURA</b></font><br/>"
            f"<font size='8.5' color='#0f172a'><b>Estado de Cuenta del Cliente</b></font><br/>"
            f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
            f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}",
            doc_meta_style
        )
        guia_header = Table([[left_block, guia_right]], colWidths=[doc.width * 0.52, doc.width * 0.48])
        guia_header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(guia_header)
        story.append(Spacer(1, 14))

        nombre_cli = esc(cliente.get('Nombre') or 'Estimado cliente')
        story.append(Paragraph(f"Estimado/a {nombre_cli},", guia_title_style))
        story.append(Paragraph(
            f"Le compartimos su <b>Estado de Cuenta</b> emitido por <b>{esc(nombre_empresa)}</b> al <b>{esc(fecha_emision)}</b>. "
            "Para que pueda revisar sus saldos e historial con total claridad, esta primera página le explica de forma sencilla "
            "cómo está organizada cada sección del documento que encontrará a partir de la siguiente hoja.",
            guia_intro_style
        ))
        story.append(Spacer(1, 12))

        # Recuadro de resumen rápido personalizado
        if saldo_total <= 0.01:
            linea_saldo = f"<b>Total a Pagar Hoy:</b> <font color='#047857'><b>{fmt_money(0)}</b></font> — Su cuenta se encuentra al día sin saldo pendiente."
        else:
            extra_sin_doc = f" (incluye {fmt_money(saldo_sin_doc)} de saldo anterior sin factura)" if saldo_sin_doc > 0.01 else ""
            estado_mora_txt = (
                f" De ese total, <font color='#b91c1c'><b>{fmt_money(monto_vencido)}</b></font> corresponden a {cant_venc} factura(s) vencida(s)."
                if monto_vencido > 0.01 else " Todas sus facturas pendientes están dentro de plazo."
            )
            linea_saldo = (
                f"<b>Total a Pagar Hoy:</b> <font color='#b91c1c'><b>{fmt_money(saldo_total)}</b></font> "
                f"en <b>{cant_pend}</b> factura(s) pendiente(s){extra_sin_doc}.{estado_mora_txt}"
            )

        if ultimo_abono:
            u_doc_txt = f" (aplicado a {esc(ultimo_abono.get('Documento'))})" if ultimo_abono.get('Documento') else ""
            linea_ult = (
                f"<b>Último Pago Recibido:</b> <font color='#047857'><b>{fmt_money(ultimo_abono.get('Monto_Aplicado') or 0)}</b></font> "
                f"el <b>{fmt_date(ultimo_abono.get('Fecha'))}</b>{u_doc_txt}."
            )
        else:
            linea_ult = "<b>Último Pago Recibido:</b> No se registran abonos en el período consultado."

        resumen_rapido_box = Table([[
            Paragraph(
                "<font size='9' color='#2c5e2e'><b>RESUMEN RÁPIDO DE SU CUENTA HOY</b></font><br/><br/>"
                f"&bull; {linea_saldo}<br/>"
                f"&bull; {linea_ult}<br/>"
                f"&bull; <b>Estado actual:</b> {esc(estado_amigable)}",
                ParagraphStyle('GuiaResumen', parent=guia_card_body, leading=13)
            )
        ]], colWidths=[doc.width])
        resumen_rapido_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f0fdf4')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#86efac')),
            ('LINEBEFORE', (0, 0), (0, -1), 4, colors.HexColor('#2c5e2e')),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('LEFTPADDING', (0, 0), (-1, -1), 12),
            ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ]))
        story.append(resumen_rapido_box)
        story.append(Spacer(1, 14))

        story.append(Paragraph("¿CÓMO LEER SU ESTADO DE CUENTA?", ParagraphStyle(
            'GuiaSubH', parent=section_style, fontSize=10, spaceBefore=0, spaceAfter=8, textColor=colors.HexColor('#2c5e2e')
        )))

        if agrupar_abonos == 'factura':
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por número de factura</b>: por cada factura verá "
                "el total facturado, cuánto se ha abonado acumulado, las <b>fechas exactas en que se registró cada abono</b> "
                "con su monto, y el saldo actual de esa factura."
            )
        elif agrupar_abonos == 'lista':
            txt_pagos_modo = (
                "En la Sección 2 encontrará el <b>detalle individual de cada pago</b> registrado en orden cronológico, "
                "indicando la fecha, el número de factura al que se aplicó, el total de esa factura, el monto abonado "
                "y la forma de pago."
            )
        else:
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por fecha de registro</b>: cada fila muestra el día del pago, "
                "el <b>monto total entregado esa fecha</b> y el detalle exacto de a qué número(s) de factura se aplicó ese dinero."
            )

        tel_emp = (empresa.get('Telefono') or '').strip()
        contacto_txt = f" al teléfono <b>{esc(tel_emp)}</b>" if tel_emp else " con nuestra área de administración"

        guia_bloques = [
            (
                "1. Facturas Pendientes de Pago (Sección 1)",
                "Esta tabla muestra <b>únicamente las facturas que aún están vigentes con saldo por pagar</b> al día de hoy. "
                "Las facturas que ya quedaron canceladas en C$ 0.00 no se muestran aquí para mantener su saldo claro. "
                "En cada fila verá el <b>N° de Factura</b>, su fecha de <b>Vencimiento</b>, lo <b>Facturado</b>, lo <b>Abonado</b> "
                "(con las fechas de sus abonos) y lo que queda <b>Por Pagar</b> (<i>Facturado menos Abonado = Por Pagar</i>).",
                '#f8fafc', '#cbd5e1', '#0f172a'
            ),
            (
                "2. ¿Por qué «Abonado en Pendientes» puede ser menor que su último pago?",
                "Este es un punto muy importante: cuando usted entrega un pago que <b>cancela por completo una factura anterior</b> "
                "y queda un sobrante, el sistema primero liquida esa factura anterior (la cual sale de pendientes porque ya está pagada) "
                "y aplica el <b>restante como abono parcial a la siguiente factura vigente</b>. Por eso, en <i>Facturado y Abonado (Pendientes)</i> "
                "solo se refleja la parte aplicada a facturas que aún debe hoy, mientras que en <b>Último Pago Recibido</b> y en "
                "<b>Pagos Recibidos (Sección 2)</b> siempre verá el <b>monto completo</b> que usted entregó.",
                '#fffbeb', '#fcd34d', '#d97706'
            ),
            (
                "3. Pagos Recibidos y Fechas de Registro (Sección 2)",
                txt_pagos_modo,
                '#f8fafc', '#cbd5e1', '#2c5e2e'
            ),
            (
                "4. Consultas, Aclaraciones y Comprobantes Recientes",
                f"Si usted realizó un pago muy reciente que todavía no aparece reflejado en este estado de cuenta, "
                f"por favor compártanos su comprobante o recibo{contacto_txt} para verificarlo y actualizar su cuenta de inmediato.",
                '#f8fafc', '#cbd5e1', '#2563eb'
            ),
        ]

        for b_titulo, b_cuerpo, bg_hex, border_hex, accent_hex in guia_bloques:
            card = Table([[
                Paragraph(b_titulo, guia_card_title),
            ], [
                Paragraph(b_cuerpo, guia_card_body),
            ]], colWidths=[doc.width])
            card.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                ('BOX', (0, 0), (-1, -1), 0.65, colors.HexColor(border_hex)),
                ('LINEBEFORE', (0, 0), (0, -1), 3.5, colors.HexColor(accent_hex)),
                ('TOPPADDING', (0, 0), (-1, 0), 7),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 1),
                ('TOPPADDING', (0, 1), (-1, 1), 1),
                ('BOTTOMPADDING', (0, 1), (-1, 1), 7),
                ('LEFTPADDING', (0, 0), (-1, -1), 10),
                ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ]))
            story.append(card)
            story.append(Spacer(1, 8))

        story.append(Spacer(1, 8))
        story.append(Paragraph(
            "<i>&rarr; A continuación, en la siguiente página encontrará el Estado de Cuenta completo con el detalle de sus facturas y pagos.</i>",
            ParagraphStyle('GuiaNext', parent=nota_style, fontSize=8.2, alignment=1, textColor=colors.HexColor('#2c5e2e'))
        ))
        story.append(PageBreak())

    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>Código:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'N/A')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}  |  <b>Ruta:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.52, doc.width * 0.48])
    t_cliente.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
    ]))
    story.append(t_cliente)
    story.append(Spacer(1, 10))

    # 3. Resumen Ejecutivo (3 bloques claros)

    ks_style = ParagraphStyle('KpiSub', parent=kpi_label_style, fontName='Helvetica', fontSize=6.8, leading=9)
    ks_left = ParagraphStyle('KpiSubL', parent=td_left, fontSize=7.2, leading=10)

    bloque_1_sub = f"En {cant_pend} factura(s) pendiente(s)" if cant_pend > 0 else ("Sin saldo pendiente" if saldo_total <= 0.01 else "Saldo anterior sin factura")
    if saldo_sin_doc > 0.01 and cant_pend > 0:
        bloque_1_sub += f"<br/>(+ {fmt_money(saldo_sin_doc)} sin factura)"

    bloque_2_body = (
        f"<b>Facturado:</b> {fmt_money(total_facturado_pend)}<br/>"
        f"<b>Abonado:</b> <font color='#047857'>{fmt_money(total_abonado_pend)}</font><br/>"
        + (f"<b>Vencido ({cant_venc}):</b> <font color='#b91c1c'>{fmt_money(monto_vencido)}</font>"
           if monto_vencido > 0.01 else "<font color='#047857'>Sin facturas vencidas</font>")
    )

    if ultimo_abono:
        ult_doc = f" · {esc(ultimo_abono.get('Documento'))}" if ultimo_abono.get('Documento') else ""
        bloque_3_val = Paragraph(fmt_money(ultimo_abono.get('Monto_Aplicado') or 0), kpi_val_success)
        bloque_3_sub = Paragraph(
            f"{fmt_date(ultimo_abono.get('Fecha'))} · {esc(ultimo_abono.get('Metodo_Pago') or 'Efectivo')}{ult_doc}<br/>"
            f"Historial: <b>{fmt_money(total_abonado_hist)}</b> ({cant_abonos} pagos)",
            ks_style
        )
    else:
        bloque_3_val = Paragraph("—", kpi_val_style)
        bloque_3_sub = Paragraph("Sin pagos registrados en el período", ks_style)

    kpi_table = Table([
        [
            Paragraph("TOTAL A PAGAR HOY", kpi_label_style),
            Paragraph("FACTURADO Y ABONADO (PENDIENTES)", kpi_label_style),
            Paragraph("ÚLTIMO PAGO RECIBIDO", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(bloque_2_body, ks_left),
            bloque_3_val,
        ],
        [
            Paragraph(bloque_1_sub, ks_style),
            Paragraph("", ks_style),
            bloque_3_sub,
        ]
    ], colWidths=[doc.width * 0.32, doc.width * 0.34, doc.width * 0.34])
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('SPAN', (1, 1), (1, 2)),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes or saldo_sin_doc > 0.01:
        pend_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Vencimiento / Estado", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Por Pagar", th_right),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            dias_mora = int(c.get('Dias_Vencido') or 0)
            dias_para_vencer = c.get('Dias_Para_Vencer')
            if c.get('Esta_Vencida'):
                estado_tag = f"<font color='#b91c1c'><b>Vencida ({dias_mora} d)</b></font>" if dias_mora > 0 else "<font color='#b91c1c'><b>Vencida</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer == 0:
                estado_tag = "<font color='#b45309'><b>Vence hoy</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer <= 7:
                estado_tag = f"<font color='#b45309'><b>Vence en {dias_para_vencer} d</b></font>"
            else:
                estado_tag = "<font color='#047857'>Al día</font>"

            ab_fechas = c.get('Abonos_Fechas') or []
            fechas_str = ""
            if ab_fechas:
                f_list = [af.get('fecha', '') for af in ab_fechas[:3] if af.get('fecha')]
                extra_f = f" (+{len(ab_fechas) - 3})" if len(ab_fechas) > 3 else ""
                fechas_str = f"<br/><font size='6.3' color='#64748b'>{esc(', '.join(f_list))}{extra_f}</font>"

            num_doc = esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}")
            pend_rows.append([
                Paragraph(f"<b>{num_doc}</b><br/><font size='6.5' color='#64748b'>Emitida: {fmt_date(c.get('Fecha'))}</font>", td_left),
                Paragraph(f"{fmt_date(c.get('Fecha_Vencimiento'))}<br/><font size='6.8'>{estado_tag}</font>", td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(f"{fmt_money(abon)}{fechas_str}", td_right_success if abon > 0.01 else td_right),
                Paragraph(fmt_money(pend), td_right_danger if c.get('Esta_Vencida') else td_right_bold),
            ])

        if saldo_sin_doc > 0.01:
            pend_rows.append([
                Paragraph("<b>Saldo anterior / ajuste</b><br/><font size='6.5' color='#64748b'>Sin número de factura asignado</font>", td_left),
                Paragraph("—", td_center),
                Paragraph("—", td_right),
                Paragraph("—", td_right),
                Paragraph(fmt_money(saldo_sin_doc), td_right_bold),
            ])

        pend_rows.append([
            Paragraph(f"TOTAL PENDIENTE ({len(cuentas_pendientes)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_orig) if cuentas_pendientes else "—", td_right_bold),
            Paragraph(fmt_money(sum_abon) if sum_abon > 0.01 else "C$ 0.00", td_right_success),
            Paragraph(fmt_money(saldo_total), td_right_danger),
        ])

        w_pend = [doc.width * 0.27, doc.width * 0.21, doc.width * 0.17, doc.width * 0.18, doc.width * 0.17]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>¡Todo al día!</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
            ParagraphStyle('OKBox', parent=td_left, textColor=colors.HexColor('#065f46'))
        )]], colWidths=[doc.width])
        ok_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ecfdf5')),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#10b981')),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(ok_box)

    # 5. Sección 2: Pagos Recibidos (agrupados por fecha, por factura o individual)
    if agrupar_abonos == 'factura' and abonos_por_factura:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FACTURA)", section_style))
        ab_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Facturado", th_right),
            Paragraph("Total Abonado", th_right),
            Paragraph("Fechas en que se Registraron los Abonos", th_left),
            Paragraph("Saldo", th_right),
        ]]
        sum_abonos = 0.0
        for gfac in abonos_por_factura:
            tot_ab = float(gfac.get('total_abonado') or 0)
            sum_abonos += tot_ab
            m_fact = gfac.get('monto_facturado')
            s_pend = gfac.get('saldo_pendiente')
            fechas_txt = ", ".join(
                f"<b>{esc(f.get('fecha', ''))}</b> ({fmt_money(f.get('monto') or 0)})"
                for f in (gfac.get('fechas') or [])
            )
            if s_pend is None:
                saldo_cell = Paragraph("—", td_right)
            elif float(s_pend) <= 0.01:
                saldo_cell = Paragraph("<font color='#047857'><b>Pagada</b></font>", td_right)
            else:
                saldo_cell = Paragraph(fmt_money(s_pend), td_right_danger)
            ab_rows.append([
                Paragraph(f"<b>{esc(gfac.get('documento') or 'Abono a cuenta')}</b><br/><font size='6.5' color='#64748b'>{gfac.get('cantidad', 0)} abono(s)</font>", td_left),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(tot_ab), td_right_success),
                Paragraph(fechas_txt or "—", td_left),
                saldo_cell,
            ])
        ab_rows.append([
            Paragraph(f"TOTAL ABONADO ({len(abonos_por_factura)} factura(s))", td_left_bold),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph(f"{len(historial_abonos)} abono(s) en total", td_left),
            Paragraph("", td_right),
        ])
        w_ab = [doc.width * 0.17, doc.width * 0.14, doc.width * 0.15, doc.width * 0.40, doc.width * 0.14]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_ab)
    elif agrupar_abonos == 'lista' and historial_abonos:
        story.append(Paragraph("2. PAGOS RECIBIDOS (DETALLE INDIVIDUAL)", section_style))
        ab_rows = [[
            Paragraph("Fecha", th_center),
            Paragraph("N° Factura", th_left),
            Paragraph("Total Factura", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            m_fact = ab.get('Monto_Facturado')
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or 'Abono a cuenta'), td_left_bold),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.19, doc.width * 0.16, doc.width * 0.16, doc.width * 0.16, doc.width * 0.17]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_ab)
    elif abonos_por_fecha:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FECHA)", section_style))
        ab_rows = [[
            Paragraph("Fecha Registro", th_center),
            Paragraph("N° Factura(s) / Detalle", th_left),
            Paragraph("Total Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for gf in abonos_por_fecha:
            tot_dia = float(gf.get('total_abonado') or 0)
            sum_abonos += tot_dia
            items_dia = gf.get('items') or []
            if len(items_dia) > 1:
                docs_detalle = "<br/>".join(
                    f"<b>{esc(it.get('Documento') or 'Abono a cuenta')}</b>: {fmt_money(it.get('Monto_Aplicado') or 0)}"
                    for it in items_dia
                )
            else:
                docs_detalle = f"<b>{esc(', '.join(gf.get('documentos') or ['Abono a cuenta']))}</b>"

            ab_rows.append([
                Paragraph(f"<b>{esc(gf.get('fecha_label', ''))}</b><br/><font size='6.5' color='#64748b'>{gf.get('cantidad', 0)} abono(s)</font>", td_center),
                Paragraph(docs_detalle, td_left),
                Paragraph(fmt_money(tot_dia), td_right_success),
                Paragraph(esc(', '.join(gf.get('metodos') or ['Efectivo'])), td_left),
                Paragraph(esc(', '.join(gf.get('vendedores') or ['Sistema'])), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s) en {len(abonos_por_fecha)} fecha(s)", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.36, doc.width * 0.17, doc.width * 0.155, doc.width * 0.155]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 4.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4.5),
        ]))
        story.append(t_ab)
    else:
        story.append(Paragraph("2. PAGOS RECIBIDOS", section_style))
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Facturas Ya Pagadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS YA PAGADAS", section_style))
        sald_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Fecha Emisión", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_sald = 0.0
        sum_sald_ab = 0.0
        for cs in cuentas_saldadas:
            m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
            m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
            sum_sald += m_f
            sum_sald_ab += m_a
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_money(m_f), td_right),
                Paragraph(fmt_money(m_a), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
            ])
        sald_rows.append([
            Paragraph(f"TOTAL PAGADO ({len(cuentas_saldadas)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_sald), td_right_bold),
            Paragraph(fmt_money(sum_sald_ab), td_right_success),
            Paragraph("", td_center),
        ])
        w_sald = [doc.width * 0.28, doc.width * 0.18, doc.width * 0.20, doc.width * 0.20, doc.width * 0.14]
        t_sald = Table(sald_rows, colWidths=w_sald, repeatRows=1)
        t_sald.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_sald)

    # 7. Resumen Final Destacado de Saldo Pendiente
    story.append(Spacer(1, 14))
    resumen_final = Table([[
        Paragraph(
            f"<b>SALDO TOTAL PENDIENTE A PAGAR AL {esc(fecha_emision)}:</b><br/>"
            f"<font size='7.5' color='#475569'>Agradecemos confirmar este estado de cuenta y programar el pago de las facturas vencidas o por vencer.</font>",
            ParagraphStyle('FinL', parent=td_left, fontSize=9, leading=12)
        ),
        Paragraph(
            f"<b>{fmt_money(saldo_total)}</b>",
            ParagraphStyle('FinR', parent=td_right, fontSize=14, leading=16,
                           textColor=colors.HexColor('#b91c1c') if saldo_total > 0 else colors.HexColor('#047857'))
        )
    ]], colWidths=[doc.width * 0.70, doc.width * 0.30])
    resumen_final.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fef2f2') if saldo_total > 0 else colors.HexColor('#ecfdf5')),
        ('BOX', (0, 0), (-1, -1), 1.2, colors.HexColor('#dc2626') if saldo_total > 0 else colors.HexColor('#10b981')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(resumen_final)

    story.append(Spacer(1, 10))
    story.append(Paragraph(
        f"Documento emitido electrónicamente por {esc(nombre_empresa)}. "
        "Si ya realizó un pago reciente que no figura en este reporte, por favor comparta su comprobante para su pronta verificación.",
        nota_style
    ))

    doc.build(story)
    buffer.seek(0)

    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_excel_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta del cliente a un libro Excel (.xlsx) multi-hoja."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = openpyxl.Workbook()

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_guia = context.get('incluir_guia', True)
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

    # Respaldo si abonos_por_fecha / abonos_por_factura no vienen precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_label': _fl, 'total_abonado': 0.0, 'cantidad': 0,
                    'documentos': [], 'facturas_unicas': {}, 'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0)})
        abonos_por_factura = list(_gfac_map.values())

    primary_fill = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid")
    dark_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    light_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )
    font_title = Font(name="Calibri", size=14, bold=True, color="2C5E2E")
    font_sec = Font(name="Calibri", size=11, bold=True, color="0F172A")
    font_header = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_regular = Font(name="Calibri", size=10, color="1E293B")
    font_danger = Font(name="Calibri", size=10, bold=True, color="B91C1C")
    font_success = Font(name="Calibri", size=10, bold=True, color="047857")
    money_fmt = '"C$" #,##0.00'

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    def auto_width(ws):
        for col in ws.columns:
            max_len = 0
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or "")
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)

    # --- HOJA 0 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA DE LECTURA ---
    if incluir_guia:
        ws_guia = wb.active
        ws_guia.title = "Guía de Lectura"
        ws_res = wb.create_sheet("Resumen")

        ws_guia['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - GUÍA DE LECTURA DEL ESTADO DE CUENTA"
        ws_guia['A1'].font = font_title
        ws_guia.merge_cells('A1:B1')
        ws_guia['A2'] = f"Cliente: {cliente.get('Nombre') or 'N/A'}  |  Fecha de emisión: {fecha_emision}"
        ws_guia['A2'].font = Font(name="Calibri", size=10, italic=True, color="475569")
        ws_guia.merge_cells('A2:B2')

        ult_txt_g = "No se registran pagos en el período consultado."
        if ultimo_abono:
            u_doc_g = f" (aplicado a {ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
            ult_txt_g = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{u_doc_g}."

        tel_emp_g = (empresa.get('Telefono') or '').strip()
        contacto_g = f" al teléfono {tel_emp_g}" if tel_emp_g else " con administración"

        guia_rows = [
            ("RESUMEN RÁPIDO DE SU CUENTA", ""),
            ("Total a Pagar Hoy", f"C$ {float(resumen.get('saldo_total') or 0):,.2f} en {int(resumen.get('total_facturas_pendientes') or 0)} factura(s) pendiente(s)."),
            ("Último Pago Recibido", ult_txt_g),
            ("", ""),
            ("¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?", ""),
            (
                "1. Hoja «Resumen»",
                "Presenta los datos generales del cliente y los totales consolidados de su saldo actual, lo facturado y abonado en facturas pendientes, y su historial de pagos."
            ),
            (
                "2. Hoja «Facturas Pendientes»",
                "Muestra únicamente las facturas que todavía tienen saldo por cancelar hoy. Por cada factura indica el N° de Factura, vencimiento, monto Facturado, lo Abonado (con sus fechas) y lo que queda Por Pagar (Facturado - Abonado = Por Pagar)."
            ),
            (
                "3. ¿Por qué «Abonado en Pendientes» puede ser menor al último pago?",
                "Cuando usted realiza un pago que liquida por completo una factura anterior y sobra dinero, el sistema primero cancela esa factura (la cual sale de pendientes porque ya quedó en C$ 0.00) y aplica el restante como abono parcial a la siguiente factura vigente. Por eso, en Facturas Pendientes solo figura la parte aplicada a facturas aún abiertas, mientras que en las hojas de Abonos siempre aparece el monto completo que usted entregó."
            ),
            (
                "4. Hoja «Abonos por Fecha»",
                "Agrupa todos sus pagos por fecha de registro, mostrando el monto total entregado cada día y a qué número(s) de factura se aplicó."
            ),
            (
                "5. Hoja «Abonos por Factura»",
                "Agrupa sus pagos por N° de Factura, mostrando el monto Facturado, el Total Abonado, el Saldo Actual y todas las fechas en que se registraron sus abonos."
            ),
            (
                "6. Hojas «Detalle de Abonos» y «Facturas Pagadas»",
                "Contienen el listado movimiento por movimiento de cada pago recibido y el historial de las facturas que usted ya canceló por completo."
            ),
            (
                "7. Comprobantes y Aclaraciones",
                f"Si realizó un pago reciente que aún no aparece reflejado, por favor compártanos su comprobante{contacto_g} para actualizar su cuenta de inmediato."
            ),
        ]

        amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
        g_row = 4
        for sec_title, sec_desc in guia_rows:
            c1 = ws_guia.cell(row=g_row, column=1, value=sec_title)
            c2 = ws_guia.cell(row=g_row, column=2, value=sec_desc)
            if sec_title in ("RESUMEN RÁPIDO DE SU CUENTA", "¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?"):
                c1.font = font_header
                c1.fill = primary_fill
                c2.fill = primary_fill
                ws_guia.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=2)
                ws_guia.row_dimensions[g_row].height = 22
            elif sec_title:
                es_alerta = sec_title.startswith("3.")
                c1.font = font_bold
                c1.fill = amber_fill if es_alerta else light_fill
                c1.border = thin_border
                c1.alignment = Alignment(vertical="top", wrap_text=True)
                c2.font = font_regular
                if es_alerta:
                    c2.fill = amber_fill
                c2.border = thin_border
                c2.alignment = Alignment(vertical="top", wrap_text=True)
                lineas_est = max(2, (len(sec_desc) // 78) + 1)
                ws_guia.row_dimensions[g_row].height = max(24, lineas_est * 15)
            g_row += 1

        ws_guia.column_dimensions['A'].width = 36
        ws_guia.column_dimensions['B'].width = 88
    else:
        ws_res = wb.active
        ws_res.title = "Resumen"

    # --- HOJA 1: RESUMEN ---
    ws_res['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - ESTADO DE CUENTA DE CLIENTE"
    ws_res['A1'].font = font_title
    ws_res['A2'] = f"Fecha de emisión: {fecha_emision}"
    ws_res['A2'].font = Font(name="Calibri", size=9, italic=True, color="64748B")
    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {fecha_inicio} al {fecha_fin}"
    elif fecha_inicio:
        periodo_txt = f"Desde {fecha_inicio}"
    elif fecha_fin:
        periodo_txt = f"Hasta {fecha_fin}"
    ws_res['A3'] = f"Período de abonos: {periodo_txt}"
    ws_res['A3'].font = Font(name="Calibri", size=9, italic=True, color="64748B")

    ult_abono_txt = "Sin pagos registrados"
    if ultimo_abono:
        ult_doc = f" ({ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
        ult_abono_txt = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{ult_doc}"

    info_rows = [
        ("DATOS DEL CLIENTE", ""),
        ("Cliente", cliente.get('Nombre') or 'N/A'),
        ("Código", f"#{cliente.get('ID_Cliente', '')}"),
        ("RUC / Cédula", cliente.get('RUC_CEDULA') or 'No registrado'),
        ("Teléfono", cliente.get('Telefono') or 'No registrado'),
        ("Ruta Asignada", cliente.get('Nombre_Ruta') or 'Sin ruta'),
        ("Dirección", cliente.get('Direccion') or 'No registrada'),
        ("Estado Crediticio", resumen.get('estado_crediticio') or 'N/A'),
        ("", ""),
        ("RESUMEN DE SALDOS Y ABONOS", ""),
        ("Total a Pagar Hoy", float(resumen.get('saldo_total') or 0)),
        ("Total Facturado (Pendientes)", float(resumen.get('total_facturado_pendiente') or 0)),
        ("Total Abonado (Pendientes)", float(resumen.get('total_abonado_a_pendientes') or 0)),
        ("Saldo Sin Factura (Anterior/Manual)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Último Pago Recibido", ult_abono_txt),
        ("Total Abonado (Historial / Período)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
        ("Fechas con Abonos Registrados", len(abonos_por_fecha)),
    ]
    money_labels = {
        "Total a Pagar Hoy", "Total Facturado (Pendientes)", "Total Abonado (Pendientes)",
        "Saldo Sin Factura (Anterior/Manual)", "Monto Vencido",
        "Total Abonado (Historial / Período)"
    }
    row_idx = 5
    for label, val in info_rows:
        c1 = ws_res.cell(row=row_idx, column=1, value=label)
        c2 = ws_res.cell(row=row_idx, column=2, value=val)
        if label in ("DATOS DEL CLIENTE", "RESUMEN DE SALDOS Y ABONOS"):
            c1.font = font_header
            c1.fill = primary_fill
            c2.fill = primary_fill
        elif label:
            c1.font = font_bold
            c1.fill = light_fill
            c1.border = thin_border
            c2.border = thin_border
            c2.font = font_regular
            if label in money_labels:
                c2.number_format = money_fmt
                if label in ("Total a Pagar Hoy", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label in ("Total Abonado (Pendientes)", "Total Abonado (Historial / Período)"):
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Facturado", "Abonado", "Fechas de Abonos", "Por Pagar", "Estado", "Observación"
    ]
    ws_pend.append(headers_pend)
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_orig = 0.0
    sum_abon = 0.0
    sum_pend = 0.0
    for c in cuentas_pendientes:
        orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        fechas_ab_str = ", ".join(
            f"{af.get('fecha', '')} (C$ {float(af.get('monto') or 0):,.2f})"
            for af in (c.get('Abonos_Fechas') or [])
        )
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            fechas_ab_str or "-",
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=6).font = font_success if abon > 0.01 else font_regular
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        sum_pend += saldo_sin_doc
        ws_pend.append(["Saldo anterior / ajuste", "-", "-", 0, None, None, "-", saldo_sin_doc, "Pendiente", "Sin número de factura asignado"])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, "", sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).font = font_success
    ws_pend.cell(row=r_tot, column=8).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=8).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: ABONOS AGRUPADOS POR FECHA ---
    ws_af = wb.create_sheet("Abonos por Fecha")
    headers_af = [
        "Fecha de Registro", "Cant. Abonos", "N° Factura(s) Abonadas",
        "Total Abonado", "Forma de Pago", "Recibido por"
    ]
    ws_af.append(headers_af)
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_af = 0.0
    for gf in abonos_por_fecha:
        tot_dia = float(gf.get('total_abonado') or 0)
        sum_af += tot_dia
        items_dia = gf.get('items') or []
        if len(items_dia) > 1:
            docs_txt = ", ".join(
                f"{it.get('Documento') or 'Abono a cuenta'} (C$ {float(it.get('Monto_Aplicado') or 0):,.2f})"
                for it in items_dia
            )
        else:
            docs_txt = ", ".join(gf.get('documentos') or ['Abono a cuenta'])
        ws_af.append([
            gf.get('fecha_label') or '-',
            int(gf.get('cantidad') or 0),
            docs_txt,
            tot_dia,
            ", ".join(gf.get('metodos') or ['Efectivo']),
            ", ".join(gf.get('vendedores') or ['Sistema']),
        ])
        r = ws_af.max_row
        for col_i in range(1, len(headers_af) + 1):
            ws_af.cell(row=r, column=col_i).border = thin_border
        ws_af.cell(row=r, column=4).number_format = money_fmt
        ws_af.cell(row=r, column=4).font = font_success

    ws_af.append(["TOTAL ABONADO", len(historial_abonos), f"{len(abonos_por_fecha)} fecha(s)", sum_af, "", ""])
    r_tot_af = ws_af.max_row
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=r_tot_af, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_af.cell(row=r_tot_af, column=4).number_format = money_fmt
    ws_af.cell(row=r_tot_af, column=4).font = font_success
    auto_width(ws_af)

    # --- HOJA 4: ABONOS AGRUPADOS POR FACTURA ---
    ws_agf = wb.create_sheet("Abonos por Factura")
    headers_agf = [
        "N° Factura", "Cant. Abonos", "Facturado", "Total Abonado",
        "Saldo Actual", "Fechas de Abonos Registrados"
    ]
    ws_agf.append(headers_agf)
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_agf = 0.0
    for gfac in abonos_por_factura:
        tot_ab = float(gfac.get('total_abonado') or 0)
        sum_agf += tot_ab
        m_fact = gfac.get('monto_facturado')
        s_pend = gfac.get('saldo_pendiente')
        fechas_txt = ", ".join(
            f"{f.get('fecha', '')} (C$ {float(f.get('monto') or 0):,.2f})"
            for f in (gfac.get('fechas') or [])
        )
        ws_agf.append([
            gfac.get('documento') or 'Abono a cuenta',
            int(gfac.get('cantidad') or 0),
            float(m_fact) if m_fact is not None else None,
            tot_ab,
            float(s_pend) if s_pend is not None else None,
            fechas_txt or "-"
        ])
        r = ws_agf.max_row
        for col_i in range(1, len(headers_agf) + 1):
            ws_agf.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_agf.cell(row=r, column=3).number_format = money_fmt
        ws_agf.cell(row=r, column=4).number_format = money_fmt
        ws_agf.cell(row=r, column=4).font = font_success
        if s_pend is not None:
            ws_agf.cell(row=r, column=5).number_format = money_fmt
            if float(s_pend) > 0.01:
                ws_agf.cell(row=r, column=5).font = font_danger

    ws_agf.append(["TOTAL ABONADO", len(historial_abonos), "", sum_agf, "", f"{len(abonos_por_factura)} factura(s)"])
    r_tot_agf = ws_agf.max_row
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=r_tot_agf, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_agf.cell(row=r_tot_agf, column=4).number_format = money_fmt
    ws_agf.cell(row=r_tot_agf, column=4).font = font_success
    auto_width(ws_agf)

    # --- HOJA 5: DETALLE INDIVIDUAL DE ABONOS ---
    ws_ab = wb.create_sheet("Detalle de Abonos")
    headers_ab = [
        "Fecha / Hora", "N° Factura", "Total de la Factura", "Abonado",
        "Forma de Pago", "Origen", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        m_fact = float(ab['Monto_Facturado']) if ab.get('Monto_Facturado') is not None else None
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or 'Abono a cuenta',
            m_fact,
            monto,
            ab.get('Metodo_Pago') or 'Efectivo',
            ab.get('Origen') or 'General',
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_ab.cell(row=r, column=3).number_format = money_fmt
        ws_ab.cell(row=r, column=4).number_format = money_fmt
        ws_ab.cell(row=r, column=4).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=8).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", sum_ab, "", "", "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=4).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=4).font = font_success
    auto_width(ws_ab)

    # --- HOJA 6: FACTURAS PAGADAS ---
    ws_sald = wb.create_sheet("Facturas Pagadas")
    headers_sald = ["N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Facturado", "Abonado", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    sum_sald_ab = 0.0
    for cs in cuentas_saldadas:
        m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
        m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
        sum_sald += m_f
        sum_sald_ab += m_a
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m_f,
            m_a,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt
        ws_sald.cell(row=r, column=5).number_format = money_fmt
        ws_sald.cell(row=r, column=5).font = font_success

    ws_sald.append(["TOTAL PAGADO", "", f"{len(cuentas_saldadas)} factura(s)", sum_sald, sum_sald_ab, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).font = font_success
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response


def exportar_pdf_general_consolidado(context, nombre_archivo="Reporte_General_Consolidado"):
    """Genera un único PDF multi-sección con el resumen general del sistema."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle


    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    story = []
    styles = getSampleStyleSheet()

    titulo_style = ParagraphStyle(
        'GenTitulo', parent=styles['Heading1'],
        fontName='Helvetica-Bold', fontSize=15,
        textColor=colors.HexColor('#1e293b'), spaceAfter=3
    )
    subtitulo_style = ParagraphStyle(
        'GenSub', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10.5,
        textColor=colors.HexColor('#0f766e'), spaceBefore=12, spaceAfter=5
    )
    meta_style = ParagraphStyle(
        'GenMeta', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8.5,
        textColor=colors.HexColor('#475569'), spaceAfter=10
    )
    body_style = ParagraphStyle(
        'GenBody', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5
    )
    body_bold = ParagraphStyle(
        'GenBodyBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5
    )
    body_right = ParagraphStyle(
        'GenBodyRight', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5, alignment=2
    )
    body_right_bold = ParagraphStyle(
        'GenBodyRightBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5, alignment=2
    )

    def fmt_money(val):
        try:
            return f"C${float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#1e293b', right_cols=None):
        if not data_rows:
            return Paragraph("No hay registros para mostrar en esta sección.", body_style)
        right_cols = set(right_cols or [])
        table_data = []
        header_cells = [
            Paragraph(
                f"<b>{h}</b>",
                ParagraphStyle(
                    f'GH_{idx}', parent=styles['Normal'],
                    fontName='Helvetica-Bold', fontSize=7.5,
                    textColor=colors.whitesmoke,
                    alignment=2 if idx in right_cols else 0
                )
            )
            for idx, h in enumerate(headers)
        ]
        table_data.append(header_cells)

        for r_idx, row in enumerate(data_rows):
            is_total = str(row[0] if row else '').upper().startswith('TOTAL')
            row_cells = []
            for c_idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    txt = str(val if val is not None else '')
                    if c_idx in right_cols:
                        row_cells.append(Paragraph(txt, body_right_bold if is_total else body_right))
                    else:
                        row_cells.append(Paragraph(txt, body_bold if is_total else body_style))
            table_data.append(row_cells)

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
        ]
        for idx in range(1, len(table_data)):
            if idx % 2 == 0:
                style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f8fafc')))
        if str(data_rows[-1][0] if data_rows[-1] else '').upper().startswith('TOTAL'):
            style_cmds.append(('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')))
        t.setStyle(TableStyle(style_cmds))
        return t

    empresa_nombre = context.get('empresa_nombre') or 'FerDel'
    periodo_txt = context.get('periodo_texto') or 'Histórico completo'
    secciones = context.get('secciones') or {}

    story.append(Paragraph(f"{empresa_nombre} - REPORTE GENERAL CONSOLIDADO", titulo_style))
    story.append(Paragraph(
        f"Período: {periodo_txt}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        meta_style
    ))

    # 1. Resumen Ejecutivo
    if secciones.get('resumen', True):
        res = context.get('resumen') or {}
        story.append(Paragraph("1. Resumen Ejecutivo", subtitulo_style))
        res_rows = [
            ["Total Ventas del Período (Oficina + Ruta)", fmt_money(res.get('total_ventas', 0))],
            ["  - Ventas de Contado", fmt_money(res.get('ventas_contado', 0))],
            ["  - Ventas al Crédito", fmt_money(res.get('ventas_credito', 0))],
            ["Total Cobros y Abonos Recibidos (CxC)", fmt_money(res.get('total_cobros', 0))],
            ["Total Gastos Operativos (Oficina + Ruta)", fmt_money(res.get('total_gastos', 0))],
            ["Cartera Pendiente por Cobrar (Clientes)", fmt_money(res.get('saldo_cxc_total', 0))],
            ["Deuda Pendiente por Pagar (Proveedores)", fmt_money(res.get('saldo_cxp_total', 0))],
            ["Cruces de Cuentas Activos en el Período", fmt_money(res.get('total_cruces', 0))],
        ]
        story.append(crear_tabla(
            ["Indicador Clave", "Monto"],
            res_rows,
            col_widths=[390, 165],
            header_bg='#0f172a',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 2. Clientes con sus Saldos Actualizados
    if secciones.get('clientes', True):
        story.append(Paragraph("2. Clientes con Saldos Actualizados", subtitulo_style))
        clientes = context.get('clientes') or []
        cli_rows = []
        tot_saldo = 0.0
        tot_vencido = 0.0
        for c in clientes:
            s = float(c.get('Saldo_Actual') or 0)
            v = float(c.get('Monto_Vencido') or 0)
            tot_saldo += s
            tot_vencido += v
            cli_rows.append([
                c.get('Nombre') or 'N/A',
                c.get('Telefono') or 'N/A',
                c.get('Perfil') or 'General',
                str(c.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if cli_rows:
            cli_rows.append([f"TOTAL ({len(clientes)} clientes)", "", "", "", fmt_money(tot_vencido), fmt_money(tot_saldo)])
        story.append(crear_tabla(
            ["Cliente", "Teléfono", "Perfil", "Docs.", "Vencido", "Saldo Actual"],
            cli_rows,
            col_widths=[165, 75, 75, 40, 100, 100],
            header_bg='#1e3a8a',
            right_cols={3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 3. Resumen de Ventas
    if secciones.get('ventas', True):
        story.append(Paragraph("3. Detalle de Ventas del Período", subtitulo_style))
        ventas = context.get('ventas') or []
        v_rows = []
        tot_v = 0.0
        for v in ventas:
            m = float(v.get('Total_Venta') or 0)
            tot_v += m
            f_val = v.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            v_rows.append([
                f_str,
                v.get('Origen') or 'OFICINA',
                v.get('Factura_Numero') or '',
                v.get('Cliente') or '',
                v.get('Vendedor') or '',
                v.get('Tipo_Venta') or '',
                fmt_money(m),
            ])
        if v_rows:
            v_rows.append([f"TOTAL ({len(ventas)} facturas)", "", "", "", "", "", fmt_money(tot_v)])
        story.append(crear_tabla(
            ["Fecha", "Origen", "Factura", "Cliente", "Vendedor", "Tipo", "Total"],
            v_rows,
            col_widths=[60, 52, 62, 138, 88, 60, 95],
            header_bg='#065f46',
            right_cols={6}
        ))
        story.append(Spacer(1, 6))

    # 4. Desempeño de Vendedores
    if secciones.get('vendedores', True):
        story.append(Paragraph("4. Desempeño por Vendedor", subtitulo_style))
        vendedores = context.get('vendedores') or []
        vend_rows = []
        t_fac = 0
        t_vend = 0.0
        t_cont = 0.0
        t_cred = 0.0
        t_cobr = 0.0
        for vd in vendedores:
            facs = int(vd.get('Facturas') or 0)
            tv = float(vd.get('Total_Vendido') or 0)
            tc = float(vd.get('Contado') or 0)
            tcr = float(vd.get('Credito') or 0)
            tcb = float(vd.get('Total_Cobrado') or 0)
            t_fac += facs
            t_vend += tv
            t_cont += tc
            t_cred += tcr
            t_cobr += tcb
            vend_rows.append([
                vd.get('Vendedor') or 'N/A',
                str(facs),
                fmt_money(tc),
                fmt_money(tcr),
                fmt_money(tv),
                fmt_money(tcb),
            ])
        if vend_rows:
            vend_rows.append([
                f"TOTAL ({len(vendedores)} vendedores)",
                str(t_fac),
                fmt_money(t_cont),
                fmt_money(t_cred),
                fmt_money(t_vend),
                fmt_money(t_cobr),
            ])
        story.append(crear_tabla(
            ["Vendedor", "Fact.", "Contado", "Crédito", "Total Vendido", "Cobros/Abonos"],
            vend_rows,
            col_widths=[145, 40, 90, 90, 95, 95],
            header_bg='#4338ca',
            right_cols={1, 2, 3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 5. Proveedores (CxP) y Flujo de Caja
    if secciones.get('proveedores_caja', True):
        story.append(Paragraph("5. Proveedores (CxP) y Flujo de Caja", subtitulo_style))
        proveedores = context.get('proveedores') or []
        prov_rows = []
        tot_cxp = 0.0
        tot_cxp_v = 0.0
        for p in proveedores:
            s = float(p.get('Saldo_Pendiente') or 0)
            v = float(p.get('Monto_Vencido') or 0)
            tot_cxp += s
            tot_cxp_v += v
            prov_rows.append([
                p.get('Nombre') or 'N/A',
                str(p.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if prov_rows:
            prov_rows.append([f"TOTAL ({len(proveedores)} proveedores)", "", fmt_money(tot_cxp_v), fmt_money(tot_cxp)])
        story.append(crear_tabla(
            ["Proveedor", "Docs. Pend.", "Vencido", "Saldo por Pagar"],
            prov_rows,
            col_widths=[255, 70, 115, 115],
            header_bg='#9a3412',
            right_cols={1, 2, 3}
        ))
        story.append(Spacer(1, 6))

        caja = context.get('caja') or {}
        caja_rows = [
            ["Total Entradas en Caja (Oficina)", fmt_money(caja.get('entradas', 0))],
            ["Total Salidas en Caja (Oficina)", fmt_money(caja.get('salidas', 0))],
            ["TOTAL FLUJO NETO DE CAJA", fmt_money(caja.get('neto', 0))],
        ]
        story.append(crear_tabla(
            ["Flujo de Caja Oficina (Período)", "Monto"],
            caja_rows,
            col_widths=[390, 165],
            header_bg='#334155',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 6. Cruces de Cuentas
    if secciones.get('cruces', True):
        story.append(Paragraph("6. Cruces de Cuentas del Período", subtitulo_style))
        cruces = context.get('cruces') or []
        cr_rows = []
        tot_cr = 0.0
        for cr in cruces:
            m = float(cr.get('Monto_Total') or 0)
            if (cr.get('Estado') or 'Activo') == 'Activo':
                tot_cr += m
            f_val = cr.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            cr_rows.append([
                f"#{cr.get('ID_Cruce')}",
                f_str,
                cr.get('Cliente') or 'N/A',
                cr.get('Proveedor') or 'N/A',
                cr.get('Origen') or 'MANUAL',
                cr.get('Estado') or 'Activo',
                fmt_money(m),
            ])
        if cr_rows:
            cr_rows.append([f"TOTAL ACTIVOS ({len(cruces)} cruces)", "", "", "", "", "", fmt_money(tot_cr)])
        story.append(crear_tabla(
            ["ID", "Fecha", "Cliente", "Proveedor", "Origen", "Estado", "Monto"],
            cr_rows,
            col_widths=[38, 60, 130, 130, 62, 50, 85],
            header_bg='#0f766e',
            right_cols={6}
        ))

    doc.build(story)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response




def exportar_pdf_competencia_vendedores(context, nombre_archivo):
    """Exportar el Reporte de Competencia y Rendimiento de Vendedores en PDF profesional apaisado con Logo y diseño ejecutivo"""
    import os
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage, PageBreak
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(letter),
        rightMargin=26,
        leftMargin=26,
        topMargin=24,
        bottomMargin=24
    )

    story = []
    styles = getSampleStyleSheet()

    # Estilos de encabezado y títulos
    titulo_style = ParagraphStyle(
        'TituloCompetencia',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=14,
        leading=16,
        textColor=colors.HexColor('#0f172a'),
        spaceAfter=2
    )

    subtitulo_style = ParagraphStyle(
        'SubCompetencia',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#059669'),
        spaceAfter=3
    )

    meta_style = ParagraphStyle(
        'MetaCompetencia',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor('#475569')
    )

    section_style = ParagraphStyle(
        'SecCompetencia',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=9.5,
        leading=12,
        textColor=colors.HexColor('#1e293b'),
        spaceBefore=6,
        spaceAfter=3
    )

    # Estilos para ENCABEZADOS DE TABLAS (Texto blanco nítido)
    th_style = ParagraphStyle('THLeft', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, textColor=colors.white)
    th_center = ParagraphStyle('THCenter', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, textColor=colors.white, alignment=1)
    th_right = ParagraphStyle('THRight', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, textColor=colors.white, alignment=2)

    # Estilos para el cuerpo de las tablas
    body_style = ParagraphStyle('TBody', parent=styles['Normal'], fontName='Helvetica', fontSize=7.5, leading=9, textColor=colors.HexColor('#1e293b'))
    body_bold = ParagraphStyle('TBodyBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, textColor=colors.HexColor('#0f172a'))
    body_center = ParagraphStyle('TBodyCenter', parent=styles['Normal'], fontName='Helvetica', fontSize=7.5, leading=9, alignment=1, textColor=colors.HexColor('#1e293b'))
    body_center_bold = ParagraphStyle('TBodyCenterBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, alignment=1, textColor=colors.HexColor('#0f172a'))
    body_right = ParagraphStyle('TBodyRight', parent=styles['Normal'], fontName='Helvetica', fontSize=7.5, leading=9, alignment=2, textColor=colors.HexColor('#1e293b'))
    body_right_bold = ParagraphStyle('TBodyRightBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=7.5, leading=9, alignment=2, textColor=colors.HexColor('#0f172a'))

    def format_money(val):
        try:
            return f"C${float(val):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def format_num(val):
        try:
            return f"{float(val):,.2f}" if float(val) % 1 != 0 else f"{int(val):,}"
        except (ValueError, TypeError):
            return "0"

    # Logo de la empresa
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logo_path = os.path.join(base_dir, 'static', 'ferdel.png')

    f_inicio = context.get('fecha_inicio_formatted', context.get('fecha_inicio', ''))
    f_fin = context.get('fecha_fin_formatted', context.get('fecha_fin', ''))
    orden_txt = {
        'efectivo': 'Mayor Efectivo Traído (Ventas Contado + Abonos)',
        'ventas': 'Mayor Venta Total',
        'abonos': 'Mayor Cobro de Cartera (Abonos)',
        'contado': 'Mayor Venta de Contado',
        'credito': 'Mayor Venta a Crédito'
    }.get(context.get('ordenar_por', 'efectivo'), 'Mayor Efectivo Traído')

    # Encabezado con Logo y Título
    info_text = [
        Paragraph("<b>FERDEL - REPORTE DE COMPETENCIA Y RENDIMIENTO DE VENDEDORES</b>", titulo_style),
        Paragraph("AUDITORÍA DE RECAUDACIÓN DE EFECTIVO, VENTAS DE CONTADO Y COBRANZA POR RUTA", subtitulo_style),
        Paragraph(
            f"<b>Período:</b> {f_inicio} al {f_fin} &nbsp;|&nbsp; <b>Criterio:</b> {orden_txt} &nbsp;|&nbsp; <b>Generado:</b> {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
            meta_style
        )
    ]

    header_table_data = []
    if os.path.exists(logo_path):
        try:
            img_logo = RLImage(logo_path, width=46, height=46)
            header_table_data = [[img_logo, info_text]]
            col_widths_hdr = [52, 688]
        except Exception:
            header_table_data = [[info_text]]
            col_widths_hdr = [740]
    else:
        header_table_data = [[info_text]]
        col_widths_hdr = [740]

    t_header = Table(header_table_data, colWidths=col_widths_hdr)
    t_header.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (0, 0), 'LEFT'),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(t_header)
    story.append(Spacer(1, 4))

    # 1. RESUMEN DE INDICADORES GLOBALES DE EFECTIVO (KPIs con encabezados blancos)
    kpi_headers = [
        Paragraph("EFECTIVO TOTAL TRAÍDO", th_center),
        Paragraph("VTAS. CONTADO", th_center),
        Paragraph("ABONOS COBRADOS", th_center),
        Paragraph("VTAS. CRÉDITO", th_center),
        Paragraph("VENTAS TOTALES", th_center)
    ]
    kpi_values = [
        Paragraph(f"<b><font color='#059669'>{format_money(context.get('total_efectivo_global', 0))}</font></b>", body_center_bold),
        Paragraph(f"<b>{format_money(context.get('total_contado_global', 0))}</b>", body_center_bold),
        Paragraph(f"<b><font color='#2563eb'>{format_money(context.get('total_abonos_global', 0))}</font></b>", body_center_bold),
        Paragraph(f"{format_money(context.get('total_credito_global', 0))}", body_center),
        Paragraph(f"<b>{format_money(context.get('total_ventas_global', 0))}</b>", body_center_bold)
    ]

    t_kpis = Table([kpi_headers, kpi_values], colWidths=[160, 145, 145, 145, 145])
    t_kpis.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
        ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#f8fafc')),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 3.5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(t_kpis)
    story.append(Spacer(1, 4))

    # 2. CUADRO DE HONOR / PODIO TOP 3 (Encabezados blancos nítidos y filas claras temáticas)
    podio = context.get('podio', [])
    if podio:
        podio_rows = []
        medallas = ['1º LUGAR (ORO)', '2º LUGAR (PLATA)', '3º LUGAR (BRONCE)']
        for idx, p in enumerate(podio[:3]):
            med_txt = medallas[idx] if idx < len(medallas) else f"#{idx+1}"
            podio_rows.append([
                Paragraph(f"<b>{med_txt}</b>", body_center_bold),
                Paragraph(f"<b>{p.get('vendedor', '')}</b>", body_bold),
                Paragraph(f"{p.get('rutas', 'Sin ruta')}", body_style),
                Paragraph(f"<b><font color='#059669'>{format_money(p.get('efectivo_total', 0))}</font></b>", body_right_bold),
                Paragraph(f"{format_money(p.get('ventas_contado', 0))}", body_right),
                Paragraph(f"{format_money(p.get('total_abonos', 0))}", body_right),
                Paragraph(f"<b>{format_money(p.get('total_ventas', 0))}</b>", body_right_bold),
                Paragraph(f"<b>{p.get('porcentaje_participacion_efectivo', p.get('porcentaje_participacion', 0))}%</b>", body_center_bold)
            ])
        
        podio_headers = [
            Paragraph("Puesto", th_center),
            Paragraph("Vendedor", th_style),
            Paragraph("Rutas", th_style),
            Paragraph("Efectivo Traído", th_right),
            Paragraph("Vtas. Contado", th_right),
            Paragraph("Abonos Cobrados", th_right),
            Paragraph("Total Ventas", th_right),
            Paragraph("% Aporte Efectivo", th_center)
        ]

        t_podio = Table([podio_headers] + podio_rows, colWidths=[80, 120, 100, 105, 95, 95, 85, 60])
        t_podio.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#fef9c3')), # Oro suave y claro
            ('BACKGROUND', (0, 2), (-1, 2), colors.HexColor('#f1f5f9')), # Plata clara
            ('BACKGROUND', (0, 3), (-1, 3), colors.HexColor('#ffedd5')), # Bronce claro
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        story.append(Paragraph("🏆 Podio de Honor y Líderes en Efectivo", section_style))
        story.append(t_podio)
        story.append(Spacer(1, 4))

    # 3. TABLA GENERAL DE COMPETENCIA (LEADERBOARD COMPLETO)
    story.append(Paragraph("📊 Tabla General de Rendimiento y Liquidación de Efectivo", section_style))

    headers_tabla = [
        Paragraph("Pos", th_center),
        Paragraph("Vendedor", th_style),
        Paragraph("Rutas", th_style),
        Paragraph("Efectivo Traído", th_right),
        Paragraph("Vtas. Contado", th_right),
        Paragraph("Abonos Cartera", th_right),
        Paragraph("Vtas. Crédito", th_right),
        Paragraph("Total Ventas", th_right),
        Paragraph("% Efectivo", th_center)
    ]

    tabla_filas = [headers_tabla]
    competidores = context.get('competidores', [])

    for c in competidores:
        pos_str = f"#{c.get('ranking', '')}"
        tabla_filas.append([
            Paragraph(pos_str, body_center_bold),
            Paragraph(f"<b>{c.get('vendedor', '')}</b>", body_style),
            Paragraph(f"{c.get('rutas', 'N/A')[:22]}", body_style),
            Paragraph(f"<b><font color='#059669'>{format_money(c.get('efectivo_total', 0))}</font></b>", body_right_bold),
            Paragraph(format_money(c.get('ventas_contado', 0)), body_right),
            Paragraph(format_money(c.get('total_abonos', 0)), body_right),
            Paragraph(format_money(c.get('ventas_credito', 0)), body_right),
            Paragraph(f"<b>{format_money(c.get('total_ventas', 0))}</b>", body_right_bold),
            Paragraph(f"{c.get('porcentaje_participacion_efectivo', c.get('porcentaje_participacion', 0))}%", body_center_bold)
        ])

    # Fila de Totales Globales
    fila_totales = [
        Paragraph("<b>TOTAL</b>", body_center_bold),
        Paragraph(f"<b>{len(competidores)} Vendedores</b>", body_bold),
        Paragraph("<b>-</b>", body_center),
        Paragraph(f"<b><font color='#059669'>{format_money(context.get('total_efectivo_global', 0))}</font></b>", body_right_bold),
        Paragraph(f"<b>{format_money(context.get('total_contado_global', 0))}</b>", body_right_bold),
        Paragraph(f"<b>{format_money(context.get('total_abonos_global', 0))}</b>", body_right_bold),
        Paragraph(f"<b>{format_money(context.get('total_credito_global', 0))}</b>", body_right_bold),
        Paragraph(f"<b>{format_money(context.get('total_ventas_global', 0))}</b>", body_right_bold),
        Paragraph("<b>100.0%</b>", body_center_bold)
    ]
    tabla_filas.append(fila_totales)

    col_widths = [34, 130, 95, 96, 75, 75, 75, 95, 65]
    t_main = Table(tabla_filas, colWidths=col_widths)
    t_main.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 2.8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2.8),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
    ]))
    story.append(t_main)

    story.append(Spacer(1, 5))
    nota_style = ParagraphStyle(
        'NotaPDF',
        parent=styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=6.5,
        leading=8,
        textColor=colors.HexColor('#64748b')
    )
    story.append(Paragraph(
        "* <b>Efectivo Traído</b> = Ventas de Contado + Abonos de Cartera cobrados en Efectivo. "
        "Documento confidencial para uso administrativo y directivo de FERDEL.",
        nota_style
    ))

    doc.build(story)
    buffer.seek(0)

    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response



def exportar_pdf_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta formal del cliente (facturas pendientes, abonos y saldo) a PDF usando ReportLab."""
    import os
    from xml.sax.saxutils import escape
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage, PageBreak
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=30,
        leftMargin=30,
        topMargin=28,
        bottomMargin=32
    )

    story = []
    styles = getSampleStyleSheet()

    def esc(val):
        return escape(str(val if val is not None else ''))

    def fmt_money(val):
        try:
            return f"C$ {float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$ 0.00"

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    # Estilos tipográficos
    empresa_style = ParagraphStyle(
        'EmpresaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=13, leading=16, textColor=colors.HexColor('#0f172a')
    )
    empresa_meta_style = ParagraphStyle(
        'EmpresaMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569')
    )
    doc_title_style = ParagraphStyle(
        'DocTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=14, leading=17, textColor=colors.HexColor('#2c5e2e'), alignment=2
    )
    doc_meta_style = ParagraphStyle(
        'DocMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569'), alignment=2
    )
    section_style = ParagraphStyle(
        'SectionTitle', parent=styles['Heading2'], fontName='Helvetica-Bold',
        fontSize=10.5, leading=13, textColor=colors.HexColor('#0f172a'),
        spaceBefore=12, spaceAfter=5
    )
    th_left = ParagraphStyle(
        'THLeft', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=0
    )
    th_right = ParagraphStyle(
        'THRight', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=2
    )
    th_center = ParagraphStyle(
        'THCenter', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=1
    )
    td_left = ParagraphStyle(
        'TDLeft', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=0
    )
    td_left_bold = ParagraphStyle(
        'TDLeftBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=0
    )
    td_right = ParagraphStyle(
        'TDRight', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=2
    )
    td_right_bold = ParagraphStyle(
        'TDRightBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=2
    )
    td_right_danger = ParagraphStyle(
        'TDRightDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#b91c1c'), alignment=2
    )
    td_right_success = ParagraphStyle(
        'TDRightSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#047857'), alignment=2
    )
    td_center = ParagraphStyle(
        'TDCenter', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=1
    )
    kpi_label_style = ParagraphStyle(
        'KPILabel', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7, leading=9, textColor=colors.HexColor('#475569'), alignment=1
    )
    kpi_val_style = ParagraphStyle(
        'KPIVal', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#0f172a'), alignment=1
    )
    kpi_val_danger = ParagraphStyle(
        'KPIValDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#b91c1c'), alignment=1
    )
    kpi_val_success = ParagraphStyle(
        'KPIValSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#047857'), alignment=1
    )
    nota_style = ParagraphStyle(
        'NotaFooter', parent=styles['Normal'], fontName='Helvetica-Oblique',
        fontSize=7.5, leading=10, textColor=colors.HexColor('#475569')
    )

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    incluir_guia = context.get('incluir_guia', True)
    agrupar_abonos = (context.get('agrupar_abonos') or 'fecha').strip().lower()
    if agrupar_abonos not in ('fecha', 'factura', 'lista'):
        agrupar_abonos = 'fecha'
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

    # Respaldo por si llaman al exportador sin abonos_por_fecha / abonos_por_factura precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_key': _fk, 'fecha_label': _fl, 'total_abonado': 0.0,
                    'cantidad': 0, 'documentos': [], 'facturas_unicas': {},
                    'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            _g['cantidad_facturas'] = len(_g['facturas_unicas'])
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({
                'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0),
                'metodo': _ab.get('Metodo_Pago') or 'Efectivo', 'vendedor': _ab.get('Vendedor') or 'Sistema'
            })
        abonos_por_factura = list(_gfac_map.values())

    # 1. Encabezado corporativo
    nombre_empresa = empresa.get('Nombre_Empresa') or 'FERDEL'
    emp_lines = [f"<b>{esc(nombre_empresa)}</b>"]
    if empresa.get('RUC'):
        emp_lines.append(f"RUC: {esc(empresa.get('RUC'))}")
    if empresa.get('Telefono'):
        emp_lines.append(f"Tel: {esc(empresa.get('Telefono'))}")
    if empresa.get('Direccion'):
        emp_lines.append(esc(empresa.get('Direccion')))

    logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'ferdel.png')
    left_block = Paragraph("<br/>".join(emp_lines), empresa_meta_style)
    if os.path.exists(logo_path):
        try:
            logo_img = RLImage(logo_path, width=48, height=48)
            left_block = Table(
                [[logo_img, Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)]],
                colWidths=[54, doc.width * 0.50 - 54]
            )
            left_block.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
        except Exception:
            left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)
    else:
        left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)

    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {esc(fecha_inicio)} al {esc(fecha_fin)}"
    elif fecha_inicio:
        periodo_txt = f"Desde {esc(fecha_inicio)}"
    elif fecha_fin:
        periodo_txt = f"Hasta {esc(fecha_fin)}"

    estado_lbl_map = {
        'AL DÍA': 'Cuenta al día',
        'EN MORA / VENCIDO': 'Tiene saldo vencido',
        'PENDIENTE AL CORRIENTE': 'Saldo pendiente (al día)',
        'SIN DEUDA': 'Sin deuda',
    }
    estado_raw = resumen.get('estado_crediticio', 'N/A')
    estado_amigable = estado_lbl_map.get(estado_raw, estado_raw)

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período pagos:</b> {periodo_txt}<br/>"
        f"<b>Estado:</b> {esc(estado_amigable)}",
        doc_meta_style
    )

    header_table = Table([[left_block, right_block]], colWidths=[doc.width * 0.52, doc.width * 0.48])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    # Variables de resumen reutilizadas tanto en la Guía (Pág. 1) como en el Estado de Cuenta (Pág. 2)
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_facturado_pend = float(resumen.get('total_facturado_pendiente') or 0)
    total_abonado_pend = float(resumen.get('total_abonado_a_pendientes') or 0)
    total_abonado_hist = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)
    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)

    # --- PÁGINA 1 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA EXPLICATIVA PARA EL CLIENTE ---
    if incluir_guia:
        guia_title_style = ParagraphStyle(
            'GuiaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=13, leading=16, textColor=colors.HexColor('#0f172a'), spaceAfter=4
        )
        guia_intro_style = ParagraphStyle(
            'GuiaIntro', parent=styles['Normal'], fontName='Helvetica',
            fontSize=9, leading=13, textColor=colors.HexColor('#334155')
        )
        guia_card_title = ParagraphStyle(
            'GuiaCardTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=9.2, leading=12.5, textColor=colors.HexColor('#0f172a'), spaceAfter=3
        )
        guia_card_body = ParagraphStyle(
            'GuiaCardBody', parent=styles['Normal'], fontName='Helvetica',
            fontSize=8.4, leading=12, textColor=colors.HexColor('#334155')
        )
        guia_right = Paragraph(
            f"<font size='12.5' color='#2c5e2e'><b>GUÍA DE LECTURA</b></font><br/>"
            f"<font size='8.5' color='#0f172a'><b>Estado de Cuenta del Cliente</b></font><br/>"
            f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
            f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}",
            doc_meta_style
        )
        guia_header = Table([[left_block, guia_right]], colWidths=[doc.width * 0.52, doc.width * 0.48])
        guia_header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(guia_header)
        story.append(Spacer(1, 14))

        nombre_cli = esc(cliente.get('Nombre') or 'Estimado cliente')
        story.append(Paragraph(f"Estimado/a {nombre_cli},", guia_title_style))
        story.append(Paragraph(
            f"Le compartimos su <b>Estado de Cuenta</b> emitido por <b>{esc(nombre_empresa)}</b> al <b>{esc(fecha_emision)}</b>. "
            "Para que pueda revisar sus saldos e historial con total claridad, esta primera página le explica de forma sencilla "
            "cómo está organizada cada sección del documento que encontrará a partir de la siguiente hoja.",
            guia_intro_style
        ))
        story.append(Spacer(1, 12))

        # Recuadro de resumen rápido personalizado
        if saldo_total <= 0.01:
            linea_saldo = f"<b>Total a Pagar Hoy:</b> <font color='#047857'><b>{fmt_money(0)}</b></font> — Su cuenta se encuentra al día sin saldo pendiente."
        else:
            extra_sin_doc = f" (incluye {fmt_money(saldo_sin_doc)} de saldo anterior sin factura)" if saldo_sin_doc > 0.01 else ""
            estado_mora_txt = (
                f" De ese total, <font color='#b91c1c'><b>{fmt_money(monto_vencido)}</b></font> corresponden a {cant_venc} factura(s) vencida(s)."
                if monto_vencido > 0.01 else " Todas sus facturas pendientes están dentro de plazo."
            )
            linea_saldo = (
                f"<b>Total a Pagar Hoy:</b> <font color='#b91c1c'><b>{fmt_money(saldo_total)}</b></font> "
                f"en <b>{cant_pend}</b> factura(s) pendiente(s){extra_sin_doc}.{estado_mora_txt}"
            )

        if ultimo_abono:
            u_doc_txt = f" (aplicado a {esc(ultimo_abono.get('Documento'))})" if ultimo_abono.get('Documento') else ""
            linea_ult = (
                f"<b>Último Pago Recibido:</b> <font color='#047857'><b>{fmt_money(ultimo_abono.get('Monto_Aplicado') or 0)}</b></font> "
                f"el <b>{fmt_date(ultimo_abono.get('Fecha'))}</b>{u_doc_txt}."
            )
        else:
            linea_ult = "<b>Último Pago Recibido:</b> No se registran abonos en el período consultado."

        resumen_rapido_box = Table([[
            Paragraph(
                "<font size='9' color='#2c5e2e'><b>RESUMEN RÁPIDO DE SU CUENTA HOY</b></font><br/><br/>"
                f"&bull; {linea_saldo}<br/>"
                f"&bull; {linea_ult}<br/>"
                f"&bull; <b>Estado actual:</b> {esc(estado_amigable)}",
                ParagraphStyle('GuiaResumen', parent=guia_card_body, leading=13)
            )
        ]], colWidths=[doc.width])
        resumen_rapido_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f0fdf4')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#86efac')),
            ('LINEBEFORE', (0, 0), (0, -1), 4, colors.HexColor('#2c5e2e')),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('LEFTPADDING', (0, 0), (-1, -1), 12),
            ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ]))
        story.append(resumen_rapido_box)
        story.append(Spacer(1, 14))

        story.append(Paragraph("¿CÓMO LEER SU ESTADO DE CUENTA?", ParagraphStyle(
            'GuiaSubH', parent=section_style, fontSize=10, spaceBefore=0, spaceAfter=8, textColor=colors.HexColor('#2c5e2e')
        )))

        if agrupar_abonos == 'factura':
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por número de factura</b>: por cada factura verá "
                "el total facturado, cuánto se ha abonado acumulado, las <b>fechas exactas en que se registró cada abono</b> "
                "con su monto, y el saldo actual de esa factura."
            )
        elif agrupar_abonos == 'lista':
            txt_pagos_modo = (
                "En la Sección 2 encontrará el <b>detalle individual de cada pago</b> registrado en orden cronológico, "
                "indicando la fecha, el número de factura al que se aplicó, el total de esa factura, el monto abonado "
                "y la forma de pago."
            )
        else:
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por fecha de registro</b>: cada fila muestra el día del pago, "
                "el <b>monto total entregado esa fecha</b> y el detalle exacto de a qué número(s) de factura se aplicó ese dinero."
            )

        tel_emp = (empresa.get('Telefono') or '').strip()
        contacto_txt = f" al teléfono <b>{esc(tel_emp)}</b>" if tel_emp else " con nuestra área de administración"

        guia_bloques = [
            (
                "1. Facturas Pendientes de Pago (Sección 1)",
                "Esta tabla muestra <b>únicamente las facturas que aún están vigentes con saldo por pagar</b> al día de hoy. "
                "Las facturas que ya quedaron canceladas en C$ 0.00 no se muestran aquí para mantener su saldo claro. "
                "En cada fila verá el <b>N° de Factura</b>, su fecha de <b>Vencimiento</b>, lo <b>Facturado</b>, lo <b>Abonado</b> "
                "(con las fechas de sus abonos) y lo que queda <b>Por Pagar</b> (<i>Facturado menos Abonado = Por Pagar</i>).",
                '#f8fafc', '#cbd5e1', '#0f172a'
            ),
            (
                "2. ¿Por qué «Abonado en Pendientes» puede ser menor que su último pago?",
                "Este es un punto muy importante: cuando usted entrega un pago que <b>cancela por completo una factura anterior</b> "
                "y queda un sobrante, el sistema primero liquida esa factura anterior (la cual sale de pendientes porque ya está pagada) "
                "y aplica el <b>restante como abono parcial a la siguiente factura vigente</b>. Por eso, en <i>Facturado y Abonado (Pendientes)</i> "
                "solo se refleja la parte aplicada a facturas que aún debe hoy, mientras que en <b>Último Pago Recibido</b> y en "
                "<b>Pagos Recibidos (Sección 2)</b> siempre verá el <b>monto completo</b> que usted entregó.",
                '#fffbeb', '#fcd34d', '#d97706'
            ),
            (
                "3. Pagos Recibidos y Fechas de Registro (Sección 2)",
                txt_pagos_modo,
                '#f8fafc', '#cbd5e1', '#2c5e2e'
            ),
            (
                "4. Consultas, Aclaraciones y Comprobantes Recientes",
                f"Si usted realizó un pago muy reciente que todavía no aparece reflejado en este estado de cuenta, "
                f"por favor compártanos su comprobante o recibo{contacto_txt} para verificarlo y actualizar su cuenta de inmediato.",
                '#f8fafc', '#cbd5e1', '#2563eb'
            ),
        ]

        for b_titulo, b_cuerpo, bg_hex, border_hex, accent_hex in guia_bloques:
            card = Table([[
                Paragraph(b_titulo, guia_card_title),
            ], [
                Paragraph(b_cuerpo, guia_card_body),
            ]], colWidths=[doc.width])
            card.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                ('BOX', (0, 0), (-1, -1), 0.65, colors.HexColor(border_hex)),
                ('LINEBEFORE', (0, 0), (0, -1), 3.5, colors.HexColor(accent_hex)),
                ('TOPPADDING', (0, 0), (-1, 0), 7),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 1),
                ('TOPPADDING', (0, 1), (-1, 1), 1),
                ('BOTTOMPADDING', (0, 1), (-1, 1), 7),
                ('LEFTPADDING', (0, 0), (-1, -1), 10),
                ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ]))
            story.append(card)
            story.append(Spacer(1, 8))

        story.append(Spacer(1, 8))
        story.append(Paragraph(
            "<i>&rarr; A continuación, en la siguiente página encontrará el Estado de Cuenta completo con el detalle de sus facturas y pagos.</i>",
            ParagraphStyle('GuiaNext', parent=nota_style, fontSize=8.2, alignment=1, textColor=colors.HexColor('#2c5e2e'))
        ))
        story.append(PageBreak())

    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>Código:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'N/A')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}  |  <b>Ruta:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.52, doc.width * 0.48])
    t_cliente.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
    ]))
    story.append(t_cliente)
    story.append(Spacer(1, 10))

    # 3. Resumen Ejecutivo (3 bloques claros)

    ks_style = ParagraphStyle('KpiSub', parent=kpi_label_style, fontName='Helvetica', fontSize=6.8, leading=9)
    ks_left = ParagraphStyle('KpiSubL', parent=td_left, fontSize=7.2, leading=10)

    bloque_1_sub = f"En {cant_pend} factura(s) pendiente(s)" if cant_pend > 0 else ("Sin saldo pendiente" if saldo_total <= 0.01 else "Saldo anterior sin factura")
    if saldo_sin_doc > 0.01 and cant_pend > 0:
        bloque_1_sub += f"<br/>(+ {fmt_money(saldo_sin_doc)} sin factura)"

    bloque_2_body = (
        f"<b>Facturado:</b> {fmt_money(total_facturado_pend)}<br/>"
        f"<b>Abonado:</b> <font color='#047857'>{fmt_money(total_abonado_pend)}</font><br/>"
        + (f"<b>Vencido ({cant_venc}):</b> <font color='#b91c1c'>{fmt_money(monto_vencido)}</font>"
           if monto_vencido > 0.01 else "<font color='#047857'>Sin facturas vencidas</font>")
    )

    if ultimo_abono:
        ult_doc = f" · {esc(ultimo_abono.get('Documento'))}" if ultimo_abono.get('Documento') else ""
        bloque_3_val = Paragraph(fmt_money(ultimo_abono.get('Monto_Aplicado') or 0), kpi_val_success)
        bloque_3_sub = Paragraph(
            f"{fmt_date(ultimo_abono.get('Fecha'))} · {esc(ultimo_abono.get('Metodo_Pago') or 'Efectivo')}{ult_doc}<br/>"
            f"Historial: <b>{fmt_money(total_abonado_hist)}</b> ({cant_abonos} pagos)",
            ks_style
        )
    else:
        bloque_3_val = Paragraph("—", kpi_val_style)
        bloque_3_sub = Paragraph("Sin pagos registrados en el período", ks_style)

    kpi_table = Table([
        [
            Paragraph("TOTAL A PAGAR HOY", kpi_label_style),
            Paragraph("FACTURADO Y ABONADO (PENDIENTES)", kpi_label_style),
            Paragraph("ÚLTIMO PAGO RECIBIDO", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(bloque_2_body, ks_left),
            bloque_3_val,
        ],
        [
            Paragraph(bloque_1_sub, ks_style),
            Paragraph("", ks_style),
            bloque_3_sub,
        ]
    ], colWidths=[doc.width * 0.32, doc.width * 0.34, doc.width * 0.34])
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('SPAN', (1, 1), (1, 2)),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes or saldo_sin_doc > 0.01:
        pend_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Vencimiento / Estado", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Por Pagar", th_right),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            dias_mora = int(c.get('Dias_Vencido') or 0)
            dias_para_vencer = c.get('Dias_Para_Vencer')
            if c.get('Esta_Vencida'):
                estado_tag = f"<font color='#b91c1c'><b>Vencida ({dias_mora} d)</b></font>" if dias_mora > 0 else "<font color='#b91c1c'><b>Vencida</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer == 0:
                estado_tag = "<font color='#b45309'><b>Vence hoy</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer <= 7:
                estado_tag = f"<font color='#b45309'><b>Vence en {dias_para_vencer} d</b></font>"
            else:
                estado_tag = "<font color='#047857'>Al día</font>"

            ab_fechas = c.get('Abonos_Fechas') or []
            fechas_str = ""
            if ab_fechas:
                f_list = [af.get('fecha', '') for af in ab_fechas[:3] if af.get('fecha')]
                extra_f = f" (+{len(ab_fechas) - 3})" if len(ab_fechas) > 3 else ""
                fechas_str = f"<br/><font size='6.3' color='#64748b'>{esc(', '.join(f_list))}{extra_f}</font>"

            num_doc = esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}")
            pend_rows.append([
                Paragraph(f"<b>{num_doc}</b><br/><font size='6.5' color='#64748b'>Emitida: {fmt_date(c.get('Fecha'))}</font>", td_left),
                Paragraph(f"{fmt_date(c.get('Fecha_Vencimiento'))}<br/><font size='6.8'>{estado_tag}</font>", td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(f"{fmt_money(abon)}{fechas_str}", td_right_success if abon > 0.01 else td_right),
                Paragraph(fmt_money(pend), td_right_danger if c.get('Esta_Vencida') else td_right_bold),
            ])

        if saldo_sin_doc > 0.01:
            pend_rows.append([
                Paragraph("<b>Saldo anterior / ajuste</b><br/><font size='6.5' color='#64748b'>Sin número de factura asignado</font>", td_left),
                Paragraph("—", td_center),
                Paragraph("—", td_right),
                Paragraph("—", td_right),
                Paragraph(fmt_money(saldo_sin_doc), td_right_bold),
            ])

        pend_rows.append([
            Paragraph(f"TOTAL PENDIENTE ({len(cuentas_pendientes)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_orig) if cuentas_pendientes else "—", td_right_bold),
            Paragraph(fmt_money(sum_abon) if sum_abon > 0.01 else "C$ 0.00", td_right_success),
            Paragraph(fmt_money(saldo_total), td_right_danger),
        ])

        w_pend = [doc.width * 0.27, doc.width * 0.21, doc.width * 0.17, doc.width * 0.18, doc.width * 0.17]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>¡Todo al día!</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
            ParagraphStyle('OKBox', parent=td_left, textColor=colors.HexColor('#065f46'))
        )]], colWidths=[doc.width])
        ok_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ecfdf5')),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#10b981')),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(ok_box)

    # 5. Sección 2: Pagos Recibidos (agrupados por fecha, por factura o individual)
    if agrupar_abonos == 'factura' and abonos_por_factura:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FACTURA)", section_style))
        ab_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Facturado", th_right),
            Paragraph("Total Abonado", th_right),
            Paragraph("Fechas en que se Registraron los Abonos", th_left),
            Paragraph("Saldo", th_right),
        ]]
        sum_abonos = 0.0
        for gfac in abonos_por_factura:
            tot_ab = float(gfac.get('total_abonado') or 0)
            sum_abonos += tot_ab
            m_fact = gfac.get('monto_facturado')
            s_pend = gfac.get('saldo_pendiente')
            fechas_txt = ", ".join(
                f"<b>{esc(f.get('fecha', ''))}</b> ({fmt_money(f.get('monto') or 0)})"
                for f in (gfac.get('fechas') or [])
            )
            if s_pend is None:
                saldo_cell = Paragraph("—", td_right)
            elif float(s_pend) <= 0.01:
                saldo_cell = Paragraph("<font color='#047857'><b>Pagada</b></font>", td_right)
            else:
                saldo_cell = Paragraph(fmt_money(s_pend), td_right_danger)
            ab_rows.append([
                Paragraph(f"<b>{esc(gfac.get('documento') or 'Abono a cuenta')}</b><br/><font size='6.5' color='#64748b'>{gfac.get('cantidad', 0)} abono(s)</font>", td_left),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(tot_ab), td_right_success),
                Paragraph(fechas_txt or "—", td_left),
                saldo_cell,
            ])
        ab_rows.append([
            Paragraph(f"TOTAL ABONADO ({len(abonos_por_factura)} factura(s))", td_left_bold),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph(f"{len(historial_abonos)} abono(s) en total", td_left),
            Paragraph("", td_right),
        ])
        w_ab = [doc.width * 0.17, doc.width * 0.14, doc.width * 0.15, doc.width * 0.40, doc.width * 0.14]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_ab)
    elif agrupar_abonos == 'lista' and historial_abonos:
        story.append(Paragraph("2. PAGOS RECIBIDOS (DETALLE INDIVIDUAL)", section_style))
        ab_rows = [[
            Paragraph("Fecha", th_center),
            Paragraph("N° Factura", th_left),
            Paragraph("Total Factura", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            m_fact = ab.get('Monto_Facturado')
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or 'Abono a cuenta'), td_left_bold),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.19, doc.width * 0.16, doc.width * 0.16, doc.width * 0.16, doc.width * 0.17]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_ab)
    elif abonos_por_fecha:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FECHA)", section_style))
        ab_rows = [[
            Paragraph("Fecha Registro", th_center),
            Paragraph("N° Factura(s) / Detalle", th_left),
            Paragraph("Total Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for gf in abonos_por_fecha:
            tot_dia = float(gf.get('total_abonado') or 0)
            sum_abonos += tot_dia
            items_dia = gf.get('items') or []
            if len(items_dia) > 1:
                docs_detalle = "<br/>".join(
                    f"<b>{esc(it.get('Documento') or 'Abono a cuenta')}</b>: {fmt_money(it.get('Monto_Aplicado') or 0)}"
                    for it in items_dia
                )
            else:
                docs_detalle = f"<b>{esc(', '.join(gf.get('documentos') or ['Abono a cuenta']))}</b>"

            ab_rows.append([
                Paragraph(f"<b>{esc(gf.get('fecha_label', ''))}</b><br/><font size='6.5' color='#64748b'>{gf.get('cantidad', 0)} abono(s)</font>", td_center),
                Paragraph(docs_detalle, td_left),
                Paragraph(fmt_money(tot_dia), td_right_success),
                Paragraph(esc(', '.join(gf.get('metodos') or ['Efectivo'])), td_left),
                Paragraph(esc(', '.join(gf.get('vendedores') or ['Sistema'])), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s) en {len(abonos_por_fecha)} fecha(s)", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.36, doc.width * 0.17, doc.width * 0.155, doc.width * 0.155]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 4.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4.5),
        ]))
        story.append(t_ab)
    else:
        story.append(Paragraph("2. PAGOS RECIBIDOS", section_style))
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Facturas Ya Pagadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS YA PAGADAS", section_style))
        sald_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Fecha Emisión", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_sald = 0.0
        sum_sald_ab = 0.0
        for cs in cuentas_saldadas:
            m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
            m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
            sum_sald += m_f
            sum_sald_ab += m_a
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_money(m_f), td_right),
                Paragraph(fmt_money(m_a), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
            ])
        sald_rows.append([
            Paragraph(f"TOTAL PAGADO ({len(cuentas_saldadas)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_sald), td_right_bold),
            Paragraph(fmt_money(sum_sald_ab), td_right_success),
            Paragraph("", td_center),
        ])
        w_sald = [doc.width * 0.28, doc.width * 0.18, doc.width * 0.20, doc.width * 0.20, doc.width * 0.14]
        t_sald = Table(sald_rows, colWidths=w_sald, repeatRows=1)
        t_sald.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_sald)

    # 7. Resumen Final Destacado de Saldo Pendiente
    story.append(Spacer(1, 14))
    resumen_final = Table([[
        Paragraph(
            f"<b>SALDO TOTAL PENDIENTE A PAGAR AL {esc(fecha_emision)}:</b><br/>"
            f"<font size='7.5' color='#475569'>Agradecemos confirmar este estado de cuenta y programar el pago de las facturas vencidas o por vencer.</font>",
            ParagraphStyle('FinL', parent=td_left, fontSize=9, leading=12)
        ),
        Paragraph(
            f"<b>{fmt_money(saldo_total)}</b>",
            ParagraphStyle('FinR', parent=td_right, fontSize=14, leading=16,
                           textColor=colors.HexColor('#b91c1c') if saldo_total > 0 else colors.HexColor('#047857'))
        )
    ]], colWidths=[doc.width * 0.70, doc.width * 0.30])
    resumen_final.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fef2f2') if saldo_total > 0 else colors.HexColor('#ecfdf5')),
        ('BOX', (0, 0), (-1, -1), 1.2, colors.HexColor('#dc2626') if saldo_total > 0 else colors.HexColor('#10b981')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(resumen_final)

    story.append(Spacer(1, 10))
    story.append(Paragraph(
        f"Documento emitido electrónicamente por {esc(nombre_empresa)}. "
        "Si ya realizó un pago reciente que no figura en este reporte, por favor comparta su comprobante para su pronta verificación.",
        nota_style
    ))

    doc.build(story)
    buffer.seek(0)

    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_excel_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta del cliente a un libro Excel (.xlsx) multi-hoja."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = openpyxl.Workbook()

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_guia = context.get('incluir_guia', True)
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

    # Respaldo si abonos_por_fecha / abonos_por_factura no vienen precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_label': _fl, 'total_abonado': 0.0, 'cantidad': 0,
                    'documentos': [], 'facturas_unicas': {}, 'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0)})
        abonos_por_factura = list(_gfac_map.values())

    primary_fill = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid")
    dark_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    light_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )
    font_title = Font(name="Calibri", size=14, bold=True, color="2C5E2E")
    font_sec = Font(name="Calibri", size=11, bold=True, color="0F172A")
    font_header = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_regular = Font(name="Calibri", size=10, color="1E293B")
    font_danger = Font(name="Calibri", size=10, bold=True, color="B91C1C")
    font_success = Font(name="Calibri", size=10, bold=True, color="047857")
    money_fmt = '"C$" #,##0.00'

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    def auto_width(ws):
        for col in ws.columns:
            max_len = 0
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or "")
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)

    # --- HOJA 0 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA DE LECTURA ---
    if incluir_guia:
        ws_guia = wb.active
        ws_guia.title = "Guía de Lectura"
        ws_res = wb.create_sheet("Resumen")

        ws_guia['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - GUÍA DE LECTURA DEL ESTADO DE CUENTA"
        ws_guia['A1'].font = font_title
        ws_guia.merge_cells('A1:B1')
        ws_guia['A2'] = f"Cliente: {cliente.get('Nombre') or 'N/A'}  |  Fecha de emisión: {fecha_emision}"
        ws_guia['A2'].font = Font(name="Calibri", size=10, italic=True, color="475569")
        ws_guia.merge_cells('A2:B2')

        ult_txt_g = "No se registran pagos en el período consultado."
        if ultimo_abono:
            u_doc_g = f" (aplicado a {ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
            ult_txt_g = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{u_doc_g}."

        tel_emp_g = (empresa.get('Telefono') or '').strip()
        contacto_g = f" al teléfono {tel_emp_g}" if tel_emp_g else " con administración"

        guia_rows = [
            ("RESUMEN RÁPIDO DE SU CUENTA", ""),
            ("Total a Pagar Hoy", f"C$ {float(resumen.get('saldo_total') or 0):,.2f} en {int(resumen.get('total_facturas_pendientes') or 0)} factura(s) pendiente(s)."),
            ("Último Pago Recibido", ult_txt_g),
            ("", ""),
            ("¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?", ""),
            (
                "1. Hoja «Resumen»",
                "Presenta los datos generales del cliente y los totales consolidados de su saldo actual, lo facturado y abonado en facturas pendientes, y su historial de pagos."
            ),
            (
                "2. Hoja «Facturas Pendientes»",
                "Muestra únicamente las facturas que todavía tienen saldo por cancelar hoy. Por cada factura indica el N° de Factura, vencimiento, monto Facturado, lo Abonado (con sus fechas) y lo que queda Por Pagar (Facturado - Abonado = Por Pagar)."
            ),
            (
                "3. ¿Por qué «Abonado en Pendientes» puede ser menor al último pago?",
                "Cuando usted realiza un pago que liquida por completo una factura anterior y sobra dinero, el sistema primero cancela esa factura (la cual sale de pendientes porque ya quedó en C$ 0.00) y aplica el restante como abono parcial a la siguiente factura vigente. Por eso, en Facturas Pendientes solo figura la parte aplicada a facturas aún abiertas, mientras que en las hojas de Abonos siempre aparece el monto completo que usted entregó."
            ),
            (
                "4. Hoja «Abonos por Fecha»",
                "Agrupa todos sus pagos por fecha de registro, mostrando el monto total entregado cada día y a qué número(s) de factura se aplicó."
            ),
            (
                "5. Hoja «Abonos por Factura»",
                "Agrupa sus pagos por N° de Factura, mostrando el monto Facturado, el Total Abonado, el Saldo Actual y todas las fechas en que se registraron sus abonos."
            ),
            (
                "6. Hojas «Detalle de Abonos» y «Facturas Pagadas»",
                "Contienen el listado movimiento por movimiento de cada pago recibido y el historial de las facturas que usted ya canceló por completo."
            ),
            (
                "7. Comprobantes y Aclaraciones",
                f"Si realizó un pago reciente que aún no aparece reflejado, por favor compártanos su comprobante{contacto_g} para actualizar su cuenta de inmediato."
            ),
        ]

        amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
        g_row = 4
        for sec_title, sec_desc in guia_rows:
            c1 = ws_guia.cell(row=g_row, column=1, value=sec_title)
            c2 = ws_guia.cell(row=g_row, column=2, value=sec_desc)
            if sec_title in ("RESUMEN RÁPIDO DE SU CUENTA", "¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?"):
                c1.font = font_header
                c1.fill = primary_fill
                c2.fill = primary_fill
                ws_guia.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=2)
                ws_guia.row_dimensions[g_row].height = 22
            elif sec_title:
                es_alerta = sec_title.startswith("3.")
                c1.font = font_bold
                c1.fill = amber_fill if es_alerta else light_fill
                c1.border = thin_border
                c1.alignment = Alignment(vertical="top", wrap_text=True)
                c2.font = font_regular
                if es_alerta:
                    c2.fill = amber_fill
                c2.border = thin_border
                c2.alignment = Alignment(vertical="top", wrap_text=True)
                lineas_est = max(2, (len(sec_desc) // 78) + 1)
                ws_guia.row_dimensions[g_row].height = max(24, lineas_est * 15)
            g_row += 1

        ws_guia.column_dimensions['A'].width = 36
        ws_guia.column_dimensions['B'].width = 88
    else:
        ws_res = wb.active
        ws_res.title = "Resumen"

    # --- HOJA 1: RESUMEN ---
    ws_res['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - ESTADO DE CUENTA DE CLIENTE"
    ws_res['A1'].font = font_title
    ws_res['A2'] = f"Fecha de emisión: {fecha_emision}"
    ws_res['A2'].font = Font(name="Calibri", size=9, italic=True, color="64748B")
    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {fecha_inicio} al {fecha_fin}"
    elif fecha_inicio:
        periodo_txt = f"Desde {fecha_inicio}"
    elif fecha_fin:
        periodo_txt = f"Hasta {fecha_fin}"
    ws_res['A3'] = f"Período de abonos: {periodo_txt}"
    ws_res['A3'].font = Font(name="Calibri", size=9, italic=True, color="64748B")

    ult_abono_txt = "Sin pagos registrados"
    if ultimo_abono:
        ult_doc = f" ({ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
        ult_abono_txt = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{ult_doc}"

    info_rows = [
        ("DATOS DEL CLIENTE", ""),
        ("Cliente", cliente.get('Nombre') or 'N/A'),
        ("Código", f"#{cliente.get('ID_Cliente', '')}"),
        ("RUC / Cédula", cliente.get('RUC_CEDULA') or 'No registrado'),
        ("Teléfono", cliente.get('Telefono') or 'No registrado'),
        ("Ruta Asignada", cliente.get('Nombre_Ruta') or 'Sin ruta'),
        ("Dirección", cliente.get('Direccion') or 'No registrada'),
        ("Estado Crediticio", resumen.get('estado_crediticio') or 'N/A'),
        ("", ""),
        ("RESUMEN DE SALDOS Y ABONOS", ""),
        ("Total a Pagar Hoy", float(resumen.get('saldo_total') or 0)),
        ("Total Facturado (Pendientes)", float(resumen.get('total_facturado_pendiente') or 0)),
        ("Total Abonado (Pendientes)", float(resumen.get('total_abonado_a_pendientes') or 0)),
        ("Saldo Sin Factura (Anterior/Manual)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Último Pago Recibido", ult_abono_txt),
        ("Total Abonado (Historial / Período)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
        ("Fechas con Abonos Registrados", len(abonos_por_fecha)),
    ]
    money_labels = {
        "Total a Pagar Hoy", "Total Facturado (Pendientes)", "Total Abonado (Pendientes)",
        "Saldo Sin Factura (Anterior/Manual)", "Monto Vencido",
        "Total Abonado (Historial / Período)"
    }
    row_idx = 5
    for label, val in info_rows:
        c1 = ws_res.cell(row=row_idx, column=1, value=label)
        c2 = ws_res.cell(row=row_idx, column=2, value=val)
        if label in ("DATOS DEL CLIENTE", "RESUMEN DE SALDOS Y ABONOS"):
            c1.font = font_header
            c1.fill = primary_fill
            c2.fill = primary_fill
        elif label:
            c1.font = font_bold
            c1.fill = light_fill
            c1.border = thin_border
            c2.border = thin_border
            c2.font = font_regular
            if label in money_labels:
                c2.number_format = money_fmt
                if label in ("Total a Pagar Hoy", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label in ("Total Abonado (Pendientes)", "Total Abonado (Historial / Período)"):
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Facturado", "Abonado", "Fechas de Abonos", "Por Pagar", "Estado", "Observación"
    ]
    ws_pend.append(headers_pend)
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_orig = 0.0
    sum_abon = 0.0
    sum_pend = 0.0
    for c in cuentas_pendientes:
        orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        fechas_ab_str = ", ".join(
            f"{af.get('fecha', '')} (C$ {float(af.get('monto') or 0):,.2f})"
            for af in (c.get('Abonos_Fechas') or [])
        )
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            fechas_ab_str or "-",
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=6).font = font_success if abon > 0.01 else font_regular
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        sum_pend += saldo_sin_doc
        ws_pend.append(["Saldo anterior / ajuste", "-", "-", 0, None, None, "-", saldo_sin_doc, "Pendiente", "Sin número de factura asignado"])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, "", sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).font = font_success
    ws_pend.cell(row=r_tot, column=8).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=8).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: ABONOS AGRUPADOS POR FECHA ---
    ws_af = wb.create_sheet("Abonos por Fecha")
    headers_af = [
        "Fecha de Registro", "Cant. Abonos", "N° Factura(s) Abonadas",
        "Total Abonado", "Forma de Pago", "Recibido por"
    ]
    ws_af.append(headers_af)
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_af = 0.0
    for gf in abonos_por_fecha:
        tot_dia = float(gf.get('total_abonado') or 0)
        sum_af += tot_dia
        items_dia = gf.get('items') or []
        if len(items_dia) > 1:
            docs_txt = ", ".join(
                f"{it.get('Documento') or 'Abono a cuenta'} (C$ {float(it.get('Monto_Aplicado') or 0):,.2f})"
                for it in items_dia
            )
        else:
            docs_txt = ", ".join(gf.get('documentos') or ['Abono a cuenta'])
        ws_af.append([
            gf.get('fecha_label') or '-',
            int(gf.get('cantidad') or 0),
            docs_txt,
            tot_dia,
            ", ".join(gf.get('metodos') or ['Efectivo']),
            ", ".join(gf.get('vendedores') or ['Sistema']),
        ])
        r = ws_af.max_row
        for col_i in range(1, len(headers_af) + 1):
            ws_af.cell(row=r, column=col_i).border = thin_border
        ws_af.cell(row=r, column=4).number_format = money_fmt
        ws_af.cell(row=r, column=4).font = font_success

    ws_af.append(["TOTAL ABONADO", len(historial_abonos), f"{len(abonos_por_fecha)} fecha(s)", sum_af, "", ""])
    r_tot_af = ws_af.max_row
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=r_tot_af, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_af.cell(row=r_tot_af, column=4).number_format = money_fmt
    ws_af.cell(row=r_tot_af, column=4).font = font_success
    auto_width(ws_af)

    # --- HOJA 4: ABONOS AGRUPADOS POR FACTURA ---
    ws_agf = wb.create_sheet("Abonos por Factura")
    headers_agf = [
        "N° Factura", "Cant. Abonos", "Facturado", "Total Abonado",
        "Saldo Actual", "Fechas de Abonos Registrados"
    ]
    ws_agf.append(headers_agf)
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_agf = 0.0
    for gfac in abonos_por_factura:
        tot_ab = float(gfac.get('total_abonado') or 0)
        sum_agf += tot_ab
        m_fact = gfac.get('monto_facturado')
        s_pend = gfac.get('saldo_pendiente')
        fechas_txt = ", ".join(
            f"{f.get('fecha', '')} (C$ {float(f.get('monto') or 0):,.2f})"
            for f in (gfac.get('fechas') or [])
        )
        ws_agf.append([
            gfac.get('documento') or 'Abono a cuenta',
            int(gfac.get('cantidad') or 0),
            float(m_fact) if m_fact is not None else None,
            tot_ab,
            float(s_pend) if s_pend is not None else None,
            fechas_txt or "-"
        ])
        r = ws_agf.max_row
        for col_i in range(1, len(headers_agf) + 1):
            ws_agf.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_agf.cell(row=r, column=3).number_format = money_fmt
        ws_agf.cell(row=r, column=4).number_format = money_fmt
        ws_agf.cell(row=r, column=4).font = font_success
        if s_pend is not None:
            ws_agf.cell(row=r, column=5).number_format = money_fmt
            if float(s_pend) > 0.01:
                ws_agf.cell(row=r, column=5).font = font_danger

    ws_agf.append(["TOTAL ABONADO", len(historial_abonos), "", sum_agf, "", f"{len(abonos_por_factura)} factura(s)"])
    r_tot_agf = ws_agf.max_row
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=r_tot_agf, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_agf.cell(row=r_tot_agf, column=4).number_format = money_fmt
    ws_agf.cell(row=r_tot_agf, column=4).font = font_success
    auto_width(ws_agf)

    # --- HOJA 5: DETALLE INDIVIDUAL DE ABONOS ---
    ws_ab = wb.create_sheet("Detalle de Abonos")
    headers_ab = [
        "Fecha / Hora", "N° Factura", "Total de la Factura", "Abonado",
        "Forma de Pago", "Origen", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        m_fact = float(ab['Monto_Facturado']) if ab.get('Monto_Facturado') is not None else None
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or 'Abono a cuenta',
            m_fact,
            monto,
            ab.get('Metodo_Pago') or 'Efectivo',
            ab.get('Origen') or 'General',
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_ab.cell(row=r, column=3).number_format = money_fmt
        ws_ab.cell(row=r, column=4).number_format = money_fmt
        ws_ab.cell(row=r, column=4).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=8).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", sum_ab, "", "", "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=4).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=4).font = font_success
    auto_width(ws_ab)

    # --- HOJA 6: FACTURAS PAGADAS ---
    ws_sald = wb.create_sheet("Facturas Pagadas")
    headers_sald = ["N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Facturado", "Abonado", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    sum_sald_ab = 0.0
    for cs in cuentas_saldadas:
        m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
        m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
        sum_sald += m_f
        sum_sald_ab += m_a
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m_f,
            m_a,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt
        ws_sald.cell(row=r, column=5).number_format = money_fmt
        ws_sald.cell(row=r, column=5).font = font_success

    ws_sald.append(["TOTAL PAGADO", "", f"{len(cuentas_saldadas)} factura(s)", sum_sald, sum_sald_ab, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).font = font_success
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response



def exportar_pdf_general_consolidado(context, nombre_archivo="Reporte_General_Consolidado"):
    """Genera un único PDF multi-sección con el resumen general del sistema."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    story = []
    styles = getSampleStyleSheet()

    titulo_style = ParagraphStyle(
        'GenTitulo', parent=styles['Heading1'],
        fontName='Helvetica-Bold', fontSize=15,
        textColor=colors.HexColor('#1e293b'), spaceAfter=3
    )
    subtitulo_style = ParagraphStyle(
        'GenSub', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10.5,
        textColor=colors.HexColor('#0f766e'), spaceBefore=12, spaceAfter=5
    )
    meta_style = ParagraphStyle(
        'GenMeta', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8.5,
        textColor=colors.HexColor('#475569'), spaceAfter=10
    )
    body_style = ParagraphStyle(
        'GenBody', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5
    )
    body_bold = ParagraphStyle(
        'GenBodyBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5
    )
    body_right = ParagraphStyle(
        'GenBodyRight', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5, alignment=2
    )
    body_right_bold = ParagraphStyle(
        'GenBodyRightBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5, alignment=2
    )

    def fmt_money(val):
        try:
            return f"C${float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#1e293b', right_cols=None):
        if not data_rows:
            return Paragraph("No hay registros para mostrar en esta sección.", body_style)
        right_cols = set(right_cols or [])
        table_data = []
        header_cells = [
            Paragraph(
                f"<b>{h}</b>",
                ParagraphStyle(
                    f'GH_{idx}', parent=styles['Normal'],
                    fontName='Helvetica-Bold', fontSize=7.5,
                    textColor=colors.whitesmoke,
                    alignment=2 if idx in right_cols else 0
                )
            )
            for idx, h in enumerate(headers)
        ]
        table_data.append(header_cells)

        for r_idx, row in enumerate(data_rows):
            is_total = str(row[0] if row else '').upper().startswith('TOTAL')
            row_cells = []
            for c_idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    txt = str(val if val is not None else '')
                    if c_idx in right_cols:
                        row_cells.append(Paragraph(txt, body_right_bold if is_total else body_right))
                    else:
                        row_cells.append(Paragraph(txt, body_bold if is_total else body_style))
            table_data.append(row_cells)

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
        ]
        for idx in range(1, len(table_data)):
            if idx % 2 == 0:
                style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f8fafc')))
        if str(data_rows[-1][0] if data_rows[-1] else '').upper().startswith('TOTAL'):
            style_cmds.append(('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')))
        t.setStyle(TableStyle(style_cmds))
        return t

    empresa_nombre = context.get('empresa_nombre') or 'FerDel'
    periodo_txt = context.get('periodo_texto') or 'Histórico completo'
    secciones = context.get('secciones') or {}

    story.append(Paragraph(f"{empresa_nombre} - REPORTE GENERAL CONSOLIDADO", titulo_style))
    story.append(Paragraph(
        f"Período: {periodo_txt}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        meta_style
    ))

    # 1. Resumen Ejecutivo
    if secciones.get('resumen', True):
        res = context.get('resumen') or {}
        story.append(Paragraph("1. Resumen Ejecutivo", subtitulo_style))
        res_rows = [
            ["Total Ventas del Período (Oficina + Ruta)", fmt_money(res.get('total_ventas', 0))],
            ["  - Ventas de Contado", fmt_money(res.get('ventas_contado', 0))],
            ["  - Ventas al Crédito", fmt_money(res.get('ventas_credito', 0))],
            ["Total Cobros y Abonos Recibidos (CxC)", fmt_money(res.get('total_cobros', 0))],
            ["Total Gastos Operativos (Oficina + Ruta)", fmt_money(res.get('total_gastos', 0))],
            ["Cartera Pendiente por Cobrar (Clientes)", fmt_money(res.get('saldo_cxc_total', 0))],
            ["Deuda Pendiente por Pagar (Proveedores)", fmt_money(res.get('saldo_cxp_total', 0))],
            ["Cruces de Cuentas Activos en el Período", fmt_money(res.get('total_cruces', 0))],
        ]
        story.append(crear_tabla(
            ["Indicador Clave", "Monto"],
            res_rows,
            col_widths=[390, 165],
            header_bg='#0f172a',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 2. Clientes con sus Saldos Actualizados
    if secciones.get('clientes', True):
        story.append(Paragraph("2. Clientes con Saldos Actualizados", subtitulo_style))
        clientes = context.get('clientes') or []
        cli_rows = []
        tot_saldo = 0.0
        tot_vencido = 0.0
        for c in clientes:
            s = float(c.get('Saldo_Actual') or 0)
            v = float(c.get('Monto_Vencido') or 0)
            tot_saldo += s
            tot_vencido += v
            cli_rows.append([
                c.get('Nombre') or 'N/A',
                c.get('Telefono') or 'N/A',
                c.get('Perfil') or 'General',
                str(c.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if cli_rows:
            cli_rows.append([f"TOTAL ({len(clientes)} clientes)", "", "", "", fmt_money(tot_vencido), fmt_money(tot_saldo)])
        story.append(crear_tabla(
            ["Cliente", "Teléfono", "Perfil", "Docs.", "Vencido", "Saldo Actual"],
            cli_rows,
            col_widths=[165, 75, 75, 40, 100, 100],
            header_bg='#1e3a8a',
            right_cols={3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 3. Resumen de Ventas
    if secciones.get('ventas', True):
        story.append(Paragraph("3. Detalle de Ventas del Período", subtitulo_style))
        ventas = context.get('ventas') or []
        v_rows = []
        tot_v = 0.0
        for v in ventas:
            m = float(v.get('Total_Venta') or 0)
            tot_v += m
            f_val = v.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            v_rows.append([
                f_str,
                v.get('Origen') or 'OFICINA',
                v.get('Factura_Numero') or '',
                v.get('Cliente') or '',
                v.get('Vendedor') or '',
                v.get('Tipo_Venta') or '',
                fmt_money(m),
            ])
        if v_rows:
            v_rows.append([f"TOTAL ({len(ventas)} facturas)", "", "", "", "", "", fmt_money(tot_v)])
        story.append(crear_tabla(
            ["Fecha", "Origen", "Factura", "Cliente", "Vendedor", "Tipo", "Total"],
            v_rows,
            col_widths=[60, 52, 62, 138, 88, 60, 95],
            header_bg='#065f46',
            right_cols={6}
        ))
        story.append(Spacer(1, 6))

    # 4. Desempeño de Vendedores
    if secciones.get('vendedores', True):
        story.append(Paragraph("4. Desempeño por Vendedor", subtitulo_style))
        vendedores = context.get('vendedores') or []
        vend_rows = []
        t_fac = 0
        t_vend = 0.0
        t_cont = 0.0
        t_cred = 0.0
        t_cobr = 0.0
        for vd in vendedores:
            facs = int(vd.get('Facturas') or 0)
            tv = float(vd.get('Total_Vendido') or 0)
            tc = float(vd.get('Contado') or 0)
            tcr = float(vd.get('Credito') or 0)
            tcb = float(vd.get('Total_Cobrado') or 0)
            t_fac += facs
            t_vend += tv
            t_cont += tc
            t_cred += tcr
            t_cobr += tcb
            vend_rows.append([
                vd.get('Vendedor') or 'N/A',
                str(facs),
                fmt_money(tc),
                fmt_money(tcr),
                fmt_money(tv),
                fmt_money(tcb),
            ])
        if vend_rows:
            vend_rows.append([
                f"TOTAL ({len(vendedores)} vendedores)",
                str(t_fac),
                fmt_money(t_cont),
                fmt_money(t_cred),
                fmt_money(t_vend),
                fmt_money(t_cobr),
            ])
        story.append(crear_tabla(
            ["Vendedor", "Fact.", "Contado", "Crédito", "Total Vendido", "Cobros/Abonos"],
            vend_rows,
            col_widths=[145, 40, 90, 90, 95, 95],
            header_bg='#4338ca',
            right_cols={1, 2, 3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 5. Proveedores (CxP) y Flujo de Caja
    if secciones.get('proveedores_caja', True):
        story.append(Paragraph("5. Proveedores (CxP) y Flujo de Caja", subtitulo_style))
        proveedores = context.get('proveedores') or []
        prov_rows = []
        tot_cxp = 0.0
        tot_cxp_v = 0.0
        for p in proveedores:
            s = float(p.get('Saldo_Pendiente') or 0)
            v = float(p.get('Monto_Vencido') or 0)
            tot_cxp += s
            tot_cxp_v += v
            prov_rows.append([
                p.get('Nombre') or 'N/A',
                str(p.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if prov_rows:
            prov_rows.append([f"TOTAL ({len(proveedores)} proveedores)", "", fmt_money(tot_cxp_v), fmt_money(tot_cxp)])
        story.append(crear_tabla(
            ["Proveedor", "Docs. Pend.", "Vencido", "Saldo por Pagar"],
            prov_rows,
            col_widths=[255, 70, 115, 115],
            header_bg='#9a3412',
            right_cols={1, 2, 3}
        ))
        story.append(Spacer(1, 6))

        caja = context.get('caja') or {}
        caja_rows = [
            ["Total Entradas en Caja (Oficina)", fmt_money(caja.get('entradas', 0))],
            ["Total Salidas en Caja (Oficina)", fmt_money(caja.get('salidas', 0))],
            ["TOTAL FLUJO NETO DE CAJA", fmt_money(caja.get('neto', 0))],
        ]
        story.append(crear_tabla(
            ["Flujo de Caja Oficina (Período)", "Monto"],
            caja_rows,
            col_widths=[390, 165],
            header_bg='#334155',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 6. Cruces de Cuentas
    if secciones.get('cruces', True):
        story.append(Paragraph("6. Cruces de Cuentas del Período", subtitulo_style))
        cruces = context.get('cruces') or []
        cr_rows = []
        tot_cr = 0.0
        for cr in cruces:
            m = float(cr.get('Monto_Total') or 0)
            if (cr.get('Estado') or 'Activo') == 'Activo':
                tot_cr += m
            f_val = cr.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            cr_rows.append([
                f"#{cr.get('ID_Cruce')}",
                f_str,
                cr.get('Cliente') or 'N/A',
                cr.get('Proveedor') or 'N/A',
                cr.get('Origen') or 'MANUAL',
                cr.get('Estado') or 'Activo',
                fmt_money(m),
            ])
        if cr_rows:
            cr_rows.append([f"TOTAL ACTIVOS ({len(cruces)} cruces)", "", "", "", "", "", fmt_money(tot_cr)])
        story.append(crear_tabla(
            ["ID", "Fecha", "Cliente", "Proveedor", "Origen", "Estado", "Monto"],
            cr_rows,
            col_widths=[38, 60, 130, 130, 62, 50, 85],
            header_bg='#0f766e',
            right_cols={6}
        ))

    doc.build(story)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response



def exportar_pdf_existencias_por_bodega(datos_por_bodega, nombre_archivo):
    """Exportar existencias separadas por bodega a un PDF"""
    if not datos_por_bodega:
        return "No hay datos para exportar", 400
        
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    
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
    
    # Título del reporte
    titulo_style = ParagraphStyle(
        'TituloReporte',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#2c5e2e'),
        spaceAfter=15
    )
    
    fecha_style = ParagraphStyle(
        'FechaReporte',
        parent=styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=9,
        textColor=colors.HexColor('#64748b'),
        spaceAfter=20
    )
    
    bodega_style = ParagraphStyle(
        'BodegaTitulo',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=14,
        textColor=colors.HexColor('#1e293b'),
        spaceBefore=15,
        spaceAfter=10
    )
    
    # Formatear el nombre del archivo para el título
    titulo_limpio = nombre_archivo.replace('_', ' ').replace('-', ' ').title()
    story.append(Paragraph(f"Reporte de {titulo_limpio}", titulo_style))
    story.append(Paragraph(f"Generado el: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fecha_style))
    
    body_style = ParagraphStyle(
        'TableBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10
    )
    
    headers = ['Código', 'Producto', 'Unidad', 'Existencias']
    
    for bodega, items in datos_por_bodega.items():
        story.append(Paragraph(f"Bodega: {bodega}", bodega_style))
        
        table_data = [headers]
        for item in items:
            row_cells = []
            for h in headers:
                val_str = str(item.get(h, ''))
                row_cells.append(Paragraph(val_str, body_style))
            table_data.append(row_cells)
            
        # Ajustar ancho de las columnas proporcionalmente
        # Total width = doc.width
        col_widths = [doc.width * 0.15, doc.width * 0.55, doc.width * 0.15, doc.width * 0.15]
        t = Table(table_data, colWidths=col_widths)
        
        # Estilo de tabla
        t_style = TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#2c5e2e')),
            ('TEXTCOLOR', (0,0), (-1,0), colors.whitesmoke),
            ('ALIGN', (0,0), (-1,-1), 'LEFT'),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
            ('BOTTOMPADDING', (0,0), (-1,0), 8),
            ('TOPPADDING', (0,0), (-1,0), 8),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#e2e8f0')),
            ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0,1), (-1,-1), 6),
            ('BOTTOMPADDING', (0,1), (-1,-1), 6),
        ])
        t.setStyle(t_style)
        story.append(t)
        story.append(Spacer(1, 15))
        
    doc.build(story)
    buffer.seek(0)
    
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_pdf_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta formal del cliente (facturas pendientes, abonos y saldo) a PDF usando ReportLab."""
    import os
    from xml.sax.saxutils import escape
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage, PageBreak
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=30,
        leftMargin=30,
        topMargin=28,
        bottomMargin=32
    )

    story = []
    styles = getSampleStyleSheet()

    def esc(val):
        return escape(str(val if val is not None else ''))

    def fmt_money(val):
        try:
            return f"C$ {float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$ 0.00"

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    # Estilos tipográficos
    empresa_style = ParagraphStyle(
        'EmpresaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=13, leading=16, textColor=colors.HexColor('#0f172a')
    )
    empresa_meta_style = ParagraphStyle(
        'EmpresaMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569')
    )
    doc_title_style = ParagraphStyle(
        'DocTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=14, leading=17, textColor=colors.HexColor('#2c5e2e'), alignment=2
    )
    doc_meta_style = ParagraphStyle(
        'DocMeta', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8, leading=11, textColor=colors.HexColor('#475569'), alignment=2
    )
    section_style = ParagraphStyle(
        'SectionTitle', parent=styles['Heading2'], fontName='Helvetica-Bold',
        fontSize=10.5, leading=13, textColor=colors.HexColor('#0f172a'),
        spaceBefore=12, spaceAfter=5
    )
    th_left = ParagraphStyle(
        'THLeft', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=0
    )
    th_right = ParagraphStyle(
        'THRight', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=2
    )
    th_center = ParagraphStyle(
        'THCenter', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.whitesmoke, alignment=1
    )
    td_left = ParagraphStyle(
        'TDLeft', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=0
    )
    td_left_bold = ParagraphStyle(
        'TDLeftBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=0
    )
    td_right = ParagraphStyle(
        'TDRight', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=2
    )
    td_right_bold = ParagraphStyle(
        'TDRightBold', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#0f172a'), alignment=2
    )
    td_right_danger = ParagraphStyle(
        'TDRightDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#b91c1c'), alignment=2
    )
    td_right_success = ParagraphStyle(
        'TDRightSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#047857'), alignment=2
    )
    td_center = ParagraphStyle(
        'TDCenter', parent=styles['Normal'], fontName='Helvetica',
        fontSize=7.5, leading=9.5, textColor=colors.HexColor('#1e293b'), alignment=1
    )
    kpi_label_style = ParagraphStyle(
        'KPILabel', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7, leading=9, textColor=colors.HexColor('#475569'), alignment=1
    )
    kpi_val_style = ParagraphStyle(
        'KPIVal', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#0f172a'), alignment=1
    )
    kpi_val_danger = ParagraphStyle(
        'KPIValDanger', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#b91c1c'), alignment=1
    )
    kpi_val_success = ParagraphStyle(
        'KPIValSuccess', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=11, leading=13, textColor=colors.HexColor('#047857'), alignment=1
    )
    nota_style = ParagraphStyle(
        'NotaFooter', parent=styles['Normal'], fontName='Helvetica-Oblique',
        fontSize=7.5, leading=10, textColor=colors.HexColor('#475569')
    )

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    incluir_guia = context.get('incluir_guia', True)
    agrupar_abonos = (context.get('agrupar_abonos') or 'fecha').strip().lower()
    if agrupar_abonos not in ('fecha', 'factura', 'lista'):
        agrupar_abonos = 'fecha'
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

    # Respaldo por si llaman al exportador sin abonos_por_fecha / abonos_por_factura precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_key': _fk, 'fecha_label': _fl, 'total_abonado': 0.0,
                    'cantidad': 0, 'documentos': [], 'facturas_unicas': {},
                    'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            _g['cantidad_facturas'] = len(_g['facturas_unicas'])
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({
                'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0),
                'metodo': _ab.get('Metodo_Pago') or 'Efectivo', 'vendedor': _ab.get('Vendedor') or 'Sistema'
            })
        abonos_por_factura = list(_gfac_map.values())

    # 1. Encabezado corporativo
    nombre_empresa = empresa.get('Nombre_Empresa') or 'FERDEL'
    emp_lines = [f"<b>{esc(nombre_empresa)}</b>"]
    if empresa.get('RUC'):
        emp_lines.append(f"RUC: {esc(empresa.get('RUC'))}")
    if empresa.get('Telefono'):
        emp_lines.append(f"Tel: {esc(empresa.get('Telefono'))}")
    if empresa.get('Direccion'):
        emp_lines.append(esc(empresa.get('Direccion')))

    logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'ferdel.png')
    left_block = Paragraph("<br/>".join(emp_lines), empresa_meta_style)
    if os.path.exists(logo_path):
        try:
            logo_img = RLImage(logo_path, width=48, height=48)
            left_block = Table(
                [[logo_img, Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)]],
                colWidths=[54, doc.width * 0.50 - 54]
            )
            left_block.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
        except Exception:
            left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)
    else:
        left_block = Paragraph(f"<font size='12'><b>{esc(nombre_empresa)}</b></font><br/>" + "<br/>".join(emp_lines[1:]), empresa_meta_style)

    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {esc(fecha_inicio)} al {esc(fecha_fin)}"
    elif fecha_inicio:
        periodo_txt = f"Desde {esc(fecha_inicio)}"
    elif fecha_fin:
        periodo_txt = f"Hasta {esc(fecha_fin)}"

    estado_lbl_map = {
        'AL DÍA': 'Cuenta al día',
        'EN MORA / VENCIDO': 'Tiene saldo vencido',
        'PENDIENTE AL CORRIENTE': 'Saldo pendiente (al día)',
        'SIN DEUDA': 'Sin deuda',
    }
    estado_raw = resumen.get('estado_crediticio', 'N/A')
    estado_amigable = estado_lbl_map.get(estado_raw, estado_raw)

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período pagos:</b> {periodo_txt}<br/>"
        f"<b>Estado:</b> {esc(estado_amigable)}",
        doc_meta_style
    )

    header_table = Table([[left_block, right_block]], colWidths=[doc.width * 0.52, doc.width * 0.48])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    # Variables de resumen reutilizadas tanto en la Guía (Pág. 1) como en el Estado de Cuenta (Pág. 2)
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_facturado_pend = float(resumen.get('total_facturado_pendiente') or 0)
    total_abonado_pend = float(resumen.get('total_abonado_a_pendientes') or 0)
    total_abonado_hist = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)
    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)

    # --- PÁGINA 1 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA EXPLICATIVA PARA EL CLIENTE ---
    if incluir_guia:
        guia_title_style = ParagraphStyle(
            'GuiaTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=13, leading=16, textColor=colors.HexColor('#0f172a'), spaceAfter=4
        )
        guia_intro_style = ParagraphStyle(
            'GuiaIntro', parent=styles['Normal'], fontName='Helvetica',
            fontSize=9, leading=13, textColor=colors.HexColor('#334155')
        )
        guia_card_title = ParagraphStyle(
            'GuiaCardTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
            fontSize=9.2, leading=12.5, textColor=colors.HexColor('#0f172a'), spaceAfter=3
        )
        guia_card_body = ParagraphStyle(
            'GuiaCardBody', parent=styles['Normal'], fontName='Helvetica',
            fontSize=8.4, leading=12, textColor=colors.HexColor('#334155')
        )
        guia_right = Paragraph(
            f"<font size='12.5' color='#2c5e2e'><b>GUÍA DE LECTURA</b></font><br/>"
            f"<font size='8.5' color='#0f172a'><b>Estado de Cuenta del Cliente</b></font><br/>"
            f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
            f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}",
            doc_meta_style
        )
        guia_header = Table([[left_block, guia_right]], colWidths=[doc.width * 0.52, doc.width * 0.48])
        guia_header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor('#2c5e2e')),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(guia_header)
        story.append(Spacer(1, 14))

        nombre_cli = esc(cliente.get('Nombre') or 'Estimado cliente')
        story.append(Paragraph(f"Estimado/a {nombre_cli},", guia_title_style))
        story.append(Paragraph(
            f"Le compartimos su <b>Estado de Cuenta</b> emitido por <b>{esc(nombre_empresa)}</b> al <b>{esc(fecha_emision)}</b>. "
            "Para que pueda revisar sus saldos e historial con total claridad, esta primera página le explica de forma sencilla "
            "cómo está organizada cada sección del documento que encontrará a partir de la siguiente hoja.",
            guia_intro_style
        ))
        story.append(Spacer(1, 12))

        # Recuadro de resumen rápido personalizado
        if saldo_total <= 0.01:
            linea_saldo = f"<b>Total a Pagar Hoy:</b> <font color='#047857'><b>{fmt_money(0)}</b></font> — Su cuenta se encuentra al día sin saldo pendiente."
        else:
            extra_sin_doc = f" (incluye {fmt_money(saldo_sin_doc)} de saldo anterior sin factura)" if saldo_sin_doc > 0.01 else ""
            estado_mora_txt = (
                f" De ese total, <font color='#b91c1c'><b>{fmt_money(monto_vencido)}</b></font> corresponden a {cant_venc} factura(s) vencida(s)."
                if monto_vencido > 0.01 else " Todas sus facturas pendientes están dentro de plazo."
            )
            linea_saldo = (
                f"<b>Total a Pagar Hoy:</b> <font color='#b91c1c'><b>{fmt_money(saldo_total)}</b></font> "
                f"en <b>{cant_pend}</b> factura(s) pendiente(s){extra_sin_doc}.{estado_mora_txt}"
            )

        if ultimo_abono:
            u_doc_txt = f" (aplicado a {esc(ultimo_abono.get('Documento'))})" if ultimo_abono.get('Documento') else ""
            linea_ult = (
                f"<b>Último Pago Recibido:</b> <font color='#047857'><b>{fmt_money(ultimo_abono.get('Monto_Aplicado') or 0)}</b></font> "
                f"el <b>{fmt_date(ultimo_abono.get('Fecha'))}</b>{u_doc_txt}."
            )
        else:
            linea_ult = "<b>Último Pago Recibido:</b> No se registran abonos en el período consultado."

        resumen_rapido_box = Table([[
            Paragraph(
                "<font size='9' color='#2c5e2e'><b>RESUMEN RÁPIDO DE SU CUENTA HOY</b></font><br/><br/>"
                f"&bull; {linea_saldo}<br/>"
                f"&bull; {linea_ult}<br/>"
                f"&bull; <b>Estado actual:</b> {esc(estado_amigable)}",
                ParagraphStyle('GuiaResumen', parent=guia_card_body, leading=13)
            )
        ]], colWidths=[doc.width])
        resumen_rapido_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f0fdf4')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#86efac')),
            ('LINEBEFORE', (0, 0), (0, -1), 4, colors.HexColor('#2c5e2e')),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('LEFTPADDING', (0, 0), (-1, -1), 12),
            ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ]))
        story.append(resumen_rapido_box)
        story.append(Spacer(1, 14))

        story.append(Paragraph("¿CÓMO LEER SU ESTADO DE CUENTA?", ParagraphStyle(
            'GuiaSubH', parent=section_style, fontSize=10, spaceBefore=0, spaceAfter=8, textColor=colors.HexColor('#2c5e2e')
        )))

        if agrupar_abonos == 'factura':
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por número de factura</b>: por cada factura verá "
                "el total facturado, cuánto se ha abonado acumulado, las <b>fechas exactas en que se registró cada abono</b> "
                "con su monto, y el saldo actual de esa factura."
            )
        elif agrupar_abonos == 'lista':
            txt_pagos_modo = (
                "En la Sección 2 encontrará el <b>detalle individual de cada pago</b> registrado en orden cronológico, "
                "indicando la fecha, el número de factura al que se aplicó, el total de esa factura, el monto abonado "
                "y la forma de pago."
            )
        else:
            txt_pagos_modo = (
                "En la Sección 2 encontrará sus pagos <b>agrupados por fecha de registro</b>: cada fila muestra el día del pago, "
                "el <b>monto total entregado esa fecha</b> y el detalle exacto de a qué número(s) de factura se aplicó ese dinero."
            )

        tel_emp = (empresa.get('Telefono') or '').strip()
        contacto_txt = f" al teléfono <b>{esc(tel_emp)}</b>" if tel_emp else " con nuestra área de administración"

        guia_bloques = [
            (
                "1. Facturas Pendientes de Pago (Sección 1)",
                "Esta tabla muestra <b>únicamente las facturas que aún están vigentes con saldo por pagar</b> al día de hoy. "
                "Las facturas que ya quedaron canceladas en C$ 0.00 no se muestran aquí para mantener su saldo claro. "
                "En cada fila verá el <b>N° de Factura</b>, su fecha de <b>Vencimiento</b>, lo <b>Facturado</b>, lo <b>Abonado</b> "
                "(con las fechas de sus abonos) y lo que queda <b>Por Pagar</b> (<i>Facturado menos Abonado = Por Pagar</i>).",
                '#f8fafc', '#cbd5e1', '#0f172a'
            ),
            (
                "2. ¿Por qué «Abonado en Pendientes» puede ser menor que su último pago?",
                "Este es un punto muy importante: cuando usted entrega un pago que <b>cancela por completo una factura anterior</b> "
                "y queda un sobrante, el sistema primero liquida esa factura anterior (la cual sale de pendientes porque ya está pagada) "
                "y aplica el <b>restante como abono parcial a la siguiente factura vigente</b>. Por eso, en <i>Facturado y Abonado (Pendientes)</i> "
                "solo se refleja la parte aplicada a facturas que aún debe hoy, mientras que en <b>Último Pago Recibido</b> y en "
                "<b>Pagos Recibidos (Sección 2)</b> siempre verá el <b>monto completo</b> que usted entregó.",
                '#fffbeb', '#fcd34d', '#d97706'
            ),
            (
                "3. Pagos Recibidos y Fechas de Registro (Sección 2)",
                txt_pagos_modo,
                '#f8fafc', '#cbd5e1', '#2c5e2e'
            ),
            (
                "4. Consultas, Aclaraciones y Comprobantes Recientes",
                f"Si usted realizó un pago muy reciente que todavía no aparece reflejado en este estado de cuenta, "
                f"por favor compártanos su comprobante o recibo{contacto_txt} para verificarlo y actualizar su cuenta de inmediato.",
                '#f8fafc', '#cbd5e1', '#2563eb'
            ),
        ]

        for b_titulo, b_cuerpo, bg_hex, border_hex, accent_hex in guia_bloques:
            card = Table([[
                Paragraph(b_titulo, guia_card_title),
            ], [
                Paragraph(b_cuerpo, guia_card_body),
            ]], colWidths=[doc.width])
            card.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                ('BOX', (0, 0), (-1, -1), 0.65, colors.HexColor(border_hex)),
                ('LINEBEFORE', (0, 0), (0, -1), 3.5, colors.HexColor(accent_hex)),
                ('TOPPADDING', (0, 0), (-1, 0), 7),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 1),
                ('TOPPADDING', (0, 1), (-1, 1), 1),
                ('BOTTOMPADDING', (0, 1), (-1, 1), 7),
                ('LEFTPADDING', (0, 0), (-1, -1), 10),
                ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ]))
            story.append(card)
            story.append(Spacer(1, 8))

        story.append(Spacer(1, 8))
        story.append(Paragraph(
            "<i>&rarr; A continuación, en la siguiente página encontrará el Estado de Cuenta completo con el detalle de sus facturas y pagos.</i>",
            ParagraphStyle('GuiaNext', parent=nota_style, fontSize=8.2, alignment=1, textColor=colors.HexColor('#2c5e2e'))
        ))
        story.append(PageBreak())

    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>Código:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'N/A')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}  |  <b>Ruta:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.52, doc.width * 0.48])
    t_cliente.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#cbd5e1')),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
    ]))
    story.append(t_cliente)
    story.append(Spacer(1, 10))

    # 3. Resumen Ejecutivo (3 bloques claros)

    ks_style = ParagraphStyle('KpiSub', parent=kpi_label_style, fontName='Helvetica', fontSize=6.8, leading=9)
    ks_left = ParagraphStyle('KpiSubL', parent=td_left, fontSize=7.2, leading=10)

    bloque_1_sub = f"En {cant_pend} factura(s) pendiente(s)" if cant_pend > 0 else ("Sin saldo pendiente" if saldo_total <= 0.01 else "Saldo anterior sin factura")
    if saldo_sin_doc > 0.01 and cant_pend > 0:
        bloque_1_sub += f"<br/>(+ {fmt_money(saldo_sin_doc)} sin factura)"

    bloque_2_body = (
        f"<b>Facturado:</b> {fmt_money(total_facturado_pend)}<br/>"
        f"<b>Abonado:</b> <font color='#047857'>{fmt_money(total_abonado_pend)}</font><br/>"
        + (f"<b>Vencido ({cant_venc}):</b> <font color='#b91c1c'>{fmt_money(monto_vencido)}</font>"
           if monto_vencido > 0.01 else "<font color='#047857'>Sin facturas vencidas</font>")
    )

    if ultimo_abono:
        ult_doc = f" · {esc(ultimo_abono.get('Documento'))}" if ultimo_abono.get('Documento') else ""
        bloque_3_val = Paragraph(fmt_money(ultimo_abono.get('Monto_Aplicado') or 0), kpi_val_success)
        bloque_3_sub = Paragraph(
            f"{fmt_date(ultimo_abono.get('Fecha'))} · {esc(ultimo_abono.get('Metodo_Pago') or 'Efectivo')}{ult_doc}<br/>"
            f"Historial: <b>{fmt_money(total_abonado_hist)}</b> ({cant_abonos} pagos)",
            ks_style
        )
    else:
        bloque_3_val = Paragraph("—", kpi_val_style)
        bloque_3_sub = Paragraph("Sin pagos registrados en el período", ks_style)

    kpi_table = Table([
        [
            Paragraph("TOTAL A PAGAR HOY", kpi_label_style),
            Paragraph("FACTURADO Y ABONADO (PENDIENTES)", kpi_label_style),
            Paragraph("ÚLTIMO PAGO RECIBIDO", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(bloque_2_body, ks_left),
            bloque_3_val,
        ],
        [
            Paragraph(bloque_1_sub, ks_style),
            Paragraph("", ks_style),
            bloque_3_sub,
        ]
    ], colWidths=[doc.width * 0.32, doc.width * 0.34, doc.width * 0.34])
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('SPAN', (1, 1), (1, 2)),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes or saldo_sin_doc > 0.01:
        pend_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Vencimiento / Estado", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Por Pagar", th_right),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            dias_mora = int(c.get('Dias_Vencido') or 0)
            dias_para_vencer = c.get('Dias_Para_Vencer')
            if c.get('Esta_Vencida'):
                estado_tag = f"<font color='#b91c1c'><b>Vencida ({dias_mora} d)</b></font>" if dias_mora > 0 else "<font color='#b91c1c'><b>Vencida</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer == 0:
                estado_tag = "<font color='#b45309'><b>Vence hoy</b></font>"
            elif dias_para_vencer is not None and dias_para_vencer <= 7:
                estado_tag = f"<font color='#b45309'><b>Vence en {dias_para_vencer} d</b></font>"
            else:
                estado_tag = "<font color='#047857'>Al día</font>"

            ab_fechas = c.get('Abonos_Fechas') or []
            fechas_str = ""
            if ab_fechas:
                f_list = [af.get('fecha', '') for af in ab_fechas[:3] if af.get('fecha')]
                extra_f = f" (+{len(ab_fechas) - 3})" if len(ab_fechas) > 3 else ""
                fechas_str = f"<br/><font size='6.3' color='#64748b'>{esc(', '.join(f_list))}{extra_f}</font>"

            num_doc = esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}")
            pend_rows.append([
                Paragraph(f"<b>{num_doc}</b><br/><font size='6.5' color='#64748b'>Emitida: {fmt_date(c.get('Fecha'))}</font>", td_left),
                Paragraph(f"{fmt_date(c.get('Fecha_Vencimiento'))}<br/><font size='6.8'>{estado_tag}</font>", td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(f"{fmt_money(abon)}{fechas_str}", td_right_success if abon > 0.01 else td_right),
                Paragraph(fmt_money(pend), td_right_danger if c.get('Esta_Vencida') else td_right_bold),
            ])

        if saldo_sin_doc > 0.01:
            pend_rows.append([
                Paragraph("<b>Saldo anterior / ajuste</b><br/><font size='6.5' color='#64748b'>Sin número de factura asignado</font>", td_left),
                Paragraph("—", td_center),
                Paragraph("—", td_right),
                Paragraph("—", td_right),
                Paragraph(fmt_money(saldo_sin_doc), td_right_bold),
            ])

        pend_rows.append([
            Paragraph(f"TOTAL PENDIENTE ({len(cuentas_pendientes)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_orig) if cuentas_pendientes else "—", td_right_bold),
            Paragraph(fmt_money(sum_abon) if sum_abon > 0.01 else "C$ 0.00", td_right_success),
            Paragraph(fmt_money(saldo_total), td_right_danger),
        ])

        w_pend = [doc.width * 0.27, doc.width * 0.21, doc.width * 0.17, doc.width * 0.18, doc.width * 0.17]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>¡Todo al día!</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
            ParagraphStyle('OKBox', parent=td_left, textColor=colors.HexColor('#065f46'))
        )]], colWidths=[doc.width])
        ok_box.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#ecfdf5')),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#10b981')),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(ok_box)

    # 5. Sección 2: Pagos Recibidos (agrupados por fecha, por factura o individual)
    if agrupar_abonos == 'factura' and abonos_por_factura:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FACTURA)", section_style))
        ab_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Facturado", th_right),
            Paragraph("Total Abonado", th_right),
            Paragraph("Fechas en que se Registraron los Abonos", th_left),
            Paragraph("Saldo", th_right),
        ]]
        sum_abonos = 0.0
        for gfac in abonos_por_factura:
            tot_ab = float(gfac.get('total_abonado') or 0)
            sum_abonos += tot_ab
            m_fact = gfac.get('monto_facturado')
            s_pend = gfac.get('saldo_pendiente')
            fechas_txt = ", ".join(
                f"<b>{esc(f.get('fecha', ''))}</b> ({fmt_money(f.get('monto') or 0)})"
                for f in (gfac.get('fechas') or [])
            )
            if s_pend is None:
                saldo_cell = Paragraph("—", td_right)
            elif float(s_pend) <= 0.01:
                saldo_cell = Paragraph("<font color='#047857'><b>Pagada</b></font>", td_right)
            else:
                saldo_cell = Paragraph(fmt_money(s_pend), td_right_danger)
            ab_rows.append([
                Paragraph(f"<b>{esc(gfac.get('documento') or 'Abono a cuenta')}</b><br/><font size='6.5' color='#64748b'>{gfac.get('cantidad', 0)} abono(s)</font>", td_left),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(tot_ab), td_right_success),
                Paragraph(fechas_txt or "—", td_left),
                saldo_cell,
            ])
        ab_rows.append([
            Paragraph(f"TOTAL ABONADO ({len(abonos_por_factura)} factura(s))", td_left_bold),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph(f"{len(historial_abonos)} abono(s) en total", td_left),
            Paragraph("", td_right),
        ])
        w_ab = [doc.width * 0.17, doc.width * 0.14, doc.width * 0.15, doc.width * 0.40, doc.width * 0.14]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(t_ab)
    elif agrupar_abonos == 'lista' and historial_abonos:
        story.append(Paragraph("2. PAGOS RECIBIDOS (DETALLE INDIVIDUAL)", section_style))
        ab_rows = [[
            Paragraph("Fecha", th_center),
            Paragraph("N° Factura", th_left),
            Paragraph("Total Factura", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            m_fact = ab.get('Monto_Facturado')
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or 'Abono a cuenta'), td_left_bold),
                Paragraph(fmt_money(m_fact) if m_fact is not None else "—", td_right),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_right),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.19, doc.width * 0.16, doc.width * 0.16, doc.width * 0.16, doc.width * 0.17]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_ab)
    elif abonos_por_fecha:
        story.append(Paragraph("2. PAGOS RECIBIDOS (AGRUPADOS POR FECHA)", section_style))
        ab_rows = [[
            Paragraph("Fecha Registro", th_center),
            Paragraph("N° Factura(s) / Detalle", th_left),
            Paragraph("Total Abonado", th_right),
            Paragraph("Forma de Pago", th_left),
            Paragraph("Recibido por", th_left),
        ]]
        sum_abonos = 0.0
        for gf in abonos_por_fecha:
            tot_dia = float(gf.get('total_abonado') or 0)
            sum_abonos += tot_dia
            items_dia = gf.get('items') or []
            if len(items_dia) > 1:
                docs_detalle = "<br/>".join(
                    f"<b>{esc(it.get('Documento') or 'Abono a cuenta')}</b>: {fmt_money(it.get('Monto_Aplicado') or 0)}"
                    for it in items_dia
                )
            else:
                docs_detalle = f"<b>{esc(', '.join(gf.get('documentos') or ['Abono a cuenta']))}</b>"

            ab_rows.append([
                Paragraph(f"<b>{esc(gf.get('fecha_label', ''))}</b><br/><font size='6.5' color='#64748b'>{gf.get('cantidad', 0)} abono(s)</font>", td_center),
                Paragraph(docs_detalle, td_left),
                Paragraph(fmt_money(tot_dia), td_right_success),
                Paragraph(esc(', '.join(gf.get('metodos') or ['Efectivo'])), td_left),
                Paragraph(esc(', '.join(gf.get('vendedores') or ['Sistema'])), td_left),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONADO", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s) en {len(abonos_por_fecha)} fecha(s)", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_left),
            Paragraph("", td_left),
        ])
        w_ab = [doc.width * 0.16, doc.width * 0.36, doc.width * 0.17, doc.width * 0.155, doc.width * 0.155]
        t_ab = Table(ab_rows, colWidths=w_ab, repeatRows=1)
        t_ab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c5e2e')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, colors.HexColor('#475569')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4.5),
            ('LEFTPADDING', (0, 0), (-1, -1), 4.5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4.5),
        ]))
        story.append(t_ab)
    else:
        story.append(Paragraph("2. PAGOS RECIBIDOS", section_style))
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Facturas Ya Pagadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS YA PAGADAS", section_style))
        sald_rows = [[
            Paragraph("N° Factura", th_left),
            Paragraph("Fecha Emisión", th_center),
            Paragraph("Facturado", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_sald = 0.0
        sum_sald_ab = 0.0
        for cs in cuentas_saldadas:
            m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
            m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
            sum_sald += m_f
            sum_sald_ab += m_a
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_money(m_f), td_right),
                Paragraph(fmt_money(m_a), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
            ])
        sald_rows.append([
            Paragraph(f"TOTAL PAGADO ({len(cuentas_saldadas)} factura(s))", td_left_bold),
            Paragraph("", td_center),
            Paragraph(fmt_money(sum_sald), td_right_bold),
            Paragraph(fmt_money(sum_sald_ab), td_right_success),
            Paragraph("", td_center),
        ])
        w_sald = [doc.width * 0.28, doc.width * 0.18, doc.width * 0.20, doc.width * 0.20, doc.width * 0.14]
        t_sald = Table(sald_rows, colWidths=w_sald, repeatRows=1)
        t_sald.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#334155')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#f8fafc')]),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t_sald)

    # 7. Resumen Final Destacado de Saldo Pendiente
    story.append(Spacer(1, 14))
    resumen_final = Table([[
        Paragraph(
            f"<b>SALDO TOTAL PENDIENTE A PAGAR AL {esc(fecha_emision)}:</b><br/>"
            f"<font size='7.5' color='#475569'>Agradecemos confirmar este estado de cuenta y programar el pago de las facturas vencidas o por vencer.</font>",
            ParagraphStyle('FinL', parent=td_left, fontSize=9, leading=12)
        ),
        Paragraph(
            f"<b>{fmt_money(saldo_total)}</b>",
            ParagraphStyle('FinR', parent=td_right, fontSize=14, leading=16,
                           textColor=colors.HexColor('#b91c1c') if saldo_total > 0 else colors.HexColor('#047857'))
        )
    ]], colWidths=[doc.width * 0.70, doc.width * 0.30])
    resumen_final.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fef2f2') if saldo_total > 0 else colors.HexColor('#ecfdf5')),
        ('BOX', (0, 0), (-1, -1), 1.2, colors.HexColor('#dc2626') if saldo_total > 0 else colors.HexColor('#10b981')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(resumen_final)

    story.append(Spacer(1, 10))
    story.append(Paragraph(
        f"Documento emitido electrónicamente por {esc(nombre_empresa)}. "
        "Si ya realizó un pago reciente que no figura en este reporte, por favor comparta su comprobante para su pronta verificación.",
        nota_style
    ))

    doc.build(story)
    buffer.seek(0)

    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response


def exportar_excel_estado_cuenta_cliente(context, nombre_archivo):
    """Exportar Estado de Cuenta del cliente a un libro Excel (.xlsx) multi-hoja."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = openpyxl.Workbook()

    empresa = context.get('empresa') or {}
    cliente = context.get('cliente') or {}
    resumen = context.get('resumen') or {}
    cuentas_pendientes = context.get('cuentas_pendientes') or []
    historial_abonos = context.get('historial_abonos') or []
    abonos_por_fecha = context.get('abonos_por_fecha') or []
    abonos_por_factura = context.get('abonos_por_factura') or []
    ultimo_abono = context.get('ultimo_abono')
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_guia = context.get('incluir_guia', True)
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

    # Respaldo si abonos_por_fecha / abonos_por_factura no vienen precalculados
    if historial_abonos and not abonos_por_fecha:
        _gf_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fk = _f.strftime('%Y-%m-%d') if hasattr(_f, 'strftime') else str(_f or 'SIN_FECHA')[:10]
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else (_fk if _f else 'Sin fecha')
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            _met = _ab.get('Metodo_Pago') or 'Efectivo'
            _ven = _ab.get('Vendedor') or 'Sistema'
            if _fk not in _gf_map:
                _gf_map[_fk] = {
                    'fecha_label': _fl, 'total_abonado': 0.0, 'cantidad': 0,
                    'documentos': [], 'facturas_unicas': {}, 'metodos': [], 'vendedores': [], 'items': []
                }
            _g = _gf_map[_fk]
            _g['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _g['cantidad'] += 1
            _g['items'].append(_ab)
            if _doc not in _g['documentos']:
                _g['documentos'].append(_doc)
            if _met not in _g['metodos']:
                _g['metodos'].append(_met)
            if _ven not in _g['vendedores']:
                _g['vendedores'].append(_ven)
            if _ab.get('Monto_Facturado') is not None and _doc not in _g['facturas_unicas']:
                _g['facturas_unicas'][_doc] = float(_ab.get('Monto_Facturado') or 0)
        for _g in _gf_map.values():
            _g['total_facturado'] = sum(_g['facturas_unicas'].values()) if _g['facturas_unicas'] else None
            abonos_por_fecha.append(_g)

    if historial_abonos and not abonos_por_factura:
        _gfac_map = {}
        for _ab in historial_abonos:
            _f = _ab.get('Fecha')
            _fl = _f.strftime('%d/%m/%Y') if hasattr(_f, 'strftime') else str(_f or 'Sin fecha')[:10]
            _doc = _ab.get('Documento') or 'Abono a cuenta'
            if _doc not in _gfac_map:
                _gfac_map[_doc] = {
                    'documento': _doc,
                    'monto_facturado': _ab.get('Monto_Facturado'),
                    'saldo_pendiente': _ab.get('Saldo_Pendiente_Factura'),
                    'total_abonado': 0.0, 'cantidad': 0, 'fechas': []
                }
            _gf = _gfac_map[_doc]
            _gf['total_abonado'] += float(_ab.get('Monto_Aplicado') or 0)
            _gf['cantidad'] += 1
            _gf['fechas'].append({'fecha': _fl, 'monto': float(_ab.get('Monto_Aplicado') or 0)})
        abonos_por_factura = list(_gfac_map.values())

    primary_fill = PatternFill(start_color="2C5E2E", end_color="2C5E2E", fill_type="solid")
    dark_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    light_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )
    font_title = Font(name="Calibri", size=14, bold=True, color="2C5E2E")
    font_sec = Font(name="Calibri", size=11, bold=True, color="0F172A")
    font_header = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_regular = Font(name="Calibri", size=10, color="1E293B")
    font_danger = Font(name="Calibri", size=10, bold=True, color="B91C1C")
    font_success = Font(name="Calibri", size=10, bold=True, color="047857")
    money_fmt = '"C$" #,##0.00'

    def fmt_date(val, with_time=False):
        if not val:
            return "-"
        if hasattr(val, 'strftime'):
            return val.strftime('%d/%m/%Y %H:%M' if with_time else '%d/%m/%Y')
        return str(val)

    def auto_width(ws):
        for col in ws.columns:
            max_len = 0
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or "")
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)

    # --- HOJA 0 (OPCIONAL, ACTIVA POR DEFECTO): GUÍA DE LECTURA ---
    if incluir_guia:
        ws_guia = wb.active
        ws_guia.title = "Guía de Lectura"
        ws_res = wb.create_sheet("Resumen")

        ws_guia['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - GUÍA DE LECTURA DEL ESTADO DE CUENTA"
        ws_guia['A1'].font = font_title
        ws_guia.merge_cells('A1:B1')
        ws_guia['A2'] = f"Cliente: {cliente.get('Nombre') or 'N/A'}  |  Fecha de emisión: {fecha_emision}"
        ws_guia['A2'].font = Font(name="Calibri", size=10, italic=True, color="475569")
        ws_guia.merge_cells('A2:B2')

        ult_txt_g = "No se registran pagos en el período consultado."
        if ultimo_abono:
            u_doc_g = f" (aplicado a {ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
            ult_txt_g = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{u_doc_g}."

        tel_emp_g = (empresa.get('Telefono') or '').strip()
        contacto_g = f" al teléfono {tel_emp_g}" if tel_emp_g else " con administración"

        guia_rows = [
            ("RESUMEN RÁPIDO DE SU CUENTA", ""),
            ("Total a Pagar Hoy", f"C$ {float(resumen.get('saldo_total') or 0):,.2f} en {int(resumen.get('total_facturas_pendientes') or 0)} factura(s) pendiente(s)."),
            ("Último Pago Recibido", ult_txt_g),
            ("", ""),
            ("¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?", ""),
            (
                "1. Hoja «Resumen»",
                "Presenta los datos generales del cliente y los totales consolidados de su saldo actual, lo facturado y abonado en facturas pendientes, y su historial de pagos."
            ),
            (
                "2. Hoja «Facturas Pendientes»",
                "Muestra únicamente las facturas que todavía tienen saldo por cancelar hoy. Por cada factura indica el N° de Factura, vencimiento, monto Facturado, lo Abonado (con sus fechas) y lo que queda Por Pagar (Facturado - Abonado = Por Pagar)."
            ),
            (
                "3. ¿Por qué «Abonado en Pendientes» puede ser menor al último pago?",
                "Cuando usted realiza un pago que liquida por completo una factura anterior y sobra dinero, el sistema primero cancela esa factura (la cual sale de pendientes porque ya quedó en C$ 0.00) y aplica el restante como abono parcial a la siguiente factura vigente. Por eso, en Facturas Pendientes solo figura la parte aplicada a facturas aún abiertas, mientras que en las hojas de Abonos siempre aparece el monto completo que usted entregó."
            ),
            (
                "4. Hoja «Abonos por Fecha»",
                "Agrupa todos sus pagos por fecha de registro, mostrando el monto total entregado cada día y a qué número(s) de factura se aplicó."
            ),
            (
                "5. Hoja «Abonos por Factura»",
                "Agrupa sus pagos por N° de Factura, mostrando el monto Facturado, el Total Abonado, el Saldo Actual y todas las fechas en que se registraron sus abonos."
            ),
            (
                "6. Hojas «Detalle de Abonos» y «Facturas Pagadas»",
                "Contienen el listado movimiento por movimiento de cada pago recibido y el historial de las facturas que usted ya canceló por completo."
            ),
            (
                "7. Comprobantes y Aclaraciones",
                f"Si realizó un pago reciente que aún no aparece reflejado, por favor compártanos su comprobante{contacto_g} para actualizar su cuenta de inmediato."
            ),
        ]

        amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
        g_row = 4
        for sec_title, sec_desc in guia_rows:
            c1 = ws_guia.cell(row=g_row, column=1, value=sec_title)
            c2 = ws_guia.cell(row=g_row, column=2, value=sec_desc)
            if sec_title in ("RESUMEN RÁPIDO DE SU CUENTA", "¿CÓMO LEER CADA SECCIÓN DE ESTE ARCHIVO?"):
                c1.font = font_header
                c1.fill = primary_fill
                c2.fill = primary_fill
                ws_guia.merge_cells(start_row=g_row, start_column=1, end_row=g_row, end_column=2)
                ws_guia.row_dimensions[g_row].height = 22
            elif sec_title:
                es_alerta = sec_title.startswith("3.")
                c1.font = font_bold
                c1.fill = amber_fill if es_alerta else light_fill
                c1.border = thin_border
                c1.alignment = Alignment(vertical="top", wrap_text=True)
                c2.font = font_regular
                if es_alerta:
                    c2.fill = amber_fill
                c2.border = thin_border
                c2.alignment = Alignment(vertical="top", wrap_text=True)
                lineas_est = max(2, (len(sec_desc) // 78) + 1)
                ws_guia.row_dimensions[g_row].height = max(24, lineas_est * 15)
            g_row += 1

        ws_guia.column_dimensions['A'].width = 36
        ws_guia.column_dimensions['B'].width = 88
    else:
        ws_res = wb.active
        ws_res.title = "Resumen"

    # --- HOJA 1: RESUMEN ---
    ws_res['A1'] = f"{empresa.get('Nombre_Empresa') or 'FERDEL'} - ESTADO DE CUENTA DE CLIENTE"
    ws_res['A1'].font = font_title
    ws_res['A2'] = f"Fecha de emisión: {fecha_emision}"
    ws_res['A2'].font = Font(name="Calibri", size=9, italic=True, color="64748B")
    periodo_txt = "Histórico completo"
    if fecha_inicio and fecha_fin:
        periodo_txt = f"Del {fecha_inicio} al {fecha_fin}"
    elif fecha_inicio:
        periodo_txt = f"Desde {fecha_inicio}"
    elif fecha_fin:
        periodo_txt = f"Hasta {fecha_fin}"
    ws_res['A3'] = f"Período de abonos: {periodo_txt}"
    ws_res['A3'].font = Font(name="Calibri", size=9, italic=True, color="64748B")

    ult_abono_txt = "Sin pagos registrados"
    if ultimo_abono:
        ult_doc = f" ({ultimo_abono.get('Documento')})" if ultimo_abono.get('Documento') else ""
        ult_abono_txt = f"C$ {float(ultimo_abono.get('Monto_Aplicado') or 0):,.2f} el {fmt_date(ultimo_abono.get('Fecha'))}{ult_doc}"

    info_rows = [
        ("DATOS DEL CLIENTE", ""),
        ("Cliente", cliente.get('Nombre') or 'N/A'),
        ("Código", f"#{cliente.get('ID_Cliente', '')}"),
        ("RUC / Cédula", cliente.get('RUC_CEDULA') or 'No registrado'),
        ("Teléfono", cliente.get('Telefono') or 'No registrado'),
        ("Ruta Asignada", cliente.get('Nombre_Ruta') or 'Sin ruta'),
        ("Dirección", cliente.get('Direccion') or 'No registrada'),
        ("Estado Crediticio", resumen.get('estado_crediticio') or 'N/A'),
        ("", ""),
        ("RESUMEN DE SALDOS Y ABONOS", ""),
        ("Total a Pagar Hoy", float(resumen.get('saldo_total') or 0)),
        ("Total Facturado (Pendientes)", float(resumen.get('total_facturado_pendiente') or 0)),
        ("Total Abonado (Pendientes)", float(resumen.get('total_abonado_a_pendientes') or 0)),
        ("Saldo Sin Factura (Anterior/Manual)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Último Pago Recibido", ult_abono_txt),
        ("Total Abonado (Historial / Período)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
        ("Fechas con Abonos Registrados", len(abonos_por_fecha)),
    ]
    money_labels = {
        "Total a Pagar Hoy", "Total Facturado (Pendientes)", "Total Abonado (Pendientes)",
        "Saldo Sin Factura (Anterior/Manual)", "Monto Vencido",
        "Total Abonado (Historial / Período)"
    }
    row_idx = 5
    for label, val in info_rows:
        c1 = ws_res.cell(row=row_idx, column=1, value=label)
        c2 = ws_res.cell(row=row_idx, column=2, value=val)
        if label in ("DATOS DEL CLIENTE", "RESUMEN DE SALDOS Y ABONOS"):
            c1.font = font_header
            c1.fill = primary_fill
            c2.fill = primary_fill
        elif label:
            c1.font = font_bold
            c1.fill = light_fill
            c1.border = thin_border
            c2.border = thin_border
            c2.font = font_regular
            if label in money_labels:
                c2.number_format = money_fmt
                if label in ("Total a Pagar Hoy", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label in ("Total Abonado (Pendientes)", "Total Abonado (Historial / Período)"):
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Facturado", "Abonado", "Fechas de Abonos", "Por Pagar", "Estado", "Observación"
    ]
    ws_pend.append(headers_pend)
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_orig = 0.0
    sum_abon = 0.0
    sum_pend = 0.0
    for c in cuentas_pendientes:
        orig = float(c.get('Monto_Facturado') or c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        fechas_ab_str = ", ".join(
            f"{af.get('fecha', '')} (C$ {float(af.get('monto') or 0):,.2f})"
            for af in (c.get('Abonos_Fechas') or [])
        )
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            fechas_ab_str or "-",
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=6).font = font_success if abon > 0.01 else font_regular
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        sum_pend += saldo_sin_doc
        ws_pend.append(["Saldo anterior / ajuste", "-", "-", 0, None, None, "-", saldo_sin_doc, "Pendiente", "Sin número de factura asignado"])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=8).number_format = money_fmt
        ws_pend.cell(row=r, column=8).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, "", sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).font = font_success
    ws_pend.cell(row=r_tot, column=8).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=8).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: ABONOS AGRUPADOS POR FECHA ---
    ws_af = wb.create_sheet("Abonos por Fecha")
    headers_af = [
        "Fecha de Registro", "Cant. Abonos", "N° Factura(s) Abonadas",
        "Total Abonado", "Forma de Pago", "Recibido por"
    ]
    ws_af.append(headers_af)
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_af = 0.0
    for gf in abonos_por_fecha:
        tot_dia = float(gf.get('total_abonado') or 0)
        sum_af += tot_dia
        items_dia = gf.get('items') or []
        if len(items_dia) > 1:
            docs_txt = ", ".join(
                f"{it.get('Documento') or 'Abono a cuenta'} (C$ {float(it.get('Monto_Aplicado') or 0):,.2f})"
                for it in items_dia
            )
        else:
            docs_txt = ", ".join(gf.get('documentos') or ['Abono a cuenta'])
        ws_af.append([
            gf.get('fecha_label') or '-',
            int(gf.get('cantidad') or 0),
            docs_txt,
            tot_dia,
            ", ".join(gf.get('metodos') or ['Efectivo']),
            ", ".join(gf.get('vendedores') or ['Sistema']),
        ])
        r = ws_af.max_row
        for col_i in range(1, len(headers_af) + 1):
            ws_af.cell(row=r, column=col_i).border = thin_border
        ws_af.cell(row=r, column=4).number_format = money_fmt
        ws_af.cell(row=r, column=4).font = font_success

    ws_af.append(["TOTAL ABONADO", len(historial_abonos), f"{len(abonos_por_fecha)} fecha(s)", sum_af, "", ""])
    r_tot_af = ws_af.max_row
    for col_i in range(1, len(headers_af) + 1):
        cell = ws_af.cell(row=r_tot_af, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_af.cell(row=r_tot_af, column=4).number_format = money_fmt
    ws_af.cell(row=r_tot_af, column=4).font = font_success
    auto_width(ws_af)

    # --- HOJA 4: ABONOS AGRUPADOS POR FACTURA ---
    ws_agf = wb.create_sheet("Abonos por Factura")
    headers_agf = [
        "N° Factura", "Cant. Abonos", "Facturado", "Total Abonado",
        "Saldo Actual", "Fechas de Abonos Registrados"
    ]
    ws_agf.append(headers_agf)
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_agf = 0.0
    for gfac in abonos_por_factura:
        tot_ab = float(gfac.get('total_abonado') or 0)
        sum_agf += tot_ab
        m_fact = gfac.get('monto_facturado')
        s_pend = gfac.get('saldo_pendiente')
        fechas_txt = ", ".join(
            f"{f.get('fecha', '')} (C$ {float(f.get('monto') or 0):,.2f})"
            for f in (gfac.get('fechas') or [])
        )
        ws_agf.append([
            gfac.get('documento') or 'Abono a cuenta',
            int(gfac.get('cantidad') or 0),
            float(m_fact) if m_fact is not None else None,
            tot_ab,
            float(s_pend) if s_pend is not None else None,
            fechas_txt or "-"
        ])
        r = ws_agf.max_row
        for col_i in range(1, len(headers_agf) + 1):
            ws_agf.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_agf.cell(row=r, column=3).number_format = money_fmt
        ws_agf.cell(row=r, column=4).number_format = money_fmt
        ws_agf.cell(row=r, column=4).font = font_success
        if s_pend is not None:
            ws_agf.cell(row=r, column=5).number_format = money_fmt
            if float(s_pend) > 0.01:
                ws_agf.cell(row=r, column=5).font = font_danger

    ws_agf.append(["TOTAL ABONADO", len(historial_abonos), "", sum_agf, "", f"{len(abonos_por_factura)} factura(s)"])
    r_tot_agf = ws_agf.max_row
    for col_i in range(1, len(headers_agf) + 1):
        cell = ws_agf.cell(row=r_tot_agf, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_agf.cell(row=r_tot_agf, column=4).number_format = money_fmt
    ws_agf.cell(row=r_tot_agf, column=4).font = font_success
    auto_width(ws_agf)

    # --- HOJA 5: DETALLE INDIVIDUAL DE ABONOS ---
    ws_ab = wb.create_sheet("Detalle de Abonos")
    headers_ab = [
        "Fecha / Hora", "N° Factura", "Total de la Factura", "Abonado",
        "Forma de Pago", "Origen", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        m_fact = float(ab['Monto_Facturado']) if ab.get('Monto_Facturado') is not None else None
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or 'Abono a cuenta',
            m_fact,
            monto,
            ab.get('Metodo_Pago') or 'Efectivo',
            ab.get('Origen') or 'General',
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        if m_fact is not None:
            ws_ab.cell(row=r, column=3).number_format = money_fmt
        ws_ab.cell(row=r, column=4).number_format = money_fmt
        ws_ab.cell(row=r, column=4).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=8).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", sum_ab, "", "", "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=4).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=4).font = font_success
    auto_width(ws_ab)

    # --- HOJA 6: FACTURAS PAGADAS ---
    ws_sald = wb.create_sheet("Facturas Pagadas")
    headers_sald = ["N° Factura", "Fecha Emisión", "Fecha Vencimiento", "Facturado", "Abonado", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    sum_sald_ab = 0.0
    for cs in cuentas_saldadas:
        m_f = float(cs.get('Monto_Facturado') or cs.get('Monto_Movimiento') or 0)
        m_a = float(cs.get('Monto_Abonado') if cs.get('Monto_Abonado') is not None else m_f)
        sum_sald += m_f
        sum_sald_ab += m_a
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m_f,
            m_a,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt
        ws_sald.cell(row=r, column=5).number_format = money_fmt
        ws_sald.cell(row=r, column=5).font = font_success

    ws_sald.append(["TOTAL PAGADO", "", f"{len(cuentas_saldadas)} factura(s)", sum_sald, sum_sald_ab, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).number_format = money_fmt
    ws_sald.cell(row=r_tot_s, column=5).font = font_success
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response


def exportar_pdf_general_consolidado(context, nombre_archivo="Reporte_General_Consolidado"):
    """Genera un único PDF multi-sección con el resumen general del sistema."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    story = []
    styles = getSampleStyleSheet()

    titulo_style = ParagraphStyle(
        'GenTitulo', parent=styles['Heading1'],
        fontName='Helvetica-Bold', fontSize=15,
        textColor=colors.HexColor('#1e293b'), spaceAfter=3
    )
    subtitulo_style = ParagraphStyle(
        'GenSub', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10.5,
        textColor=colors.HexColor('#0f766e'), spaceBefore=12, spaceAfter=5
    )
    meta_style = ParagraphStyle(
        'GenMeta', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8.5,
        textColor=colors.HexColor('#475569'), spaceAfter=10
    )
    body_style = ParagraphStyle(
        'GenBody', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5
    )
    body_bold = ParagraphStyle(
        'GenBodyBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5
    )
    body_right = ParagraphStyle(
        'GenBodyRight', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7.5, leading=9.5, alignment=2
    )
    body_right_bold = ParagraphStyle(
        'GenBodyRightBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7.5, leading=9.5, alignment=2
    )

    def fmt_money(val):
        try:
            return f"C${float(val or 0):,.2f}"
        except (ValueError, TypeError):
            return "C$0.00"

    def crear_tabla(headers, data_rows, col_widths=None, header_bg='#1e293b', right_cols=None):
        if not data_rows:
            return Paragraph("No hay registros para mostrar en esta sección.", body_style)
        right_cols = set(right_cols or [])
        table_data = []
        header_cells = [
            Paragraph(
                f"<b>{h}</b>",
                ParagraphStyle(
                    f'GH_{idx}', parent=styles['Normal'],
                    fontName='Helvetica-Bold', fontSize=7.5,
                    textColor=colors.whitesmoke,
                    alignment=2 if idx in right_cols else 0
                )
            )
            for idx, h in enumerate(headers)
        ]
        table_data.append(header_cells)

        for r_idx, row in enumerate(data_rows):
            is_total = str(row[0] if row else '').upper().startswith('TOTAL')
            row_cells = []
            for c_idx, val in enumerate(row):
                if isinstance(val, Paragraph):
                    row_cells.append(val)
                else:
                    txt = str(val if val is not None else '')
                    if c_idx in right_cols:
                        row_cells.append(Paragraph(txt, body_right_bold if is_total else body_right))
                    else:
                        row_cells.append(Paragraph(txt, body_bold if is_total else body_style))
            table_data.append(row_cells)

        t = Table(table_data, colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
        ]
        for idx in range(1, len(table_data)):
            if idx % 2 == 0:
                style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f8fafc')))
        if str(data_rows[-1][0] if data_rows[-1] else '').upper().startswith('TOTAL'):
            style_cmds.append(('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#e2e8f0')))
        t.setStyle(TableStyle(style_cmds))
        return t

    empresa_nombre = context.get('empresa_nombre') or 'FerDel'
    periodo_txt = context.get('periodo_texto') or 'Histórico completo'
    secciones = context.get('secciones') or {}

    story.append(Paragraph(f"{empresa_nombre} - REPORTE GENERAL CONSOLIDADO", titulo_style))
    story.append(Paragraph(
        f"Período: {periodo_txt}  |  Generado: {datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        meta_style
    ))

    # 1. Resumen Ejecutivo
    if secciones.get('resumen', True):
        res = context.get('resumen') or {}
        story.append(Paragraph("1. Resumen Ejecutivo", subtitulo_style))
        res_rows = [
            ["Total Ventas del Período (Oficina + Ruta)", fmt_money(res.get('total_ventas', 0))],
            ["  - Ventas de Contado", fmt_money(res.get('ventas_contado', 0))],
            ["  - Ventas al Crédito", fmt_money(res.get('ventas_credito', 0))],
            ["Total Cobros y Abonos Recibidos (CxC)", fmt_money(res.get('total_cobros', 0))],
            ["Total Gastos Operativos (Oficina + Ruta)", fmt_money(res.get('total_gastos', 0))],
            ["Cartera Pendiente por Cobrar (Clientes)", fmt_money(res.get('saldo_cxc_total', 0))],
            ["Deuda Pendiente por Pagar (Proveedores)", fmt_money(res.get('saldo_cxp_total', 0))],
            ["Cruces de Cuentas Activos en el Período", fmt_money(res.get('total_cruces', 0))],
        ]
        story.append(crear_tabla(
            ["Indicador Clave", "Monto"],
            res_rows,
            col_widths=[390, 165],
            header_bg='#0f172a',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 2. Clientes con sus Saldos Actualizados
    if secciones.get('clientes', True):
        story.append(Paragraph("2. Clientes con Saldos Actualizados", subtitulo_style))
        clientes = context.get('clientes') or []
        cli_rows = []
        tot_saldo = 0.0
        tot_vencido = 0.0
        for c in clientes:
            s = float(c.get('Saldo_Actual') or 0)
            v = float(c.get('Monto_Vencido') or 0)
            tot_saldo += s
            tot_vencido += v
            cli_rows.append([
                c.get('Nombre') or 'N/A',
                c.get('Telefono') or 'N/A',
                c.get('Perfil') or 'General',
                str(c.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if cli_rows:
            cli_rows.append([f"TOTAL ({len(clientes)} clientes)", "", "", "", fmt_money(tot_vencido), fmt_money(tot_saldo)])
        story.append(crear_tabla(
            ["Cliente", "Teléfono", "Perfil", "Docs.", "Vencido", "Saldo Actual"],
            cli_rows,
            col_widths=[165, 75, 75, 40, 100, 100],
            header_bg='#1e3a8a',
            right_cols={3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 3. Resumen de Ventas
    if secciones.get('ventas', True):
        story.append(Paragraph("3. Detalle de Ventas del Período", subtitulo_style))
        ventas = context.get('ventas') or []
        v_rows = []
        tot_v = 0.0
        for v in ventas:
            m = float(v.get('Total_Venta') or 0)
            tot_v += m
            f_val = v.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            v_rows.append([
                f_str,
                v.get('Origen') or 'OFICINA',
                v.get('Factura_Numero') or '',
                v.get('Cliente') or '',
                v.get('Vendedor') or '',
                v.get('Tipo_Venta') or '',
                fmt_money(m),
            ])
        if v_rows:
            v_rows.append([f"TOTAL ({len(ventas)} facturas)", "", "", "", "", "", fmt_money(tot_v)])
        story.append(crear_tabla(
            ["Fecha", "Origen", "Factura", "Cliente", "Vendedor", "Tipo", "Total"],
            v_rows,
            col_widths=[60, 52, 62, 138, 88, 60, 95],
            header_bg='#065f46',
            right_cols={6}
        ))
        story.append(Spacer(1, 6))

    # 4. Desempeño de Vendedores
    if secciones.get('vendedores', True):
        story.append(Paragraph("4. Desempeño por Vendedor", subtitulo_style))
        vendedores = context.get('vendedores') or []
        vend_rows = []
        t_fac = 0
        t_vend = 0.0
        t_cont = 0.0
        t_cred = 0.0
        t_cobr = 0.0
        for vd in vendedores:
            facs = int(vd.get('Facturas') or 0)
            tv = float(vd.get('Total_Vendido') or 0)
            tc = float(vd.get('Contado') or 0)
            tcr = float(vd.get('Credito') or 0)
            tcb = float(vd.get('Total_Cobrado') or 0)
            t_fac += facs
            t_vend += tv
            t_cont += tc
            t_cred += tcr
            t_cobr += tcb
            vend_rows.append([
                vd.get('Vendedor') or 'N/A',
                str(facs),
                fmt_money(tc),
                fmt_money(tcr),
                fmt_money(tv),
                fmt_money(tcb),
            ])
        if vend_rows:
            vend_rows.append([
                f"TOTAL ({len(vendedores)} vendedores)",
                str(t_fac),
                fmt_money(t_cont),
                fmt_money(t_cred),
                fmt_money(t_vend),
                fmt_money(t_cobr),
            ])
        story.append(crear_tabla(
            ["Vendedor", "Fact.", "Contado", "Crédito", "Total Vendido", "Cobros/Abonos"],
            vend_rows,
            col_widths=[145, 40, 90, 90, 95, 95],
            header_bg='#4338ca',
            right_cols={1, 2, 3, 4, 5}
        ))
        story.append(Spacer(1, 6))

    # 5. Proveedores (CxP) y Flujo de Caja
    if secciones.get('proveedores_caja', True):
        story.append(Paragraph("5. Proveedores (CxP) y Flujo de Caja", subtitulo_style))
        proveedores = context.get('proveedores') or []
        prov_rows = []
        tot_cxp = 0.0
        tot_cxp_v = 0.0
        for p in proveedores:
            s = float(p.get('Saldo_Pendiente') or 0)
            v = float(p.get('Monto_Vencido') or 0)
            tot_cxp += s
            tot_cxp_v += v
            prov_rows.append([
                p.get('Nombre') or 'N/A',
                str(p.get('Docs_Pendientes') or 0),
                fmt_money(v),
                fmt_money(s),
            ])
        if prov_rows:
            prov_rows.append([f"TOTAL ({len(proveedores)} proveedores)", "", fmt_money(tot_cxp_v), fmt_money(tot_cxp)])
        story.append(crear_tabla(
            ["Proveedor", "Docs. Pend.", "Vencido", "Saldo por Pagar"],
            prov_rows,
            col_widths=[255, 70, 115, 115],
            header_bg='#9a3412',
            right_cols={1, 2, 3}
        ))
        story.append(Spacer(1, 6))

        caja = context.get('caja') or {}
        caja_rows = [
            ["Total Entradas en Caja (Oficina)", fmt_money(caja.get('entradas', 0))],
            ["Total Salidas en Caja (Oficina)", fmt_money(caja.get('salidas', 0))],
            ["TOTAL FLUJO NETO DE CAJA", fmt_money(caja.get('neto', 0))],
        ]
        story.append(crear_tabla(
            ["Flujo de Caja Oficina (Período)", "Monto"],
            caja_rows,
            col_widths=[390, 165],
            header_bg='#334155',
            right_cols={1}
        ))
        story.append(Spacer(1, 6))

    # 6. Cruces de Cuentas
    if secciones.get('cruces', True):
        story.append(Paragraph("6. Cruces de Cuentas del Período", subtitulo_style))
        cruces = context.get('cruces') or []
        cr_rows = []
        tot_cr = 0.0
        for cr in cruces:
            m = float(cr.get('Monto_Total') or 0)
            if (cr.get('Estado') or 'Activo') == 'Activo':
                tot_cr += m
            f_val = cr.get('Fecha')
            f_str = f_val.strftime('%d/%m/%Y') if hasattr(f_val, 'strftime') else str(f_val or '')
            cr_rows.append([
                f"#{cr.get('ID_Cruce')}",
                f_str,
                cr.get('Cliente') or 'N/A',
                cr.get('Proveedor') or 'N/A',
                cr.get('Origen') or 'MANUAL',
                cr.get('Estado') or 'Activo',
                fmt_money(m),
            ])
        if cr_rows:
            cr_rows.append([f"TOTAL ACTIVOS ({len(cruces)} cruces)", "", "", "", "", "", fmt_money(tot_cr)])
        story.append(crear_tabla(
            ["ID", "Fecha", "Cliente", "Proveedor", "Origen", "Estado", "Monto"],
            cr_rows,
            col_widths=[38, 60, 130, 130, 62, 50, 85],
            header_bg='#0f766e',
            right_cols={6}
        ))

    doc.build(story)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response



