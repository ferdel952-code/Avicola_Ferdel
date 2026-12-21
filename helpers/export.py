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
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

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

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período abonos:</b> {periodo_txt}<br/>"
        f"<b>Estado crediticio:</b> {esc(resumen.get('estado_crediticio', 'N/A'))}",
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
    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'No registrado')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}", td_left),
            Paragraph(f"<b>Ruta asignada:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
        ],
        [
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
            Paragraph(f"<b>Código Cliente:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>Perfil:</b> {esc(cliente.get('perfil_cliente') or 'N/A')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.55, doc.width * 0.45])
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

    # 3. Tarjetas KPI de Resumen
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_abonado = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)

    kpi_table = Table([
        [
            Paragraph("SALDO PENDIENTE TOTAL", kpi_label_style),
            Paragraph("MONTO VENCIDO", kpi_label_style),
            Paragraph("TOTAL ABONADO", kpi_label_style),
            Paragraph("FACTURAS PENDIENTES", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(fmt_money(monto_vencido), kpi_val_danger if monto_vencido > 0 else kpi_val_success),
            Paragraph(fmt_money(total_abonado), kpi_val_success),
            Paragraph(f"{cant_pend} ({cant_venc} venc.)", kpi_val_style),
        ],
        [
            Paragraph("Saldo total a pagar", ParagraphStyle('KS', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Requiere atención" if monto_vencido > 0 else "Al día", ParagraphStyle('KS2', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph(f"{cant_abonos} abono(s) registrado(s)", ParagraphStyle('KS3', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Documentos con saldo", ParagraphStyle('KS4', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
        ]
    ], colWidths=[doc.width * 0.25] * 4)
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (3, 0), (3, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        story.append(Spacer(1, 6))
        aviso_table = Table([[Paragraph(
            f"<b>Nota de conciliación:</b> Del saldo pendiente total ({fmt_money(saldo_total)}), "
            f"{fmt_money(resumen.get('saldo_documentado', 0))} corresponden a facturas pendientes listadas abajo "
            f"y {fmt_money(saldo_sin_doc)} corresponden a saldo inicial / manual sin documento asignado.",
            ParagraphStyle('WarnNote', parent=td_left, fontSize=7.5, textColor=colors.HexColor('#92400e'))
        )]], colWidths=[doc.width])
        aviso_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fffbeb')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#f59e0b')),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(aviso_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes:
        pend_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Mora", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Saldo Pendiente", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        sum_pend = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            sum_pend += pend
            dias_mora = int(c.get('Dias_Vencido') or 0)
            mora_txt = f"{dias_mora} d" if dias_mora > 0 else "Al día"
            estado_txt = c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente'
            pend_rows.append([
                Paragraph(esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(c.get('Fecha')), td_center),
                Paragraph(fmt_date(c.get('Fecha_Vencimiento')), td_center),
                Paragraph(esc(mora_txt), td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(fmt_money(abon), td_right_success),
                Paragraph(fmt_money(pend), td_right_danger),
                Paragraph(esc(estado_txt), td_center),
            ])
        pend_rows.append([
            Paragraph("TOTAL FACTURAS PENDIENTES", td_left_bold),
            Paragraph("", td_center),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_pendientes)} doc.", td_center),
            Paragraph(fmt_money(sum_orig), td_right_bold),
            Paragraph(fmt_money(sum_abon), td_right_success),
            Paragraph(fmt_money(sum_pend), td_right_danger),
            Paragraph("", td_center),
        ])

        w_pend = [
            doc.width * 0.16, doc.width * 0.105, doc.width * 0.115, doc.width * 0.08,
            doc.width * 0.14, doc.width * 0.135, doc.width * 0.155, doc.width * 0.11
        ]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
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
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>Sin facturas pendientes:</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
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

    # 5. Sección 2: Historial de Abonos y Pagos Recibidos
    story.append(Paragraph("2. HISTORIAL DE ABONOS Y PAGOS RECIBIDOS", section_style))
    if historial_abonos:
        ab_rows = [[
            Paragraph("Fecha / Hora", th_center),
            Paragraph("Documento", th_left),
            Paragraph("Origen", th_center),
            Paragraph("Método Pago", th_left),
            Paragraph("Cobrador", th_left),
            Paragraph("Monto Abonado", th_right),
            Paragraph("Saldo Nuevo", th_right),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            saldo_nuevo_txt = fmt_money(ab.get('Saldo_Nuevo')) if ab.get('Saldo_Nuevo') is not None else "-"
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or '-'), td_left_bold),
                Paragraph(esc(ab.get('Origen') or 'General'), td_center),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(saldo_nuevo_txt, td_right),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONOS EN REPORTE", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_center),
            Paragraph("", td_left),
            Paragraph("", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_right),
        ])

        w_ab = [
            doc.width * 0.15, doc.width * 0.15, doc.width * 0.13, doc.width * 0.15,
            doc.width * 0.14, doc.width * 0.14, doc.width * 0.14
        ]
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
    else:
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Cuentas Saldadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS SALDADAS / CANCELADAS", section_style))
        sald_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Estado", th_center),
            Paragraph("Observación", th_left),
        ]]
        sum_sald = 0.0
        for cs in cuentas_saldadas:
            m = float(cs.get('Monto_Movimiento') or 0)
            sum_sald += m
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_date(cs.get('Fecha_Vencimiento')), td_center),
                Paragraph(fmt_money(m), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
                Paragraph(esc(cs.get('Observacion') or '-'), td_left),
            ])
        sald_rows.append([
            Paragraph("TOTAL SALDADO", td_left_bold),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_saldadas)} doc.", td_center),
            Paragraph(fmt_money(sum_sald), td_right_success),
            Paragraph("", td_center),
            Paragraph("", td_left),
        ])
        w_sald = [doc.width * 0.17, doc.width * 0.11, doc.width * 0.12, doc.width * 0.15, doc.width * 0.12, doc.width * 0.33]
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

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
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 45)

    # --- HOJA 1: RESUMEN ---
    ws_res = wb.active
    ws_res.title = "Resumen"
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
        ("Saldo Pendiente Total", float(resumen.get('saldo_total') or 0)),
        ("Saldo en Facturas Pendientes", float(resumen.get('saldo_documentado') or 0)),
        ("Saldo Sin Documento (Manual/Inicial)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Total Abonado (Período/Histórico)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
    ]
    money_labels = {
        "Saldo Pendiente Total", "Saldo en Facturas Pendientes",
        "Saldo Sin Documento (Manual/Inicial)", "Monto Vencido",
        "Total Abonado (Período/Histórico)"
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
                if label in ("Saldo Pendiente Total", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label == "Total Abonado (Período/Histórico)":
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Monto Original", "Monto Abonado", "Saldo Pendiente", "Estado", "Observación"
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
        orig = float(c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=7).number_format = money_fmt
        ws_pend.cell(row=r, column=7).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: HISTORIAL DE ABONOS ---
    ws_ab = wb.create_sheet("Historial de Abonos")
    headers_ab = [
        "Fecha / Hora", "Documento", "Origen", "Método de Pago",
        "Monto Abonado", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or '-',
            ab.get('Origen') or 'General',
            ab.get('Metodo_Pago') or 'Efectivo',
            monto,
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        ws_ab.cell(row=r, column=5).number_format = money_fmt
        ws_ab.cell(row=r, column=5).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=6).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", "", sum_ab, "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=5).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=5).font = font_success
    auto_width(ws_ab)

    # --- HOJA 4: CUENTAS SALDADAS ---
    ws_sald = wb.create_sheet("Cuentas Saldadas")
    headers_sald = ["N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Monto Original", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    for cs in cuentas_saldadas:
        m = float(cs.get('Monto_Movimiento') or 0)
        sum_sald += m
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt

    ws_sald.append(["TOTAL SALDADO", "", f"{len(cuentas_saldadas)} doc.", sum_sald, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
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
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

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

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período abonos:</b> {periodo_txt}<br/>"
        f"<b>Estado crediticio:</b> {esc(resumen.get('estado_crediticio', 'N/A'))}",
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
    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'No registrado')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}", td_left),
            Paragraph(f"<b>Ruta asignada:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
        ],
        [
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
            Paragraph(f"<b>Código Cliente:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>Perfil:</b> {esc(cliente.get('perfil_cliente') or 'N/A')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.55, doc.width * 0.45])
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

    # 3. Tarjetas KPI de Resumen
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_abonado = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)

    kpi_table = Table([
        [
            Paragraph("SALDO PENDIENTE TOTAL", kpi_label_style),
            Paragraph("MONTO VENCIDO", kpi_label_style),
            Paragraph("TOTAL ABONADO", kpi_label_style),
            Paragraph("FACTURAS PENDIENTES", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(fmt_money(monto_vencido), kpi_val_danger if monto_vencido > 0 else kpi_val_success),
            Paragraph(fmt_money(total_abonado), kpi_val_success),
            Paragraph(f"{cant_pend} ({cant_venc} venc.)", kpi_val_style),
        ],
        [
            Paragraph("Saldo total a pagar", ParagraphStyle('KS', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Requiere atención" if monto_vencido > 0 else "Al día", ParagraphStyle('KS2', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph(f"{cant_abonos} abono(s) registrado(s)", ParagraphStyle('KS3', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Documentos con saldo", ParagraphStyle('KS4', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
        ]
    ], colWidths=[doc.width * 0.25] * 4)
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (3, 0), (3, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        story.append(Spacer(1, 6))
        aviso_table = Table([[Paragraph(
            f"<b>Nota de conciliación:</b> Del saldo pendiente total ({fmt_money(saldo_total)}), "
            f"{fmt_money(resumen.get('saldo_documentado', 0))} corresponden a facturas pendientes listadas abajo "
            f"y {fmt_money(saldo_sin_doc)} corresponden a saldo inicial / manual sin documento asignado.",
            ParagraphStyle('WarnNote', parent=td_left, fontSize=7.5, textColor=colors.HexColor('#92400e'))
        )]], colWidths=[doc.width])
        aviso_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fffbeb')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#f59e0b')),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(aviso_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes:
        pend_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Mora", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Saldo Pendiente", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        sum_pend = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            sum_pend += pend
            dias_mora = int(c.get('Dias_Vencido') or 0)
            mora_txt = f"{dias_mora} d" if dias_mora > 0 else "Al día"
            estado_txt = c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente'
            pend_rows.append([
                Paragraph(esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(c.get('Fecha')), td_center),
                Paragraph(fmt_date(c.get('Fecha_Vencimiento')), td_center),
                Paragraph(esc(mora_txt), td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(fmt_money(abon), td_right_success),
                Paragraph(fmt_money(pend), td_right_danger),
                Paragraph(esc(estado_txt), td_center),
            ])
        pend_rows.append([
            Paragraph("TOTAL FACTURAS PENDIENTES", td_left_bold),
            Paragraph("", td_center),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_pendientes)} doc.", td_center),
            Paragraph(fmt_money(sum_orig), td_right_bold),
            Paragraph(fmt_money(sum_abon), td_right_success),
            Paragraph(fmt_money(sum_pend), td_right_danger),
            Paragraph("", td_center),
        ])

        w_pend = [
            doc.width * 0.16, doc.width * 0.105, doc.width * 0.115, doc.width * 0.08,
            doc.width * 0.14, doc.width * 0.135, doc.width * 0.155, doc.width * 0.11
        ]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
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
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>Sin facturas pendientes:</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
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

    # 5. Sección 2: Historial de Abonos y Pagos Recibidos
    story.append(Paragraph("2. HISTORIAL DE ABONOS Y PAGOS RECIBIDOS", section_style))
    if historial_abonos:
        ab_rows = [[
            Paragraph("Fecha / Hora", th_center),
            Paragraph("Documento", th_left),
            Paragraph("Origen", th_center),
            Paragraph("Método Pago", th_left),
            Paragraph("Cobrador", th_left),
            Paragraph("Monto Abonado", th_right),
            Paragraph("Saldo Nuevo", th_right),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            saldo_nuevo_txt = fmt_money(ab.get('Saldo_Nuevo')) if ab.get('Saldo_Nuevo') is not None else "-"
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or '-'), td_left_bold),
                Paragraph(esc(ab.get('Origen') or 'General'), td_center),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(saldo_nuevo_txt, td_right),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONOS EN REPORTE", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_center),
            Paragraph("", td_left),
            Paragraph("", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_right),
        ])

        w_ab = [
            doc.width * 0.15, doc.width * 0.15, doc.width * 0.13, doc.width * 0.15,
            doc.width * 0.14, doc.width * 0.14, doc.width * 0.14
        ]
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
    else:
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Cuentas Saldadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS SALDADAS / CANCELADAS", section_style))
        sald_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Estado", th_center),
            Paragraph("Observación", th_left),
        ]]
        sum_sald = 0.0
        for cs in cuentas_saldadas:
            m = float(cs.get('Monto_Movimiento') or 0)
            sum_sald += m
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_date(cs.get('Fecha_Vencimiento')), td_center),
                Paragraph(fmt_money(m), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
                Paragraph(esc(cs.get('Observacion') or '-'), td_left),
            ])
        sald_rows.append([
            Paragraph("TOTAL SALDADO", td_left_bold),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_saldadas)} doc.", td_center),
            Paragraph(fmt_money(sum_sald), td_right_success),
            Paragraph("", td_center),
            Paragraph("", td_left),
        ])
        w_sald = [doc.width * 0.17, doc.width * 0.11, doc.width * 0.12, doc.width * 0.15, doc.width * 0.12, doc.width * 0.33]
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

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
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 45)

    # --- HOJA 1: RESUMEN ---
    ws_res = wb.active
    ws_res.title = "Resumen"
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
        ("Saldo Pendiente Total", float(resumen.get('saldo_total') or 0)),
        ("Saldo en Facturas Pendientes", float(resumen.get('saldo_documentado') or 0)),
        ("Saldo Sin Documento (Manual/Inicial)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Total Abonado (Período/Histórico)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
    ]
    money_labels = {
        "Saldo Pendiente Total", "Saldo en Facturas Pendientes",
        "Saldo Sin Documento (Manual/Inicial)", "Monto Vencido",
        "Total Abonado (Período/Histórico)"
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
                if label in ("Saldo Pendiente Total", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label == "Total Abonado (Período/Histórico)":
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Monto Original", "Monto Abonado", "Saldo Pendiente", "Estado", "Observación"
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
        orig = float(c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=7).number_format = money_fmt
        ws_pend.cell(row=r, column=7).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: HISTORIAL DE ABONOS ---
    ws_ab = wb.create_sheet("Historial de Abonos")
    headers_ab = [
        "Fecha / Hora", "Documento", "Origen", "Método de Pago",
        "Monto Abonado", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or '-',
            ab.get('Origen') or 'General',
            ab.get('Metodo_Pago') or 'Efectivo',
            monto,
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        ws_ab.cell(row=r, column=5).number_format = money_fmt
        ws_ab.cell(row=r, column=5).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=6).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", "", sum_ab, "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=5).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=5).font = font_success
    auto_width(ws_ab)

    # --- HOJA 4: CUENTAS SALDADAS ---
    ws_sald = wb.create_sheet("Cuentas Saldadas")
    headers_sald = ["N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Monto Original", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    for cs in cuentas_saldadas:
        m = float(cs.get('Monto_Movimiento') or 0)
        sum_sald += m
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt

    ws_sald.append(["TOTAL SALDADO", "", f"{len(cuentas_saldadas)} doc.", sum_sald, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response



def exportar_pdf_competencia_vendedores(context, nombre_archivo):
    """Exportar el Reporte de Competencia y Rendimiento de Vendedores en PDF profesional apaisado con Logo y diseño ejecutivo"""
    import os
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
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
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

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

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período abonos:</b> {periodo_txt}<br/>"
        f"<b>Estado crediticio:</b> {esc(resumen.get('estado_crediticio', 'N/A'))}",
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
    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'No registrado')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}", td_left),
            Paragraph(f"<b>Ruta asignada:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
        ],
        [
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
            Paragraph(f"<b>Código Cliente:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>Perfil:</b> {esc(cliente.get('perfil_cliente') or 'N/A')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.55, doc.width * 0.45])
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

    # 3. Tarjetas KPI de Resumen
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_abonado = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)

    kpi_table = Table([
        [
            Paragraph("SALDO PENDIENTE TOTAL", kpi_label_style),
            Paragraph("MONTO VENCIDO", kpi_label_style),
            Paragraph("TOTAL ABONADO", kpi_label_style),
            Paragraph("FACTURAS PENDIENTES", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(fmt_money(monto_vencido), kpi_val_danger if monto_vencido > 0 else kpi_val_success),
            Paragraph(fmt_money(total_abonado), kpi_val_success),
            Paragraph(f"{cant_pend} ({cant_venc} venc.)", kpi_val_style),
        ],
        [
            Paragraph("Saldo total a pagar", ParagraphStyle('KS', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Requiere atención" if monto_vencido > 0 else "Al día", ParagraphStyle('KS2', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph(f"{cant_abonos} abono(s) registrado(s)", ParagraphStyle('KS3', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Documentos con saldo", ParagraphStyle('KS4', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
        ]
    ], colWidths=[doc.width * 0.25] * 4)
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (3, 0), (3, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        story.append(Spacer(1, 6))
        aviso_table = Table([[Paragraph(
            f"<b>Nota de conciliación:</b> Del saldo pendiente total ({fmt_money(saldo_total)}), "
            f"{fmt_money(resumen.get('saldo_documentado', 0))} corresponden a facturas pendientes listadas abajo "
            f"y {fmt_money(saldo_sin_doc)} corresponden a saldo inicial / manual sin documento asignado.",
            ParagraphStyle('WarnNote', parent=td_left, fontSize=7.5, textColor=colors.HexColor('#92400e'))
        )]], colWidths=[doc.width])
        aviso_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fffbeb')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#f59e0b')),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(aviso_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes:
        pend_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Mora", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Saldo Pendiente", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        sum_pend = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            sum_pend += pend
            dias_mora = int(c.get('Dias_Vencido') or 0)
            mora_txt = f"{dias_mora} d" if dias_mora > 0 else "Al día"
            estado_txt = c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente'
            pend_rows.append([
                Paragraph(esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(c.get('Fecha')), td_center),
                Paragraph(fmt_date(c.get('Fecha_Vencimiento')), td_center),
                Paragraph(esc(mora_txt), td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(fmt_money(abon), td_right_success),
                Paragraph(fmt_money(pend), td_right_danger),
                Paragraph(esc(estado_txt), td_center),
            ])
        pend_rows.append([
            Paragraph("TOTAL FACTURAS PENDIENTES", td_left_bold),
            Paragraph("", td_center),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_pendientes)} doc.", td_center),
            Paragraph(fmt_money(sum_orig), td_right_bold),
            Paragraph(fmt_money(sum_abon), td_right_success),
            Paragraph(fmt_money(sum_pend), td_right_danger),
            Paragraph("", td_center),
        ])

        w_pend = [
            doc.width * 0.16, doc.width * 0.105, doc.width * 0.115, doc.width * 0.08,
            doc.width * 0.14, doc.width * 0.135, doc.width * 0.155, doc.width * 0.11
        ]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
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
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>Sin facturas pendientes:</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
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

    # 5. Sección 2: Historial de Abonos y Pagos Recibidos
    story.append(Paragraph("2. HISTORIAL DE ABONOS Y PAGOS RECIBIDOS", section_style))
    if historial_abonos:
        ab_rows = [[
            Paragraph("Fecha / Hora", th_center),
            Paragraph("Documento", th_left),
            Paragraph("Origen", th_center),
            Paragraph("Método Pago", th_left),
            Paragraph("Cobrador", th_left),
            Paragraph("Monto Abonado", th_right),
            Paragraph("Saldo Nuevo", th_right),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            saldo_nuevo_txt = fmt_money(ab.get('Saldo_Nuevo')) if ab.get('Saldo_Nuevo') is not None else "-"
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or '-'), td_left_bold),
                Paragraph(esc(ab.get('Origen') or 'General'), td_center),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(saldo_nuevo_txt, td_right),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONOS EN REPORTE", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_center),
            Paragraph("", td_left),
            Paragraph("", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_right),
        ])

        w_ab = [
            doc.width * 0.15, doc.width * 0.15, doc.width * 0.13, doc.width * 0.15,
            doc.width * 0.14, doc.width * 0.14, doc.width * 0.14
        ]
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
    else:
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Cuentas Saldadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS SALDADAS / CANCELADAS", section_style))
        sald_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Estado", th_center),
            Paragraph("Observación", th_left),
        ]]
        sum_sald = 0.0
        for cs in cuentas_saldadas:
            m = float(cs.get('Monto_Movimiento') or 0)
            sum_sald += m
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_date(cs.get('Fecha_Vencimiento')), td_center),
                Paragraph(fmt_money(m), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
                Paragraph(esc(cs.get('Observacion') or '-'), td_left),
            ])
        sald_rows.append([
            Paragraph("TOTAL SALDADO", td_left_bold),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_saldadas)} doc.", td_center),
            Paragraph(fmt_money(sum_sald), td_right_success),
            Paragraph("", td_center),
            Paragraph("", td_left),
        ])
        w_sald = [doc.width * 0.17, doc.width * 0.11, doc.width * 0.12, doc.width * 0.15, doc.width * 0.12, doc.width * 0.33]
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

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
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 45)

    # --- HOJA 1: RESUMEN ---
    ws_res = wb.active
    ws_res.title = "Resumen"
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
        ("Saldo Pendiente Total", float(resumen.get('saldo_total') or 0)),
        ("Saldo en Facturas Pendientes", float(resumen.get('saldo_documentado') or 0)),
        ("Saldo Sin Documento (Manual/Inicial)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Total Abonado (Período/Histórico)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
    ]
    money_labels = {
        "Saldo Pendiente Total", "Saldo en Facturas Pendientes",
        "Saldo Sin Documento (Manual/Inicial)", "Monto Vencido",
        "Total Abonado (Período/Histórico)"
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
                if label in ("Saldo Pendiente Total", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label == "Total Abonado (Período/Histórico)":
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Monto Original", "Monto Abonado", "Saldo Pendiente", "Estado", "Observación"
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
        orig = float(c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=7).number_format = money_fmt
        ws_pend.cell(row=r, column=7).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: HISTORIAL DE ABONOS ---
    ws_ab = wb.create_sheet("Historial de Abonos")
    headers_ab = [
        "Fecha / Hora", "Documento", "Origen", "Método de Pago",
        "Monto Abonado", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or '-',
            ab.get('Origen') or 'General',
            ab.get('Metodo_Pago') or 'Efectivo',
            monto,
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        ws_ab.cell(row=r, column=5).number_format = money_fmt
        ws_ab.cell(row=r, column=5).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=6).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", "", sum_ab, "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=5).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=5).font = font_success
    auto_width(ws_ab)

    # --- HOJA 4: CUENTAS SALDADAS ---
    ws_sald = wb.create_sheet("Cuentas Saldadas")
    headers_sald = ["N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Monto Original", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    for cs in cuentas_saldadas:
        m = float(cs.get('Monto_Movimiento') or 0)
        sum_sald += m
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt

    ws_sald.append(["TOTAL SALDADO", "", f"{len(cuentas_saldadas)} doc.", sum_sald, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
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
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    incluir_saldadas = context.get('incluir_saldadas', False)
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')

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

    right_block = Paragraph(
        f"<font size='13' color='#2c5e2e'><b>ESTADO DE CUENTA</b></font><br/>"
        f"<b>Fecha de emisión:</b> {esc(fecha_emision)}<br/>"
        f"<b>Período abonos:</b> {periodo_txt}<br/>"
        f"<b>Estado crediticio:</b> {esc(resumen.get('estado_crediticio', 'N/A'))}",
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
    story.append(header_table)
    story.append(Spacer(1, 10))

    # 2. Datos del Cliente
    cliente_info_data = [
        [
            Paragraph(f"<b>Cliente:</b> {esc(cliente.get('Nombre', 'N/A'))}", td_left),
            Paragraph(f"<b>RUC / Cédula:</b> {esc(cliente.get('RUC_CEDULA') or 'No registrado')}", td_left),
        ],
        [
            Paragraph(f"<b>Teléfono:</b> {esc(cliente.get('Telefono') or 'No registrado')}", td_left),
            Paragraph(f"<b>Ruta asignada:</b> {esc(cliente.get('Nombre_Ruta') or 'Sin ruta')}", td_left),
        ],
        [
            Paragraph(f"<b>Dirección:</b> {esc(cliente.get('Direccion') or 'No registrada')}", td_left),
            Paragraph(f"<b>Código Cliente:</b> #{esc(cliente.get('ID_Cliente', ''))}  |  <b>Perfil:</b> {esc(cliente.get('perfil_cliente') or 'N/A')}", td_left),
        ]
    ]
    t_cliente = Table(cliente_info_data, colWidths=[doc.width * 0.55, doc.width * 0.45])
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

    # 3. Tarjetas KPI de Resumen
    saldo_total = float(resumen.get('saldo_total') or 0)
    monto_vencido = float(resumen.get('monto_vencido') or 0)
    total_abonado = float(resumen.get('total_abonos_monto') or 0)
    cant_pend = int(resumen.get('total_facturas_pendientes') or 0)
    cant_venc = int(resumen.get('facturas_vencidas') or 0)
    cant_abonos = int(resumen.get('total_abonos_count') or 0)

    kpi_table = Table([
        [
            Paragraph("SALDO PENDIENTE TOTAL", kpi_label_style),
            Paragraph("MONTO VENCIDO", kpi_label_style),
            Paragraph("TOTAL ABONADO", kpi_label_style),
            Paragraph("FACTURAS PENDIENTES", kpi_label_style),
        ],
        [
            Paragraph(fmt_money(saldo_total), kpi_val_danger if saldo_total > 0 else kpi_val_success),
            Paragraph(fmt_money(monto_vencido), kpi_val_danger if monto_vencido > 0 else kpi_val_success),
            Paragraph(fmt_money(total_abonado), kpi_val_success),
            Paragraph(f"{cant_pend} ({cant_venc} venc.)", kpi_val_style),
        ],
        [
            Paragraph("Saldo total a pagar", ParagraphStyle('KS', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Requiere atención" if monto_vencido > 0 else "Al día", ParagraphStyle('KS2', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph(f"{cant_abonos} abono(s) registrado(s)", ParagraphStyle('KS3', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
            Paragraph("Documentos con saldo", ParagraphStyle('KS4', parent=kpi_label_style, fontName='Helvetica', fontSize=6.5)),
        ]
    ], colWidths=[doc.width * 0.25] * 4)
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BOX', (0, 0), (0, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (1, 0), (1, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (2, 0), (2, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BOX', (3, 0), (3, -1), 0.8, colors.HexColor('#cbd5e1')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)

    saldo_sin_doc = float(resumen.get('saldo_sin_documento') or 0)
    if saldo_sin_doc > 0.01:
        story.append(Spacer(1, 6))
        aviso_table = Table([[Paragraph(
            f"<b>Nota de conciliación:</b> Del saldo pendiente total ({fmt_money(saldo_total)}), "
            f"{fmt_money(resumen.get('saldo_documentado', 0))} corresponden a facturas pendientes listadas abajo "
            f"y {fmt_money(saldo_sin_doc)} corresponden a saldo inicial / manual sin documento asignado.",
            ParagraphStyle('WarnNote', parent=td_left, fontSize=7.5, textColor=colors.HexColor('#92400e'))
        )]], colWidths=[doc.width])
        aviso_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fffbeb')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#f59e0b')),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(aviso_table)

    # 4. Sección 1: Facturas Pendientes de Pago
    story.append(Paragraph("1. FACTURAS PENDIENTES DE PAGO", section_style))
    if cuentas_pendientes:
        pend_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Mora", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Abonado", th_right),
            Paragraph("Saldo Pendiente", th_right),
            Paragraph("Estado", th_center),
        ]]
        sum_orig = 0.0
        sum_abon = 0.0
        sum_pend = 0.0
        for c in cuentas_pendientes:
            orig = float(c.get('Monto_Movimiento') or 0)
            pend = float(c.get('Saldo_Pendiente') or 0)
            abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
            sum_orig += orig
            sum_abon += abon
            sum_pend += pend
            dias_mora = int(c.get('Dias_Vencido') or 0)
            mora_txt = f"{dias_mora} d" if dias_mora > 0 else "Al día"
            estado_txt = c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente'
            pend_rows.append([
                Paragraph(esc(c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(c.get('Fecha')), td_center),
                Paragraph(fmt_date(c.get('Fecha_Vencimiento')), td_center),
                Paragraph(esc(mora_txt), td_center),
                Paragraph(fmt_money(orig), td_right),
                Paragraph(fmt_money(abon), td_right_success),
                Paragraph(fmt_money(pend), td_right_danger),
                Paragraph(esc(estado_txt), td_center),
            ])
        pend_rows.append([
            Paragraph("TOTAL FACTURAS PENDIENTES", td_left_bold),
            Paragraph("", td_center),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_pendientes)} doc.", td_center),
            Paragraph(fmt_money(sum_orig), td_right_bold),
            Paragraph(fmt_money(sum_abon), td_right_success),
            Paragraph(fmt_money(sum_pend), td_right_danger),
            Paragraph("", td_center),
        ])

        w_pend = [
            doc.width * 0.16, doc.width * 0.105, doc.width * 0.115, doc.width * 0.08,
            doc.width * 0.14, doc.width * 0.135, doc.width * 0.155, doc.width * 0.11
        ]
        t_pend = Table(pend_rows, colWidths=w_pend, repeatRows=1)
        t_pend.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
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
        story.append(t_pend)
    else:
        ok_box = Table([[Paragraph(
            "<b>Sin facturas pendientes:</b> Este cliente no registra facturas con saldo pendiente a la fecha.",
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

    # 5. Sección 2: Historial de Abonos y Pagos Recibidos
    story.append(Paragraph("2. HISTORIAL DE ABONOS Y PAGOS RECIBIDOS", section_style))
    if historial_abonos:
        ab_rows = [[
            Paragraph("Fecha / Hora", th_center),
            Paragraph("Documento", th_left),
            Paragraph("Origen", th_center),
            Paragraph("Método Pago", th_left),
            Paragraph("Cobrador", th_left),
            Paragraph("Monto Abonado", th_right),
            Paragraph("Saldo Nuevo", th_right),
        ]]
        sum_abonos = 0.0
        for ab in historial_abonos:
            monto = float(ab.get('Monto_Aplicado') or 0)
            sum_abonos += monto
            saldo_nuevo_txt = fmt_money(ab.get('Saldo_Nuevo')) if ab.get('Saldo_Nuevo') is not None else "-"
            ab_rows.append([
                Paragraph(fmt_date(ab.get('Fecha'), with_time=True), td_center),
                Paragraph(esc(ab.get('Documento') or '-'), td_left_bold),
                Paragraph(esc(ab.get('Origen') or 'General'), td_center),
                Paragraph(esc(ab.get('Metodo_Pago') or 'Efectivo'), td_left),
                Paragraph(esc(ab.get('Vendedor') or 'Sistema'), td_left),
                Paragraph(fmt_money(monto), td_right_success),
                Paragraph(saldo_nuevo_txt, td_right),
            ])
        ab_rows.append([
            Paragraph("TOTAL ABONOS EN REPORTE", td_left_bold),
            Paragraph(f"{len(historial_abonos)} pago(s)", td_left),
            Paragraph("", td_center),
            Paragraph("", td_left),
            Paragraph("", td_left),
            Paragraph(fmt_money(sum_abonos), td_right_success),
            Paragraph("", td_right),
        ])

        w_ab = [
            doc.width * 0.15, doc.width * 0.15, doc.width * 0.13, doc.width * 0.15,
            doc.width * 0.14, doc.width * 0.14, doc.width * 0.14
        ]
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
    else:
        story.append(Paragraph("No se registran abonos o pagos en el período consultado.", nota_style))

    # 6. Sección 3 (Opcional): Historial de Cuentas Saldadas
    if incluir_saldadas and cuentas_saldadas:
        story.append(Paragraph("3. HISTORIAL DE FACTURAS SALDADAS / CANCELADAS", section_style))
        sald_rows = [[
            Paragraph("N° Documento", th_left),
            Paragraph("Emisión", th_center),
            Paragraph("Vencimiento", th_center),
            Paragraph("Monto Original", th_right),
            Paragraph("Estado", th_center),
            Paragraph("Observación", th_left),
        ]]
        sum_sald = 0.0
        for cs in cuentas_saldadas:
            m = float(cs.get('Monto_Movimiento') or 0)
            sum_sald += m
            sald_rows.append([
                Paragraph(esc(cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}"), td_left_bold),
                Paragraph(fmt_date(cs.get('Fecha')), td_center),
                Paragraph(fmt_date(cs.get('Fecha_Vencimiento')), td_center),
                Paragraph(fmt_money(m), td_right_success),
                Paragraph(esc(cs.get('Estado') or 'Pagada'), td_center),
                Paragraph(esc(cs.get('Observacion') or '-'), td_left),
            ])
        sald_rows.append([
            Paragraph("TOTAL SALDADO", td_left_bold),
            Paragraph("", td_center),
            Paragraph(f"{len(cuentas_saldadas)} doc.", td_center),
            Paragraph(fmt_money(sum_sald), td_right_success),
            Paragraph("", td_center),
            Paragraph("", td_left),
        ])
        w_sald = [doc.width * 0.17, doc.width * 0.11, doc.width * 0.12, doc.width * 0.15, doc.width * 0.12, doc.width * 0.33]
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
    cuentas_saldadas = context.get('cuentas_saldadas') or []
    fecha_emision = context.get('fecha_emision') or datetime.now().strftime('%d/%m/%Y %H:%M')
    fecha_inicio = context.get('fecha_inicio') or ''
    fecha_fin = context.get('fecha_fin') or ''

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
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 45)

    # --- HOJA 1: RESUMEN ---
    ws_res = wb.active
    ws_res.title = "Resumen"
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
        ("Saldo Pendiente Total", float(resumen.get('saldo_total') or 0)),
        ("Saldo en Facturas Pendientes", float(resumen.get('saldo_documentado') or 0)),
        ("Saldo Sin Documento (Manual/Inicial)", float(resumen.get('saldo_sin_documento') or 0)),
        ("Monto Vencido", float(resumen.get('monto_vencido') or 0)),
        ("Facturas Pendientes", int(resumen.get('total_facturas_pendientes') or 0)),
        ("Facturas Vencidas", int(resumen.get('facturas_vencidas') or 0)),
        ("Total Abonado (Período/Histórico)", float(resumen.get('total_abonos_monto') or 0)),
        ("Cantidad de Abonos Registrados", int(resumen.get('total_abonos_count') or 0)),
    ]
    money_labels = {
        "Saldo Pendiente Total", "Saldo en Facturas Pendientes",
        "Saldo Sin Documento (Manual/Inicial)", "Monto Vencido",
        "Total Abonado (Período/Histórico)"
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
                if label in ("Saldo Pendiente Total", "Monto Vencido") and float(val or 0) > 0:
                    c2.font = font_danger
                elif label == "Total Abonado (Período/Histórico)":
                    c2.font = font_success
        row_idx += 1
    auto_width(ws_res)

    # --- HOJA 2: FACTURAS PENDIENTES ---
    ws_pend = wb.create_sheet("Facturas Pendientes")
    headers_pend = [
        "N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Días Mora",
        "Monto Original", "Monto Abonado", "Saldo Pendiente", "Estado", "Observación"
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
        orig = float(c.get('Monto_Movimiento') or 0)
        pend = float(c.get('Saldo_Pendiente') or 0)
        abon = float(c.get('Monto_Abonado') if c.get('Monto_Abonado') is not None else max(0.0, orig - pend))
        sum_orig += orig
        sum_abon += abon
        sum_pend += pend
        ws_pend.append([
            c.get('Num_Documento') or f"CXC-{c.get('ID_Movimiento', '')}",
            fmt_date(c.get('Fecha')),
            fmt_date(c.get('Fecha_Vencimiento')),
            int(c.get('Dias_Vencido') or 0),
            orig,
            abon,
            pend,
            c.get('Estado_Efectivo') or c.get('Estado') or 'Pendiente',
            c.get('Observacion') or ''
        ])
        r = ws_pend.max_row
        for col_i in range(1, len(headers_pend) + 1):
            ws_pend.cell(row=r, column=col_i).border = thin_border
        ws_pend.cell(row=r, column=5).number_format = money_fmt
        ws_pend.cell(row=r, column=6).number_format = money_fmt
        ws_pend.cell(row=r, column=7).number_format = money_fmt
        ws_pend.cell(row=r, column=7).font = font_danger

    ws_pend.append(["TOTALES", "", "", len(cuentas_pendientes), sum_orig, sum_abon, sum_pend, "", ""])
    r_tot = ws_pend.max_row
    for col_i in range(1, len(headers_pend) + 1):
        cell = ws_pend.cell(row=r_tot, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_pend.cell(row=r_tot, column=5).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=6).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).number_format = money_fmt
    ws_pend.cell(row=r_tot, column=7).font = font_danger
    auto_width(ws_pend)

    # --- HOJA 3: HISTORIAL DE ABONOS ---
    ws_ab = wb.create_sheet("Historial de Abonos")
    headers_ab = [
        "Fecha / Hora", "Documento", "Origen", "Método de Pago",
        "Monto Abonado", "Saldo Anterior", "Saldo Nuevo", "Cobrador", "Ruta / Referencia"
    ]
    ws_ab.append(headers_ab)
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=1, column=col_i)
        cell.fill = primary_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_ab = 0.0
    for ab in historial_abonos:
        monto = float(ab.get('Monto_Aplicado') or 0)
        sum_ab += monto
        s_ant = float(ab['Saldo_Anterior']) if ab.get('Saldo_Anterior') is not None else None
        s_nvo = float(ab['Saldo_Nuevo']) if ab.get('Saldo_Nuevo') is not None else None
        ref = ab.get('Ruta') or ab.get('Referencia') or ''
        ws_ab.append([
            fmt_date(ab.get('Fecha'), with_time=True),
            ab.get('Documento') or '-',
            ab.get('Origen') or 'General',
            ab.get('Metodo_Pago') or 'Efectivo',
            monto,
            s_ant,
            s_nvo,
            ab.get('Vendedor') or 'Sistema',
            ref
        ])
        r = ws_ab.max_row
        for col_i in range(1, len(headers_ab) + 1):
            ws_ab.cell(row=r, column=col_i).border = thin_border
        ws_ab.cell(row=r, column=5).number_format = money_fmt
        ws_ab.cell(row=r, column=5).font = font_success
        if s_ant is not None:
            ws_ab.cell(row=r, column=6).number_format = money_fmt
        if s_nvo is not None:
            ws_ab.cell(row=r, column=7).number_format = money_fmt

    ws_ab.append(["TOTAL ABONOS", f"{len(historial_abonos)} pago(s)", "", "", sum_ab, "", "", "", ""])
    r_tot_ab = ws_ab.max_row
    for col_i in range(1, len(headers_ab) + 1):
        cell = ws_ab.cell(row=r_tot_ab, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_ab.cell(row=r_tot_ab, column=5).number_format = money_fmt
    ws_ab.cell(row=r_tot_ab, column=5).font = font_success
    auto_width(ws_ab)

    # --- HOJA 4: CUENTAS SALDADAS ---
    ws_sald = wb.create_sheet("Cuentas Saldadas")
    headers_sald = ["N° Documento", "Fecha Emisión", "Fecha Vencimiento", "Monto Original", "Estado", "Observación"]
    ws_sald.append(headers_sald)
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=1, column=col_i)
        cell.fill = dark_fill
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sum_sald = 0.0
    for cs in cuentas_saldadas:
        m = float(cs.get('Monto_Movimiento') or 0)
        sum_sald += m
        ws_sald.append([
            cs.get('Num_Documento') or f"CXC-{cs.get('ID_Movimiento', '')}",
            fmt_date(cs.get('Fecha')),
            fmt_date(cs.get('Fecha_Vencimiento')),
            m,
            cs.get('Estado') or 'Pagada',
            cs.get('Observacion') or ''
        ])
        r = ws_sald.max_row
        for col_i in range(1, len(headers_sald) + 1):
            ws_sald.cell(row=r, column=col_i).border = thin_border
        ws_sald.cell(row=r, column=4).number_format = money_fmt

    ws_sald.append(["TOTAL SALDADO", "", f"{len(cuentas_saldadas)} doc.", sum_sald, "", ""])
    r_tot_s = ws_sald.max_row
    for col_i in range(1, len(headers_sald) + 1):
        cell = ws_sald.cell(row=r_tot_s, column=col_i)
        cell.fill = total_fill
        cell.font = font_bold
        cell.border = thin_border
    ws_sald.cell(row=r_tot_s, column=4).number_format = money_fmt
    auto_width(ws_sald)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={nombre_archivo}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response


