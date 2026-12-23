"""
Funciones compartidas entre módulos del administrador
"""
import json
from flask import session
from flask_login import current_user
from config.database import get_db_cursor


def get_empresa_id():
    """Obtiene el ID_Empresa del usuario autenticado desde sesión o BD."""
    emp = session.get('id_empresa') or session.get('empresa_id')
    if emp is not None:
        try:
            return int(emp)
        except (ValueError, TypeError):
            pass
    if current_user and getattr(current_user, 'is_authenticated', False):
        try:
            with get_db_cursor(commit=False) as cursor:
                cursor.execute(
                    "SELECT ID_Empresa FROM usuarios WHERE ID_Usuario = %s",
                    (current_user.id,)
                )
                row = cursor.fetchone()
                if row and row.get('ID_Empresa'):
                    emp_id = int(row['ID_Empresa'])
                    session['id_empresa'] = emp_id
                    session['empresa_id'] = emp_id
                    return emp_id
        except Exception:
            pass
    return 1


def formatear_existencia_display(stock_val, unidad_medida):
    """Formatea existencias respetando base-30 para cajas (Unidad_Medida == 1)."""
    val = safe_float(stock_val, 0.0)
    if unidad_medida == 1:
        signo = "-" if val < 0 else ""
        abs_val = abs(val)
        cajillas = int(abs_val)
        unidades = int(round((abs_val - cajillas) * 30))
        if unidades >= 30:
            cajillas += 1
            unidades = 0
        return f"{signo}{cajillas}.{unidades:02d}"
    return f"{val:g}"


def obtener_metricas_kpis(id_empresa=None):
    """Obtiene las métricas principales del dashboard optimizadas con índices y commit=False"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        # Usuarios y empresas activos en una sola consulta
        cursor.execute("""
            SELECT 
                (SELECT COUNT(*) FROM usuarios WHERE UPPER(Estado) = 'ACTIVO' AND ID_Empresa = %s) AS usuarios_count,
                (SELECT COUNT(*) FROM empresa WHERE Estado = 'Activo') AS empresas_count
        """, (id_empresa,))
        conteos = cursor.fetchone() or {}
        usuarios_count = conteos.get('usuarios_count', 0)
        empresas_count = conteos.get('empresas_count', 0)
        
        # Ventas de hoy (solo contado, netas de descuento) utilizando rangos indexados
        cursor.execute("""
            SELECT COALESCE(SUM(Ventas_Totales), 0) AS Total_Ventas_Contado_Hoy
            FROM (
                SELECT GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Ventas_Totales 
                FROM detalle_facturacion df
                INNER JOIN facturacion fac ON df.ID_Factura = fac.ID_Factura
                WHERE fac.Fecha_Creacion >= CURDATE() 
                AND fac.Fecha_Creacion < CURDATE() + INTERVAL 1 DAY
                AND fac.Estado = 'Activa'
                AND fac.Credito_Contado = 0
                AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, fac.Descuento
                
                UNION ALL
                
                SELECT GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(facr.Descuento, 0)) AS Ventas_Totales 
                FROM detalle_facturacion_ruta dfr
                INNER JOIN facturacion_ruta facr ON dfr.ID_FacturaRuta = facr.ID_FacturaRuta
                WHERE facr.Fecha_Creacion >= CURDATE()
                AND facr.Fecha_Creacion < CURDATE() + INTERVAL 1 DAY
                AND facr.Estado = 'Activa'
                AND facr.Credito_Contado = 1
                AND facr.ID_Empresa = %s
                GROUP BY facr.ID_FacturaRuta, facr.Descuento
            ) AS Ventas
        """, (id_empresa, id_empresa))
        ventas_hoy = cursor.fetchone()['Total_Ventas_Contado_Hoy'] or 0
        
        # Cobros de hoy (únicamente en efectivo - ID_MetodoPago = 1, sin anulados)
        cursor.execute("""
            SELECT COALESCE(SUM(Monto_Cobrado), 0) AS Total_Cobrado_Hoy
            FROM (
                SELECT ad.Monto_Aplicado AS Monto_Cobrado
                FROM abonos_detalle ad
                INNER JOIN clientes c ON ad.ID_Cliente = c.ID_Cliente
                LEFT JOIN movimientos_caja_ruta mcr ON ad.ID_Movimiento_Caja = mcr.ID_Movimiento
                WHERE ad.Fecha >= CURDATE() AND ad.Fecha < CURDATE() + INTERVAL 1 DAY
                AND ad.ID_MetodoPago = 1
                AND c.ID_Empresa = %s
                AND (ad.ID_Movimiento_Caja IS NULL OR mcr.Estado = 'ACTIVO')
                
                UNION ALL
                
                SELECT ag.Monto_Aplicado AS Monto_Cobrado
                FROM abonos_general ag
                INNER JOIN clientes c ON ag.ID_Cliente = c.ID_Cliente
                WHERE ag.Fecha >= CURDATE() AND ag.Fecha < CURDATE() + INTERVAL 1 DAY
                AND ag.ID_MetodoPago = 1
                AND c.ID_Empresa = %s
                AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                AND COALESCE(ag.caja_movimientos, '') NOT IN ('Cruce de Cuentas', 'AJUSTE_SALDO')
                
                UNION ALL
                
                SELECT pc.Monto AS Monto_Cobrado
                FROM pagos_cuentascobrar pc
                INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
                WHERE pc.Fecha >= CURDATE() AND pc.Fecha < CURDATE() + INTERVAL 1 DAY
                AND pc.ID_MetodoPago = 1
                AND COALESCE(pc.Estado, 'Activo') = 'Activo'
                AND cxc.Estado != 'Anulada'
                AND c.ID_Empresa = %s
            ) AS Cobros
        """, (id_empresa, id_empresa, id_empresa))
        cobros_hoy = cursor.fetchone()['Total_Cobrado_Hoy'] or 0
        
        # Saldo pendiente y facturas vencidas en una sola consulta
        cursor.execute("""
            SELECT 
                COALESCE(SUM(CASE WHEN cxc.Estado IN ('Pendiente', 'Vencida') AND cxc.Saldo_Pendiente > 0 THEN cxc.Saldo_Pendiente ELSE 0 END), 0) AS Saldo_Total_Pendiente,
                COUNT(CASE WHEN cxc.Saldo_Pendiente > 0 AND (cxc.Estado = 'Vencida' OR (cxc.Estado = 'Pendiente' AND cxc.Fecha_Vencimiento < CURDATE())) THEN 1 END) AS Facturas_Vencidas
            FROM cuentas_por_cobrar cxc
            INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE cxc.Estado != 'Anulada'
              AND c.ID_Empresa = %s
        """, (id_empresa,))
        cxc_res = cursor.fetchone() or {}
        saldo_pendiente = cxc_res.get('Saldo_Total_Pendiente', 0)
        facturas_vencidas = cxc_res.get('Facturas_Vencidas', 0)
        
        # Productos con stock bajo (bodegas activas de la empresa)
        cursor.execute("""
            SELECT COUNT(*) as count
            FROM inventario_bodega ib
            INNER JOIN productos p ON ib.ID_Producto = p.ID_Producto
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE b.ID_Empresa = %s
            AND LOWER(b.Estado) = 'activa'
            AND LOWER(p.Estado) = 'activo'
            AND p.ID_Empresa = %s
            AND ib.Existencias <= p.Stock_Minimo
        """, (id_empresa, id_empresa))
        productos_bajo_stock = cursor.fetchone()['count'] or 0

        # Saldo en caja actual (excluyendo CIERRE de la resta y verificando que no esté cerrada)
        cursor.execute("""
            SELECT 
                COALESCE(SUM(CASE 
                    WHEN Tipo_Movimiento = 'ENTRADA' THEN Monto 
                    WHEN Tipo_Movimiento = 'SALIDA' AND COALESCE(Referencia_Documento, '') != 'CIERRE' THEN -Monto 
                    ELSE 0 
                END), 0) as saldo_caja,
                CASE 
                    WHEN EXISTS (
                        SELECT 1 FROM caja_movimientos 
                        WHERE Tipo_Movimiento = 'ENTRADA' 
                        AND (Referencia_Documento = 'APERTURA' OR Descripcion LIKE '%%Apertura%%')
                        AND Fecha >= CURDATE() AND Fecha < CURDATE() + INTERVAL 1 DAY
                        AND Estado = 'ACTIVO'
                    ) AND NOT EXISTS (
                        SELECT 1 FROM caja_movimientos 
                        WHERE Referencia_Documento = 'CIERRE'
                        AND Fecha >= CURDATE() AND Fecha < CURDATE() + INTERVAL 1 DAY
                        AND Estado = 'ACTIVO'
                    ) THEN 'ABIERTA'
                    ELSE 'CERRADA'
                END as estado_caja
            FROM caja_movimientos
            WHERE Fecha >= CURDATE() AND Fecha < CURDATE() + INTERVAL 1 DAY
            AND Estado = 'ACTIVO'
        """)
        caja_info = cursor.fetchone() or {}
        saldo_caja = caja_info.get('saldo_caja') or 0
        estado_caja = caja_info.get('estado_caja') or 'CERRADA'
    
    return {
        'usuarios_count': usuarios_count,
        'empresas_count': empresas_count,
        'ventas_hoy': float(ventas_hoy),
        'cobros_hoy': float(cobros_hoy),
        'saldo_caja': float(saldo_caja),
        'estado_caja': estado_caja,
        'saldo_pendiente': float(saldo_pendiente),
        'facturas_vencidas': facturas_vencidas,
        'productos_bajo_stock': productos_bajo_stock
    }

def obtener_ventas_mes(id_empresa=None):
    """Obtiene datos de ventas del mes actual (local + ruta) para gráficos con rango indexado"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT Dia, COALESCE(SUM(Neto), 0) AS Total_Vendido
            FROM (
                SELECT DAY(fac.Fecha_Creacion) AS Dia,
                       GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Neto
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Fecha_Creacion >= DATE_FORMAT(CURDATE(), '%%Y-%%m-01 00:00:00')
                  AND fac.Fecha_Creacion < DATE_ADD(DATE_FORMAT(CURDATE(), '%%Y-%%m-01 00:00:00'), INTERVAL 1 MONTH)
                  AND fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, DAY(fac.Fecha_Creacion), fac.Descuento

                UNION ALL

                SELECT DAY(facr.Fecha_Creacion) AS Dia,
                       GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(facr.Descuento, 0)) AS Neto
                FROM facturacion_ruta facr
                INNER JOIN detalle_facturacion_ruta dfr ON facr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE facr.Fecha_Creacion >= DATE_FORMAT(CURDATE(), '%%Y-%%m-01 00:00:00')
                  AND facr.Fecha_Creacion < DATE_ADD(DATE_FORMAT(CURDATE(), '%%Y-%%m-01 00:00:00'), INTERVAL 1 MONTH)
                  AND facr.Estado = 'Activa'
                  AND facr.ID_Empresa = %s
                GROUP BY facr.ID_FacturaRuta, DAY(facr.Fecha_Creacion), facr.Descuento
            ) sub
            GROUP BY Dia
            ORDER BY Dia ASC
        """, (id_empresa, id_empresa))
        return cursor.fetchall()

def obtener_top_clientes_deudores(id_empresa=None):
    """Obtiene los 5 clientes con mayor deuda"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                c.Nombre AS Cliente,
                c.Telefono,
                COALESCE(SUM(cxc.Saldo_Pendiente), 0) AS Deuda_Total
            FROM cuentas_por_cobrar cxc
            INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE cxc.Estado IN ('Pendiente', 'Vencida')
              AND cxc.Saldo_Pendiente > 0
              AND c.ID_Empresa = %s
            GROUP BY c.ID_Cliente, c.Nombre, c.Telefono
            ORDER BY Deuda_Total DESC
            LIMIT 5
        """, (id_empresa,))
        return cursor.fetchall()

def obtener_productos_bajo_stock(id_empresa=None):
    """Obtiene productos con stock bajo en bodegas activas de la empresa"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                p.Descripcion AS Producto,
                p.COD_Producto,
                ib.Existencias AS Stock_Actual,
                p.Stock_Minimo,
                (p.Stock_Minimo - ib.Existencias) AS Faltante
            FROM inventario_bodega ib
            INNER JOIN productos p ON ib.ID_Producto = p.ID_Producto
            INNER JOIN bodegas b ON ib.ID_Bodega = b.ID_Bodega
            WHERE b.ID_Empresa = %s
              AND LOWER(b.Estado) = 'activa'
              AND LOWER(p.Estado) = 'activo'
              AND p.ID_Empresa = %s
              AND ib.Existencias <= p.Stock_Minimo
            ORDER BY ib.Existencias ASC
            LIMIT 10
        """, (id_empresa, id_empresa))
        return cursor.fetchall()

def obtener_gastos_mes(id_empresa=None):
    """Obtiene gastos del mes por categoría con rango indexado"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                tg.Nombre AS Tipo_Gasto,
                COALESCE(SUM(gg.Monto), 0) AS Total_Gastado
            FROM gastos_generales gg
            INNER JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            WHERE gg.Fecha >= DATE_FORMAT(CURDATE(), '%%Y-%%m-01')
              AND gg.Fecha < DATE_ADD(DATE_FORMAT(CURDATE(), '%%Y-%%m-01'), INTERVAL 1 MONTH)
              AND gg.Estado = 'Activo'
              AND gg.ID_Empresa = %s
            GROUP BY tg.ID_Tipo_Gasto, tg.Nombre
            ORDER BY Total_Gastado DESC
            LIMIT 5
        """, (id_empresa,))
        return cursor.fetchall()

def obtener_ventas_vendedores(id_empresa=None):
    """Obtiene ventas por vendedor del día actual con rango indexado"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                sub.Vendedor,
                COUNT(*) AS Facturas,
                COALESCE(SUM(sub.Neto), 0) AS Total_Vendido
            FROM (
                SELECT 
                    u.ID_Usuario,
                    u.NombreUsuario AS Vendedor,
                    fr.ID_FacturaRuta,
                    GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0)) AS Neto
                FROM facturacion_ruta fr
                INNER JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                INNER JOIN asignacion_vendedores av ON fr.ID_Asignacion = av.ID_Asignacion
                INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
                WHERE fr.Fecha_Creacion >= CURDATE()
                  AND fr.Fecha_Creacion < CURDATE() + INTERVAL 1 DAY
                  AND fr.Estado = 'Activa'
                  AND fr.ID_Empresa = %s
                GROUP BY u.ID_Usuario, u.NombreUsuario, fr.ID_FacturaRuta, fr.Descuento
            ) sub
            GROUP BY sub.ID_Usuario, sub.Vendedor
            ORDER BY Total_Vendido DESC
            LIMIT 5
        """, (id_empresa,))
        return cursor.fetchall()

def obtener_rutas_activas(id_empresa=None):
    """Obtiene rutas activas con vendedor y vehículo"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                r.Nombre_Ruta AS Ruta,
                u.NombreUsuario AS Vendedor,
                v.Placa AS Vehiculo,
                av.Estado
            FROM asignacion_vendedores av
            INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            INNER JOIN usuarios u ON av.ID_Usuario = u.ID_Usuario
            LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
            WHERE av.Estado = 'Activa'
              AND av.ID_Empresa = %s
        """, (id_empresa,))
        return cursor.fetchall()

def obtener_ventas_7dias(id_empresa=None):
    """Obtiene ventas de los últimos 7 días (local + ruta) con rango indexado"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT Fecha, COALESCE(SUM(Neto), 0) AS Total_Vendido
            FROM (
                SELECT DATE(fac.Fecha_Creacion) AS Fecha,
                       GREATEST(0, COALESCE(SUM(df.Total), 0) - COALESCE(fac.Descuento, 0)) AS Neto
                FROM facturacion fac
                INNER JOIN detalle_facturacion df ON fac.ID_Factura = df.ID_Factura
                WHERE fac.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)
                  AND fac.Estado = 'Activa'
                  AND fac.ID_Empresa = %s
                GROUP BY fac.ID_Factura, DATE(fac.Fecha_Creacion), fac.Descuento

                UNION ALL

                SELECT DATE(facr.Fecha_Creacion) AS Fecha,
                       GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(facr.Descuento, 0)) AS Neto
                FROM facturacion_ruta facr
                INNER JOIN detalle_facturacion_ruta dfr ON facr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE facr.Fecha_Creacion >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)
                  AND facr.Estado = 'Activa'
                  AND facr.ID_Empresa = %s
                GROUP BY facr.ID_FacturaRuta, DATE(facr.Fecha_Creacion), facr.Descuento
            ) sub
            GROUP BY Fecha
            ORDER BY Fecha ASC
        """, (id_empresa, id_empresa))
        return cursor.fetchall()

def obtener_movimientos_caja(id_empresa=None):
    """Obtiene movimientos de caja de ruta del día actual con rango indexado"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                mcr.Tipo,
                COUNT(*) as Cantidad,
                COALESCE(SUM(mcr.Monto), 0) as Total
            FROM movimientos_caja_ruta mcr
            INNER JOIN asignacion_vendedores av ON mcr.ID_Asignacion = av.ID_Asignacion
            WHERE mcr.Fecha >= CURDATE() AND mcr.Fecha < CURDATE() + INTERVAL 1 DAY
              AND mcr.Estado = 'ACTIVO'
              AND av.ID_Empresa = %s
            GROUP BY mcr.Tipo
        """, (id_empresa,))
        return cursor.fetchall()

def obtener_proximos_vencimientos(id_empresa=None):
    """Obtiene facturas con próximos vencimientos (7 días)"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                c.Nombre AS Cliente,
                cxc.Num_Documento,
                cxc.Fecha_Vencimiento,
                cxc.Saldo_Pendiente
            FROM cuentas_por_cobrar cxc
            INNER JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE cxc.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY)
              AND cxc.Estado = 'Pendiente'
              AND cxc.Saldo_Pendiente > 0
              AND c.ID_Empresa = %s
            ORDER BY cxc.Fecha_Vencimiento ASC
            LIMIT 5
        """, (id_empresa,))
        return cursor.fetchall()

def preparar_datos_graficos(ventas_mes, ventas_7dias, gastos_mes, movimientos_caja=None):
    """Prepara datos JSON para los gráficos del dashboard"""
    # Datos para gráfico de ventas del mes
    ventas_mes_data = {
        'dias': [v['Dia'] for v in ventas_mes],
        'totales': [float(v['Total_Vendido']) for v in ventas_mes]
    }
    
    # Datos para gráfico de tendencia 7 días
    ventas_7dias_data = {
        'fechas': [v['Fecha'].strftime('%d/%m') for v in ventas_7dias],
        'totales': [float(v['Total_Vendido']) for v in ventas_7dias]
    }
    
    # Datos para gráfico de gastos
    gastos_mes_data = {
        'categorias': [g['Tipo_Gasto'] for g in gastos_mes],
        'montos': [float(g['Total_Gastado']) for g in gastos_mes]
    }
    
    return {
        'ventas_mes_json': json.dumps(ventas_mes_data),
        'ventas_7dias_json': json.dumps(ventas_7dias_data),
        'gastos_mes_json': json.dumps(gastos_mes_data)
    }


def safe_float(val, default=0.0):
    """Convierte valor a float de manera segura"""
    if val is None or val == '':
        return float(default)
    try:
        return float(val)
    except (ValueError, TypeError):
        return float(default)


def safe_int(val, default=0):
    """Convierte valor a int de manera segura"""
    if val is None or val == '':
        return int(default)
    try:
        return int(val)
    except (ValueError, TypeError):
        return int(default)


def obtener_catalogos_productos_admin(cursor, id_empresa=None):
    """Obtiene categorías, empresas, bodegas y unidades para filtros y formularios"""
    if id_empresa is None:
        id_empresa = get_empresa_id()
    cursor.execute("SELECT ID_Categoria, Descripcion FROM categorias_producto ORDER BY Descripcion")
    categorias = [{'id': c['ID_Categoria'], 'nombre': c['Descripcion']} for c in cursor.fetchall()]

    cursor.execute(
        "SELECT ID_Empresa, Nombre_Empresa FROM empresa WHERE Estado = 'Activo' AND ID_Empresa = %s ORDER BY Nombre_Empresa",
        (id_empresa,)
    )
    empresas = [{'id': e['ID_Empresa'], 'nombre': e['Nombre_Empresa']} for e in cursor.fetchall()]

    cursor.execute("""
        SELECT b.ID_Bodega, b.Nombre, b.ID_Empresa, e.Nombre_Empresa 
        FROM bodegas b 
        JOIN empresa e ON b.ID_Empresa = e.ID_Empresa 
        WHERE LOWER(b.Estado) = 'activa'
          AND b.ID_Empresa = %s
        ORDER BY e.Nombre_Empresa, b.Nombre
    """, (id_empresa,))
    bodegas = [{
        'id': b['ID_Bodega'],
        'nombre': b['Nombre'],
        'id_empresa': b['ID_Empresa'],
        'empresa': b['Nombre_Empresa']
    } for b in cursor.fetchall()]

    cursor.execute("SELECT ID_Unidad, Descripcion, Abreviatura FROM unidades_medida ORDER BY ID_Unidad")
    unidades = [{
        'id': u['ID_Unidad'],
        'nombre': u['Descripcion'],
        'abreviatura': u['Abreviatura'] or ''
    } for u in cursor.fetchall()]

    return {
        'categorias': categorias,
        'empresas': empresas,
        'bodegas': bodegas,
        'unidades': unidades
    }


def formatear_producto_para_listado(producto):
    """Formatea un registro de producto desde MySQL para renderizado en tabla"""
    stock_val = safe_float(producto.get('Stock'), 0.0)
    unidad_medida = producto.get('Unidad_Medida')
    stock_display = formatear_existencia_display(stock_val, unidad_medida)
        
    return {
        'id': producto.get('ID_Producto'),
        'codigo': producto.get('COD_Producto') or 'N/A',
        'nombre': producto.get('Descripcion') or '',
        'unidad': producto.get('Unidad') or 'Und',
        'stock': stock_val,
        'stock_display': stock_display,
        'desglose_bodegas': producto.get('Desglose_Bodegas') or '',
        'estado': producto.get('Estado') or 'activo',
        'categoria': producto.get('Categoria') or 'Sin categoría',
        'precio_mercado': safe_float(producto.get('Precio_Mercado'), 0.0),
        'precio_mayorista': safe_float(producto.get('Precio_Mayorista'), 0.0),
        'precio_ruta': safe_float(producto.get('Precio_Ruta'), 0.0),
        'empresa': producto.get('Empresa') or 'Sin empresa',
        'stock_minimo': safe_float(producto.get('Stock_Minimo'), 5.0)
    }
