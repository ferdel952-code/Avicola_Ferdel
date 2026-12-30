from flask import render_template, redirect, url_for, request, flash, jsonify, session, current_app
from datetime import date, datetime, timedelta
import logging
import json
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from helpers.export import exportar_csv, exportar_json, exportar_excel, exportar_pdf
from . import admin_bp
from .utils import get_empresa_id
import functools

logger = logging.getLogger(__name__)

# ============================================
# HELPERS DE PARÁMETROS PARA REPORTES
# ============================================

def _validar_fecha(fecha_str, default_str):
    """Valida formato YYYY-MM-DD y retorna default_str si la entrada es malformada."""
    if not fecha_str:
        return default_str
    valor = str(fecha_str).strip()
    try:
        datetime.strptime(valor, '%Y-%m-%d')
        return valor
    except (ValueError, TypeError):
        return default_str

def get_date_filters(default_monthly=True):
    """Retorna fecha_inicio y fecha_fin desde request.args con valores por defecto validados"""
    now = datetime.now()
    today_str = now.strftime('%Y-%m-%d')
    start_default = now.strftime('%Y-%m-01') if default_monthly else today_str
    
    fecha_inicio = _validar_fecha(request.args.get('fecha_inicio'), start_default)
    fecha_fin = _validar_fecha(request.args.get('fecha_fin'), today_str)
    return fecha_inicio, fecha_fin

def get_corte_filter():
    """Retorna fecha_corte desde request.args con valor por defecto validado"""
    today_str = datetime.now().strftime('%Y-%m-%d')
    return _validar_fecha(request.args.get('fecha_corte'), today_str)

def get_period_date_range(default_period='mes'):
    """Retorna fecha_inicio, fecha_fin y periodo según los filtros rápidos o personalizados"""
    today = datetime.now()
    today_str = today.strftime('%Y-%m-%d')
    month_start_str = today.strftime('%Y-%m-01')
    
    periodo = (request.args.get('periodo') or '').strip()
    fecha_inicio_raw = (request.args.get('fecha_inicio') or '').strip()
    fecha_fin_raw = (request.args.get('fecha_fin') or '').strip()
    
    # Si se especificaron fechas explícitas (desde el formulario o URL) y el período es personalizado o vacío
    if fecha_inicio_raw and fecha_fin_raw and (not periodo or periodo == 'personalizado'):
        return _validar_fecha(fecha_inicio_raw, month_start_str), _validar_fecha(fecha_fin_raw, today_str), 'personalizado'
    
    # Si no se pasó período, verificar si hay fechas o usar el default
    if not periodo:
        if fecha_inicio_raw and fecha_fin_raw:
            return _validar_fecha(fecha_inicio_raw, month_start_str), _validar_fecha(fecha_fin_raw, today_str), 'personalizado'
        periodo = default_period
        
    if periodo in ['dia', 'hoy']:
        fecha_inicio = today_str
        fecha_fin = today_str
        periodo = 'dia'
    elif periodo == 'ayer':
        ayer = today - timedelta(days=1)
        fecha_inicio = ayer.strftime('%Y-%m-%d')
        fecha_fin = ayer.strftime('%Y-%m-%d')
        periodo = 'ayer'
    elif periodo == 'semana':
        fecha_inicio = (today - timedelta(days=6)).strftime('%Y-%m-%d')
        fecha_fin = today_str
    elif periodo == 'mes':
        fecha_inicio = month_start_str
        fecha_fin = today_str
    elif periodo in ['mes_anterior', 'mes_pasado']:
        primer_dia_mes_actual = today.replace(day=1)
        ultimo_dia_mes_anterior = primer_dia_mes_actual - timedelta(days=1)
        primer_dia_mes_anterior = ultimo_dia_mes_anterior.replace(day=1)
        fecha_inicio = primer_dia_mes_anterior.strftime('%Y-%m-%d')
        fecha_fin = ultimo_dia_mes_anterior.strftime('%Y-%m-%d')
        periodo = 'mes_anterior'
    elif periodo in ['ano', 'anual']:
        fecha_inicio = today.strftime('%Y-01-01')
        fecha_fin = today_str
    elif periodo == 'todo':
        fecha_inicio = '2020-01-01'
        fecha_fin = today_str
    else:
        fecha_inicio = _validar_fecha(fecha_inicio_raw, month_start_str)
        fecha_fin = _validar_fecha(fecha_fin_raw, today_str)
        periodo = 'personalizado'
        
    return fecha_inicio, fecha_fin, periodo

# ============================================
# DECORADOR DE CONTROL Y EXPORTACIÓN DE REPORTES
# ============================================

def report_handler(filename):
    """
    Decorador para centralizar la exportación CSV/JSON y el control de errores.
    Espera que la función retorne una tupla: (datos_exportar, template_name, context_dict)
    """
    def decorator(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            try:
                result = f(*args, **kwargs)
                if isinstance(result, tuple) and len(result) == 3:
                    datos, template_name, context = result
                    formato = request.args.get('formato', 'html')
                    
                    if formato in ['csv', 'json', 'excel', 'pdf']:
                        if formato == 'csv':
                            return exportar_csv(datos, filename)
                        elif formato == 'json':
                            return exportar_json(datos, filename)
                        elif formato == 'excel':
                            return exportar_excel(datos, filename)
                        elif formato == 'pdf':
                            if filename == 'reporte_diario':
                                from helpers.export import exportar_pdf_diario
                                return exportar_pdf_diario(context, filename)
                            elif filename == 'reporte_competencia_vendedores':
                                from helpers.export import exportar_pdf_competencia_vendedores
                                return exportar_pdf_competencia_vendedores(context, filename)
                            return exportar_pdf(datos, filename)
                    if 'now' not in context:
                        context['now'] = datetime.now()
                        
                    return render_template(template_name, **context)
                return result
            except Exception as e:
                logger.exception("Error al generar reporte '%s': %s", filename, e)
                flash(f"Error al generar reporte: {e}", "danger")
                return redirect(url_for('admin.reportes'))
        return wrapper
    return decorator

@admin_bp.route('/admin/reportes')
@admin_required
def reportes():
    """Panel principal de reportes ejecutivos"""
    return render_template('admin/reportes/reportes.html',
                            now=datetime.now())

@admin_bp.route('/admin/reporte/ventas')
@admin_required
@report_handler('reporte_ventas')
def reporte_ventas():
    """Reporte de ventas con filtros (incluye facturación normal y de ruta)"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=False)
    tipo_venta = request.args.get('tipo_venta', 'todos')
    vendedor_id = request.args.get('vendedor_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Query principal de ventas (UNION de facturación normal + facturación ruta, netas de descuento)
        query = """
            SELECT 
                Fecha,
                Tipo_Venta,
                Vendedor,
                Cliente,
                Factura_Numero,
                Items,
                Cantidad_Total,
                Total_Venta,
                Origen
            FROM (
                -- FACTURACIÓN NORMAL
                SELECT 
                    DATE(fac.Fecha_Creacion) AS Fecha,
                    CASE 
                        WHEN fac.Credito_Contado = 0 THEN 'CONTADO' 
                        WHEN fac.Credito_Contado = 1 THEN 'CREDITO'
                        ELSE 'NO DEFINIDO'
                    END AS Tipo_Venta,
                    u.NombreUsuario AS Vendedor,
                    c.Nombre AS Cliente,
                    CAST(fac.ID_Factura AS CHAR) AS Factura_Numero,
                    COUNT(df.ID_Detalle) AS Items,
                    SUM(df.Cantidad) AS Cantidad_Total,
                    GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Total_Venta,
                    'NORMAL' AS Origen
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                INNER JOIN clientes c ON fac.IDCliente = c.ID_Cliente
                INNER JOIN usuarios u ON fac.ID_Usuario_Creacion = u.ID_Usuario
                WHERE fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, fac.Fecha_Creacion, fac.Credito_Contado, fac.Descuento, u.NombreUsuario, c.Nombre
                
                UNION ALL
                
                -- FACTURACIÓN DE RUTA
                SELECT 
                    DATE(fr.Fecha_Creacion) AS Fecha,
                    CASE 
                        WHEN fr.Credito_Contado = 1 THEN 'CONTADO' 
                        WHEN fr.Credito_Contado = 2 THEN 'CREDITO'
                        ELSE 'NO DEFINIDO'
                    END AS Tipo_Venta,
                    u.NombreUsuario AS Vendedor,
                    c.Nombre AS Cliente,
                    CONCAT('R-', fr.ID_FacturaRuta) AS Factura_Numero,
                    COUNT(dfr.ID_DetalleRuta) AS Items,
                    SUM(dfr.Cantidad) AS Cantidad_Total,
                    GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Total_Venta,
                    'RUTA' AS Origen
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, fr.Credito_Contado, fr.Descuento, u.NombreUsuario, c.Nombre
            ) AS todas_ventas
            WHERE 1=1
        """
        
        params = [fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin, id_empresa]
        
        # Filtro por tipo de venta
        if tipo_venta != 'todos':
            query += " AND Tipo_Venta = %s"
            params.append(tipo_venta.upper())
        
        # Filtro por vendedor
        if vendedor_id:
            query += " AND Vendedor IN (SELECT NombreUsuario FROM usuarios WHERE ID_Usuario = %s AND ID_Empresa = %s)"
            params.extend([vendedor_id, id_empresa])
        
        query += " ORDER BY Fecha DESC, Origen"
        
        cursor.execute(query, params)
        ventas = cursor.fetchall()
        
        # Calcular resumen general y por origen directamente sobre las ventas filtradas
        total_facturas = len(ventas)
        clientes_unicos = len(set(v['Cliente'] for v in ventas if v.get('Cliente')))
        monto_total = sum(float(v['Total_Venta'] or 0) for v in ventas)
        ticket_promedio = (monto_total / total_facturas) if total_facturas > 0 else 0.0
        
        resumen = {
            'Total_Facturas': total_facturas,
            'Clientes_Atendidos': clientes_unicos,
            'Monto_Total': monto_total,
            'Ticket_Promedio': ticket_promedio
        }
        
        origenes_map = {}
        for v in ventas:
            orig = v.get('Origen') or 'NORMAL'
            if orig not in origenes_map:
                origenes_map[orig] = {'Origen': orig, 'Cantidad': 0, 'Total': 0.0}
            origenes_map[orig]['Cantidad'] += 1
            origenes_map[orig]['Total'] += float(v['Total_Venta'] or 0)
        resumen_origen = list(origenes_map.values())
        
        # Vendedores para filtro (de ambas fuentes, acotado por empresa)
        cursor.execute("""
            SELECT DISTINCT u.ID_Usuario, u.NombreUsuario
            FROM usuarios u
            WHERE u.Estado = 'ACTIVO'
              AND u.ID_Empresa = %s
              AND (
                  u.ID_Usuario IN (SELECT ID_Usuario_Creacion FROM facturacion WHERE ID_Empresa = %s)
                  OR u.ID_Usuario IN (SELECT ID_Usuario FROM asignacion_vendedores WHERE ID_Empresa = %s)
              )
            ORDER BY u.NombreUsuario
        """, (id_empresa, id_empresa, id_empresa))
        vendedores = cursor.fetchall()
        
        return ventas, 'admin/reportes/reporte_ventas.html', {
            'ventas': ventas,
            'resumen': resumen,
            'resumen_origen': resumen_origen,
            'vendedores': vendedores,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'tipo_venta': tipo_venta,
            'vendedor_id': vendedor_id
        }

@admin_bp.route('/admin/reporte/cartera')
@admin_required
@report_handler('reporte_cartera')
def reporte_cartera():
    """Reporte de cartera y cuentas por cobrar"""
    fecha_corte = get_corte_filter()
    estado = request.args.get('estado', 'todos')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                c.Nombre AS Cliente,
                c.Telefono,
                cxc.Num_Documento,
                cxc.Fecha,
                cxc.Fecha_Vencimiento,
                DATEDIFF(%s, cxc.Fecha_Vencimiento) AS Dias_Vencido,
                cxc.Monto_Movimiento AS Monto_Original,
                cxc.Saldo_Pendiente,
                cxc.Estado AS Estado_Actual,
                CASE 
                    WHEN cxc.Estado = 'Pagada' THEN 'PAGADA'
                    WHEN DATEDIFF(%s, cxc.Fecha_Vencimiento) > 0 THEN 'VENCIDA'
                    ELSE 'PENDIENTE'
                END AS Estado_Calculado,
                CASE 
                    WHEN DATEDIFF(%s, cxc.Fecha_Vencimiento) <= 0 THEN 'AL DIA'
                    WHEN DATEDIFF(%s, cxc.Fecha_Vencimiento) <= 30 THEN '1-30 días'
                    WHEN DATEDIFF(%s, cxc.Fecha_Vencimiento) <= 60 THEN '31-60 días'
                    WHEN DATEDIFF(%s, cxc.Fecha_Vencimiento) <= 90 THEN '61-90 días'
                    ELSE '90+ días'
                END AS Rango_Mora
            FROM cuentas_por_cobrar cxc
            INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE cxc.Fecha <= %s
              AND cxc.Saldo_Pendiente > 0
              AND cxc.Estado != 'Anulada'
              AND cxc.ID_Empresa = %s
        """
        params = [fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, id_empresa]
        
        if estado != 'todos':
            if estado == 'vencida':
                query += " AND (cxc.Estado = 'Vencida' OR DATEDIFF(%s, cxc.Fecha_Vencimiento) > 0)"
                params.append(fecha_corte)
            else:
                query += " AND cxc.Estado = %s"
                params.append(estado.capitalize())
        
        query += " ORDER BY Dias_Vencido DESC"
        
        cursor.execute(query, params)
        cartera = cursor.fetchall()
        
        # Resumen de cartera calculado directamente sobre las filas filtradas
        cartera_al_dia = 0.0
        cartera_30 = 0.0
        cartera_60 = 0.0
        cartera_90 = 0.0
        cartera_90_mas = 0.0
        total_cartera = 0.0
        
        for row in cartera:
            saldo = float(row['Saldo_Pendiente'] or 0)
            dias = int(row['Dias_Vencido'] or 0)
            total_cartera += saldo
            if dias <= 0:
                cartera_al_dia += saldo
            elif dias <= 30:
                cartera_30 += saldo
            elif dias <= 60:
                cartera_60 += saldo
            elif dias <= 90:
                cartera_90 += saldo
            else:
                cartera_90_mas += saldo
                
        resumen = {
            'Cartera_Al_Dia': cartera_al_dia,
            'Cartera_30_Dias': cartera_30,
            'Cartera_60_Dias': cartera_60,
            'Cartera_90_Dias': cartera_90,
            'Cartera_90_Mas': cartera_90_mas,
            'Total_Cartera': total_cartera
        }
        
        return cartera, 'admin/reportes/reporte_cartera.html', {
            'cartera': cartera,
            'resumen': resumen,
            'fecha_corte': fecha_corte,
            'estado': estado
        }

@admin_bp.route('/admin/reporte/inventario')
@admin_required
@report_handler('reporte_inventario')
def reporte_inventario():
    """Reporte de inventario y productos"""
    categoria_id = request.args.get('categoria_id', '')
    stock_status = request.args.get('stock_status', 'todos')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                cp.Descripcion AS Categoria,
                GROUP_CONCAT(CASE WHEN b.ID_Bodega IS NOT NULL THEN CONCAT(b.Nombre, ': ', COALESCE(ib.Existencias, 0)) END ORDER BY b.Nombre SEPARATOR '; ') AS Bodegas_Stock,
                SUM(CASE WHEN b.ID_Bodega IS NOT NULL THEN COALESCE(ib.Existencias, 0) ELSE 0 END) AS Stock_Actual,
                p.Stock_Minimo,
                CASE 
                    WHEN SUM(CASE WHEN b.ID_Bodega IS NOT NULL THEN COALESCE(ib.Existencias, 0) ELSE 0 END) <= p.Stock_Minimo THEN 'STOCK BAJO'
                    WHEN SUM(CASE WHEN b.ID_Bodega IS NOT NULL THEN COALESCE(ib.Existencias, 0) ELSE 0 END) <= p.Stock_Minimo * 2 THEN 'STOCK MINIMO'
                    ELSE 'NORMAL'
                END AS Estado_Stock,
                MAX(COALESCE(Vendido.Vendido_Ultimo_Mes, 0)) AS Vendido_Ultimo_Mes
            FROM productos p
            INNER JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
            LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
            LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega AND LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s
            LEFT JOIN (
                SELECT ID_Producto, SUM(Cantidad) AS Vendido_Ultimo_Mes
                FROM (
                    SELECT df.ID_Producto, df.Cantidad
                    FROM detalle_facturacion df
                    INNER JOIN facturacion fac ON df.ID_Factura = fac.ID_Factura 
                    WHERE fac.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                      AND fac.Estado = 'Activa'
                      AND fac.ID_Empresa = %s
                    UNION ALL
                    SELECT dfr.ID_Producto, dfr.Cantidad
                    FROM detalle_facturacion_ruta dfr
                    INNER JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
                    WHERE fr.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                      AND fr.Estado = 'Activa'
                      AND fr.ID_Empresa = %s
                ) ventas_30d
                GROUP BY ID_Producto
            ) Vendido ON p.ID_Producto = Vendido.ID_Producto
            WHERE LOWER(p.Estado) = 'activo'
              AND p.ID_Empresa = %s
        """
        params = [id_empresa, id_empresa, id_empresa, id_empresa]
        
        if categoria_id:
            query += " AND p.ID_Categoria = %s"
            params.append(categoria_id)
        
        query += " GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, cp.Descripcion, p.Stock_Minimo"
        
        if stock_status == 'critico':
            query += " HAVING Stock_Actual <= Stock_Minimo"
        elif stock_status == 'minimo':
            query += " HAVING Stock_Actual <= Stock_Minimo * 2 AND Stock_Actual > Stock_Minimo"
        elif stock_status == 'normal':
            query += " HAVING Stock_Actual > Stock_Minimo * 2"
        
        query += " ORDER BY Estado_Stock, Stock_Actual ASC"
        
        cursor.execute(query, params)
        inventario = cursor.fetchall()
        
        # Categorías para filtro
        cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto WHERE Estado = 'Activo'")
        categorias = cursor.fetchall()
        
        # Resumen (solo bodegas activas de la empresa)
        cursor.execute("""
            SELECT 
                COUNT(*) AS Total_Productos,
                SUM(CASE WHEN Stock_Actual <= Stock_Minimo THEN 1 ELSE 0 END) AS Stock_Critico,
                SUM(CASE WHEN Stock_Actual <= 0 THEN 1 ELSE 0 END) AS Stock_Cero
            FROM (
                SELECT 
                    p.ID_Producto,
                    p.Stock_Minimo,
                    SUM(CASE WHEN b.ID_Bodega IS NOT NULL THEN COALESCE(ib.Existencias, 0) ELSE 0 END) AS Stock_Actual
                FROM productos p
                LEFT JOIN inventario_bodega ib ON p.ID_Producto = ib.ID_Producto
                LEFT JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega AND LOWER(b.Estado) = 'activa' AND b.ID_Empresa = %s
                WHERE LOWER(p.Estado) = 'activo'
                  AND p.ID_Empresa = %s
                GROUP BY p.ID_Producto, p.Stock_Minimo
            ) AS calculo
        """, (id_empresa, id_empresa))
        resumen = cursor.fetchone()
        
        return inventario, 'admin/reportes/reporte_inventario.html', {
            'inventario': inventario,
            'resumen': resumen,
            'categorias': categorias,
            'categoria_id': categoria_id,
            'stock_status': stock_status
        }

@admin_bp.route('/admin/reporte/estado_resultados')
@admin_required
@report_handler('reporte_estado_resultados')
def reporte_estado_resultados():
    """Estado de resultados financiero"""
    mes = request.args.get('mes', datetime.now().strftime('%Y-%m'))
    try:
        año = int(mes.split('-')[0])
        mes_num = int(mes.split('-')[1])
        if not (1 <= mes_num <= 12 and 2000 <= año <= 2100):
            raise ValueError("Mes fuera de rango")
        mes = f"{año:04d}-{mes_num:02d}"
    except (ValueError, IndexError, AttributeError):
        now = datetime.now()
        mes = now.strftime('%Y-%m')
        año = now.year
        mes_num = now.month
    
    id_empresa = get_empresa_id()
    fecha_mes_inicio = f"{año:04d}-{mes_num:02d}-01"
    fecha_mes_fin_excl = f"{año + 1:04d}-01-01" if mes_num == 12 else f"{año:04d}-{mes_num + 1:02d}-01"
    
    with get_db_cursor(commit=False) as cursor:
        # Ingresos por ventas de contado (Oficina: Credito_Contado=0 + Ruta: Credito_Contado=1, netas de descuento)
        cursor.execute("""
            SELECT 
                'INGRESOS' AS Tipo,
                'Ventas de Contado' AS Concepto,
                COALESCE(SUM(Monto), 0) AS Monto
            FROM (
                SELECT GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Monto
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < %s
                  AND fac.Estado = 'Activa'
                  AND fac.Credito_Contado = 0
                  AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, fac.Descuento
                UNION ALL
                SELECT GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Monto
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < %s
                  AND fr.Estado = 'Activa'
                  AND fr.Credito_Contado = 1
                  AND fr.ID_Empresa = %s
                GROUP BY fr.ID_FacturaRuta, fr.Descuento
            ) ventas_contado
        """, [fecha_mes_inicio, fecha_mes_fin_excl, id_empresa, fecha_mes_inicio, fecha_mes_fin_excl, id_empresa])
        ingresos_ventas = cursor.fetchall()
        
        # Ingresos por cobros de cartera (Ruta sin anulados + General sin Cruce duplicado + Pagos CxC)
        cursor.execute("""
            SELECT 
                'INGRESOS' AS Tipo,
                'Cobros de Cartera' AS Concepto,
                COALESCE(SUM(Monto), 0) AS Monto
            FROM (
                SELECT ad.Monto_Aplicado AS Monto
                FROM abonos_detalle ad
                INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
                LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                WHERE ad.Fecha >= %s
                  AND ad.Fecha < %s
                  AND c.ID_Empresa = %s
                  AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                UNION ALL
                SELECT ag.Monto_Aplicado AS Monto
                FROM abonos_general ag
                INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
                WHERE ag.Fecha >= %s
                  AND ag.Fecha < %s
                  AND c.ID_Empresa = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')
                UNION ALL
                SELECT pc.Monto AS Monto
                FROM pagos_cuentascobrar pc
                INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                WHERE pc.Fecha >= %s
                  AND pc.Fecha < %s
                  AND COALESCE(pc.Estado, 'Activo') = 'Activo'
                  AND cxc.Estado != 'Anulada'
                  AND cxc.ID_Empresa = %s
            ) cobros_cartera
        """, [
            fecha_mes_inicio, fecha_mes_fin_excl, id_empresa,
            fecha_mes_inicio, fecha_mes_fin_excl, id_empresa,
            fecha_mes_inicio, fecha_mes_fin_excl, id_empresa
        ])
        ingresos_abonos = cursor.fetchall()
        
        # Gastos generales y operativos de ruta
        cursor.execute("""
            SELECT 
                'GASTOS' AS Tipo,
                Concepto,
                COALESCE(SUM(Monto), 0) AS Monto
            FROM (
                SELECT 
                    tg.Nombre AS Concepto,
                    gg.Monto AS Monto
                FROM gastos_generales gg
                INNER JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE gg.Fecha >= %s
                  AND gg.Fecha < %s
                  AND gg.Estado = 'Activo'
                  AND gg.ID_Empresa = %s
                UNION ALL
                SELECT 
                    'Gastos Operativos de Ruta' AS Concepto,
                    mcr.Monto AS Monto
                FROM movimientos_caja_ruta mcr
                INNER JOIN asignacion_vendedores av ON mcr.ID_Asignacion = av.ID_Asignacion
                WHERE mcr.Fecha >= %s
                  AND mcr.Fecha < %s
                  AND mcr.Tipo = 'GASTO'
                  AND mcr.Estado = 'ACTIVO'
                  AND av.ID_Empresa = %s
            ) gastos_unificados
            GROUP BY Concepto
            HAVING Monto > 0
            ORDER BY Monto DESC
        """, [fecha_mes_inicio, fecha_mes_fin_excl, id_empresa, fecha_mes_inicio, fecha_mes_fin_excl, id_empresa])
        gastos = cursor.fetchall()
        
        # Consolidar resultados
        resultados = []
        total_ingresos = 0
        total_gastos = 0
        
        for ingreso in ingresos_ventas:
            resultados.append(ingreso)
            total_ingresos += float(ingreso['Monto'])
        
        for ingreso in ingresos_abonos:
            resultados.append(ingreso)
            total_ingresos += float(ingreso['Monto'])
        
        for gasto in gastos:
            resultados.append(gasto)
            total_gastos += float(gasto['Monto'])
        
        utilidad = total_ingresos - total_gastos
        margen = (utilidad / total_ingresos * 100) if total_ingresos > 0 else 0
        
        # ============================================
        # MESES DISPONIBLES (Oficina + Ruta)
        # ============================================
        cursor.execute("""
            SELECT DISTINCT mes
            FROM (
                SELECT CONCAT(YEAR(f.Fecha_Creacion), '-', LPAD(MONTH(f.Fecha_Creacion), 2, '0')) AS mes
                FROM facturacion f
                WHERE f.Estado = 'Activa'
                  AND f.ID_Empresa = %s
                UNION
                SELECT CONCAT(YEAR(fr.Fecha_Creacion), '-', LPAD(MONTH(fr.Fecha_Creacion), 2, '0')) AS mes
                FROM facturacion_ruta fr
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
            ) meses_unificados
            ORDER BY mes DESC
            LIMIT 12
        """, (id_empresa, id_empresa))
        meses_disponibles = cursor.fetchall()
        
        return resultados, 'admin/reportes/reporte_estado_resultados.html', {
            'resultados': resultados,
            'total_ingresos': total_ingresos,
            'total_gastos': total_gastos,
            'utilidad': utilidad,
            'margen': margen,
            'mes_actual': mes,
            'meses_disponibles': meses_disponibles
        }

@admin_bp.route('/admin/reporte/utilidad_ventas')
@admin_required
@report_handler('reporte_utilidad_ventas')
def reporte_utilidad_ventas():
    """Reporte de utilidad y margen de ventas (Local + Ruta)"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                Canal,
                Fecha,
                Documento_ID,
                Cliente,
                Producto,
                Cantidad_Vendidas,
                (Costo_Unitario * Cantidad_Vendidas) AS Costo_Total,
                Venta_Total,
                (Venta_Total - (Costo_Unitario * Cantidad_Vendidas)) AS Utilidad_Neta,
                ROUND(((Venta_Total - (Costo_Unitario * Cantidad_Vendidas)) / NULLIF(Venta_Total, 0)) * 100, 2) AS Porcentaje_Margen
            FROM (
                SELECT 
                    'Local' AS Canal,
                    DATE(f.Fecha_Creacion) AS Fecha,
                    CAST(f.ID_Factura AS CHAR) AS Documento_ID,
                    c.Nombre AS Cliente,
                    p.Descripcion AS Producto,
                    df.Cantidad AS Cantidad_Vendidas,
                    COALESCE(
                        (SELECT dmi_c.Costo_Unitario 
                         FROM detalle_movimientos_inventario dmi_c
                         JOIN movimientos_inventario mi_c ON dmi_c.ID_Movimiento = mi_c.ID_Movimiento
                         WHERE dmi_c.ID_Producto = df.ID_Producto
                           AND dmi_c.Costo_Unitario > 0
                           AND mi_c.ID_TipoMovimiento = 1
                           AND mi_c.Estado = 'Activa'
                           AND mi_c.ID_Empresa = %s
                           AND mi_c.Fecha <= DATE(f.Fecha_Creacion)
                         ORDER BY mi_c.Fecha DESC, mi_c.ID_Movimiento DESC
                         LIMIT 1
                        ),
                        0.00
                    ) AS Costo_Unitario,
                    df.Total AS Venta_Total
                FROM facturacion f
                JOIN detalle_facturacion df ON f.ID_Factura = df.ID_Factura
                JOIN clientes c ON f.IDCliente = c.ID_Cliente
                JOIN productos p ON df.ID_Producto = p.ID_Producto
                WHERE f.Estado = 'Activa'
                  AND f.ID_Empresa = %s
                  AND f.Fecha_Creacion >= %s
                  AND f.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                
                UNION ALL
                
                SELECT 
                    'Ruta' AS Canal,
                    DATE(fr.Fecha_Creacion) AS Fecha,
                    CONCAT('R-', fr.ID_FacturaRuta) AS Documento_ID,
                    c.Nombre AS Cliente,
                    p.Descripcion AS Producto,
                    dfr.Cantidad AS Cantidad_Vendidas,
                    COALESCE(
                        (SELECT dmi_c.Costo_Unitario 
                         FROM detalle_movimientos_inventario dmi_c
                         JOIN movimientos_inventario mi_c ON dmi_c.ID_Movimiento = mi_c.ID_Movimiento
                         WHERE dmi_c.ID_Producto = dfr.ID_Producto
                           AND dmi_c.Costo_Unitario > 0
                           AND mi_c.ID_TipoMovimiento = 1
                           AND mi_c.Estado = 'Activa'
                           AND mi_c.ID_Empresa = %s
                           AND mi_c.Fecha <= DATE(fr.Fecha_Creacion)
                         ORDER BY mi_c.Fecha DESC, mi_c.ID_Movimiento DESC
                         LIMIT 1
                        ),
                        0.00
                    ) AS Costo_Unitario,
                    dfr.Total AS Venta_Total
                FROM facturacion_ruta fr
                JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  AND fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
            ) AS u_ventas
            ORDER BY Fecha DESC, Documento_ID DESC
        """
        cursor.execute(query, [
            id_empresa, id_empresa, fecha_inicio, fecha_fin,
            id_empresa, id_empresa, fecha_inicio, fecha_fin
        ])
        resultados = cursor.fetchall()
        
        # Resumen acumulativo calculado directamente en memoria sobre los resultados obtenidos
        costo_acumulado = sum(float(r['Costo_Total'] or 0) for r in resultados)
        venta_acumulada = sum(float(r['Venta_Total'] or 0) for r in resultados)
        utilidad_acumulada = sum(float(r['Utilidad_Neta'] or 0) for r in resultados)
        margen_promedio = round((utilidad_acumulada / venta_acumulada) * 100, 2) if venta_acumulada > 0 else 0.0
        
        resumen = {
            'Costo_Acumulado': costo_acumulado,
            'Venta_Acumulada': venta_acumulada,
            'Utilidad_Acumulada': utilidad_acumulada,
            'Margen_Promedio': margen_promedio
        }
        
        return resultados, 'admin/reportes/reporte_utilidad_ventas.html', {
            'resultados': resultados,
            'resumen': resumen,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin
        }

@admin_bp.route('/admin/reporte/caja_ruta')
@admin_required
def reporte_caja_ruta():
    """Redirección al reporte unificado de conciliación monetaria"""
    return redirect(url_for('admin.reporte_conciliacion_monetaria', **request.args))

@admin_bp.route('/admin/reporte/kardex')
@admin_required
@report_handler('reporte_kardex')
def reporte_kardex():
    """Reporte de Kardex de movimientos de inventario"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    bodega_id = request.args.get('bodega_id', '')
    producto_id = request.args.get('producto_id', '')
    tipo_movimiento_id = request.args.get('tipo_movimiento_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                b.Nombre AS Bodega,
                mi.Fecha,
                cm.Descripcion AS Tipo_Movimiento,
                mi.ID_Movimiento AS Documento_ID,
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                CASE 
                    WHEN UPPER(COALESCE(cm.Adicion, '')) IN ('ENTRADA', 'SUMA') OR cm.Letra IN ('E', 'C', 'TE', 'AP', 'EC') THEN ABS(dmi.Cantidad) 
                    ELSE 0.00 
                END AS Cantidad_Entrada,
                CASE 
                    WHEN UPPER(COALESCE(cm.Adicion, '')) IN ('SALIDA', 'RESTA') OR cm.Letra IN ('S', 'V', 'TS', 'T', 'AN', 'SA', 'ME') THEN ABS(dmi.Cantidad) 
                    ELSE 0.00 
                END AS Cantidad_Salida,
                dmi.Costo_Unitario,
                ABS(dmi.Subtotal) AS Subtotal_Movimiento,
                u.NombreUsuario AS Creado_Por
            FROM movimientos_inventario mi
            JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            JOIN productos p ON dmi.ID_Producto = p.ID_Producto
            JOIN bodegas b ON mi.ID_Bodega = b.ID_Bodega
            JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
            JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
            WHERE mi.Estado = 'Activa'
              AND mi.ID_Empresa = %s
              AND mi.Fecha BETWEEN %s AND %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin]
        
        if bodega_id:
            query += " AND mi.ID_Bodega = %s"
            params.append(bodega_id)
        if producto_id:
            query += " AND dmi.ID_Producto = %s"
            params.append(producto_id)
        if tipo_movimiento_id:
            query += " AND mi.ID_TipoMovimiento = %s"
            params.append(tipo_movimiento_id)
            
        query += " ORDER BY mi.Fecha DESC, mi.ID_Movimiento DESC"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Catálogos para filtros (acotados por empresa)
        cursor.execute("SELECT ID_Bodega, Nombre FROM bodegas WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s", (id_empresa,))
        bodegas = cursor.fetchall()
        
        cursor.execute("SELECT ID_Producto, Descripcion FROM productos WHERE LOWER(Estado) = 'activo' AND ID_Empresa = %s", (id_empresa,))
        productos = cursor.fetchall()
        
        cursor.execute("SELECT ID_TipoMovimiento, Descripcion FROM catalogo_movimientos ORDER BY Descripcion")
        tipos_movimiento = cursor.fetchall()
        
        return resultados, 'admin/reportes/reporte_kardex.html', {
            'resultados': resultados,
            'bodegas': bodegas,
            'productos': productos,
            'tipos_movimiento': tipos_movimiento,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'bodega_id': bodega_id,
            'producto_id': producto_id,
            'tipo_movimiento_id': tipo_movimiento_id
        }

@admin_bp.route('/admin/reporte/gastos_vehiculos')
@admin_required
@report_handler('reporte_gastos_vehiculos')
def reporte_gastos_vehiculos():
    """Reporte de costos y gastos por vehículo"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    vehiculo_id = request.args.get('vehiculo_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                v.Placa,
                CONCAT(v.Marca, ' ', v.Modelo) AS Vehiculo,
                gg.Fecha,
                tg.Nombre AS Categoria_Gasto,
                sg.Nombre AS Subcategoria,
                gg.N_Factura AS Factura_N,
                prov.Nombre AS Proveedor,
                gvd.Kilometraje,
                gvd.Tipo_Mantenimiento,
                gvd.Taller,
                gg.Monto AS Importe_Gasto,
                gg.Descripcion AS Notas
            FROM gastos_generales gg
            JOIN vehiculos v ON gg.ID_Vehiculo = v.ID_Vehiculo
            JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
            LEFT JOIN proveedores prov ON gg.ID_Proveedor = prov.ID_Proveedor
            LEFT JOIN gastos_vehiculo_detalle gvd ON gg.ID_Gasto = gvd.ID_Gasto
            WHERE gg.Estado = 'Activo'
              AND gg.ID_Empresa = %s
              AND gg.Fecha BETWEEN %s AND %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin]
        
        if vehiculo_id:
            query += " AND gg.ID_Vehiculo = %s"
            params.append(vehiculo_id)
            
        query += " ORDER BY v.Placa, gg.Fecha DESC"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Filtro de vehículos (acotado por empresa)
        cursor.execute("SELECT ID_Vehiculo, Placa, Marca, Modelo FROM vehiculos WHERE Estado != 'Inactivo' AND ID_Empresa = %s", (id_empresa,))
        vehiculos = cursor.fetchall()
        
        return resultados, 'admin/reportes/reporte_gastos_vehiculos.html', {
            'resultados': resultados,
            'vehiculos': vehiculos,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'vehiculo_id': vehiculo_id
        }

@admin_bp.route('/admin/reporte/compras_cargas')
@admin_required
@report_handler('reporte_compras_cargas')
def reporte_compras_cargas():
    """Reporte de auditoría de cargas de compras y control de recepción"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    estado = request.args.get('estado', 'todos')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                cpr.ID_Carga,
                prov.Nombre AS Proveedor,
                cpr.Num_Factura AS Factura_N,
                cpr.Fecha_Carga AS Fecha_Envio,
                p.Descripcion AS Producto,
                cpd.Cantidad_Cargada AS Cantidad_Esperada,
                cpd.Cantidad_Recibida AS Cantidad_Recibida,
                (cpd.Cantidad_Cargada - cpd.Cantidad_Recibida) AS Diferencia_Cajas,
                cpd.Costo_Unitario AS Costo_Unitario,
                (cpd.Cantidad_Cargada * cpd.Costo_Unitario) AS Costo_Total_Esperado,
                (cpd.Cantidad_Recibida * cpd.Costo_Unitario) AS Costo_Total_Recibido,
                cpr.Estado AS Estado_Recepcion,
                cpr.Fecha_Recepcion AS Fecha_Recepcion,
                uc.NombreUsuario AS Usuario_Carga,
                ur.NombreUsuario AS Usuario_Recepcion
            FROM cargas_pendientes_recepcion cpr
            JOIN movimientos_inventario mi ON cpr.ID_Movimiento = mi.ID_Movimiento
            JOIN cargas_pendientes_detalle cpd ON cpr.ID_Carga = cpd.ID_Carga
            JOIN proveedores prov ON cpr.ID_Proveedor = prov.ID_Proveedor
            JOIN productos p ON cpd.ID_Producto = p.ID_Producto
            JOIN usuarios uc ON cpr.ID_Usuario_Carga = uc.ID_Usuario
            LEFT JOIN usuarios ur ON cpr.ID_Usuario_Recepcion = ur.ID_Usuario
            WHERE mi.ID_Empresa = %s
              AND cpr.Fecha_Carga BETWEEN %s AND %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin]
        
        if estado != 'todos':
            query += " AND cpr.Estado = %s"
            params.append(estado.upper())
            
        query += " ORDER BY cpr.Fecha_Carga DESC, cpr.ID_Carga DESC"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        return resultados, 'admin/reportes/reporte_compras_cargas.html', {
            'resultados': resultados,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'estado': estado
        }

@admin_bp.route('/admin/reporte/conciliacion_productos')
@admin_required
def reporte_conciliacion_productos():
    """Redirección al reporte unificado de consolidado de carga y ventas"""
    return redirect(url_for('admin.reporte_consolidado_carga_ventas', **request.args))

@admin_bp.route('/admin/reporte/conciliacion_monetaria')
@admin_required
@report_handler('reporte_conciliacion_monetaria')
def reporte_conciliacion_monetaria():
    """Reporte de conciliación monetaria completa de ruta (Contado, Crédito, Abonos)"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=False)
    vendedor_id = request.args.get('vendedor_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            WITH Asignaciones_Periodo AS (
                SELECT ID_Asignacion
                FROM asignacion_vendedores
                WHERE Estado IN ('Activa', 'Finalizada')
                  AND ID_Empresa = %s
                  AND Fecha_Asignacion BETWEEN %s AND %s
            ),
            Facturado_CTE AS (
                SELECT 
                    sub.ID_Asignacion,
                    COALESCE(SUM(sub.Neto_Factura), 0.00) AS Total_Facturado_Contado
                FROM (
                    SELECT 
                        fr.ID_Asignacion,
                        fr.ID_FacturaRuta,
                        GREATEST(0, COALESCE(SUM(dfr.Total), 0.00) - COALESCE(fr.Descuento, 0.00)) AS Neto_Factura
                    FROM facturacion_ruta fr
                    JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.Credito_Contado = 1
                      AND fr.Estado = 'Activa'
                      AND fr.ID_Empresa = %s
                      AND (fr.ID_MetodoPago = 1 OR fr.ID_MetodoPago IS NULL)
                      AND fr.ID_Asignacion IN (SELECT ID_Asignacion FROM Asignaciones_Periodo)
                    GROUP BY fr.ID_Asignacion, fr.ID_FacturaRuta, fr.Descuento
                ) sub
                GROUP BY sub.ID_Asignacion
            ),
            Abonos_CTE AS (
                SELECT 
                    ad.ID_Asignacion,
                    COALESCE(SUM(ad.Monto_Aplicado), 0.00) AS Total_Abonos_Detallados
                FROM abonos_detalle ad
                LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                WHERE ad.ID_Asignacion IN (SELECT ID_Asignacion FROM Asignaciones_Periodo)
                  AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                  AND (ad.ID_MetodoPago = 1 OR ad.ID_MetodoPago IS NULL)
                GROUP BY ad.ID_Asignacion
            ),
            Caja_CTE AS (
                SELECT 
                    mcr.ID_Asignacion,
                    COALESCE(SUM(CASE WHEN mcr.Tipo = 'APERTURA' THEN mcr.Monto ELSE 0 END), 0.00) AS Caja_Apertura,
                    COALESCE(SUM(CASE WHEN mcr.Tipo = 'VENTA' AND (mcr.Tipo_Pago = 'CONTADO' OR mcr.Tipo_Pago IS NULL) AND (mcr.ID_MetodoPago = 1 OR mcr.ID_MetodoPago IS NULL) THEN mcr.Monto ELSE 0 END), 0.00) AS Caja_Ventas_Registradas,
                    COALESCE(SUM(CASE WHEN mcr.Tipo = 'ABONO' AND (mcr.ID_MetodoPago = 1 OR mcr.ID_MetodoPago IS NULL) THEN mcr.Monto ELSE 0 END), 0.00) AS Caja_Abonos_Registrados,
                    COALESCE(SUM(CASE WHEN mcr.Tipo = 'GASTO' THEN mcr.Monto ELSE 0 END), 0.00) AS Caja_Gastos_Ruta,
                    COALESCE(SUM(CASE WHEN mcr.Tipo = 'CIERRE' THEN mcr.Monto ELSE 0 END), 0.00) AS Caja_Cierre_Declarado
                FROM movimientos_caja_ruta mcr
                WHERE mcr.Estado = 'ACTIVO'
                  AND mcr.ID_Asignacion IN (SELECT ID_Asignacion FROM Asignaciones_Periodo)
                GROUP BY mcr.ID_Asignacion
            )
            SELECT 
                av.ID_Asignacion,
                av.Fecha_Asignacion AS Fecha,
                r.Nombre_Ruta AS Ruta,
                u.NombreUsuario AS Vendedor,
                
                COALESCE(f.Total_Facturado_Contado, 0.00) AS Facturado_Contado,
                COALESCE(c.Caja_Ventas_Registradas, 0.00) AS Efectivo_Ventas_Caja,
                (COALESCE(f.Total_Facturado_Contado, 0.00) - COALESCE(c.Caja_Ventas_Registradas, 0.00)) AS Discrepancia_Dinero_Ventas,
                
                COALESCE(a.Total_Abonos_Detallados, 0.00) AS Abonos_Clientes_Detalle,
                COALESCE(c.Caja_Abonos_Registrados, 0.00) AS Efectivo_Abonos_Caja,
                (COALESCE(a.Total_Abonos_Detallados, 0.00) - COALESCE(c.Caja_Abonos_Registrados, 0.00)) AS Discrepancia_Dinero_Abonos,
                
                COALESCE(c.Caja_Apertura, 0.00) AS Caja_Inicial,
                COALESCE(c.Caja_Gastos_Ruta, 0.00) AS Egresos_Gastos_Ruta,
                (
                    COALESCE(c.Caja_Apertura, 0.00) + 
                    COALESCE(c.Caja_Ventas_Registradas, 0.00) + 
                    COALESCE(c.Caja_Abonos_Registrados, 0.00) - 
                    COALESCE(c.Caja_Gastos_Ruta, 0.00)
                ) AS Saldo_Teorico_Total,
                COALESCE(c.Caja_Cierre_Declarado, 0.00) AS Caja_Cierre_Declarado,
                (
                    COALESCE(c.Caja_Cierre_Declarado, 0.00) - 
                    (
                        COALESCE(c.Caja_Apertura, 0.00) + 
                        COALESCE(c.Caja_Ventas_Registradas, 0.00) + 
                        COALESCE(c.Caja_Abonos_Registrados, 0.00) - 
                        COALESCE(c.Caja_Gastos_Ruta, 0.00)
                    )
                ) AS Cuadre_Final_Caja
            FROM asignacion_vendedores av
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
            LEFT JOIN Facturado_CTE f ON av.ID_Asignacion = f.ID_Asignacion
            LEFT JOIN Abonos_CTE a ON av.ID_Asignacion = a.ID_Asignacion
            LEFT JOIN Caja_CTE c ON av.ID_Asignacion = c.ID_Asignacion
            WHERE av.Estado IN ('Activa', 'Finalizada')
              AND av.ID_Empresa = %s
              AND av.Fecha_Asignacion BETWEEN %s AND %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin, id_empresa, id_empresa, fecha_inicio, fecha_fin]
        
        if vendedor_id:
            query += " AND av.ID_Usuario = %s"
            params.append(vendedor_id)
            
        query += " ORDER BY av.Fecha_Asignacion DESC, r.Nombre_Ruta"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Filtro de vendedores (acotado por empresa)
        cursor.execute("""
            SELECT u.ID_Usuario, u.NombreUsuario 
            FROM usuarios u
            INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
            WHERE u.Estado = 'ACTIVO'
              AND u.ID_Empresa = %s
              AND r.Nombre_Rol LIKE '%%Vendedor%%'
            ORDER BY u.NombreUsuario
        """, (id_empresa,))
        vendedores = cursor.fetchall()
        
        return resultados, 'admin/reportes/reporte_conciliacion_monetaria.html', {
            'resultados': resultados,
            'vendedores': vendedores,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'vendedor_id': vendedor_id
        }

@admin_bp.route('/admin/reporte/cxp')
@admin_required
@report_handler('reporte_cxp')
def reporte_cxp():
    """Reporte ejecutivo de cuentas por pagar (CxP)"""
    fecha_corte = get_corte_filter()
    estado = request.args.get('estado', 'todos')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        query = """
            SELECT 
                p.Nombre AS Proveedor,
                p.Telefono,
                cpp.Num_Documento,
                cpp.Fecha,
                cpp.Fecha_Vencimiento,
                DATEDIFF(%s, cpp.Fecha_Vencimiento) AS Dias_Vencido,
                cpp.Monto_Movimiento AS Monto_Original,
                cpp.Saldo_Pendiente,
                cpp.Estado AS Estado_Actual,
                CASE 
                    WHEN cpp.Estado = 'Pagada' THEN 'PAGADA'
                    WHEN DATEDIFF(%s, cpp.Fecha_Vencimiento) > 0 THEN 'VENCIDA'
                    ELSE 'PENDIENTE'
                END AS Estado_Calculado,
                CASE 
                    WHEN DATEDIFF(%s, cpp.Fecha_Vencimiento) <= 0 THEN 'AL DIA'
                    WHEN DATEDIFF(%s, cpp.Fecha_Vencimiento) <= 30 THEN '1-30 días'
                    WHEN DATEDIFF(%s, cpp.Fecha_Vencimiento) <= 60 THEN '31-60 días'
                    WHEN DATEDIFF(%s, cpp.Fecha_Vencimiento) <= 90 THEN '61-90 días'
                    ELSE '90+ días'
                END AS Rango_Mora
            FROM cuentas_por_pagar cpp
            INNER JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
            WHERE cpp.Fecha <= %s
              AND cpp.Saldo_Pendiente > 0
              AND cpp.Estado != 'Anulada'
              AND COALESCE(cpp.ID_Empresa, p.ID_Empresa) = %s
        """
        params = [fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, fecha_corte, id_empresa]
        
        if estado != 'todos':
            if estado == 'vencida':
                query += " AND (cpp.Estado = 'Vencida' OR DATEDIFF(%s, cpp.Fecha_Vencimiento) > 0)"
                params.append(fecha_corte)
            else:
                query += " AND cpp.Estado = %s"
                params.append(estado.capitalize())
        
        query += " ORDER BY Dias_Vencido DESC"
        
        cursor.execute(query, params)
        cartera = cursor.fetchall()
        
        # Resumen de CxP calculado directamente sobre las filas filtradas
        cartera_al_dia = 0.0
        cartera_30 = 0.0
        cartera_60 = 0.0
        cartera_90 = 0.0
        cartera_90_mas = 0.0
        total_cartera = 0.0
        
        for row in cartera:
            saldo = float(row['Saldo_Pendiente'] or 0)
            dias = int(row['Dias_Vencido'] or 0)
            total_cartera += saldo
            if dias <= 0:
                cartera_al_dia += saldo
            elif dias <= 30:
                cartera_30 += saldo
            elif dias <= 60:
                cartera_60 += saldo
            elif dias <= 90:
                cartera_90 += saldo
            else:
                cartera_90_mas += saldo
                
        resumen = {
            'Cartera_Al_Dia': cartera_al_dia,
            'Cartera_30_Dias': cartera_30,
            'Cartera_60_Dias': cartera_60,
            'Cartera_90_Dias': cartera_90,
            'Cartera_90_Mas': cartera_90_mas,
            'Total_Cartera': total_cartera
        }
        
        return cartera, 'admin/reportes/reporte_cxp.html', {
            'cartera': cartera,
            'resumen': resumen,
            'fecha_corte': fecha_corte,
            'estado': estado
        }

@admin_bp.route('/admin/reporte/flujo_caja')
@admin_required
@report_handler('reporte_flujo_caja')
def reporte_flujo_caja():
    """Reporte de Flujo de Caja General (Oficina)"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Movimientos detallados
        query = """
            SELECT 
                DATE(cm.Fecha) AS Fecha,
                cm.ID_Movimiento,
                cm.Tipo_Movimiento,
                cm.Descripcion,
                cm.Monto,
                cm.Referencia_Documento,
                cm.Estado,
                u.NombreUsuario AS Creado_Por
            FROM caja_movimientos cm
            JOIN usuarios u ON cm.ID_Usuario = u.ID_Usuario
            WHERE cm.Fecha >= %s
              AND cm.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND u.ID_Empresa = %s
            ORDER BY cm.Fecha DESC, cm.ID_Movimiento DESC
        """
        cursor.execute(query, [fecha_inicio, fecha_fin, id_empresa])
        resultados = cursor.fetchall()
        
        # Totales del período (activos) calculados directamente en memoria
        total_entradas = sum(
            float(r['Monto'] or 0)
            for r in resultados
            if r.get('Estado') == 'ACTIVO' and r.get('Tipo_Movimiento') == 'ENTRADA'
        )
        total_salidas = sum(
            float(r['Monto'] or 0)
            for r in resultados
            if r.get('Estado') == 'ACTIVO' and r.get('Tipo_Movimiento') == 'SALIDA'
        )
        resumen = {
            'Total_Entradas': total_entradas,
            'Total_Salidas': total_salidas
        }
        
        return resultados, 'admin/reportes/reporte_flujo_caja.html', {
            'resultados': resultados,
            'resumen': resumen,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin
        }

@admin_bp.route('/admin/reporte/rotacion_productos')
@admin_required
@report_handler('reporte_rotacion_productos')
def reporte_rotacion_productos():
    """Reporte de rotación e indicadores de venta por producto"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=True)
    categoria_id = request.args.get('categoria_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Query principal de rotación (Ventas totales por producto de Facturación Normal y Ruta)
        query = """
            SELECT 
                Codigo,
                Producto,
                Categoria,
                SUM(Cantidad) AS Cantidad_Vendida,
                SUM(Total_Venta) AS Ventas_Totales,
                SUM(Costo_Total) AS Costo_Acumulado,
                (SUM(Total_Venta) - SUM(Costo_Total)) AS Utilidad_Bruta,
                ROUND(((SUM(Total_Venta) - SUM(Costo_Total)) / NULLIF(SUM(Total_Venta), 0)) * 100, 2) AS Margen_Porcentaje
            FROM (
                -- Ventas Oficina
                SELECT 
                    p.COD_Producto AS Codigo,
                    p.Descripcion AS Producto,
                    cp.Descripcion AS Categoria,
                    p.ID_Categoria,
                    df.Cantidad,
                    df.Total AS Total_Venta,
                    df.Cantidad * COALESCE(
                        (SELECT dmi_c.Costo_Unitario 
                         FROM detalle_movimientos_inventario dmi_c
                         JOIN movimientos_inventario mi_c ON dmi_c.ID_Movimiento = mi_c.ID_Movimiento
                         WHERE dmi_c.ID_Producto = df.ID_Producto
                           AND dmi_c.Costo_Unitario > 0
                           AND mi_c.ID_TipoMovimiento = 1
                           AND mi_c.Estado = 'Activa'
                           AND mi_c.ID_Empresa = %s
                           AND mi_c.Fecha <= DATE(fac.Fecha_Creacion)
                         ORDER BY mi_c.Fecha DESC, mi_c.ID_Movimiento DESC
                         LIMIT 1
                        ),
                        0.00
                    ) AS Costo_Total
                  FROM facturacion fac
                  JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                  JOIN productos p ON df.ID_Producto = p.ID_Producto
                  JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                  WHERE fac.Estado = 'Activa'
                    AND fac.ID_Empresa = %s
                    AND fac.Fecha_Creacion >= %s
                    AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                    
                  UNION ALL
                  
                  -- Ventas Ruta
                  SELECT 
                      p.COD_Producto AS Codigo,
                      p.Descripcion AS Producto,
                      cp.Descripcion AS Categoria,
                      p.ID_Categoria,
                      dfr.Cantidad,
                      dfr.Total AS Total_Venta,
                      dfr.Cantidad * COALESCE(
                          (SELECT dmi_c.Costo_Unitario 
                           FROM detalle_movimientos_inventario dmi_c
                           JOIN movimientos_inventario mi_c ON dmi_c.ID_Movimiento = mi_c.ID_Movimiento
                           WHERE dmi_c.ID_Producto = dfr.ID_Producto
                             AND dmi_c.Costo_Unitario > 0
                             AND mi_c.ID_TipoMovimiento = 1
                             AND mi_c.Estado = 'Activa'
                             AND mi_c.ID_Empresa = %s
                             AND mi_c.Fecha <= DATE(fr.Fecha_Creacion)
                           ORDER BY mi_c.Fecha DESC, mi_c.ID_Movimiento DESC
                           LIMIT 1
                          ),
                          0.00
                      ) AS Costo_Total
                  FROM facturacion_ruta fr
                  JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                  JOIN productos p ON dfr.ID_Producto = p.ID_Producto
                  JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                  WHERE fr.Estado = 'Activa'
                    AND fr.ID_Empresa = %s
                    AND fr.Fecha_Creacion >= %s
                    AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
              ) AS ventas_unificadas
              WHERE 1=1
          """
        params = [
            id_empresa, id_empresa, fecha_inicio, fecha_fin,
            id_empresa, id_empresa, fecha_inicio, fecha_fin
        ]
        
        if categoria_id:
            query += " AND ID_Categoria = %s"
            params.append(categoria_id)
            
        query += " GROUP BY Codigo, Producto, Categoria ORDER BY Cantidad_Vendida DESC"
        
        cursor.execute(query, params)
        rotacion = cursor.fetchall()
        
        # Categorías para filtros
        cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto WHERE Estado = 'Activo'")
        categorias = cursor.fetchall()
        
        return rotacion, 'admin/reportes/reporte_rotacion_productos.html', {
            'rotacion': rotacion,
            'categorias': categorias,
            'categoria_id': categoria_id,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin
        }

@admin_bp.route('/admin/reporte/consolidado_carga_ventas')
@admin_required
@report_handler('reporte_consolidado_carga_ventas')
def reporte_consolidado_carga_ventas():
    """Reporte consolidado de carga en camiones vs vendido por facturas en ruta"""
    fecha_inicio, fecha_fin = get_date_filters(default_monthly=False)
    vendedor_id = request.args.get('vendedor_id', '')
    categoria_id = request.args.get('categoria_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Obtener todos los vendedores de la empresa para el selector
        cursor.execute("""
            SELECT u.ID_Usuario, u.NombreUsuario 
            FROM usuarios u
            INNER JOIN roles r ON u.ID_Rol = r.ID_Rol
            WHERE u.Estado = 'ACTIVO'
              AND u.ID_Empresa = %s
              AND r.Nombre_Rol LIKE '%%Vendedor%%'
            ORDER BY u.NombreUsuario
        """, (id_empresa,))
        vendedores = cursor.fetchall()
        
        # Obtener todas las categorías para el selector
        cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto WHERE Estado = 'Activo'")
        categorias = cursor.fetchall()
        
        # Si no hay vendedor_id seleccionado, obtenemos el listado de vendedores con asignaciones
        if not vendedor_id:
            cursor.execute("""
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    GROUP_CONCAT(DISTINCT r.Nombre_Ruta SEPARATOR ', ') AS Rutas,
                    MIN(av.Fecha_Asignacion) AS Primera_Asignacion,
                    MAX(av.Fecha_Asignacion) AS Ultima_Asignacion,
                    COUNT(DISTINCT av.ID_Asignacion) AS Total_Asignaciones
                FROM asignacion_vendedores av
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE av.ID_Empresa = %s
                  AND (av.Fecha_Asignacion BETWEEN %s AND %s OR av.Estado = 'Activa')
                  AND av.Estado IN ('Activa', 'Finalizada')
                GROUP BY u.ID_Usuario, u.NombreUsuario
                ORDER BY u.NombreUsuario
            """, (id_empresa, fecha_inicio, fecha_fin))
            vendedores_activos = cursor.fetchall()
            
            return vendedores_activos, 'admin/reportes/reporte_consolidado_carga_ventas.html', {
                'vendedores_activos': vendedores_activos,
                'vendedores': vendedores,
                'categorias': categorias,
                'fecha_inicio': fecha_inicio,
                'fecha_fin': fecha_fin,
                'vendedor_id': vendedor_id,
                'categoria_id': categoria_id
            }
        
        # Si hay un vendedor_id seleccionado, obtenemos su consolidado
        params_carga_bodega = [id_empresa, fecha_inicio, fecha_fin, vendedor_id]
        params_carga_prov = [id_empresa, fecha_inicio, fecha_fin, vendedor_id]
        params_venta = [id_empresa, fecha_inicio, fecha_fin, fecha_inicio, fecha_fin, vendedor_id]
        params_devolucion = [id_empresa, fecha_inicio, fecha_fin, vendedor_id]
        params_merma = [id_empresa, fecha_inicio, fecha_fin, vendedor_id]
        params_stock = [id_empresa, vendedor_id]
        
        query = """
            SELECT 
                p.ID_Producto,
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                cp.Descripcion AS Categoria,
                COALESCE(carga_bodega.Carga_Bodega, 0.00) AS Carga_Bodega,
                COALESCE(carga_prov.Carga_Proveedor, 0.00) AS Carga_Proveedor,
                (COALESCE(carga_bodega.Carga_Bodega, 0.00) + COALESCE(carga_prov.Carga_Proveedor, 0.00)) AS Total_Cargado,
                COALESCE(venta.Total_Vendido, 0.00) AS Total_Vendido,
                COALESCE(devolucion.Total_Devuelto, 0.00) AS Total_Devuelto,
                COALESCE(merma.Total_Mermado, 0.00) AS Total_Mermado,
                COALESCE(stock.Stock_Camion, 0.00) AS Stock_Camion,
                ((COALESCE(carga_bodega.Carga_Bodega, 0.00) + COALESCE(carga_prov.Carga_Proveedor, 0.00))
                 - COALESCE(venta.Total_Vendido, 0.00) 
                 - COALESCE(devolucion.Total_Devuelto, 0.00) 
                 - COALESCE(merma.Total_Mermado, 0.00) 
                 - COALESCE(stock.Stock_Camion, 0.00)) AS Diferencia
            FROM productos p
            JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
            LEFT JOIN (
                SELECT 
                    mrd.ID_Producto,
                    SUM(mrd.Cantidad) AS Carga_Bodega
                FROM movimientos_ruta_cabecera mrc
                JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                WHERE mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND (mrc.Documento_Numero LIKE 'TS-%%' OR mrc.Documento_Numero LIKE 'CARGA-%%' OR mrc.ID_TipoMovimiento = 13) -- Despacho/Traslado de Bodega Local
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.ID_Usuario = %s
                GROUP BY mrd.ID_Producto
            ) carga_bodega ON p.ID_Producto = carga_bodega.ID_Producto
            LEFT JOIN (
                SELECT 
                    mrd.ID_Producto,
                    SUM(mrd.Cantidad) AS Carga_Proveedor
                FROM movimientos_ruta_cabecera mrc
                JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                WHERE mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND (mrc.ID_TipoMovimiento = 1 OR (mrc.ID_TipoMovimiento = 15 AND mrc.Documento_Numero NOT LIKE 'TS-%%' AND mrc.Documento_Numero NOT LIKE 'CARGA-%%')) -- Carga Inmediata / Compra en Ruta
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.ID_Usuario = %s
                GROUP BY mrd.ID_Producto
            ) carga_prov ON p.ID_Producto = carga_prov.ID_Producto
            LEFT JOIN (
                SELECT 
                    dfr.ID_Producto,
                    SUM(dfr.Cantidad) AS Total_Vendido
                FROM facturacion_ruta fr
                JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  AND ((fr.Fecha_Creacion >= %s AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY))
                       OR (fr.Fecha_Creacion IS NULL AND fr.Fecha BETWEEN %s AND %s))
                  AND av.ID_Usuario = %s
                GROUP BY dfr.ID_Producto
            ) venta ON p.ID_Producto = venta.ID_Producto
            LEFT JOIN (
                SELECT 
                    mrd.ID_Producto,
                    SUM(mrd.Cantidad) AS Total_Devuelto
                FROM movimientos_ruta_cabecera mrc
                JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                WHERE mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND mrc.ID_TipoMovimiento = 11 -- Devolución Ruta
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.ID_Usuario = %s
                GROUP BY mrd.ID_Producto
            ) devolucion ON p.ID_Producto = devolucion.ID_Producto
            LEFT JOIN (
                SELECT 
                    mrd.ID_Producto,
                    SUM(mrd.Cantidad) AS Total_Mermado
                FROM movimientos_ruta_cabecera mrc
                JOIN movimientos_ruta_detalle mrd ON mrc.ID_Movimiento = mrd.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                WHERE mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND mrc.ID_TipoMovimiento IN (19, 7) -- Merma Ruta
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.ID_Usuario = %s
                GROUP BY mrd.ID_Producto
            ) merma ON p.ID_Producto = merma.ID_Producto
            LEFT JOIN (
                SELECT 
                    ir.ID_Producto,
                    SUM(ir.Cantidad) AS Stock_Camion
                FROM inventario_ruta ir
                JOIN asignacion_vendedores av ON ir.ID_Asignacion = av.ID_Asignacion
                WHERE av.Estado = 'Activa'
                  AND av.ID_Empresa = %s
                  AND av.ID_Usuario = %s
                GROUP BY ir.ID_Producto
            ) stock ON p.ID_Producto = stock.ID_Producto
            WHERE p.ID_Empresa = %s
              AND (COALESCE(carga_bodega.Carga_Bodega, 0) > 0 
                OR COALESCE(carga_prov.Carga_Proveedor, 0) > 0 
                OR venta.Total_Vendido > 0 
                OR devolucion.Total_Devuelto > 0 
                OR merma.Total_Mermado > 0 
                OR stock.Stock_Camion > 0)
        """
        
        params = params_carga_bodega + params_carga_prov + params_venta + params_devolucion + params_merma + params_stock + [id_empresa]
        
        if categoria_id:
            query += " AND p.ID_Categoria = %s"
            params.append(categoria_id)
            
        query += " ORDER BY Total_Cargado DESC, p.Descripcion"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Obtener facturas realizadas en ruta por este vendedor en el período (netas de descuento)
        cursor.execute("""
            SELECT 
                fr.ID_FacturaRuta AS Factura_ID,
                CONCAT('R-', fr.ID_FacturaRuta) AS Factura_N,
                fr.Fecha_Creacion AS Fecha,
                c.Nombre AS Cliente,
                fr.Credito_Contado,
                GREATEST(0, COALESCE(SUM(dfr.Total), 0.00) - COALESCE(fr.Descuento, 0.00)) AS Total
            FROM facturacion_ruta fr
            JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
            JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
            JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
            WHERE fr.Estado = 'Activa'
              AND fr.ID_Empresa = %s
              AND av.ID_Usuario = %s
              AND ((fr.Fecha_Creacion >= %s AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY))
                   OR (fr.Fecha_Creacion IS NULL AND fr.Fecha BETWEEN %s AND %s))
            GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, c.Nombre, fr.Credito_Contado, fr.Descuento
            ORDER BY fr.Fecha_Creacion DESC
        """, (id_empresa, vendedor_id, fecha_inicio, fecha_fin, fecha_inicio, fecha_fin))
        facturas_realizadas = cursor.fetchall()
        
        # Obtener devoluciones de ruta realizadas por este vendedor en el período
        cursor.execute("""
            SELECT 
                mrc.ID_Movimiento,
                mrc.Fecha_Movimiento AS Fecha,
                r.Nombre_Ruta AS Ruta,
                mrc.Documento_Numero,
                mrc.Total_Productos,
                mrc.Total_Subtotal
            FROM movimientos_ruta_cabecera mrc
            JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            WHERE mrc.Estado = 'ACTIVO'
              AND mrc.ID_Empresa = %s
              AND mrc.ID_TipoMovimiento = 11 -- Devolución Ruta
              AND av.ID_Usuario = %s
              AND mrc.Fecha_Movimiento >= %s
              AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
            ORDER BY mrc.Fecha_Movimiento DESC
        """, (id_empresa, vendedor_id, fecha_inicio, fecha_fin))
        devoluciones_realizadas = cursor.fetchall()

        # Obtener despachos/cargas desde bodega local en el período
        cursor.execute("""
            SELECT 
                mrc.ID_Movimiento,
                mrc.Fecha_Movimiento AS Fecha,
                r.Nombre_Ruta AS Ruta,
                mrc.Documento_Numero,
                mrc.Total_Productos,
                mrc.Total_Items,
                mrc.Total_Subtotal
            FROM movimientos_ruta_cabecera mrc
            JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            WHERE mrc.Estado = 'ACTIVO'
              AND mrc.ID_Empresa = %s
              AND (mrc.Documento_Numero LIKE 'TS-%%' OR mrc.Documento_Numero LIKE 'CARGA-%%' OR mrc.ID_TipoMovimiento = 13) -- Despacho Local
              AND av.ID_Usuario = %s
              AND mrc.Fecha_Movimiento >= %s
              AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
            ORDER BY mrc.Fecha_Movimiento DESC
        """, (id_empresa, vendedor_id, fecha_inicio, fecha_fin))
        cargas_bodega_realizadas = cursor.fetchall()

        # Obtener compras/cargas de proveedor en ruta en el período
        cursor.execute("""
            SELECT 
                mrc.ID_Movimiento,
                mrc.Fecha_Movimiento AS Fecha,
                r.Nombre_Ruta AS Ruta,
                mrc.Documento_Numero,
                mrc.Total_Productos,
                mrc.Total_Items,
                mrc.Total_Subtotal
            FROM movimientos_ruta_cabecera mrc
            JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            WHERE mrc.Estado = 'ACTIVO'
              AND mrc.ID_Empresa = %s
              AND (mrc.ID_TipoMovimiento = 1 OR (mrc.ID_TipoMovimiento = 15 AND mrc.Documento_Numero NOT LIKE 'TS-%%' AND mrc.Documento_Numero NOT LIKE 'CARGA-%%')) -- Carga Inmediata / Proveedor
              AND av.ID_Usuario = %s
              AND mrc.Fecha_Movimiento >= %s
              AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
            ORDER BY mrc.Fecha_Movimiento DESC
        """, (id_empresa, vendedor_id, fecha_inicio, fecha_fin))
        cargas_proveedor_realizadas = cursor.fetchall()
        
        vendedor_nombre = next((v['NombreUsuario'] for v in vendedores if str(v['ID_Usuario']) == str(vendedor_id)), '')

        return resultados, 'admin/reportes/reporte_consolidado_carga_ventas.html', {
            'resultados': resultados,
            'facturas_realizadas': facturas_realizadas,
            'devoluciones_realizadas': devoluciones_realizadas,
            'cargas_bodega_realizadas': cargas_bodega_realizadas,
            'cargas_proveedor_realizadas': cargas_proveedor_realizadas,
            'vendedores': vendedores,
            'categorias': categorias,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'vendedor_id': vendedor_id,
            'vendedor_nombre': vendedor_nombre,
            'categoria_id': categoria_id
        }

@admin_bp.route('/admin/reporte/consolidado_carga_ventas/detalle')
@admin_required
def reporte_consolidado_carga_ventas_detalle():
    """Obtiene el desglose estructurado y cronológico de movimientos de un producto"""
    try:
        producto_id = request.args.get('producto_id', '').strip()
        fecha_inicio = request.args.get('fecha_inicio', '').strip()
        fecha_fin = request.args.get('fecha_fin', '').strip()
        vendedor_id = request.args.get('vendedor_id', '').strip()
        id_empresa = get_empresa_id()
        
        if not producto_id or not fecha_inicio or not fecha_fin:
            return jsonify({'error': 'Parámetros insuficientes'}), 400
        try:
            datetime.strptime(fecha_inicio, '%Y-%m-%d')
            datetime.strptime(fecha_fin, '%Y-%m-%d')
        except ValueError:
            return jsonify({'error': 'Formato de fecha inválido (use YYYY-MM-DD)'}), 400
            
        with get_db_cursor(commit=False) as cursor:
            filter_vendedor = ""
            if vendedor_id:
                filter_vendedor = " AND av.ID_Usuario = %s"
                
            # 1. Cargas desde Bodega Central (TS-xxx, CARGA-xxx, Traslado)
            params_carga_bodega = [producto_id, id_empresa, fecha_inicio, fecha_fin]
            if vendedor_id:
                params_carga_bodega.append(vendedor_id)
                
            cursor.execute(f"""
                SELECT 
                    mrc.ID_Movimiento AS Movimiento_ID,
                    DATE_FORMAT(mrc.Fecha_Movimiento, '%d/%m/%Y %H:%i') AS Fecha_Formato,
                    mrc.Fecha_Movimiento AS Fecha_Raw,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta AS Ruta,
                    mrc.Documento_Numero AS Documento,
                    mrd.Cantidad
                FROM movimientos_ruta_detalle mrd
                JOIN movimientos_ruta_cabecera mrc ON mrd.ID_Movimiento = mrc.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE mrd.ID_Producto = %s
                  AND mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND (mrc.Documento_Numero LIKE 'TS-%%' OR mrc.Documento_Numero LIKE 'CARGA-%%' OR mrc.ID_TipoMovimiento = 13) -- Bodega Local
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.Estado IN ('Activa', 'Finalizada')
                  {filter_vendedor}
                ORDER BY mrc.Fecha_Movimiento ASC
            """, params_carga_bodega)
            cargas_bodega = cursor.fetchall()
            
            # 2. Cargas Inmediatas a Venta / Compras de Proveedor en Ruta
            params_carga_prov = [producto_id, id_empresa, fecha_inicio, fecha_fin]
            if vendedor_id:
                params_carga_prov.append(vendedor_id)
                
            cursor.execute(f"""
                SELECT 
                    mrc.ID_Movimiento AS Movimiento_ID,
                    DATE_FORMAT(mrc.Fecha_Movimiento, '%d/%m/%Y %H:%i') AS Fecha_Formato,
                    mrc.Fecha_Movimiento AS Fecha_Raw,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta AS Ruta,
                    mrc.Documento_Numero AS Documento,
                    mrd.Cantidad
                FROM movimientos_ruta_detalle mrd
                JOIN movimientos_ruta_cabecera mrc ON mrd.ID_Movimiento = mrc.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE mrd.ID_Producto = %s
                  AND mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND (mrc.ID_TipoMovimiento = 1 OR (mrc.ID_TipoMovimiento = 15 AND mrc.Documento_Numero NOT LIKE 'TS-%%' AND mrc.Documento_Numero NOT LIKE 'CARGA-%%')) -- Carga Inmediata / Proveedor
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.Estado IN ('Activa', 'Finalizada')
                  {filter_vendedor}
                ORDER BY mrc.Fecha_Movimiento ASC
            """, params_carga_prov)
            cargas_proveedor = cursor.fetchall()
            
            # 3. Ventas (Facturas)
            params_venta = [producto_id, id_empresa, fecha_inicio, fecha_fin, fecha_inicio, fecha_fin]
            if vendedor_id:
                params_venta.append(vendedor_id)
                
            cursor.execute(f"""
                SELECT 
                    fr.ID_FacturaRuta AS Factura_ID,
                    CONCAT('R-', fr.ID_FacturaRuta) AS Factura_N,
                    DATE_FORMAT(fr.Fecha_Creacion, '%d/%m/%Y %H:%i') AS Fecha_Formato,
                    fr.Fecha_Creacion AS Fecha_Raw,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta AS Ruta,
                    c.Nombre AS Cliente_Nombre,
                    dfr.Cantidad,
                    dfr.Total
                FROM detalle_facturacion_ruta dfr
                JOIN facturacion_ruta fr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                WHERE dfr.ID_Producto = %s
                  AND fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  AND ((fr.Fecha_Creacion >= %s AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY))
                       OR (fr.Fecha_Creacion IS NULL AND fr.Fecha BETWEEN %s AND %s))
                  AND av.Estado IN ('Activa', 'Finalizada')
                  {filter_vendedor}
                ORDER BY fr.Fecha_Creacion ASC
            """, params_venta)
            ventas = cursor.fetchall()
            
            # 4. Devoluciones (ID 11)
            params_devolucion = [producto_id, id_empresa, fecha_inicio, fecha_fin]
            if vendedor_id:
                params_devolucion.append(vendedor_id)
                
            cursor.execute(f"""
                SELECT 
                    mrc.ID_Movimiento AS Movimiento_ID,
                    DATE_FORMAT(mrc.Fecha_Movimiento, '%d/%m/%Y %H:%i') AS Fecha_Formato,
                    mrc.Fecha_Movimiento AS Fecha_Raw,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta AS Ruta,
                    mrc.Documento_Numero AS Documento,
                    mrd.Cantidad
                FROM movimientos_ruta_detalle mrd
                JOIN movimientos_ruta_cabecera mrc ON mrd.ID_Movimiento = mrc.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE mrd.ID_Producto = %s
                  AND mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND mrc.ID_TipoMovimiento = 11 -- Devolución Ruta
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.Estado IN ('Activa', 'Finalizada')
                  {filter_vendedor}
                ORDER BY mrc.Fecha_Movimiento ASC
            """, params_devolucion)
            devoluciones = cursor.fetchall()
            
            # 5. Mermas (ID 7)
            params_merma = [producto_id, id_empresa, fecha_inicio, fecha_fin]
            if vendedor_id:
                params_merma.append(vendedor_id)
                
            cursor.execute(f"""
                SELECT 
                    mrc.ID_Movimiento AS Movimiento_ID,
                    DATE_FORMAT(mrc.Fecha_Movimiento, '%d/%m/%Y %H:%i') AS Fecha_Formato,
                    mrc.Fecha_Movimiento AS Fecha_Raw,
                    u.NombreUsuario AS Vendedor,
                    r.Nombre_Ruta AS Ruta,
                    mrd.Cantidad,
                    mrc.Documento_Numero AS Observaciones
                FROM movimientos_ruta_detalle mrd
                JOIN movimientos_ruta_cabecera mrc ON mrd.ID_Movimiento = mrc.ID_Movimiento
                JOIN asignacion_vendedores av ON mrc.ID_Asignacion = av.ID_Asignacion
                JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE mrd.ID_Producto = %s
                  AND mrc.Estado = 'ACTIVO'
                  AND mrc.ID_Empresa = %s
                  AND mrc.ID_TipoMovimiento IN (19, 7) -- Merma
                  AND mrc.Fecha_Movimiento >= %s
                  AND mrc.Fecha_Movimiento < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND av.Estado IN ('Activa', 'Finalizada')
                  {filter_vendedor}
                ORDER BY mrc.Fecha_Movimiento ASC
            """, params_merma)
            mermas = cursor.fetchall()
            
            # Construir Cronología Unificada (Timeline)
            timeline_items = []
            
            for cb in cargas_bodega:
                cant = float(cb['Cantidad']) if cb.get('Cantidad') is not None else 0.0
                cb['Cantidad'] = cant
                timeline_items.append({
                    'fecha_raw': str(cb['Fecha_Raw']),
                    'fecha': cb['Fecha_Formato'],
                    'tipo': 'CARGA_BODEGA',
                    'tipo_texto': 'Carga Bodega Central (Local)',
                    'badge_class': 'bg-primary',
                    'icono': 'bi-building-fill-up',
                    'signo': '+',
                    'cantidad': cant,
                    'documento': cb.get('Documento') or f"#{cb['Movimiento_ID']}",
                    'detalle': f"Ruta: {cb['Ruta']}"
                })
                
            for cp in cargas_proveedor:
                cant = float(cp['Cantidad']) if cp.get('Cantidad') is not None else 0.0
                cp['Cantidad'] = cant
                timeline_items.append({
                    'fecha_raw': str(cp['Fecha_Raw']),
                    'fecha': cp['Fecha_Formato'],
                    'tipo': 'CARGA_PROVEEDOR',
                    'tipo_texto': 'Carga Proveedor (Ruta)',
                    'badge_class': 'bg-info text-dark',
                    'icono': 'bi-truck-flatbed',
                    'signo': '+',
                    'cantidad': cant,
                    'documento': cp.get('Documento') or f"#{cp['Movimiento_ID']}",
                    'detalle': f"Compra en ruta ({cp['Ruta']})"
                })
                
            for v in ventas:
                cant = float(v['Cantidad']) if v.get('Cantidad') is not None else 0.0
                total = float(v['Total']) if v.get('Total') is not None else 0.0
                v['Cantidad'] = cant
                v['Total'] = total
                timeline_items.append({
                    'fecha_raw': str(v['Fecha_Raw']),
                    'fecha': v['Fecha_Formato'],
                    'tipo': 'VENTA',
                    'tipo_texto': 'Venta Facturada',
                    'badge_class': 'bg-success',
                    'icono': 'bi-receipt',
                    'signo': '-',
                    'cantidad': cant,
                    'documento': v['Factura_N'],
                    'detalle': f"Cliente: {v['Cliente_Nombre']} | Total: C$ {total:,.2f}"
                })
                
            for d in devoluciones:
                cant = float(d['Cantidad']) if d.get('Cantidad') is not None else 0.0
                d['Cantidad'] = cant
                timeline_items.append({
                    'fecha_raw': str(d['Fecha_Raw']),
                    'fecha': d['Fecha_Formato'],
                    'tipo': 'DEVOLUCION',
                    'tipo_texto': 'Devolución a Bodega',
                    'badge_class': 'bg-warning text-dark',
                    'icono': 'bi-arrow-return-left',
                    'signo': '-',
                    'cantidad': cant,
                    'documento': d.get('Documento') or f"#{d['Movimiento_ID']}",
                    'detalle': f"Retorno a Bodega ({d['Ruta']})"
                })
                
            for m in mermas:
                cant = float(m['Cantidad']) if m.get('Cantidad') is not None else 0.0
                m['Cantidad'] = cant
                timeline_items.append({
                    'fecha_raw': str(m['Fecha_Raw']),
                    'fecha': m['Fecha_Formato'],
                    'tipo': 'MERMA',
                    'tipo_texto': 'Merma en Ruta',
                    'badge_class': 'bg-danger',
                    'icono': 'bi-trash',
                    'signo': '-',
                    'cantidad': cant,
                    'documento': f"#{m['Movimiento_ID']}",
                    'detalle': f"Obs: {m.get('Observaciones') or 'Sin observación'}"
                })
                
            # Ordenar timeline por fecha ascendente y calcular saldo acumulado en camión
            timeline_items.sort(key=lambda x: x['fecha_raw'])
            saldo_acumulado = 0.0
            for item in timeline_items:
                if item['signo'] == '+':
                    saldo_acumulado += item['cantidad']
                else:
                    saldo_acumulado -= item['cantidad']
                item['saldo_acumulado'] = saldo_acumulado
                
            # Sanitizar objetos para JSON serializable
            def sanitize_dict_list(items):
                clean = []
                for item in items:
                    d = dict(item)
                    for k, v in list(d.items()):
                        if v is not None and not isinstance(v, (int, float, str, bool, list, dict)):
                            d[k] = str(v)
                    clean.append(d)
                return clean

            cargas_bodega_clean = sanitize_dict_list(cargas_bodega)
            cargas_prov_clean = sanitize_dict_list(cargas_proveedor)
            ventas_clean = sanitize_dict_list(ventas)
            devoluciones_clean = sanitize_dict_list(devoluciones)
            mermas_clean = sanitize_dict_list(mermas)

            # Cargas consolidadas para retrocompatibilidad
            cargas_consolidadas = []
            for cb in cargas_bodega_clean:
                cb_copy = dict(cb)
                cb_copy['Origen'] = 'Bodega Central'
                cargas_consolidadas.append(cb_copy)
            for cp in cargas_prov_clean:
                cp_copy = dict(cp)
                cp_copy['Origen'] = 'Proveedor'
                cargas_consolidadas.append(cp_copy)
            cargas_consolidadas.sort(key=lambda x: str(x.get('Fecha_Raw', '')), reverse=True)

            return jsonify({
                'cargas_bodega': cargas_bodega_clean,
                'cargas_proveedor': cargas_prov_clean,
                'cargas': cargas_consolidadas,
                'ventas': ventas_clean,
                'devoluciones': devoluciones_clean,
                'mermas': mermas_clean,
                'timeline': timeline_items
            })
    except Exception as e:
        logger.exception("Error en reporte_consolidado_carga_ventas_detalle: %s", e)
        return jsonify({'error': str(e)}), 500

@admin_bp.route('/admin/reporte/categoria_compras')
@admin_required
@report_handler('reporte_categoria_compras')
def reporte_categoria_compras():
    """Reporte de Compras por Categoría y Proveedor"""
    fecha_inicio, fecha_fin, periodo = get_period_date_range('dia')
    categoria_id = request.args.get('categoria_id', '')
    proveedor_id = request.args.get('proveedor_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Query de compras agrupadas por producto
        query = """
            SELECT 
                p.ID_Producto,
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                cp.Descripcion AS Categoria,
                SUM(dmi.Cantidad) AS Cantidad_Comprada,
                SUM(dmi.Subtotal) AS Monto_Comprado
            FROM movimientos_inventario mi
            JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            JOIN productos p ON dmi.ID_Producto = p.ID_Producto
            JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
            WHERE mi.Estado = 'Activa'
              AND mi.ID_TipoMovimiento = 1 -- Compra
              AND mi.ID_Empresa = %s
              AND mi.Fecha BETWEEN %s AND %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin]
        
        if categoria_id:
            query += " AND p.ID_Categoria = %s"
            params.append(categoria_id)
            
        if proveedor_id:
            query += " AND mi.ID_Proveedor = %s"
            params.append(proveedor_id)
            
        query += " GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, cp.Descripcion ORDER BY Monto_Comprado DESC, p.Descripcion"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Formatear decimales en los resultados
        for r in resultados:
            r['Cantidad_Comprada'] = float(r['Cantidad_Comprada'])
            r['Monto_Comprado'] = float(r['Monto_Comprado'])
        
        # Obtener categorías
        cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto WHERE Estado = 'Activo' ORDER BY Descripcion")
        categorias = cursor.fetchall()
        
        # Obtener proveedores de la empresa
        cursor.execute("SELECT ID_Proveedor, Nombre FROM proveedores WHERE Estado = 'ACTIVO' AND ID_Empresa = %s ORDER BY Nombre", (id_empresa,))
        proveedores = cursor.fetchall()
        
        fecha_inicio_formatted = datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y')
        fecha_fin_formatted = datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y')
        
        return resultados, 'admin/reportes/reporte_categoria_compras.html', {
            'resultados': resultados,
            'categorias': categorias,
            'proveedores': proveedores,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'fecha_inicio_formatted': fecha_inicio_formatted,
            'fecha_fin_formatted': fecha_fin_formatted,
            'categoria_id': categoria_id,
            'proveedor_id': proveedor_id,
            'periodo': periodo
        }

@admin_bp.route('/admin/reporte/categoria_ventas')
@admin_required
@report_handler('reporte_categoria_ventas')
def reporte_categoria_ventas():
    """Reporte de Ventas por Categoría"""
    fecha_inicio, fecha_fin, periodo = get_period_date_range('dia')
    categoria_id = request.args.get('categoria_id', '')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # Query de ventas agrupadas por producto
        query = """
            SELECT 
                p.ID_Producto,
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                cp.Descripcion AS Categoria,
                SUM(venta.Cantidad_Vendida) AS Cantidad_Vendida,
                SUM(venta.Monto_Vendido) AS Monto_Vendido
            FROM productos p
            JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
            JOIN (
                SELECT 
                    df.ID_Producto,
                    df.Cantidad AS Cantidad_Vendida,
                    df.Total AS Monto_Vendido
                FROM facturacion fac
                JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                  AND fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                
                UNION ALL
                
                SELECT 
                    dfr.ID_Producto,
                    dfr.Cantidad AS Cantidad_Vendida,
                    dfr.Total AS Monto_Vendido
                FROM facturacion_ruta fr
                JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  AND fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
            ) venta ON p.ID_Producto = venta.ID_Producto
            WHERE p.ID_Empresa = %s
        """
        params = [id_empresa, fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin, id_empresa]
        
        if categoria_id:
            query += " AND p.ID_Categoria = %s"
            params.append(categoria_id)
            
        query += " GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion, cp.Descripcion ORDER BY Monto_Vendido DESC, p.Descripcion"
        
        cursor.execute(query, params)
        resultados = cursor.fetchall()
        
        # Formatear decimales en los resultados
        for r in resultados:
            r['Cantidad_Vendida'] = float(r['Cantidad_Vendida'])
            r['Monto_Vendido'] = float(r['Monto_Vendido'])
        
        # Obtener categorías
        cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto WHERE Estado = 'Activo' ORDER BY Descripcion")
        categorias = cursor.fetchall()
        
        fecha_inicio_formatted = datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y')
        fecha_fin_formatted = datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y')
        
        return resultados, 'admin/reportes/reporte_categoria_ventas.html', {
            'resultados': resultados,
            'categorias': categorias,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'fecha_inicio_formatted': fecha_inicio_formatted,
            'fecha_fin_formatted': fecha_fin_formatted,
            'categoria_id': categoria_id,
            'periodo': periodo
        }

@admin_bp.route('/admin/reporte/diario')
@admin_required
@report_handler('reporte_diario')
def reporte_diario():
    """Reporte Diario Consolidado del Sistema (Finiquito Global)"""
    fecha_str = request.args.get('fecha', datetime.now().strftime('%Y-%m-%d'))
    try:
        fecha_dt = datetime.strptime(fecha_str, '%Y-%m-%d')
    except (ValueError, TypeError):
        fecha_dt = datetime.now()
        fecha_str = fecha_dt.strftime('%Y-%m-%d')
        
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # =========================================================
        # 1. VENTAS DEL DÍA (OFICINA Y RUTAS)
        # =========================================================
        # Ventas Central / Oficina (netas de descuento)
        cursor.execute("""
            SELECT 
                fac.ID_Factura,
                fac.IDCliente AS ID_Cliente,
                fac.Fecha_Creacion AS Fecha,
                'OFICINA' AS Origen,
                cl.Nombre AS Cliente,
                cl.RUC_CEDULA AS Identificacion_Cliente,
                u.NombreUsuario AS Vendedor,
                CASE WHEN fac.Credito_Contado = 0 THEN 'CONTADO' ELSE 'CREDITO' END AS Tipo_Venta,
                fac.metodos_pago,
                GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Total_Venta
            FROM facturacion fac
            INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
            LEFT JOIN clientes cl ON fac.IDCliente = cl.ID_Cliente
            LEFT JOIN usuarios u ON fac.ID_Usuario_Creacion = u.ID_Usuario
            WHERE fac.Fecha_Creacion >= %s
              AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
              AND fac.Estado = 'Activa'
              AND fac.ID_Empresa = %s
            GROUP BY fac.ID_Factura, fac.IDCliente, fac.Fecha_Creacion, cl.Nombre, cl.RUC_CEDULA, u.NombreUsuario, fac.Credito_Contado, fac.metodos_pago, fac.Descuento
            ORDER BY fac.Fecha_Creacion ASC
        """, [fecha_str, fecha_str, id_empresa])
        ventas_oficina_db = cursor.fetchall()

        # Ventas en Ruta (netas de descuento)
        cursor.execute("""
            SELECT 
                fr.ID_FacturaRuta AS ID_Factura,
                fr.ID_Cliente AS ID_Cliente,
                fr.Fecha_Creacion AS Fecha,
                'RUTA' AS Origen,
                cl.Nombre AS Cliente,
                cl.RUC_CEDULA AS Identificacion_Cliente,
                u.NombreUsuario AS Vendedor,
                CASE WHEN fr.Credito_Contado = 1 THEN 'CONTADO' ELSE 'CREDITO' END AS Tipo_Venta,
                fr.ID_MetodoPago,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Total_Venta
            FROM facturacion_ruta fr
            INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
            LEFT JOIN clientes cl ON fr.ID_Cliente = cl.ID_Cliente
            LEFT JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
            LEFT JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
            LEFT JOIN metodos_pago mp ON fr.ID_MetodoPago = mp.ID_MetodoPago
            WHERE fr.Fecha_Creacion >= %s
              AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
              AND fr.Estado = 'Activa'
              AND fr.ID_Empresa = %s
            GROUP BY fr.ID_FacturaRuta, fr.ID_Cliente, fr.Fecha_Creacion, cl.Nombre, cl.RUC_CEDULA, u.NombreUsuario, fr.Credito_Contado, fr.ID_MetodoPago, mp.Nombre, fr.Descuento
            ORDER BY fr.Fecha_Creacion ASC
        """, [fecha_str, fecha_str, id_empresa])
        ventas_ruta_db = cursor.fetchall()

        def _extraer_efectivo_oficina(metodos_raw, total_neto):
            """Determina el monto en efectivo de una venta de oficina de contado."""
            if not metodos_raw:
                return total_neto
            try:
                parsed = json.loads(metodos_raw) if isinstance(metodos_raw, (str, bytes)) else metodos_raw
                if isinstance(parsed, list):
                    efectivo_sum = 0.0
                    for item in parsed:
                        if not isinstance(item, dict):
                            continue
                        id_m = item.get('id_metodo')
                        nom = str(item.get('nombre') or '').upper()
                        if id_m == 1 or str(id_m) == '1' or 'EFECTIVO' in nom:
                            efectivo_sum += float(item.get('monto') or 0)
                    return min(efectivo_sum, total_neto)
            except (ValueError, TypeError):
                pass
            return total_neto if 'EFECTIVO' in str(metodos_raw).upper() else 0.0

        # Consolidar lista completa de ventas
        ventas_detalle_list = []
        ventas_total = 0.0
        ventas_contado = 0.0
        ventas_credito = 0.0
        ventas_normal = 0.0
        ventas_ruta = 0.0
        ventas_contado_oficina_efectivo = 0.0
        ventas_contado_ruta_efectivo = 0.0

        for v in ventas_oficina_db:
            monto = float(v['Total_Venta'] or 0)
            ventas_total += monto
            ventas_normal += monto
            if v['Tipo_Venta'] == 'CONTADO':
                ventas_contado += monto
                ventas_contado_oficina_efectivo += _extraer_efectivo_oficina(v.get('metodos_pago'), monto)
            else:
                ventas_credito += monto
            ventas_detalle_list.append({
                'id_factura': f"FAC-{v['ID_Factura']:05d}",
                'fecha': v['Fecha'],
                'origen': 'Oficina / Central',
                'cliente': v['Cliente'] or 'Consumidor Final',
                'vendedor': v['Vendedor'] or 'Administración',
                'tipo_venta': v['Tipo_Venta'],
                'total': monto
            })

        for v in ventas_ruta_db:
            monto = float(v['Total_Venta'] or 0)
            ventas_total += monto
            ventas_ruta += monto
            if v['Tipo_Venta'] == 'CONTADO':
                ventas_contado += monto
                es_ef_ruta = (
                    v.get('ID_MetodoPago') == 1
                    or v.get('ID_MetodoPago') is None
                    or 'EFECTIVO' in str(v.get('Metodo_Pago') or '').upper()
                )
                if es_ef_ruta:
                    ventas_contado_ruta_efectivo += monto
            else:
                ventas_credito += monto
            ventas_detalle_list.append({
                'id_factura': f"RUT-{v['ID_Factura']:05d}",
                'fecha': v['Fecha'],
                'origen': 'Venta en Ruta',
                'cliente': v['Cliente'] or 'Cliente de Ruta',
                'vendedor': v['Vendedor'] or 'Vendedor',
                'tipo_venta': v['Tipo_Venta'],
                'total': monto
            })

        # Ordenar todas las ventas por fecha
        ventas_detalle_list.sort(key=lambda x: str(x['fecha']))

        # =========================================================
        # 2. COBROS Y ABONOS DEL DÍA (RECAUDACIÓN UNIFICADA)
        # =========================================================
        cursor.execute("""
            SELECT 
                'ABONO_RUTA' AS Origen,
                ad.ID_Detalle AS ID,
                ad.Fecha,
                ad.ID_Cliente,
                c.Nombre AS Cliente,
                u.NombreUsuario AS Cobrador,
                ad.Monto_Aplicado AS Monto,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                ad.ID_MetodoPago,
                cxc.Num_Documento AS Factura_Referencia
            FROM abonos_detalle ad
            INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
            LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
            LEFT JOIN usuarios u ON ad.ID_Usuario = u.ID_Usuario
            LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
            LEFT JOIN cuentas_por_cobrar cxc ON ad.ID_CuentaCobrar = cxc.ID_Movimiento
            WHERE ad.Fecha >= %s
              AND ad.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND c.ID_Empresa = %s
              AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')

            UNION ALL

            SELECT 
                'ABONO_GENERAL' AS Origen,
                ag.ID_Detalle AS ID,
                ag.Fecha,
                ag.ID_Cliente,
                c.Nombre AS Cliente,
                u.NombreUsuario AS Cobrador,
                ag.Monto_Aplicado AS Monto,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                ag.ID_MetodoPago,
                cxc.Num_Documento AS Factura_Referencia
            FROM abonos_general ag
            INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
            LEFT JOIN usuarios u ON ag.ID_Usuario = u.ID_Usuario
            LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
            LEFT JOIN cuentas_por_cobrar cxc ON ag.ID_CuentaCobrar = cxc.ID_Movimiento
            WHERE ag.Fecha >= %s
              AND ag.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND c.ID_Empresa = %s
              AND COALESCE(ag.Estado, 'Activo') = 'Activo'
              AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')

            UNION ALL

            SELECT 
                'PAGO_CXC' AS Origen,
                pc.ID_Pago AS ID,
                pc.Fecha,
                cxc.ID_Cliente,
                c.Nombre AS Cliente,
                u.NombreUsuario AS Cobrador,
                pc.Monto,
                COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                pc.ID_MetodoPago,
                cxc.Num_Documento AS Factura_Referencia
            FROM pagos_cuentascobrar pc
            INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
            INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            LEFT JOIN usuarios u ON pc.ID_Usuario_Creacion = u.ID_Usuario
            LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
            WHERE pc.Fecha >= %s
              AND pc.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND COALESCE(pc.Estado, 'Activo') = 'Activo'
              AND cxc.Estado != 'Anulada'
              AND cxc.ID_Empresa = %s
            ORDER BY Fecha ASC
        """, [
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa
        ])
        abonos_db = cursor.fetchall()

        cobros_total = 0.0
        cobros_efectivo = 0.0
        cobros_bancos = 0.0
        cobros_list = []
        cobros_por_cliente_map = {}

        for ab in abonos_db:
            monto_val = float(ab['Monto'] or 0)
            cobros_total += monto_val
            metodo = ab['Metodo_Pago'] or 'Efectivo'
            es_efectivo = (ab['ID_MetodoPago'] == 1 or 'EFECTIVO' in metodo.upper())
            
            if es_efectivo:
                cobros_efectivo += monto_val
            else:
                cobros_bancos += monto_val

            # Agrupar abonos por cliente para cálculo de variaciones
            cid = ab['ID_Cliente']
            cobros_por_cliente_map[cid] = cobros_por_cliente_map.get(cid, 0.0) + monto_val

            cobros_list.append({
                'origen': ab['Origen'],
                'fecha': ab['Fecha'],
                'cliente': ab['Cliente'],
                'cobrador': ab['Cobrador'] or 'Administración',
                'metodo': metodo,
                'es_efectivo': es_efectivo,
                'factura': ab['Factura_Referencia'] or 'N/A',
                'monto': monto_val
            })

        # =========================================================
        # 3. GASTOS DEL DÍA (OFICINA Y RUTAS)
        # =========================================================
        # Gastos Generales de Oficina
        cursor.execute("""
            SELECT 
                'GASTO_OFICINA' AS origen,
                tg.Nombre AS tipo_gasto,
                sg.Nombre AS subcategoria,
                gg.Monto AS monto,
                gg.N_Factura AS factura,
                pr.Nombre AS proveedor,
                COALESCE(v.Placa, 'N/A') AS vehiculo,
                gg.Fecha,
                gg.Descripcion AS concepto,
                UPPER(COALESCE(gg.Metodo_Pago, 'EFECTIVO')) AS metodo_pago
            FROM gastos_generales gg
            JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
            LEFT JOIN proveedores pr ON gg.ID_Proveedor = pr.ID_Proveedor
            LEFT JOIN vehiculos v ON gg.ID_Vehiculo = v.ID_Vehiculo
            WHERE gg.Estado = 'Activo'
              AND gg.ID_Empresa = %s
              AND gg.Fecha = %s
        """, [id_empresa, fecha_str])
        gastos_oficina_db = cursor.fetchall()

        # Gastos de Ruta (movimientos_caja_ruta con Tipo='GASTO')
        cursor.execute("""
            SELECT 
                'GASTO_RUTA' AS origen,
                'Gasto Operativo de Ruta' AS tipo_gasto,
                r.Nombre_Ruta AS subcategoria,
                mcr.Monto AS monto,
                CONCAT('Ruta: ', r.Nombre_Ruta) AS factura,
                CONCAT('Vendedor: ', u.NombreUsuario) AS proveedor,
                COALESCE(veh.Placa, 'Ruta') AS vehiculo,
                mcr.Fecha,
                mcr.Concepto AS concepto,
                u.NombreUsuario AS vendedor,
                r.Nombre_Ruta AS ruta
            FROM movimientos_caja_ruta mcr
            JOIN asignacion_vendedores av ON mcr.ID_Asignacion = av.ID_Asignacion
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            JOIN usuarios u ON mcr.ID_Usuario = u.ID_Usuario
            LEFT JOIN vehiculos veh ON av.ID_Vehiculo = veh.ID_Vehiculo
            WHERE mcr.Tipo = 'GASTO'
              AND mcr.Estado = 'ACTIVO'
              AND av.ID_Empresa = %s
              AND mcr.Fecha >= %s
              AND mcr.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
        """, [id_empresa, fecha_str, fecha_str])
        gastos_ruta_db = cursor.fetchall()
        
        gastos_oficina_total = 0.0
        gastos_oficina_efectivo = 0.0
        gastos_ruta_total = 0.0
        gastos_list = []

        for g in gastos_oficina_db:
            monto_val = float(g['monto'] or 0)
            gastos_oficina_total += monto_val
            if str(g.get('metodo_pago') or 'EFECTIVO').upper() == 'EFECTIVO':
                gastos_oficina_efectivo += monto_val
            gastos_list.append({
                'origen': 'Oficina / Central',
                'tipo_gasto': g['tipo_gasto'],
                'subcategoria': g['subcategoria'] or 'General',
                'monto': monto_val,
                'factura': g['factura'] or 'N/A',
                'proveedor': g['proveedor'] or 'N/A',
                'vehiculo': g['vehiculo'] or 'N/A',
                'concepto': g.get('concepto') or '',
                'fecha': g['Fecha']
            })

        for g in gastos_ruta_db:
            monto_val = float(g['monto'] or 0)
            gastos_ruta_total += monto_val
            gastos_list.append({
                'origen': 'Gasto en Ruta',
                'tipo_gasto': 'Gasto de Ruta',
                'subcategoria': g['subcategoria'] or 'Ruta',
                'monto': monto_val,
                'factura': g['factura'] or 'N/A',
                'proveedor': g['proveedor'] or 'N/A',
                'vehiculo': g['vehiculo'] or 'Ruta',
                'concepto': g.get('concepto') or '',
                'fecha': g['Fecha']
            })

        gastos_total = gastos_oficina_total + gastos_ruta_total

        # =========================================================
        # 4. COMPRAS DEL DÍA (sin full-table scan en detalle)
        # =========================================================
        cursor.execute("""
            SELECT 
                mi.ID_Movimiento,
                mi.N_Factura_Externa,
                p.Nombre AS Proveedor,
                mi.Tipo_Compra,
                mi.ID_MetodoPago,
                GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - COALESCE(mi.Descuento, 0)) AS Total_Compra,
                mi.Estado
            FROM movimientos_inventario mi
            LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            WHERE mi.ID_TipoMovimiento = 1
              AND (mi.ID_Factura_Venta IS NULL OR mi.ID_Factura_Venta = 0)
              AND mi.Estado = 'Activa'
              AND mi.ID_Empresa = %s
              AND mi.Fecha = %s
            GROUP BY mi.ID_Movimiento, mi.N_Factura_Externa, p.Nombre, mi.Tipo_Compra, mi.ID_MetodoPago, mi.Descuento, mi.Estado
        """, [id_empresa, fecha_str])
        compras_dia_db = cursor.fetchall()
        
        compras_total = 0.0
        compras_contado = 0.0
        compras_contado_efectivo = 0.0
        compras_credito = 0.0
        compras_list = []
        for c in compras_dia_db:
            total_val = float(c['Total_Compra'] or 0)
            compras_total += total_val
            
            if c['Tipo_Compra'] and c['Tipo_Compra'].upper() == 'CREDITO':
                compras_credito += total_val
            else:
                compras_contado += total_val
                if c.get('ID_MetodoPago') in (None, 1):
                    compras_contado_efectivo += total_val
                
            compras_list.append({
                'id_movimiento': c['ID_Movimiento'],
                'factura': c['N_Factura_Externa'] or 'N/A',
                'proveedor': c['Proveedor'] or 'N/A',
                'tipo_compra': c['Tipo_Compra'] or 'CONTADO',
                'total': total_val
            })

        # =========================================================
        # 5. FLUJO DE CAJA CHICA Y CONCILIACIÓN DE EFECTIVO
        # =========================================================
        # Obtener apertura de caja registrada (acotado por empresa)
        cursor.execute("""
            SELECT cm.Monto, cm.Descripcion, cm.Fecha
            FROM caja_movimientos cm
            INNER JOIN usuarios u ON cm.ID_Usuario = u.ID_Usuario
            WHERE cm.Fecha >= %s
              AND cm.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND cm.Estado = 'ACTIVO'
              AND u.ID_Empresa = %s
              AND UPPER(cm.Descripcion) LIKE '%%APERTURA%%'
            ORDER BY cm.Fecha ASC
            LIMIT 1
        """, [fecha_str, fecha_str, id_empresa])
        apertura_row = cursor.fetchone()
        caja_apertura = float(apertura_row['Monto']) if apertura_row else 0.0

        # Movimientos independientes manuales en caja (que no sean facturación, abonos ni aperturas)
        cursor.execute("""
            SELECT 
                cm.ID_Movimiento,
                cm.Tipo_Movimiento,
                cm.Descripcion,
                cm.Monto,
                cm.Referencia_Documento,
                cm.Fecha
            FROM caja_movimientos cm
            INNER JOIN usuarios u ON cm.ID_Usuario = u.ID_Usuario
            WHERE cm.Fecha >= %s
              AND cm.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND cm.Estado = 'ACTIVO'
              AND u.ID_Empresa = %s
              AND cm.ID_Factura IS NULL
              AND cm.ID_Pagos_cxc IS NULL
              AND UPPER(cm.Descripcion) NOT LIKE '%%APERTURA%%'
              AND UPPER(cm.Descripcion) NOT LIKE '%%VENTA%%'
              AND UPPER(cm.Descripcion) NOT LIKE '%%ABONO%%'
              AND UPPER(cm.Descripcion) NOT LIKE '%%FACTURA%%'
              AND UPPER(cm.Descripcion) NOT LIKE '%%RUTA%%'
            ORDER BY cm.Fecha ASC
        """, [fecha_str, fecha_str, id_empresa])
        caja_movimientos_manuales = cursor.fetchall()

        caja_otras_entradas = 0.0
        caja_otras_salidas = 0.0
        caja_timeline = []

        if caja_apertura > 0:
            caja_timeline.append({
                'tipo': 'APERTURA',
                'descripcion': 'Apertura de Caja Chica del Día',
                'monto': caja_apertura,
                'referencia': 'INICIAL',
                'fecha': apertura_row['Fecha'] if apertura_row else fecha_str
            })

        # Sumar ingresos de ventas al contado en EFECTIVO (Oficina y Ruta)
        ventas_contado_efectivo = ventas_contado_oficina_efectivo + ventas_contado_ruta_efectivo

        if ventas_contado_oficina_efectivo > 0:
            caja_timeline.append({
                'tipo': 'ENTRADA',
                'descripcion': 'Ventas de Oficina al Contado (Efectivo)',
                'monto': ventas_contado_oficina_efectivo,
                'referencia': 'VENTAS-OFICINA',
                'fecha': f"{fecha_str} 12:00:00"
            })

        if ventas_contado_ruta_efectivo > 0:
            caja_timeline.append({
                'tipo': 'ENTRADA',
                'descripcion': 'Ventas de Ruta al Contado (Efectivo)',
                'monto': ventas_contado_ruta_efectivo,
                'referencia': 'VENTAS-RUTA',
                'fecha': f"{fecha_str} 17:00:00"
            })

        # Sumar abonos recibidos en efectivo
        if cobros_efectivo > 0:
            caja_timeline.append({
                'tipo': 'ENTRADA',
                'descripcion': 'Abonos y Cobranza a Clientes en Efectivo',
                'monto': cobros_efectivo,
                'referencia': 'ABONOS-EFECTIVO',
                'fecha': f"{fecha_str} 17:30:00"
            })

        # Otros movimientos manuales
        for m in caja_movimientos_manuales:
            monto_val = float(m['Monto'] or 0)
            if m['Tipo_Movimiento'] == 'ENTRADA':
                caja_otras_entradas += monto_val
            elif m['Tipo_Movimiento'] == 'SALIDA':
                caja_otras_salidas += monto_val
            caja_timeline.append({
                'tipo': m['Tipo_Movimiento'],
                'descripcion': m['Descripcion'],
                'monto': monto_val,
                'referencia': m['Referencia_Documento'] or 'N/A',
                'fecha': m['Fecha']
            })

        # Restar egresos operativos pagados en EFECTIVO (Oficina y Ruta)
        if gastos_oficina_efectivo > 0:
            caja_timeline.append({
                'tipo': 'SALIDA',
                'descripcion': 'Gastos Operativos de Oficina / Central (Efectivo)',
                'monto': gastos_oficina_efectivo,
                'referencia': 'GASTOS-OFICINA',
                'fecha': f"{fecha_str} 18:00:00"
            })

        if gastos_ruta_total > 0:
            caja_timeline.append({
                'tipo': 'SALIDA',
                'descripcion': 'Gastos Operativos en Ruta (Combustible, Viáticos, etc.)',
                'monto': gastos_ruta_total,
                'referencia': 'GASTOS-RUTA',
                'fecha': f"{fecha_str} 18:05:00"
            })

        if compras_contado_efectivo > 0:
            caja_timeline.append({
                'tipo': 'SALIDA',
                'descripcion': 'Compras a Proveedores de Contado (Efectivo)',
                'monto': compras_contado_efectivo,
                'referencia': 'COMPRAS-CONT',
                'fecha': f"{fecha_str} 18:15:00"
            })

        # Total entradas y salidas de caja consolidadas (solo efectivo físico)
        caja_total_entradas_efectivo = ventas_contado_efectivo + cobros_efectivo + caja_otras_entradas
        caja_total_salidas_efectivo = gastos_oficina_efectivo + gastos_ruta_total + compras_contado_efectivo + caja_otras_salidas
        caja_saldo_efectivo_esperado = (caja_apertura + caja_total_entradas_efectivo) - caja_total_salidas_efectivo

        # =========================================================
        # 6. CARTERA DE CLIENTES: SALDOS Y VARIACIÓN DEL DÍA
        # =========================================================
        # Créditos otorgados hoy por cliente
        creditos_por_cliente_map = {}
        for v in ventas_oficina_db:
            if v['Tipo_Venta'] == 'CREDITO':
                cid = v.get('ID_Cliente') or 0
                creditos_por_cliente_map[cid] = creditos_por_cliente_map.get(cid, 0.0) + float(v['Total_Venta'] or 0)
        for v in ventas_ruta_db:
            if v['Tipo_Venta'] == 'CREDITO':
                cid = v.get('ID_Cliente') or 0
                creditos_por_cliente_map[cid] = creditos_por_cliente_map.get(cid, 0.0) + float(v['Total_Venta'] or 0)

        # Consultar clientes con saldo actual o que tuvieron actividad hoy (acotado por empresa)
        cursor.execute("""
            SELECT 
                c.ID_Cliente,
                c.Nombre,
                c.RUC_CEDULA,
                c.Telefono,
                COALESCE(SUM(cxc.Saldo_Pendiente), 0) AS Saldo_Actual,
                SUM(CASE WHEN cxc.Fecha_Vencimiento < CURDATE() AND cxc.Saldo_Pendiente > 0 THEN 1 ELSE 0 END) AS Facturas_Vencidas,
                SUM(CASE WHEN cxc.Estado IN ('Pendiente', 'Vencida') AND cxc.Saldo_Pendiente > 0 THEN 1 ELSE 0 END) AS Facturas_Pendientes
            FROM clientes c
            LEFT JOIN cuentas_por_cobrar cxc ON c.ID_Cliente = cxc.ID_Cliente
                AND cxc.Estado IN ('Pendiente', 'Vencida')
                AND cxc.Saldo_Pendiente > 0
                AND cxc.ID_Empresa = %s
            WHERE (c.Estado = 'ACTIVO' OR c.Estado = 'Activo')
              AND c.ID_Empresa = %s
            GROUP BY c.ID_Cliente, c.Nombre, c.RUC_CEDULA, c.Telefono
            HAVING Saldo_Actual > 0 OR c.ID_Cliente IN (
                SELECT IDCliente FROM facturacion
                WHERE Fecha_Creacion >= %s AND Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND Estado = 'Activa' AND Credito_Contado = 1 AND ID_Empresa = %s
                UNION
                SELECT ID_Cliente FROM facturacion_ruta
                WHERE Fecha_Creacion >= %s AND Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND Estado = 'Activa' AND Credito_Contado = 2 AND ID_Empresa = %s
                UNION
                SELECT ad.ID_Cliente FROM abonos_detalle ad
                INNER JOIN clientes c2 ON ad.ID_Cliente = c2.ID_Cliente
                LEFT JOIN movimientos_caja_ruta mcr2 ON ad.ID_Movimiento_Caja = mcr2.ID_Movimiento
                WHERE ad.Fecha >= %s AND ad.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c2.ID_Empresa = %s
                  AND (ad.ID_Movimiento_Caja IS NULL OR mcr2.Estado = 'ACTIVO')
                UNION
                SELECT ag.ID_Cliente FROM abonos_general ag
                INNER JOIN clientes c3 ON ag.ID_Cliente = c3.ID_Cliente
                WHERE ag.Fecha >= %s AND ag.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c3.ID_Empresa = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')
            )
            ORDER BY Saldo_Actual DESC, c.Nombre ASC
        """, [
            id_empresa, id_empresa,
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa
        ])
        clientes_cartera_db = cursor.fetchall()

        clientes_cartera = []
        cxc_total_nuevos_creditos_hoy = 0.0
        cxc_total_abonos_hoy = 0.0
        cxc_clientes_con_saldo_count = 0
        cxc_clientes_vencidos_count = 0

        for cl in clientes_cartera_db:
            cid = cl['ID_Cliente']
            saldo_actual = float(cl['Saldo_Actual'] or 0)
            credito_hoy = creditos_por_cliente_map.get(cid, 0.0)
            abono_hoy = cobros_por_cliente_map.get(cid, 0.0)
            saldo_inicial = saldo_actual - credito_hoy + abono_hoy
            variacion_neta = credito_hoy - abono_hoy
            vencidas = int(cl['Facturas_Vencidas'] or 0)

            cxc_total_nuevos_creditos_hoy += credito_hoy
            cxc_total_abonos_hoy += abono_hoy
            if saldo_actual > 0:
                cxc_clientes_con_saldo_count += 1
            if vencidas > 0:
                cxc_clientes_vencidos_count += 1

            # Determinar estado y comportamiento de saldo
            if saldo_actual <= 0:
                estado_deuda = 'Al Día (Saldado)'
                estado_badge = 'bg-success'
            elif vencidas > 0:
                estado_deuda = f'Vencido ({vencidas} facturas)'
                estado_badge = 'bg-danger'
            else:
                estado_deuda = 'Al Corriente'
                estado_badge = 'bg-warning text-dark'

            if variacion_neta > 0.01:
                tipo_variacion = 'AUMENTÓ'
                variacion_class = 'text-danger fw-bold'
                variacion_icon = 'bi-arrow-up-right'
            elif variacion_neta < -0.01:
                tipo_variacion = 'DISMINUYÓ'
                variacion_class = 'text-success fw-bold'
                variacion_icon = 'bi-arrow-down-left'
            else:
                tipo_variacion = 'SIN CAMBIO'
                variacion_class = 'text-muted'
                variacion_icon = 'bi-dash'

            clientes_cartera.append({
                'id_cliente': cid,
                'codigo': f"CLI-{cid:04d}",
                'identificacion': cl['RUC_CEDULA'] or 'N/A',
                'nombre': cl['Nombre'],
                'telefono': cl['Telefono'] or 'N/A',
                'saldo_inicial': max(0.0, saldo_inicial),
                'credito_hoy': credito_hoy,
                'abono_hoy': abono_hoy,
                'saldo_actual': saldo_actual,
                'variacion_neta': variacion_neta,
                'tipo_variacion': tipo_variacion,
                'variacion_class': variacion_class,
                'variacion_icon': variacion_icon,
                'estado_deuda': estado_deuda,
                'estado_badge': estado_badge,
                'facturas_vencidas': vencidas
            })

        # --- Cuentas por Cobrar y Pagar Globales (acotado por empresa) ---
        cursor.execute("""
            SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Total
            FROM cuentas_por_cobrar
            WHERE Estado IN ('Pendiente', 'Vencida')
              AND Saldo_Pendiente > 0
              AND ID_Empresa = %s
        """, (id_empresa,))
        cxc_res = cursor.fetchone()
        cxc_saldo_total = float(cxc_res['Saldo_Total']) if cxc_res else 0.0

        cursor.execute("""
            SELECT COALESCE(SUM(cpp.Saldo_Pendiente), 0) AS Saldo_Total
            FROM cuentas_por_pagar cpp
            INNER JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
            WHERE cpp.Estado IN ('Pendiente', 'Vencida')
              AND cpp.Saldo_Pendiente > 0
              AND COALESCE(cpp.ID_Empresa, p.ID_Empresa) = %s
        """, (id_empresa,))
        cxp_res = cursor.fetchone()
        cxp_saldo_total = float(cxp_res['Saldo_Total']) if cxp_res else 0.0

        # =========================================================
        # 7. VENDEDORES Y RENDIMIENTO DE RUTA (neto de descuentos)
        # =========================================================
        cursor.execute("""
            SELECT 
                sub.ID_Usuario,
                sub.Vendedor,
                COUNT(*) AS Facturas,
                COALESCE(SUM(CASE WHEN sub.Credito_Contado = 1 THEN sub.Neto ELSE 0 END), 0) AS Ventas_Contado,
                COALESCE(SUM(CASE WHEN sub.Credito_Contado = 1 AND sub.Es_Efectivo = 1 THEN sub.Neto ELSE 0 END), 0) AS Ventas_Contado_Efectivo,
                COALESCE(SUM(CASE WHEN sub.Credito_Contado = 2 THEN sub.Neto ELSE 0 END), 0) AS Ventas_Credito,
                COALESCE(SUM(sub.Neto), 0) AS Total_Vendido
            FROM (
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    fr.ID_FacturaRuta,
                    fr.Credito_Contado,
                    CASE WHEN fr.ID_MetodoPago = 1 OR fr.ID_MetodoPago IS NULL THEN 1 ELSE 0 END AS Es_Efectivo,
                    GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                GROUP BY u.ID_Usuario, u.NombreUsuario, fr.ID_FacturaRuta, fr.Credito_Contado, fr.ID_MetodoPago, fr.Descuento
            ) sub
            GROUP BY sub.ID_Usuario, sub.Vendedor
            ORDER BY Total_Vendido DESC
        """, [fecha_str, fecha_str, id_empresa])
        vendedores_resumen_db = cursor.fetchall()

        # Gastos por vendedor en ruta hoy
        cursor.execute("""
            SELECT 
                mcr.ID_Usuario,
                COALESCE(SUM(mcr.Monto), 0) AS Gastos_Ruta
            FROM movimientos_caja_ruta mcr
            INNER JOIN asignacion_vendedores av ON mcr.ID_Asignacion = av.ID_Asignacion
            WHERE mcr.Tipo = 'GASTO'
              AND mcr.Estado = 'ACTIVO'
              AND av.ID_Empresa = %s
              AND mcr.Fecha >= %s
              AND mcr.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
            GROUP BY mcr.ID_Usuario
        """, [id_empresa, fecha_str, fecha_str])
        gastos_vendedores_map = {row['ID_Usuario']: float(row['Gastos_Ruta']) for row in cursor.fetchall()}

        # Abonos en efectivo cobrados por cada vendedor hoy (sin anulados ni cruce duplicado)
        cursor.execute("""
            SELECT 
                Cobrador_ID,
                COALESCE(SUM(Monto), 0) AS Abonos_Efectivo
            FROM (
                SELECT ad.ID_Usuario AS Cobrador_ID, ad.Monto_Aplicado AS Monto
                FROM abonos_detalle ad
                INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
                LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
                WHERE ad.Fecha >= %s
                  AND ad.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c.ID_Empresa = %s
                  AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                  AND (ad.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR ad.ID_MetodoPago IS NULL)
                
                UNION ALL
                
                SELECT ag.ID_Usuario AS Cobrador_ID, ag.Monto_Aplicado AS Monto
                FROM abonos_general ag
                INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
                LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
                WHERE ag.Fecha >= %s
                  AND ag.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c.ID_Empresa = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')
                  AND (ag.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR ag.ID_MetodoPago IS NULL)
                
                UNION ALL
                
                SELECT pc.ID_Usuario_Creacion AS Cobrador_ID, pc.Monto AS Monto
                FROM pagos_cuentascobrar pc
                INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
                WHERE pc.Fecha >= %s
                  AND pc.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND COALESCE(pc.Estado, 'Activo') = 'Activo'
                  AND cxc.Estado != 'Anulada'
                  AND cxc.ID_Empresa = %s
                  AND (pc.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR pc.ID_MetodoPago IS NULL)
            ) AS abonos
            WHERE Cobrador_ID IS NOT NULL
            GROUP BY Cobrador_ID
        """, [
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa,
            fecha_str, fecha_str, id_empresa
        ])
        abonos_vendedores_map = {row['Cobrador_ID']: float(row['Abonos_Efectivo']) for row in cursor.fetchall()}
        
        vendedores_list = []
        for v in vendedores_resumen_db:
            vid = v['ID_Usuario']
            v_contado = float(v['Ventas_Contado'])
            v_contado_efectivo = float(v['Ventas_Contado_Efectivo'])
            v_credito = float(v['Ventas_Credito'])
            v_total = float(v['Total_Vendido'])
            v_gastos = gastos_vendedores_map.get(vid, 0.0)
            v_abonos = abonos_vendedores_map.get(vid, 0.0)
            v_efectivo_neto = v_contado_efectivo + v_abonos - v_gastos
            vendedores_list.append({
                'id_usuario': vid,
                'vendedor': v['Vendedor'],
                'facturas': v['Facturas'],
                'ventas_contado': v_contado,
                'ventas_credito': v_credito,
                'abonos_efectivo': v_abonos,
                'gastos_ruta': v_gastos,
                'efectivo_neto': v_efectivo_neto,
                'total_vendido': v_total
            })

        # =========================================================
        # 8. PRODUCTOS VENDIDOS HOY Y STOCK CRÍTICO
        # =========================================================
        cursor.execute("""
            SELECT 
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                SUM(Cantidad) AS Cantidad_Vendida,
                SUM(Total) AS Monto_Total
            FROM (
                SELECT df.ID_Producto, df.Cantidad, df.Total
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                
                UNION ALL
                
                SELECT dfr.ID_Producto, dfr.Cantidad, dfr.Total
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
            ) AS det
            INNER JOIN productos p ON det.ID_Producto = p.ID_Producto
            GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion
            ORDER BY Cantidad_Vendida DESC
            LIMIT 15
        """, [fecha_str, fecha_str, id_empresa, fecha_str, fecha_str, id_empresa])
        productos_vendidos_db = cursor.fetchall()
        
        productos_vendidos = []
        for p in productos_vendidos_db:
            productos_vendidos.append({
                'codigo': p['Codigo'],
                'producto': p['Producto'],
                'cantidad': float(p['Cantidad_Vendida']),
                'total': float(p['Monto_Total'])
            })

        cursor.execute("""
            SELECT 
                p.Descripcion AS Producto,
                p.COD_Producto AS Codigo,
                SUM(COALESCE(ib.Existencias, 0)) AS Stock_Actual,
                p.Stock_Minimo
            FROM inventario_bodega ib
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            INNER JOIN productos p ON ib.ID_Producto = p.ID_Producto
            WHERE b.ID_Empresa = %s
              AND LOWER(b.Estado) = 'activa'
              AND p.ID_Empresa = %s
              AND LOWER(p.Estado) = 'activo'
            GROUP BY p.ID_Producto, p.Descripcion, p.COD_Producto, p.Stock_Minimo
            HAVING Stock_Actual <= p.Stock_Minimo
            ORDER BY Stock_Actual ASC
            LIMIT 10
        """, (id_empresa, id_empresa))
        bajo_stock_db = cursor.fetchall()
        bajo_stock = []
        for b in bajo_stock_db:
            bajo_stock.append({
                'codigo': b['Codigo'],
                'producto': b['Producto'],
                'existencias': b['Stock_Actual'],
                'stock_minimo': b['Stock_Minimo']
            })
            
        cursor.execute("SELECT COUNT(ID_Producto) AS Total_Cat FROM productos WHERE LOWER(Estado) = 'activo' AND ID_Empresa = %s", (id_empresa,))
        inv_cat = cursor.fetchone()
        inventario_total_productos = inv_cat['Total_Cat'] if inv_cat else 0

        fecha_formatted = fecha_dt.strftime('%d/%m/%Y')
        
        context = {
            'fecha': fecha_str,
            'fecha_formatted': fecha_formatted,
            # Ventas
            'ventas_total': ventas_total,
            'ventas_contado': ventas_contado,
            'ventas_credito': ventas_credito,
            'ventas_normal': ventas_normal,
            'ventas_ruta': ventas_ruta,
            'ventas_detalle': ventas_detalle_list,
            # Cobranza y Abonos
            'cobros_total': cobros_total,
            'cobros_efectivo': cobros_efectivo,
            'cobros_bancos': cobros_bancos,
            'cobros_list': cobros_list,
            # Egresos
            'gastos_total': gastos_total,
            'gastos_oficina_total': gastos_oficina_total,
            'gastos_ruta_total': gastos_ruta_total,
            'gastos': gastos_list,
            'compras_total': compras_total,
            'compras_contado': compras_contado,
            'compras_credito': compras_credito,
            'compras': compras_list,
            # Cartera y Clientes
            'clientes_cartera': clientes_cartera,
            'cxc_saldo_total': cxc_saldo_total,
            'cxp_saldo_total': cxp_saldo_total,
            'cxc_nuevos_creditos_hoy': cxc_total_nuevos_creditos_hoy,
            'cxc_abonos_recuperados_hoy': cxc_total_abonos_hoy,
            'cxc_clientes_con_saldo_count': cxc_clientes_con_saldo_count,
            'cxc_clientes_vencidos_count': cxc_clientes_vencidos_count,
            # Flujo de Caja y Efectivo
            'caja_apertura': caja_apertura,
            'caja_total_entradas': caja_total_entradas_efectivo,
            'caja_total_salidas': caja_total_salidas_efectivo,
            'caja_saldo_neto': caja_saldo_efectivo_esperado,
            'caja_movimientos': caja_timeline,
            # Vendedores, Productos, Inventario
            'vendedores': vendedores_list,
            'productos_vendidos': productos_vendidos,
            'bajo_stock': bajo_stock,
            'inventario_total_productos': inventario_total_productos
        }
        
        datos_exportar = [
            {'Metrica': 'VENTAS TOTALES', 'Valor': ventas_total},
            {'Metrica': ' - Ventas Contado (Efectivo)', 'Valor': ventas_contado},
            {'Metrica': ' - Ventas Crédito', 'Valor': ventas_credito},
            {'Metrica': ' - Ventas Oficina / Central', 'Valor': ventas_normal},
            {'Metrica': ' - Ventas en Rutas', 'Valor': ventas_ruta},
            {'Metrica': 'COBRANZA TOTAL HOY', 'Valor': cobros_total},
            {'Metrica': ' - Cobranza Efectivo', 'Valor': cobros_efectivo},
            {'Metrica': ' - Cobranza Bancos / Otros', 'Valor': cobros_bancos},
            {'Metrica': 'CUENTAS POR COBRAR (Saldo Total Global)', 'Valor': cxc_saldo_total},
            {'Metrica': ' - Nuevos Créditos Otorgados Hoy', 'Valor': cxc_total_nuevos_creditos_hoy},
            {'Metrica': ' - Abonos Recuperados Hoy', 'Valor': cxc_total_abonos_hoy},
            {'Metrica': 'COMPRAS TOTALES', 'Valor': compras_total},
            {'Metrica': ' - Compras Contado', 'Valor': compras_contado},
            {'Metrica': ' - Compras Crédito', 'Valor': compras_credito},
            {'Metrica': 'GASTOS OPERATIVOS TOTALES HOY', 'Valor': gastos_total},
            {'Metrica': ' - Gastos de Oficina / Central', 'Valor': gastos_oficina_total},
            {'Metrica': ' - Gastos Operativos de Ruta', 'Valor': gastos_ruta_total},
            {'Metrica': 'SALDO ESPERADO EN CAJA (EFECTIVO)', 'Valor': caja_saldo_efectivo_esperado}
        ]
        
        return datos_exportar, 'admin/reportes/reporte_diario.html', context


@admin_bp.route('/admin/reporte/competencia_vendedores')
@admin_required
@report_handler('reporte_competencia_vendedores')
def reporte_competencia_vendedores():
    """Reporte de competencia y ranking comercial entre vendedores y rutas"""
    fecha_inicio, fecha_fin, periodo = get_period_date_range('mes')
    ruta_id = request.args.get('ruta_id', '')
    vendedor_id = request.args.get('vendedor_id', '')
    ordenar_por = request.args.get('ordenar_por', 'efectivo')  # 'efectivo', 'ventas', 'abonos', 'contado', 'credito'
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # 1. Obtener catálogo de rutas activas de la empresa para filtros
        cursor.execute(
            "SELECT ID_Ruta, Nombre_Ruta FROM rutas WHERE Estado = 'Activa' AND ID_Empresa = %s ORDER BY Nombre_Ruta",
            (id_empresa,)
        )
        rutas_lista = cursor.fetchall()
        
        # 1.1 Obtener catálogo de vendedores de la empresa para filtros
        cursor.execute("""
            SELECT DISTINCT u.ID_Usuario, u.NombreUsuario
            FROM usuarios u
            INNER JOIN roles ro ON u.ID_Rol = ro.ID_Rol
            WHERE u.ID_Empresa = %s
              AND (ro.Nombre_Rol LIKE '%%Vendedor%%' OR u.ID_Usuario IN (
                  SELECT DISTINCT ID_Usuario_Creacion FROM facturacion WHERE ID_Empresa = %s
                  UNION
                  SELECT DISTINCT av.ID_Usuario FROM asignacion_vendedores av WHERE av.ID_Empresa = %s
              ))
              AND (u.Estado = 'ACTIVO' OR u.Estado = 'Activo' OR u.Estado IS NULL)
            ORDER BY u.NombreUsuario
        """, (id_empresa, id_empresa, id_empresa))
        vendedores_lista = cursor.fetchall()
        
        # 2. Obtener lista de vendedores activos o que tienen asignaciones
        filter_ruta_asig = ""
        filter_vendedor_asig = ""
        params_asig = []
        if ruta_id:
            filter_ruta_asig = " AND av.ID_Ruta = %s"
            params_asig.append(ruta_id)
        if vendedor_id:
            filter_vendedor_asig = " AND u.ID_Usuario = %s"
            params_asig.append(vendedor_id)
            
        cursor.execute(f"""
            SELECT DISTINCT 
                u.ID_Usuario, 
                u.NombreUsuario,
                COALESCE(GROUP_CONCAT(DISTINCT r.Nombre_Ruta SEPARATOR ', '), 'Sin Ruta Fija') AS Rutas_Asignadas
            FROM usuarios u
            INNER JOIN roles ro ON u.ID_Rol = ro.ID_Rol
            LEFT JOIN asignacion_vendedores av ON u.ID_Usuario = av.ID_Usuario AND av.Estado IN ('Activa', 'Finalizada') AND av.ID_Empresa = %s
            LEFT JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            WHERE u.ID_Empresa = %s
              AND (ro.Nombre_Rol LIKE '%%Vendedor%%' OR u.ID_Usuario IN (
                  SELECT DISTINCT ID_Usuario_Creacion
                  FROM facturacion
                  WHERE Fecha_Creacion >= %s AND Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND Estado = 'Activa'
                    AND ID_Empresa = %s
                  UNION
                  SELECT DISTINCT av2.ID_Usuario
                  FROM facturacion_ruta fr2
                  JOIN asignacion_vendedores av2 ON fr2.ID_Asignacion = av2.ID_Asignacion
                  WHERE fr2.Fecha_Creacion >= %s AND fr2.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                    AND fr2.Estado = 'Activa'
                    AND fr2.ID_Empresa = %s
              ))
            {filter_ruta_asig}
            {filter_vendedor_asig}
            GROUP BY u.ID_Usuario, u.NombreUsuario
            ORDER BY u.NombreUsuario
        """, [
            id_empresa, id_empresa,
            fecha_inicio, fecha_fin, id_empresa,
            fecha_inicio, fecha_fin, id_empresa
        ] + params_asig)
        vendedores_db = cursor.fetchall()
        
        # 3. Ventas por Vendedor (Oficina y Ruta, netas de descuento y filtradas por ruta si aplica)
        filter_oficina_ruta = " AND 1=0" if ruta_id else ""
        filter_ruta_ventas = " AND av.ID_Ruta = %s" if ruta_id else ""
        params_ventas = [id_empresa, fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin]
        if ruta_id:
            params_ventas.append(ruta_id)

        cursor.execute(f"""
            SELECT 
                Vendedor_ID,
                COALESCE(SUM(Total_Venta), 0) AS Total_Venta,
                COALESCE(SUM(CASE WHEN Tipo_Venta = 'CONTADO' THEN Total_Venta ELSE 0 END), 0) AS Ventas_Contado,
                COALESCE(SUM(CASE WHEN Tipo_Venta = 'CREDITO' THEN Total_Venta ELSE 0 END), 0) AS Ventas_Credito,
                COUNT(DISTINCT Factura_Numero) AS Total_Facturas,
                COUNT(DISTINCT ID_Cliente) AS Clientes_Atendidos,
                COALESCE(SUM(Cantidad_Total), 0) AS Unidades_Vendidas
            FROM (
                -- Facturación Normal (Oficina)
                SELECT 
                    fac.ID_Usuario_Creacion AS Vendedor_ID,
                    fac.IDCliente AS ID_Cliente,
                    CAST(fac.ID_Factura AS CHAR) AS Factura_Numero,
                    CASE WHEN fac.Credito_Contado = 0 THEN 'CONTADO' ELSE 'CREDITO' END AS Tipo_Venta,
                    SUM(df.Cantidad) AS Cantidad_Total,
                    GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Total_Venta
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                  AND fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  {filter_oficina_ruta}
                GROUP BY fac.ID_Factura, fac.ID_Usuario_Creacion, fac.IDCliente, fac.Credito_Contado, fac.Descuento
                
                UNION ALL
                
                -- Facturación en Ruta
                SELECT 
                    av.ID_Usuario AS Vendedor_ID,
                    fr.ID_Cliente AS ID_Cliente,
                    CONCAT('R-', fr.ID_FacturaRuta) AS Factura_Numero,
                    CASE WHEN fr.Credito_Contado = 1 THEN 'CONTADO' ELSE 'CREDITO' END AS Tipo_Venta,
                    SUM(dfr.Cantidad) AS Cantidad_Total,
                    GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Total_Venta
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  AND fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  {filter_ruta_ventas}
                GROUP BY fr.ID_FacturaRuta, av.ID_Usuario, fr.ID_Cliente, fr.Credito_Contado, fr.Descuento
            ) AS ventas_consolidadas
            GROUP BY Vendedor_ID
        """, params_ventas)
        ventas_stats_db = {row['Vendedor_ID']: row for row in cursor.fetchall()}
        
        # 4. Cobros / Abonos recaudados por cada Vendedor (sin anulados ni cruce duplicado, filtrados por ruta si aplica)
        filter_abonos_ruta = " AND av.ID_Ruta = %s" if ruta_id else ""
        filter_abonos_no_ruta = " AND 1=0" if ruta_id else ""
        params_abonos = [fecha_inicio, fecha_fin, id_empresa]
        if ruta_id:
            params_abonos.append(ruta_id)
        params_abonos.extend([fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin, id_empresa])

        cursor.execute(f"""
            SELECT 
                Cobrador_ID,
                COALESCE(SUM(Monto), 0) AS Total_Abonos,
                COALESCE(SUM(CASE WHEN Es_Efectivo = 1 THEN Monto ELSE 0 END), 0) AS Abonos_Efectivo,
                COALESCE(SUM(CASE WHEN Es_Efectivo = 0 THEN Monto ELSE 0 END), 0) AS Abonos_Otros
            FROM (
                -- Abonos de ruta
                SELECT 
                    ad.ID_Usuario AS Cobrador_ID,
                    ad.Monto_Aplicado AS Monto,
                    CASE WHEN ad.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR mp.Nombre LIKE '%%CONTADO%%' OR ad.ID_MetodoPago IS NULL THEN 1 ELSE 0 END AS Es_Efectivo
                FROM abonos_detalle ad
                INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
                INNER JOIN asignacion_vendedores av ON ad.ID_Asignacion = av.ID_Asignacion
                LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                LEFT JOIN metodos_pago mp ON ad.ID_MetodoPago = mp.ID_MetodoPago
                WHERE ad.Fecha >= %s
                  AND ad.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c.ID_Empresa = %s
                  AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                  {filter_abonos_ruta}
                
                UNION ALL
                
                -- Abonos generales (excluyendo duplicado de Cruce de Cuentas)
                SELECT 
                    ag.ID_Usuario AS Cobrador_ID,
                    ag.Monto_Aplicado AS Monto,
                    CASE WHEN ag.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR mp.Nombre LIKE '%%CONTADO%%' OR ag.ID_MetodoPago IS NULL THEN 1 ELSE 0 END AS Es_Efectivo
                FROM abonos_general ag
                INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
                LEFT JOIN metodos_pago mp ON ag.ID_MetodoPago = mp.ID_MetodoPago
                WHERE ag.Fecha >= %s
                  AND ag.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND c.ID_Empresa = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')
                  {filter_abonos_no_ruta}
                
                UNION ALL
                
                -- Pagos directos de CxC
                SELECT 
                    pc.ID_Usuario_Creacion AS Cobrador_ID,
                    pc.Monto AS Monto,
                    CASE WHEN pc.ID_MetodoPago = 1 OR mp.Nombre LIKE '%%Efectivo%%' OR mp.Nombre LIKE '%%CONTADO%%' OR pc.ID_MetodoPago IS NULL THEN 1 ELSE 0 END AS Es_Efectivo
                FROM pagos_cuentascobrar pc
                LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
                INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                WHERE pc.Fecha >= %s
                  AND pc.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND COALESCE(pc.Estado, 'Activo') = 'Activo'
                  AND cxc.Estado != 'Anulada'
                  AND cxc.ID_Empresa = %s
                  {filter_abonos_no_ruta}
            ) AS abonos_consolidados
            WHERE Cobrador_ID IS NOT NULL
            GROUP BY Cobrador_ID
        """, params_abonos)
        abonos_stats_db = {row['Cobrador_ID']: row for row in cursor.fetchall()}
        
        # 5. Consolidación de Competencia por Vendedor
        competidores = []
        total_ventas_global = 0.0
        total_efectivo_global = 0.0
        total_unidades_global = 0.0
        total_facturas_global = 0
        total_contado_global = 0.0
        total_credito_global = 0.0
        total_abonos_global = 0.0
        
        for v in vendedores_db:
            vid = v['ID_Usuario']
            v_stats = ventas_stats_db.get(vid, {
                'Total_Venta': 0.0,
                'Ventas_Contado': 0.0,
                'Ventas_Credito': 0.0,
                'Total_Facturas': 0,
                'Clientes_Atendidos': 0,
                'Unidades_Vendidas': 0.0
            })
            a_stats = abonos_stats_db.get(vid, {
                'Total_Abonos': 0.0,
                'Abonos_Efectivo': 0.0,
                'Abonos_Otros': 0.0
            })
            
            monto_venta = float(v_stats['Total_Venta'] or 0)
            ventas_contado = float(v_stats['Ventas_Contado'] or 0)
            ventas_credito = float(v_stats['Ventas_Credito'] or 0)
            total_facturas = int(v_stats['Total_Facturas'] or 0)
            clientes_atendidos = int(v_stats['Clientes_Atendidos'] or 0)
            unidades_vendidas = float(v_stats['Unidades_Vendidas'] or 0)
            
            total_abonos = float(a_stats['Total_Abonos'] or 0)
            abonos_efectivo = float(a_stats['Abonos_Efectivo'] or 0)
            abonos_otros = float(a_stats['Abonos_Otros'] or 0)
            
            # Efectivo total recaudado y traído por el vendedor (Ventas Contado + Abonos Efectivo)
            efectivo_total = ventas_contado + abonos_efectivo
            
            ticket_promedio = (monto_venta / total_facturas) if total_facturas > 0 else 0.0
            
            # Acumuladores globales
            total_ventas_global += monto_venta
            total_efectivo_global += efectivo_total
            total_unidades_global += unidades_vendidas
            total_facturas_global += total_facturas
            total_contado_global += ventas_contado
            total_credito_global += ventas_credito
            total_abonos_global += total_abonos
            
            competidores.append({
                'id_usuario': vid,
                'vendedor': v['NombreUsuario'],
                'rutas': v['Rutas_Asignadas'],
                'total_ventas': monto_venta,
                'ventas_contado': ventas_contado,
                'ventas_credito': ventas_credito,
                'total_facturas': total_facturas,
                'clientes_atendidos': clientes_atendidos,
                'unidades_vendidas': unidades_vendidas,
                'total_abonos': total_abonos,
                'abonos_efectivo': abonos_efectivo,
                'abonos_otros': abonos_otros,
                'efectivo_total': efectivo_total,
                'ticket_promedio': ticket_promedio,
                'porcentaje_participacion': 0.0,  # Se calcula a continuación
                'porcentaje_efectivo': (efectivo_total / (monto_venta + abonos_efectivo) * 100) if (monto_venta + abonos_efectivo) > 0 else 0.0
            })
            
        # Calcular porcentaje de participación de cada vendedor (en Efectivo y en Ventas)
        for c in competidores:
            if total_efectivo_global > 0:
                c['porcentaje_participacion_efectivo'] = round((c['efectivo_total'] / total_efectivo_global) * 100, 2)
            else:
                c['porcentaje_participacion_efectivo'] = 0.0

            if total_ventas_global > 0:
                c['porcentaje_participacion'] = round((c['total_ventas'] / total_ventas_global) * 100, 2)
            else:
                c['porcentaje_participacion'] = 0.0
                
        # 6. Ordenar competidores según el criterio monetario seleccionado (por defecto Dinero en Efectivo)
        if ordenar_por == 'ventas':
            competidores.sort(key=lambda x: (x['total_ventas'], x['efectivo_total']), reverse=True)
        elif ordenar_por == 'abonos':
            competidores.sort(key=lambda x: (x['total_abonos'], x['efectivo_total']), reverse=True)
        elif ordenar_por == 'contado':
            competidores.sort(key=lambda x: (x['ventas_contado'], x['efectivo_total']), reverse=True)
        elif ordenar_por == 'credito':
            competidores.sort(key=lambda x: (x['ventas_credito'], x['efectivo_total']), reverse=True)
        else:  # Por defecto 'efectivo'
            competidores.sort(key=lambda x: (x['efectivo_total'], x['total_ventas']), reverse=True)
            
        # Asignar posición de ranking y medallas
        for idx, c in enumerate(competidores, 1):
            c['ranking'] = idx
            if idx == 1:
                c['medalla'] = '🥇'
                c['badge_rank'] = 'bg-warning text-dark'
            elif idx == 2:
                c['medalla'] = '🥈'
                c['badge_rank'] = 'bg-secondary text-white'
            elif idx == 3:
                c['medalla'] = '🥉'
                c['badge_rank'] = 'bg-brown text-white'
            else:
                c['medalla'] = f"#{idx}"
                c['badge_rank'] = 'bg-light text-dark'
                
        # 7. Identificar líderes en categorías monetarias
        lider_efectivo = max(competidores, key=lambda x: x['efectivo_total']) if competidores and total_efectivo_global > 0 else None
        lider_ventas = max(competidores, key=lambda x: x['total_ventas']) if competidores and total_ventas_global > 0 else None
        lider_unidades = max(competidores, key=lambda x: x['unidades_vendidas']) if competidores and total_unidades_global > 0 else None
        
        # Podio (Top 3)
        podio = competidores[:3] if len(competidores) >= 3 else competidores
        
        # Formato de fechas
        fecha_inicio_formatted = datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y')
        fecha_fin_formatted = datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y')
        
        datos_exportar = [
            {
                'Ranking': c['ranking'],
                'Vendedor': c['vendedor'],
                'Rutas': c['rutas'],
                'Efectivo Recaudado (C$)': c['efectivo_total'],
                'Ventas Contado (C$)': c['ventas_contado'],
                'Cobros Cartera (C$)': c['total_abonos'],
                'Ventas Crédito (C$)': c['ventas_credito'],
                'Total Facturado (C$)': c['total_ventas'],
                '% Aporte Efectivo': f"{c['porcentaje_participacion_efectivo']}%"
            }
            for c in competidores
        ]
        
        context = {
            'competidores': competidores,
            'podio': podio,
            'lider_ventas': lider_ventas,
            'lider_efectivo': lider_efectivo,
            'lider_unidades': lider_unidades,
            'total_ventas_global': total_ventas_global,
            'total_efectivo_global': total_efectivo_global,
            'total_unidades_global': total_unidades_global,
            'total_facturas_global': total_facturas_global,
            'total_contado_global': total_contado_global,
            'total_credito_global': total_credito_global,
            'total_abonos_global': total_abonos_global,
            'rutas_lista': rutas_lista,
            'ruta_id': ruta_id,
            'vendedores_lista': vendedores_lista,
            'vendedor_id': vendedor_id,
            'ordenar_por': ordenar_por,
            'periodo': periodo,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'fecha_inicio_formatted': fecha_inicio_formatted,
            'fecha_fin_formatted': fecha_fin_formatted
        }
        
        return datos_exportar, 'admin/reportes/reporte_competencia_vendedores.html', context


@admin_bp.route('/admin/reporte/gastos_categorias')
@admin_required
@report_handler('reporte_gastos_categorias')
def reporte_gastos_categorias():
    """Reporte Ejecutivo de Gastos clasificados por Categorías y Subcategorías"""
    from collections import defaultdict
    
    fecha_inicio, fecha_fin, periodo = get_period_date_range('mes')
    tipo_id = request.args.get('tipo_id', '')
    subcategoria_id = request.args.get('subcategoria_id', '')
    origen_filtro = request.args.get('origen', 'TODOS')
    metodo_pago_filtro = request.args.get('metodo_pago', 'TODOS')
    id_empresa = get_empresa_id()
    
    with get_db_cursor(commit=False) as cursor:
        # 1. Catálogos para filtros
        cursor.execute("""
            SELECT ID_Tipo_Gasto, Nombre, Origen 
            FROM tipos_gasto 
            WHERE ID_Empresa = %s AND Estado = 'Activo'
            ORDER BY Nombre
        """, [id_empresa])
        tipos_gasto_lista = cursor.fetchall()
        
        cursor.execute("""
            SELECT sg.ID_Subcategoria, sg.Nombre, sg.ID_Tipo_Gasto, tg.Nombre AS Tipo_Nombre
            FROM subcategorias_gasto sg
            INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            WHERE tg.ID_Empresa = %s AND sg.Estado = 'Activo'
            ORDER BY tg.Nombre, sg.Nombre
        """, [id_empresa])
        subcategorias_lista = cursor.fetchall()
        
        # 2. Consultar Gastos Directos
        gastos_directos = []
        if origen_filtro in ['TODOS', 'GASTO_DIRECTO']:
            query_gd = """
                SELECT 
                    gg.ID_Gasto,
                    gg.Fecha AS Fecha,
                    CAST(gg.Monto AS DECIMAL(12,2)) AS Monto,
                    gg.Descripcion,
                    COALESCE(gg.N_Factura, 'S/F') AS Factura,
                    gg.Metodo_Pago,
                    gg.Estado,
                    tg.ID_Tipo_Gasto,
                    tg.Nombre AS Tipo_Gasto,
                    sg.ID_Subcategoria,
                    COALESCE(sg.Nombre, 'Sin Subcategoría') AS Subcategoria,
                    pr.ID_Proveedor,
                    COALESCE(pr.Nombre, 'Gasto General / No especificado') AS Proveedor,
                    v.ID_Vehiculo,
                    v.Placa AS Vehiculo_Placa,
                    u.NombreUsuario AS Usuario_Registro,
                    'GASTO_DIRECTO' AS Origen
                FROM gastos_generales gg
                INNER JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
                LEFT JOIN proveedores pr ON gg.ID_Proveedor = pr.ID_Proveedor
                LEFT JOIN vehiculos v ON gg.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN usuarios u ON gg.ID_Usuario_Registro = u.ID_Usuario
                WHERE gg.Estado = 'Activo' AND gg.ID_Empresa = %s
                  AND gg.Fecha BETWEEN %s AND %s
            """
            params_gd = [id_empresa, fecha_inicio, fecha_fin]
            
            if tipo_id and tipo_id.isdigit():
                query_gd += " AND tg.ID_Tipo_Gasto = %s"
                params_gd.append(int(tipo_id))
                
            if subcategoria_id and subcategoria_id.isdigit():
                query_gd += " AND sg.ID_Subcategoria = %s"
                params_gd.append(int(subcategoria_id))
                
            if metodo_pago_filtro != 'TODOS':
                query_gd += " AND gg.Metodo_Pago = %s"
                params_gd.append(metodo_pago_filtro)
                
            cursor.execute(query_gd, params_gd)
            gastos_directos = cursor.fetchall()
            
        # 3. Consultar Compras de Inventario (netas de descuento y respetando método de pago)
        compras_inventario = []
        if origen_filtro in ['TODOS', 'INVENTARIO'] and not subcategoria_id:
            query_inv = """
                SELECT 
                    mi.ID_Movimiento AS ID_Gasto,
                    mi.Fecha AS Fecha,
                    CAST(
                        GREATEST(
                            0,
                            COALESCE(SUM(dmi.Cantidad * dmi.Costo_Unitario), 0) -
                            COALESCE(mi.Descuento, 0) * COALESCE(
                                SUM(dmi.Cantidad * dmi.Costo_Unitario) / NULLIF(
                                    (SELECT SUM(d2.Cantidad * d2.Costo_Unitario)
                                     FROM detalle_movimientos_inventario d2
                                     WHERE d2.ID_Movimiento = mi.ID_Movimiento),
                                    0
                                ),
                                1
                            )
                        ) AS DECIMAL(12,2)
                    ) AS Monto,
                    CONCAT('Recepción de Inventario: ', COALESCE(mi.Observacion, 'Stock fábrica')) AS Descripcion,
                    COALESCE(mi.N_Factura_Externa, CONCAT('MOV-', mi.ID_Movimiento)) AS Factura,
                    UPPER(COALESCE(mp.Nombre, CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN 'CREDITO' ELSE 'TRANSFERENCIA' END)) AS Metodo_Pago,
                    mi.Estado,
                    cp.ID_Categoria AS ID_Tipo_Gasto,
                    CONCAT('Inv: ', cp.Descripcion) AS Tipo_Gasto,
                    NULL AS ID_Subcategoria,
                    'Compras de Inventario' AS Subcategoria,
                    pr.ID_Proveedor,
                    COALESCE(pr.Nombre, 'Proveedor de Fábrica') AS Proveedor,
                    NULL AS ID_Vehiculo,
                    NULL AS Vehiculo_Placa,
                    u.NombreUsuario AS Usuario_Registro,
                    'INVENTARIO' AS Origen
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                INNER JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN metodos_pago mp ON mi.ID_MetodoPago = mp.ID_MetodoPago
                LEFT JOIN proveedores pr ON mi.ID_Proveedor = pr.ID_Proveedor
                LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
                WHERE mi.ID_TipoMovimiento = 1 AND mi.Estado = 'Activa' AND mi.ID_Empresa = %s
                  AND mi.Fecha BETWEEN %s AND %s
            """
            params_inv = [id_empresa, fecha_inicio, fecha_fin]

            if metodo_pago_filtro != 'TODOS':
                if metodo_pago_filtro.upper() == 'EFECTIVO':
                    query_inv += " AND (mi.ID_MetodoPago = 1 OR UPPER(COALESCE(mp.Nombre, '')) = 'EFECTIVO')"
                else:
                    query_inv += " AND UPPER(COALESCE(mp.Nombre, CASE WHEN mi.Tipo_Compra = 'CREDITO' THEN 'CREDITO' ELSE 'TRANSFERENCIA' END)) = %s"
                    params_inv.append(metodo_pago_filtro.upper())
            
            # Si se filtró por un tipo de gasto de inventario específico
            if tipo_id and tipo_id.isdigit():
                # Comprobar si ese tipo_id mapea a categoría de inventario
                cursor.execute(
                    "SELECT ID_Categoria_Inventario FROM tipos_gasto WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s",
                    [int(tipo_id), id_empresa]
                )
                tipo_row = cursor.fetchone()
                if tipo_row and tipo_row['ID_Categoria_Inventario']:
                    query_inv += " AND cp.ID_Categoria = %s"
                    params_inv.append(tipo_row['ID_Categoria_Inventario'])
                else:
                    query_inv += " AND 1=0"  # No coincide con inventario
                    
            query_inv += " GROUP BY mi.ID_Movimiento, mi.Fecha, mi.Observacion, mi.N_Factura_Externa, mi.Descuento, mi.Tipo_Compra, mi.ID_MetodoPago, mp.Nombre, mi.Estado, cp.ID_Categoria, cp.Descripcion, pr.ID_Proveedor, pr.Nombre, u.NombreUsuario"
            
            cursor.execute(query_inv, params_inv)
            compras_inventario = cursor.fetchall()
            
        # 4. Unificar registros
        todos_los_gastos = []
        for g in gastos_directos:
            todos_los_gastos.append({
                'id_gasto': g['ID_Gasto'],
                'fecha': g['Fecha'].strftime('%Y-%m-%d') if hasattr(g['Fecha'], 'strftime') else str(g['Fecha']),
                'fecha_formatted': g['Fecha'].strftime('%d/%m/%Y') if hasattr(g['Fecha'], 'strftime') else str(g['Fecha']),
                'monto': float(g['Monto'] or 0),
                'descripcion': g['Descripcion'] or '',
                'factura': g['Factura'] or 'S/F',
                'metodo_pago': g['Metodo_Pago'] or 'EFECTIVO',
                'tipo_gasto': g['Tipo_Gasto'] or 'Sin Categoría',
                'subcategoria': g['Subcategoria'] or 'General',
                'proveedor': g['Proveedor'] or 'N/A',
                'vehiculo': g['Vehiculo_Placa'] or '-',
                'usuario': g['Usuario_Registro'] or 'Admin',
                'origen': g['Origen']
            })
            
        for g in compras_inventario:
            todos_los_gastos.append({
                'id_gasto': g['ID_Gasto'],
                'fecha': g['Fecha'].strftime('%Y-%m-%d') if hasattr(g['Fecha'], 'strftime') else str(g['Fecha']),
                'fecha_formatted': g['Fecha'].strftime('%d/%m/%Y') if hasattr(g['Fecha'], 'strftime') else str(g['Fecha']),
                'monto': float(g['Monto'] or 0),
                'descripcion': g['Descripcion'] or '',
                'factura': g['Factura'] or 'S/F',
                'metodo_pago': g['Metodo_Pago'] or 'TRANSFERENCIA',
                'tipo_gasto': g['Tipo_Gasto'] or 'Inventario',
                'subcategoria': g['Subcategoria'] or 'Compras',
                'proveedor': g['Proveedor'] or 'Fábrica',
                'vehiculo': '-',
                'usuario': g['Usuario_Registro'] or 'Bodega',
                'origen': g['Origen']
            })
            
        # Ordenar por fecha descendente
        todos_los_gastos.sort(key=lambda x: x['fecha'], reverse=True)
        
        # 5. Métricas Globales
        total_gastos = sum(g['monto'] for g in todos_los_gastos)
        total_directos = sum(g['monto'] for g in todos_los_gastos if g['origen'] == 'GASTO_DIRECTO')
        total_inventario = sum(g['monto'] for g in todos_los_gastos if g['origen'] == 'INVENTARIO')
        cantidad_transacciones = len(todos_los_gastos)
        promedio_transaccion = (total_gastos / cantidad_transacciones) if cantidad_transacciones > 0 else 0.0
        
        # 6. Agrupación por Categoría / Tipo de Gasto
        categorias_dict = {}
        for g in todos_los_gastos:
            cat_name = g['tipo_gasto']
            sub_name = g['subcategoria']
            monto = g['monto']
            
            if cat_name not in categorias_dict:
                categorias_dict[cat_name] = {
                    'nombre': cat_name,
                    'origen': g['origen'],
                    'total': 0.0,
                    'cantidad': 0,
                    'porcentaje': 0.0,
                    'subcategorias': {}
                }
                
            categorias_dict[cat_name]['total'] += monto
            categorias_dict[cat_name]['cantidad'] += 1
            
            if sub_name not in categorias_dict[cat_name]['subcategorias']:
                categorias_dict[cat_name]['subcategorias'][sub_name] = {
                    'nombre': sub_name,
                    'total': 0.0,
                    'cantidad': 0,
                    'porcentaje_en_categoria': 0.0
                }
            categorias_dict[cat_name]['subcategorias'][sub_name]['total'] += monto
            categorias_dict[cat_name]['subcategorias'][sub_name]['cantidad'] += 1
            
        # Calcular porcentajes
        categorias_lista = []
        for cat_name, cat_data in categorias_dict.items():
            cat_data['porcentaje'] = round((cat_data['total'] / total_gastos * 100), 2) if total_gastos > 0 else 0.0
            
            # Subcategorías list
            sub_list = []
            for sub_name, sub_data in cat_data['subcategorias'].items():
                sub_data['porcentaje_en_categoria'] = round((sub_data['total'] / cat_data['total'] * 100), 2) if cat_data['total'] > 0 else 0.0
                sub_list.append(sub_data)
                
            sub_list.sort(key=lambda x: x['total'], reverse=True)
            cat_data['subcategorias_lista'] = sub_list
            categorias_lista.append(cat_data)
            
        categorias_lista.sort(key=lambda x: x['total'], reverse=True)
        categoria_top = categorias_lista[0] if categorias_lista else None
        
        # 7. Agrupación por Método de Pago
        metodos_dict = defaultdict(lambda: {'total': 0.0, 'cantidad': 0, 'porcentaje': 0.0})
        for g in todos_los_gastos:
            mp = g['metodo_pago'] or 'EFECTIVO'
            metodos_dict[mp]['total'] += g['monto']
            metodos_dict[mp]['cantidad'] += 1
            
        metodos_pago_lista = []
        for mp, mdata in metodos_dict.items():
            mdata['nombre'] = mp
            mdata['porcentaje'] = round((mdata['total'] / total_gastos * 100), 2) if total_gastos > 0 else 0.0
            metodos_pago_lista.append(mdata)
        metodos_pago_lista.sort(key=lambda x: x['total'], reverse=True)
        
        # 8. Evolución Temporal Diaria (para gráfico)
        fechas_dict = defaultdict(float)
        for g in todos_los_gastos:
            fechas_dict[g['fecha']] += g['monto']
            
        fechas_sorted = sorted(fechas_dict.keys())
        chart_labels = [datetime.strptime(f, '%Y-%m-%d').strftime('%d/%m') for f in fechas_sorted]
        chart_values = [round(fechas_dict[f], 2) for f in fechas_sorted]
        
        # Gráfico de Dona por Categorías
        chart_cat_labels = [c['nombre'] for c in categorias_lista[:8]]
        chart_cat_values = [round(c['total'], 2) for c in categorias_lista[:8]]
        
        # Si hay más de 8 categorías, agrupar resto en "Otras"
        if len(categorias_lista) > 8:
            otras_total = sum(c['total'] for c in categorias_lista[8:])
            chart_cat_labels.append('Otras Categorías')
            chart_cat_values.append(round(otras_total, 2))
            
        # 9. Datos para Exportar (CSV/Excel/PDF)
        datos_exportar = [
            {
                'Fecha': g['fecha_formatted'],
                'Categoría (Tipo)': g['tipo_gasto'],
                'Subcategoría': g['subcategoria'],
                'Descripción': g['descripcion'],
                'Factura': g['factura'],
                'Método Pago': g['metodo_pago'],
                'Proveedor / Taller': g['proveedor'],
                'Vehículo': g['vehiculo'],
                'Usuario': g['usuario'],
                'Origen': g['origen'],
                'Monto (C$)': g['monto']
            }
            for g in todos_los_gastos
        ]
        
        context = {
            'gastos': todos_los_gastos,
            'categorias_lista': categorias_lista,
            'metodos_pago_lista': metodos_pago_lista,
            'total_gastos': total_gastos,
            'total_directos': total_directos,
            'total_inventario': total_inventario,
            'cantidad_transacciones': cantidad_transacciones,
            'promedio_transaccion': promedio_transaccion,
            'categoria_top': categoria_top,
            'tipos_gasto_lista': tipos_gasto_lista,
            'subcategorias_lista': subcategorias_lista,
            'tipo_id': tipo_id,
            'subcategoria_id': subcategoria_id,
            'origen_filtro': origen_filtro,
            'metodo_pago_filtro': metodo_pago_filtro,
            'periodo': periodo,
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'fecha_inicio_formatted': datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y') if fecha_inicio else '',
            'fecha_fin_formatted': datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y') if fecha_fin else '',
            'chart_labels': json.dumps(chart_labels),
            'chart_values': json.dumps(chart_values),
            'chart_cat_labels': json.dumps(chart_cat_labels),
            'chart_cat_values': json.dumps(chart_cat_values),
            'titulo': "Reporte de Gastos por Categorías"
        }
        
        return datos_exportar, 'admin/reportes/reporte_gastos_categorias.html', context


@admin_bp.route('/admin/reporte/auditoria')
@admin_required
@report_handler('expediente_auditoria_fiscal')
def reporte_auditoria():
    """Centro de Auditoría Integral y Cumplimiento Fiscal (Vista Interactiva + Exportación Excel Multipestaña / PDF)"""
    import io
    from flask import make_response
    fecha_inicio, fecha_fin, periodo = get_period_date_range('mes')
    formato = request.args.get('formato', 'html')
    id_empresa = get_empresa_id()

    with get_db_cursor(commit=False) as cursor:
        # 1. TODAS LAS FACTURAS EMITIDAS (OFICINA Y RUTA - ACTIVAS Y ANULADAS) PARA VERIFICAR CORRELATIVIDAD
        cursor.execute("""
            SELECT 
                Origen,
                ID_Raw,
                Numero_Documento,
                DATE_FORMAT(Fecha_Emision, '%Y-%m-%d %H:%i') AS Fecha_Emision,
                Cliente,
                RUC_Cliente,
                Vendedor,
                Condicion_Pago,
                Estado,
                ROUND(Subtotal_Bruto, 2) AS Subtotal_Bruto,
                ROUND(Descuento, 2) AS Descuento,
                ROUND(GREATEST(0, Subtotal_Bruto - Descuento), 2) AS Total_Neto,
                Observacion
            FROM (
                SELECT 
                    'OFICINA' AS Origen,
                    fac.ID_Factura AS ID_Raw,
                    CONCAT('FAC-', LPAD(fac.ID_Factura, 5, '0')) AS Numero_Documento,
                    fac.Fecha_Creacion AS Fecha_Emision,
                    COALESCE(c.Nombre, 'Consumidor Final') AS Cliente,
                    COALESCE(c.RUC_CEDULA, 'N/A') AS RUC_Cliente,
                    COALESCE(u.NombreUsuario, 'Sistema') AS Vendedor,
                    CASE WHEN fac.Credito_Contado = 0 THEN 'CONTADO' WHEN fac.Credito_Contado = 1 THEN 'CREDITO' ELSE 'REPARTO' END AS Condicion_Pago,
                    fac.Estado AS Estado,
                    COALESCE(SUM(df.Total), 0) AS Subtotal_Bruto,
                    COALESCE(fac.Descuento, 0) AS Descuento,
                    COALESCE(fac.Observacion, '') AS Observacion
                FROM facturacion fac
                LEFT JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                LEFT JOIN clientes c ON fac.IDCliente = c.ID_Cliente
                LEFT JOIN usuarios u ON fac.ID_Usuario_Creacion = u.ID_Usuario
                WHERE fac.Fecha_Creacion >= %s
                  AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, fac.Fecha_Creacion, c.Nombre, c.RUC_CEDULA, u.NombreUsuario, fac.Credito_Contado, fac.Estado, fac.Descuento, fac.Observacion

                UNION ALL

                SELECT 
                    'RUTA' AS Origen,
                    fr.ID_FacturaRuta AS ID_Raw,
                    CONCAT('RUT-', LPAD(fr.ID_FacturaRuta, 5, '0')) AS Numero_Documento,
                    fr.Fecha_Creacion AS Fecha_Emision,
                    COALESCE(c.Nombre, 'Cliente Ruta') AS Cliente,
                    COALESCE(c.RUC_CEDULA, 'N/A') AS RUC_Cliente,
                    COALESCE(u.NombreUsuario, 'Vendedor') AS Vendedor,
                    CASE WHEN fr.Credito_Contado = 1 THEN 'CONTADO' ELSE 'CREDITO' END AS Condicion_Pago,
                    fr.Estado AS Estado,
                    COALESCE(SUM(dfr.Total), 0) AS Subtotal_Bruto,
                    COALESCE(fr.Descuento, 0) AS Descuento,
                    COALESCE(fr.Observacion, '') AS Observacion
                FROM facturacion_ruta fr
                LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                LEFT JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                LEFT JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                LEFT JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE fr.Fecha_Creacion >= %s
                  AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)
                  AND fr.ID_Empresa = %s
                GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, c.Nombre, c.RUC_CEDULA, u.NombreUsuario, fr.Credito_Contado, fr.Estado, fr.Descuento, fr.Observacion
            ) AS libro_ventas
            ORDER BY Origen ASC, ID_Raw ASC
        """, [fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin, id_empresa])
        facturas_auditoria = cursor.fetchall()

        # Verificar saltos de correlatividad en Oficina y en Ruta dentro del rango
        ids_oficina = sorted([int(f['ID_Raw']) for f in facturas_auditoria if f['Origen'] == 'OFICINA'])
        ids_ruta = sorted([int(f['ID_Raw']) for f in facturas_auditoria if f['Origen'] == 'RUTA'])

        def detectar_saltos(lista_ids):
            saltos = []
            for i in range(1, len(lista_ids)):
                if lista_ids[i] - lista_ids[i - 1] > 1:
                    for faltante in range(lista_ids[i - 1] + 1, lista_ids[i]):
                        saltos.append(faltante)
            return saltos

        saltos_oficina = detectar_saltos(ids_oficina)
        saltos_ruta = detectar_saltos(ids_ruta)

        # 2. REGISTRO DE FACTURAS ANULADAS Y MOTIVOS (log_anulaciones + facturas con Estado='Anulada')
        cursor.execute("""
            SELECT 
                la.ID_Log,
                UPPER(la.Tipo) AS Origen,
                CASE WHEN LOWER(la.Tipo) = 'ruta' THEN CONCAT('RUT-', LPAD(la.ID_Factura, 5, '0')) ELSE CONCAT('FAC-', LPAD(la.ID_Factura, 5, '0')) END AS Numero_Documento,
                DATE_FORMAT(la.Fecha_Anulacion, '%Y-%m-%d %H:%i:%S') AS Fecha_Anulacion,
                COALESCE(u.NombreUsuario, 'Admin') AS Usuario_Autoriza,
                la.Motivo
            FROM log_anulaciones la
            LEFT JOIN usuarios u ON la.ID_Usuario_Anula = u.ID_Usuario
            WHERE la.Fecha_Anulacion >= %s
              AND la.Fecha_Anulacion < DATE_ADD(%s, INTERVAL 1 DAY)
              AND la.ID_Empresa = %s
            ORDER BY la.Fecha_Anulacion DESC
        """, [fecha_inicio, fecha_fin, id_empresa])
        anulaciones_log = cursor.fetchall()

        # 3. LIBRO DE COMPRAS Y GASTOS RESPALDADOS CON FACTURA
        cursor.execute("""
            SELECT 
                'COMPRA INVENTARIO' AS Tipo_Egreso,
                DATE_FORMAT(mi.Fecha, '%Y-%m-%d') AS Fecha,
                COALESCE(mi.N_Factura_Externa, CONCAT('MOV-', mi.ID_Movimiento)) AS Numero_Factura,
                COALESCE(p.Nombre, 'Proveedor General') AS Proveedor,
                COALESCE(p.RUC_CEDULA, 'N/A') AS RUC_Proveedor,
                COALESCE(mi.Tipo_Compra, 'CONTADO') AS Condicion,
                ROUND(GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - COALESCE(mi.Descuento, 0)), 2) AS Monto_Total,
                mi.Estado,
                COALESCE(u.NombreUsuario, 'Sistema') AS Registrado_Por
            FROM movimientos_inventario mi
            INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            LEFT JOIN proveedores p ON mi.ID_Proveedor = p.ID_Proveedor
            LEFT JOIN usuarios u ON mi.ID_Usuario_Creacion = u.ID_Usuario
            WHERE mi.ID_TipoMovimiento = 1
              AND mi.ID_Empresa = %s
              AND mi.Fecha BETWEEN %s AND %s
            GROUP BY mi.ID_Movimiento, mi.Fecha, mi.N_Factura_Externa, p.Nombre, p.RUC_CEDULA, mi.Tipo_Compra, mi.Descuento, mi.Estado, u.NombreUsuario

            UNION ALL

            SELECT 
                CONCAT('GASTO: ', tg.Nombre) AS Tipo_Egreso,
                DATE_FORMAT(gg.Fecha, '%Y-%m-%d') AS Fecha,
                COALESCE(gg.N_Factura, 'S/F') AS Numero_Factura,
                COALESCE(pr.Nombre, 'Gasto Operativo') AS Proveedor,
                COALESCE(pr.RUC_CEDULA, 'N/A') AS RUC_Proveedor,
                COALESCE(gg.Metodo_Pago, 'EFECTIVO') AS Condicion,
                ROUND(gg.Monto, 2) AS Monto_Total,
                gg.Estado,
                COALESCE(u.NombreUsuario, 'Admin') AS Registrado_Por
            FROM gastos_generales gg
            INNER JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            LEFT JOIN proveedores pr ON gg.ID_Proveedor = pr.ID_Proveedor
            LEFT JOIN usuarios u ON gg.ID_Usuario_Registro = u.ID_Usuario
            WHERE gg.ID_Empresa = %s
              AND gg.Fecha BETWEEN %s AND %s
            ORDER BY Fecha DESC
        """, [id_empresa, fecha_inicio, fecha_fin, id_empresa, fecha_inicio, fecha_fin])
        compras_gastos_auditoria = cursor.fetchall()

        # 4. RESUMEN DE KARDEX DE INVENTARIO (ENTRADAS VS SALIDAS EN EL PERÍODO)
        cursor.execute("""
            SELECT 
                p.COD_Producto AS Codigo,
                p.Descripcion AS Producto,
                ROUND(SUM(CASE WHEN UPPER(COALESCE(cm.Adicion, '')) IN ('ENTRADA', 'SUMA') OR cm.Letra IN ('E', 'C', 'TE', 'AP', 'EC') THEN ABS(dmi.Cantidad) ELSE 0 END), 2) AS Entradas_Periodo,
                ROUND(SUM(CASE WHEN UPPER(COALESCE(cm.Adicion, '')) IN ('SALIDA', 'RESTA') OR cm.Letra IN ('S', 'V', 'TS', 'T', 'AN', 'SA', 'ME') THEN ABS(dmi.Cantidad) ELSE 0 END), 2) AS Salidas_Periodo,
                ROUND(COALESCE((
                    SELECT SUM(ib.Existencias)
                    FROM inventario_bodega ib
                    INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
                    WHERE ib.ID_Producto = p.ID_Producto
                      AND b.ID_Empresa = %s
                      AND LOWER(b.Estado) = 'activa'
                ), 0), 2) AS Stock_Bodega_Actual
            FROM movimientos_inventario mi
            INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
            INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
            INNER JOIN catalogo_movimientos cm ON mi.ID_TipoMovimiento = cm.ID_TipoMovimiento
            WHERE mi.Estado = 'Activa'
              AND mi.ID_Empresa = %s
              AND mi.Fecha BETWEEN %s AND %s
            GROUP BY p.ID_Producto, p.COD_Producto, p.Descripcion
            ORDER BY Salidas_Periodo DESC
        """, [id_empresa, id_empresa, fecha_inicio, fecha_fin])
        kardex_resumen = cursor.fetchall()

        # 5. BITÁCORA DE SEGURIDAD, ACCESOS Y OPERACIONES CRÍTICAS
        cursor.execute("""
            SELECT 
                b.ID_Bitacora,
                DATE_FORMAT(b.Fecha, '%Y-%m-%d %H:%i:%S') AS Fecha_Hora,
                COALESCE(u.NombreUsuario, 'Sistema') AS Usuario,
                COALESCE(b.Modulo, 'GENERAL') AS Modulo,
                COALESCE(b.Accion, '') AS Accion,
                COALESCE(b.IP_Acceso, '127.0.0.1') AS IP_Acceso
            FROM bitacora b
            INNER JOIN usuarios u ON b.ID_Usuario = u.ID_Usuario
            WHERE b.Fecha >= %s
              AND b.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)
              AND u.ID_Empresa = %s
            ORDER BY b.Fecha DESC
            LIMIT 500
        """, [fecha_inicio, fecha_fin, id_empresa])
        bitacora_auditoria = cursor.fetchall()

        # 6. MÉTRICAS EJECUTIVAS DE AUDITORÍA
        facturas_activas = [f for f in facturas_auditoria if f['Estado'] == 'Activa']
        facturas_anuladas = [f for f in facturas_auditoria if f['Estado'] == 'Anulada']
        total_facturado_activo = sum(float(f['Total_Neto'] or 0) for f in facturas_activas)
        total_facturado_anulado = sum(float(f['Total_Neto'] or 0) for f in facturas_anuladas)
        total_egresos_respaldados = sum(float(c['Monto_Total'] or 0) for c in compras_gastos_auditoria if c['Estado'] in ('Activa', 'Activo'))

        # Si el usuario solicita descarga de EXPEDIENTE COMPLETO EN EXCEL (Multipestaña)
        if formato == 'expediente_excel':
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill

            wb = openpyxl.Workbook()
            header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
            header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

            def llenar_hoja(ws, titulo_hoja, filas_dict):
                ws.title = titulo_hoja
                if not filas_dict:
                    ws.append(["Sin registros en el período seleccionado"])
                    return
                headers = list(filas_dict[0].keys())
                ws.append(headers)
                for col_num in range(1, len(headers) + 1):
                    cell = ws.cell(row=1, column=col_num)
                    cell.fill = header_fill
                    cell.font = header_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                for r in filas_dict:
                    ws.append([r[k] if r[k] is not None else "" for k in headers])
                for col in ws.columns:
                    col_letter = openpyxl.utils.get_column_letter(col[0].column)
                    max_len = max((len(str(c.value or "")) for c in col), default=10)
                    ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 48)

            # Hoja 1: Carátula Resumen
            resumen_rows = [
                {'Indicador de Auditoría': 'Período Auditado', 'Valor': f"{fecha_inicio} al {fecha_fin}"},
                {'Indicador de Auditoría': 'Total Facturas Emitidas (Oficina + Ruta)', 'Valor': len(facturas_auditoria)},
                {'Indicador de Auditoría': 'Facturas Activas', 'Valor': len(facturas_activas)},
                {'Indicador de Auditoría': 'Facturas Anuladas (Con Respaldo)', 'Valor': len(facturas_anuladas)},
                {'Indicador de Auditoría': 'Saltos de Correlatividad Detectados (Oficina)', 'Valor': len(saltos_oficina)},
                {'Indicador de Auditoría': 'Saltos de Correlatividad Detectados (Ruta)', 'Valor': len(saltos_ruta)},
                {'Indicador de Auditoría': 'Monto Total Ventas Activas (C$)', 'Valor': round(total_facturado_activo, 2)},
                {'Indicador de Auditoría': 'Monto Total Facturas Anuladas (C$)', 'Valor': round(total_facturado_anulado, 2)},
                {'Indicador de Auditoría': 'Total Compras y Gastos Respaldados (C$)', 'Valor': round(total_egresos_respaldados, 2)},
                {'Indicador de Auditoría': 'Eventos Registrados en Bitácora de Seguridad', 'Valor': len(bitacora_auditoria)},
            ]
            llenar_hoja(wb.active, "1_Resumen_Ejecutivo", resumen_rows)
            llenar_hoja(wb.create_sheet(), "2_Libro_Facturacion", facturas_auditoria)
            llenar_hoja(wb.create_sheet(), "3_Historial_Anulaciones", anulaciones_log)
            llenar_hoja(wb.create_sheet(), "4_Compras_y_Gastos", compras_gastos_auditoria)
            llenar_hoja(wb.create_sheet(), "5_Kardex_Inventario", kardex_resumen)
            llenar_hoja(wb.create_sheet(), "6_Bitacora_Seguridad", bitacora_auditoria)

            output = io.BytesIO()
            wb.save(output)
            output.seek(0)
            response = make_response(output.getvalue())
            response.headers['Content-Disposition'] = f'attachment; filename=Expediente_Auditoria_FerDel_{fecha_inicio}_{fecha_fin}.xlsx'
            response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            return response

        fecha_inicio_formatted = datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y')
        fecha_fin_formatted = datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y')

        context = {
            'fecha_inicio': fecha_inicio,
            'fecha_fin': fecha_fin,
            'fecha_inicio_formatted': fecha_inicio_formatted,
            'fecha_fin_formatted': fecha_fin_formatted,
            'periodo': periodo,
            'facturas_auditoria': facturas_auditoria,
            'facturas_activas_count': len(facturas_activas),
            'facturas_anuladas_count': len(facturas_anuladas),
            'total_facturado_activo': total_facturado_activo,
            'total_facturado_anulado': total_facturado_anulado,
            'total_egresos_respaldados': total_egresos_respaldados,
            'saltos_oficina': saltos_oficina,
            'saltos_ruta': saltos_ruta,
            'anulaciones_log': anulaciones_log,
            'compras_gastos_auditoria': compras_gastos_auditoria,
            'kardex_resumen': kardex_resumen,
            'bitacora_auditoria': bitacora_auditoria,
        }

        return facturas_auditoria, 'admin/reportes/reporte_auditoria.html', context


@admin_bp.route('/admin/reporte/general_consolidado')
@admin_required
@bitacora_decorator('REPORTE_GENERAL_CONSOLIDADO')
def reporte_general_consolidado():
    """Reporte General Consolidado (vista previa HTML y exportación única en PDF)."""
    from helpers.export import exportar_pdf_general_consolidado

    id_empresa = get_empresa_id()
    hoy_str = date.today().strftime('%Y-%m-%d')
    inicio_mes_str = date.today().replace(day=1).strftime('%Y-%m-%d')

    todo_historico = request.args.get('todo') == '1'
    fecha_inicio = _validar_fecha(request.args.get('fecha_inicio'), inicio_mes_str)
    fecha_fin = _validar_fecha(request.args.get('fecha_fin'), hoy_str)
    if fecha_inicio > fecha_fin:
        fecha_inicio, fecha_fin = fecha_fin, fecha_inicio

    aplicar = request.args.get('aplicar') == '1' or request.args.get('formato') == 'pdf'
    secciones = {
        'resumen': (request.args.get('sec_resumen') == '1') if aplicar else True,
        'clientes': (request.args.get('sec_clientes') == '1') if aplicar else True,
        'ventas': (request.args.get('sec_ventas') == '1') if aplicar else True,
        'vendedores': (request.args.get('sec_vendedores') == '1') if aplicar else True,
        'proveedores_caja': (request.args.get('sec_proveedores_caja') == '1') if aplicar else True,
        'cruces': (request.args.get('sec_cruces') == '1') if aplicar else True,
    }
    if not any(secciones.values()):
        secciones['resumen'] = True

    with get_db_cursor(commit=False) as cursor:
        cursor.execute("SELECT Nombre_Empresa FROM empresa WHERE ID_Empresa = %s", (id_empresa,))
        emp_row = cursor.fetchone() or {}
        empresa_nombre = emp_row.get('Nombre_Empresa') or 'FerDel'

        # 1. Clientes con sus saldos actualizados
        cursor.execute("""
            SELECT
                c.ID_Cliente,
                c.Nombre,
                COALESCE(c.Telefono, 'N/A') AS Telefono,
                COALESCE(c.perfil_cliente, 'General') AS Perfil,
                COALESCE(c.Saldo_Pendiente_Total, 0) AS Saldo_Actual,
                COUNT(cxc.ID_Movimiento) AS Docs_Pendientes,
                COALESCE(SUM(
                    CASE
                        WHEN cxc.Fecha_Vencimiento IS NOT NULL AND cxc.Fecha_Vencimiento < CURDATE()
                        THEN cxc.Saldo_Pendiente
                        ELSE 0
                    END
                ), 0) AS Monto_Vencido
            FROM clientes c
            LEFT JOIN cuentas_por_cobrar cxc
                ON c.ID_Cliente = cxc.ID_Cliente
               AND cxc.ID_Empresa = %s
               AND cxc.Saldo_Pendiente > 0
               AND cxc.Estado != 'Anulada'
            WHERE c.ID_Empresa = %s
              AND c.Estado = 'ACTIVO'
            GROUP BY c.ID_Cliente, c.Nombre, c.Telefono, c.perfil_cliente, c.Saldo_Pendiente_Total
            HAVING Saldo_Actual > 0.005 OR Docs_Pendientes > 0
            ORDER BY Saldo_Actual DESC, c.Nombre ASC
        """, (id_empresa, id_empresa))
        clientes_saldos = cursor.fetchall() or []
        saldo_cxc_total = sum(float(c.get('Saldo_Actual') or 0) for c in clientes_saldos)

        # 2. Ventas del período (Oficina + Ruta)
        filtro_fac_fecha = "" if todo_historico else "AND fac.Fecha_Creacion >= %s AND fac.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)"
        filtro_ruta_fecha = "" if todo_historico else "AND fr.Fecha_Creacion >= %s AND fr.Fecha_Creacion < DATE_ADD(%s, INTERVAL 1 DAY)"
        params_ventas = (
            [id_empresa] if todo_historico else [fecha_inicio, fecha_fin, id_empresa]
        ) + (
            [id_empresa] if todo_historico else [fecha_inicio, fecha_fin, id_empresa]
        )

        cursor.execute(f"""
            SELECT * FROM (
                SELECT
                    DATE(fac.Fecha_Creacion) AS Fecha,
                    CASE
                        WHEN fac.Credito_Contado = 1 THEN 'CONTADO'
                        WHEN fac.Credito_Contado = 2 THEN 'CREDITO'
                        ELSE 'NO DEFINIDO'
                    END AS Tipo_Venta,
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    c.Nombre AS Cliente,
                    CONCAT('FAC-', fac.ID_Factura) AS Factura_Numero,
                    GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Total_Venta,
                    'OFICINA' AS Origen
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                INNER JOIN clientes c ON fac.IDCliente = c.ID_Cliente
                INNER JOIN usuarios u ON fac.ID_Usuario_Creacion = u.ID_Usuario
                WHERE fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                  {filtro_fac_fecha}
                GROUP BY fac.ID_Factura, fac.Fecha_Creacion, fac.Credito_Contado, fac.Descuento, u.ID_Usuario, u.NombreUsuario, c.Nombre

                UNION ALL

                SELECT
                    DATE(fr.Fecha_Creacion) AS Fecha,
                    CASE
                        WHEN fr.Credito_Contado = 1 THEN 'CONTADO'
                        WHEN fr.Credito_Contado = 2 THEN 'CREDITO'
                        ELSE 'NO DEFINIDO'
                    END AS Tipo_Venta,
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    c.Nombre AS Cliente,
                    CONCAT('R-', fr.ID_FacturaRuta) AS Factura_Numero,
                    GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Total_Venta,
                    'RUTA' AS Origen
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                INNER JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
                INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                  {filtro_ruta_fecha}
                GROUP BY fr.ID_FacturaRuta, fr.Fecha_Creacion, fr.Credito_Contado, fr.Descuento, u.ID_Usuario, u.NombreUsuario, c.Nombre
            ) AS v_all
            ORDER BY Fecha DESC, Factura_Numero DESC
        """, ([id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]) + [id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin])))
        ventas_lista = cursor.fetchall() or []

        ventas_contado = sum(float(v['Total_Venta'] or 0) for v in ventas_lista if v.get('Tipo_Venta') == 'CONTADO')
        ventas_credito = sum(float(v['Total_Venta'] or 0) for v in ventas_lista if v.get('Tipo_Venta') == 'CREDITO')
        total_ventas = sum(float(v['Total_Venta'] or 0) for v in ventas_lista)

        # 3. Cobros y abonos activos del período (para KPI y desempeño por vendedor)
        f_p = "" if todo_historico else "AND p.Fecha >= %s AND p.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        f_ag = "" if todo_historico else "AND ag.Fecha >= %s AND ag.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        f_ad = "" if todo_historico else "AND ad.Fecha >= %s AND ad.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        p_cob = (
            ([id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]))
            + ([id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]))
            + ([id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]))
        )
        cursor.execute(f"""
            SELECT Vendedor, COALESCE(SUM(Monto), 0) AS Total_Cobrado
            FROM (
                SELECT u.NombreUsuario AS Vendedor, p.Monto AS Monto
                FROM pagos_cuentascobrar p
                INNER JOIN cuentas_por_cobrar cxc ON p.ID_Movimiento = cxc.ID_Movimiento
                INNER JOIN usuarios u ON p.ID_Usuario_Creacion = u.ID_Usuario
                WHERE cxc.ID_Empresa = %s
                  AND COALESCE(p.Estado, 'Activo') = 'Activo'
                  AND COALESCE(p.Detalles_Metodo, '') NOT LIKE '%%Cruce de Cuentas%%'
                  AND COALESCE(p.Comentarios, '') NOT LIKE '%%Cruce de Cuentas%%'
                  {f_p}
                UNION ALL
                SELECT u2.NombreUsuario AS Vendedor, ag.Monto_Aplicado AS Monto
                FROM abonos_general ag
                INNER JOIN clientes c2 ON ag.ID_Cliente = c2.ID_Cliente
                INNER JOIN usuarios u2 ON ag.ID_Usuario = u2.ID_Usuario
                WHERE c2.ID_Empresa = %s
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND COALESCE(ag.caja_movimientos, '') NOT LIKE '%%Cruce%%'
                  AND COALESCE(ag.caja_movimientos, '') NOT LIKE '%%AJUSTE%%'
                  {f_ag}
                UNION ALL
                SELECT u3.NombreUsuario AS Vendedor, ad.Monto_Aplicado AS Monto
                FROM abonos_detalle ad
                INNER JOIN clientes c3 ON ad.ID_Cliente = c3.ID_Cliente
                INNER JOIN usuarios u3 ON ad.ID_Usuario = u3.ID_Usuario
                WHERE c3.ID_Empresa = %s
                  AND COALESCE(ad.Estado, 'Activo') = 'Activo'
                  {f_ad}
            ) cobros
            GROUP BY Vendedor
        """, p_cob)
        cobros_por_vendedor = {r['Vendedor']: float(r['Total_Cobrado'] or 0) for r in (cursor.fetchall() or [])}
        total_cobros = sum(cobros_por_vendedor.values())

        # Consolidar desempeño por vendedor
        vendedores_map = {}
        for v in ventas_lista:
            nom = v.get('Vendedor') or 'Sin Vendedor'
            if nom not in vendedores_map:
                vendedores_map[nom] = {'Vendedor': nom, 'Facturas': 0, 'Contado': 0.0, 'Credito': 0.0, 'Total_Vendido': 0.0, 'Total_Cobrado': 0.0}
            m = float(v.get('Total_Venta') or 0)
            vendedores_map[nom]['Facturas'] += 1
            vendedores_map[nom]['Total_Vendido'] += m
            if v.get('Tipo_Venta') == 'CONTADO':
                vendedores_map[nom]['Contado'] += m
            elif v.get('Tipo_Venta') == 'CREDITO':
                vendedores_map[nom]['Credito'] += m
        for nom, cob in cobros_por_vendedor.items():
            if nom not in vendedores_map:
                vendedores_map[nom] = {'Vendedor': nom, 'Facturas': 0, 'Contado': 0.0, 'Credito': 0.0, 'Total_Vendido': 0.0, 'Total_Cobrado': 0.0}
            vendedores_map[nom]['Total_Cobrado'] = cob
        vendedores_resumen = sorted(vendedores_map.values(), key=lambda x: x['Total_Vendido'], reverse=True)

        # 4. Proveedores (CxP) pendientes
        cursor.execute("""
            SELECT
                p.Nombre,
                COUNT(cpp.ID_Cuenta) AS Docs_Pendientes,
                COALESCE(SUM(cpp.Saldo_Pendiente), 0) AS Saldo_Pendiente,
                COALESCE(SUM(
                    CASE
                        WHEN cpp.Fecha_Vencimiento IS NOT NULL AND cpp.Fecha_Vencimiento < CURDATE()
                        THEN cpp.Saldo_Pendiente
                        ELSE 0
                    END
                ), 0) AS Monto_Vencido
            FROM cuentas_por_pagar cpp
            INNER JOIN proveedores p ON cpp.ID_Proveedor = p.ID_Proveedor
            WHERE cpp.Saldo_Pendiente > 0
              AND cpp.Estado != 'Anulada'
              AND COALESCE(cpp.ID_Empresa, p.ID_Empresa) = %s
            GROUP BY p.ID_Proveedor, p.Nombre
            ORDER BY Saldo_Pendiente DESC, p.Nombre ASC
        """, (id_empresa,))
        proveedores_saldos = cursor.fetchall() or []
        saldo_cxp_total = sum(float(p.get('Saldo_Pendiente') or 0) for p in proveedores_saldos)

        # 5. Flujo de Caja Oficina y Gastos
        f_caja = "" if todo_historico else "AND Fecha >= %s AND Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        p_caja = [] if todo_historico else [fecha_inicio, fecha_fin]
        cursor.execute(f"""
            SELECT
                COALESCE(SUM(CASE WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto ELSE 0 END), 0) AS entradas,
                COALESCE(SUM(CASE WHEN Tipo_Movimiento != 'ENTRADA' THEN Monto ELSE 0 END), 0) AS salidas
            FROM caja_movimientos
            WHERE Estado = 'ACTIVO'
              {f_caja}
        """, p_caja)
        caja_row = cursor.fetchone() or {}
        entradas_caja = float(caja_row.get('entradas') or 0)
        salidas_caja = float(caja_row.get('salidas') or 0)
        caja_resumen = {
            'entradas': entradas_caja,
            'salidas': salidas_caja,
            'neto': entradas_caja - salidas_caja,
        }

        f_gg = "" if todo_historico else "AND gg.Fecha >= %s AND gg.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        f_mcr = "" if todo_historico else "AND mcr.Fecha >= %s AND mcr.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        p_gastos = ([id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]) + [id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]))
        cursor.execute(f"""
            SELECT COALESCE(SUM(Monto), 0) AS Total_Gastos FROM (
                SELECT gg.Monto FROM gastos_generales gg
                WHERE gg.Estado = 'Activo' AND gg.ID_Empresa = %s {f_gg}
                UNION ALL
                SELECT mcr.Monto FROM movimientos_caja_ruta mcr
                INNER JOIN asignacion_vendedores av ON mcr.ID_Asignacion = av.ID_Asignacion
                WHERE mcr.Tipo = 'GASTO' AND mcr.Estado = 'ACTIVO' AND av.ID_Empresa = %s {f_mcr}
            ) g_all
        """, p_gastos)
        total_gastos = float((cursor.fetchone() or {}).get('Total_Gastos') or 0)

        # 6. Cruces de Cuentas
        f_cr = "" if todo_historico else "AND cc.Fecha >= %s AND cc.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
        cursor.execute(f"""
            SELECT
                cc.ID_Cruce,
                cc.Fecha,
                cc.Monto_Total,
                cc.Origen,
                cc.Estado,
                COALESCE(c.Nombre, 'N/A') AS Cliente,
                COALESCE(p.Nombre, 'N/A') AS Proveedor
            FROM cruces_cuentas cc
            LEFT JOIN clientes c ON cc.ID_Cliente = c.ID_Cliente
            LEFT JOIN proveedores p ON cc.ID_Proveedor = p.ID_Proveedor
            WHERE cc.ID_Empresa = %s
              {f_cr}
            ORDER BY cc.Fecha DESC, cc.ID_Cruce DESC
        """, [id_empresa] + ([] if todo_historico else [fecha_inicio, fecha_fin]))
        cruces_lista = cursor.fetchall() or []
        total_cruces = sum(float(cr.get('Monto_Total') or 0) for cr in cruces_lista if (cr.get('Estado') or 'Activo') == 'Activo')

    periodo_texto = (
        "Histórico completo"
        if todo_historico
        else f"{datetime.strptime(fecha_inicio, '%Y-%m-%d').strftime('%d/%m/%Y')} al {datetime.strptime(fecha_fin, '%Y-%m-%d').strftime('%d/%m/%Y')}"
    )

    context = {
        'empresa_nombre': empresa_nombre,
        'periodo_texto': periodo_texto,
        'todo_historico': todo_historico,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'secciones': secciones,
        'resumen': {
            'total_ventas': total_ventas,
            'ventas_contado': ventas_contado,
            'ventas_credito': ventas_credito,
            'total_cobros': total_cobros,
            'total_gastos': total_gastos,
            'saldo_cxc_total': saldo_cxc_total,
            'saldo_cxp_total': saldo_cxp_total,
            'total_cruces': total_cruces,
        },
        'clientes': clientes_saldos,
        'ventas': ventas_lista,
        'vendedores': vendedores_resumen,
        'proveedores': proveedores_saldos,
        'caja': caja_resumen,
        'cruces': cruces_lista,
    }

    if request.args.get('formato') == 'pdf':
        return exportar_pdf_general_consolidado(context, 'Reporte_General_Consolidado')

    return render_template('admin/reportes/reporte_general_consolidado.html', **context)