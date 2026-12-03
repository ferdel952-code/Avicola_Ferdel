# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, date, time
import traceback
from flask import json, jsonify, render_template, flash, redirect, request, url_for, session, Response
from flask_login import login_required, current_user
from config.database import get_db_cursor
from auth.decorators import vendedor_required
from . import vendedor_bp
from .utils import convertir_hora_db, procesar_asignacion, procesar_lista_asignaciones, calcular_saldo_caja_ruta

@vendedor_bp.route('/dashboard')
@vendedor_bp.route('/vendedor/dashboard')
@vendedor_required
def vendedor_dashboard():
    # Obtener el ID del usuario logueado (asumiendo que está en session)
    user_id = current_user.id
    empresa_id = session.get('id_empresa', session.get('empresa_id', 1))
    
    if not user_id:
        flash('Usuario no autenticado', 'danger')
        return redirect(url_for('auth.login'))
    
    with get_db_cursor() as cursor:
        # 1. Obtener asignaciones activas del vendedor (con info de vehículo si posee)
        cursor.execute("""
            SELECT av.ID_Asignacion, av.ID_Ruta, r.Nombre_Ruta, av.Fecha_Asignacion,
                   av.Estado, av.Hora_Inicio, av.Hora_Fin, av.ID_Vehiculo,
                   v.Placa, v.Marca, v.Modelo, v.Tipo_Combustible
            FROM asignacion_vendedores av
            JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
            LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
            WHERE av.ID_Usuario = %s 
              AND av.Estado = 'Activa'
        """, (user_id,))
        asignacion_activa = cursor.fetchone()
        
        # ID de asignación actual (si existe)
        asignacion_id = asignacion_activa['ID_Asignacion'] if asignacion_activa else None

        # Si no hay asignación activa, obtener la última asignación en las últimas 2 semanas
        ultima_asignacion_pasada = None
        if not asignacion_activa:
            cursor.execute("""
                SELECT av.ID_Asignacion, av.ID_Ruta, r.Nombre_Ruta, av.Fecha_Asignacion,
                       av.Estado, av.Hora_Inicio, av.Hora_Fin, av.ID_Vehiculo,
                       v.Placa, v.Marca, v.Modelo, v.Tipo_Combustible
                FROM asignacion_vendedores av
                JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON av.ID_Vehiculo = v.ID_Vehiculo
                WHERE av.ID_Usuario = %s 
                  AND av.Fecha_Asignacion >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
                  AND av.Estado = 'Finalizada'
                ORDER BY av.Fecha_Asignacion DESC, av.ID_Asignacion DESC
                LIMIT 1
            """, (user_id,))
            ultima_asignacion_pasada = cursor.fetchone()

        # Verificar si el vendedor posee asignaciones anteriores (en un lapso de las últimas 2 semanas)
        cursor.execute("""
            SELECT COUNT(*) AS Conteo
            FROM asignacion_vendedores
            WHERE ID_Usuario = %s
              AND Fecha_Asignacion >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
              AND Estado = 'Finalizada'
        """, (user_id,))
        res_previas = cursor.fetchone()
        posee_asignaciones_previas = (res_previas['Conteo'] > 0) if res_previas else False

        # Obtener vehículos disponibles + el vehículo actual de la asignación (si existe)
        vehiculos_disponibles = []
        if asignacion_activa or ultima_asignacion_pasada:
            current_vehiculo_id = asignacion_activa['ID_Vehiculo'] if asignacion_activa else ultima_asignacion_pasada['ID_Vehiculo']
            cursor.execute("""
                SELECT ID_Vehiculo, Placa, Marca, Modelo, Tipo_Combustible,
                       CONCAT(Placa, ' - ', Marca, ' ', Modelo) AS Descripcion
                FROM vehiculos
                WHERE ID_Empresa = %s
                  AND (Estado = 'Disponible' OR ID_Vehiculo = %s)
                ORDER BY Placa
            """, (empresa_id, current_vehiculo_id))
            vehiculos_disponibles = cursor.fetchall()
        
        from .ventas import _asegurar_columna_descuento
        tiene_descuento = _asegurar_columna_descuento(cursor)
        expr_neto_factura = "GREATEST(0, COALESCE(SUM(dfr.Total), 0) - COALESCE(fr.Descuento, 0))" if tiene_descuento else "COALESCE(SUM(dfr.Total), 0)"
        group_desc = ", fr.Descuento" if tiene_descuento else ""

        # 2. Tarjeta: Ventas de Contado (Hoy) - EFECTIVO QUE ENTRA
        if asignacion_id:
            cursor.execute(f"""
                SELECT COALESCE(SUM(sub.Neto), 0) AS Total_Ventas_Contado_Hoy
                FROM (
                    SELECT {expr_neto_factura} AS Neto
                    FROM facturacion_ruta fr
                    JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.ID_Asignacion = %s
                      AND fr.Estado = 'Activa'
                      AND fr.Credito_Contado = 1
                    GROUP BY fr.ID_FacturaRuta{group_desc}
                ) sub
            """, (asignacion_id,))
        else:
            cursor.execute(f"""
                SELECT COALESCE(SUM(sub.Neto), 0) AS Total_Ventas_Contado_Hoy
                FROM (
                    SELECT {expr_neto_factura} AS Neto
                    FROM facturacion_ruta fr
                    JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.ID_Usuario_Creacion = %s
                      AND DATE(fr.Fecha) = CURDATE()
                      AND fr.Estado = 'Activa'
                      AND fr.Credito_Contado = 1
                    GROUP BY fr.ID_FacturaRuta{group_desc}
                ) sub
            """, (user_id,))
        result = cursor.fetchone()
        total_ventas_contado_hoy = result['Total_Ventas_Contado_Hoy'] if result else 0
        
        # 3. Tarjeta: Ventas a Crédito (Hoy) - FIADO
        if asignacion_id:
            cursor.execute(f"""
                SELECT COALESCE(SUM(sub.Neto), 0) AS Total_Ventas_Credito_Hoy
                FROM (
                    SELECT {expr_neto_factura} AS Neto
                    FROM facturacion_ruta fr
                    JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.ID_Asignacion = %s
                      AND fr.Estado = 'Activa'
                      AND fr.Credito_Contado = 2
                    GROUP BY fr.ID_FacturaRuta{group_desc}
                ) sub
            """, (asignacion_id,))
        else:
            cursor.execute(f"""
                SELECT COALESCE(SUM(sub.Neto), 0) AS Total_Ventas_Credito_Hoy
                FROM (
                    SELECT {expr_neto_factura} AS Neto
                    FROM facturacion_ruta fr
                    JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                    WHERE fr.ID_Usuario_Creacion = %s
                      AND DATE(fr.Fecha) = CURDATE()
                      AND fr.Estado = 'Activa'
                      AND fr.Credito_Contado = 2
                    GROUP BY fr.ID_FacturaRuta{group_desc}
                ) sub
            """, (user_id,))
        result = cursor.fetchone()
        total_ventas_credito_hoy = result['Total_Ventas_Credito_Hoy'] if result else 0
        
        # 4. Tarjeta: Total Ventas (Contado + Crédito)
        total_ventas_hoy = total_ventas_contado_hoy + total_ventas_credito_hoy
        
        # 5. Tarjeta: Cobros Realizados (Hoy) - ABONOS A CRÉDITO
        if asignacion_id:
            cursor.execute("""
                SELECT COALESCE(SUM(ad.Monto_Aplicado), 0) AS Total_Cobrado_Hoy
                FROM abonos_detalle ad
                WHERE ad.ID_Asignacion = %s
            """, (asignacion_id,))
        else:
            cursor.execute("""
                SELECT COALESCE(SUM(ad.Monto_Aplicado), 0) AS Total_Cobrado_Hoy
                FROM abonos_detalle ad
                WHERE ad.ID_Usuario = %s
                  AND DATE(ad.Fecha) = CURDATE()
            """, (user_id,))
        result = cursor.fetchone()
        total_cobrado_hoy = result['Total_Cobrado_Hoy'] if result else 0
        
        # 6. Tarjeta: Saldo de Caja (Actual)
        saldo_caja = 0
        if asignacion_id:
            cursor.execute("""
                SELECT COALESCE(SUM(CASE 
                    WHEN Tipo = 'GASTO' THEN -Monto 
                    WHEN Tipo = 'CIERRE' THEN 0
                    ELSE Monto 
                END), 0) as Saldo_Actual
                FROM movimientos_caja_ruta
                WHERE ID_Asignacion = %s
                  AND Estado = 'ACTIVO'
            """, (asignacion_id,))
            resultado_saldo = cursor.fetchone()
            if resultado_saldo:
                saldo_caja = calcular_saldo_caja_ruta(cursor, asignacion_id)
        
        # 7. Tarjeta: Cobros por Vencer (Próximos 7 días)
        cursor.execute("""
            SELECT COUNT(*) AS Cobros_Proximos,
                   COALESCE(SUM(cxc.Saldo_Pendiente), 0) AS Monto_Proximo
            FROM cuentas_por_cobrar cxc
            JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE c.ID_Ruta IN (
                SELECT ID_Ruta FROM asignacion_vendedores 
                WHERE ID_Usuario = %s AND Estado = 'Activa'
            )
              AND cxc.Estado IN ('Pendiente', 'Vencida')
              AND cxc.Saldo_Pendiente > 0
              AND cxc.Fecha_Vencimiento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY)
        """, (user_id,))
        result = cursor.fetchone()
        cobros_proximos = result['Cobros_Proximos'] if result else 0
        monto_proximo = result['Monto_Proximo'] if result else 0
        
        # 8. Gráfico: Ventas Diarias (Últimos 30 días)
        cursor.execute(f"""
            SELECT 
                sub.Dia,
                COALESCE(SUM(CASE WHEN sub.Credito_Contado = 1 THEN sub.Neto ELSE 0 END), 0) as Ventas_Contado,
                COALESCE(SUM(CASE WHEN sub.Credito_Contado = 2 THEN sub.Neto ELSE 0 END), 0) as Ventas_Credito,
                COALESCE(SUM(sub.Neto), 0) as Total_Ventas
            FROM (
                SELECT 
                    DATE(fr.Fecha) as Dia,
                    fr.Credito_Contado,
                    {expr_neto_factura} as Neto
                FROM facturacion_ruta fr
                LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
                WHERE fr.ID_Usuario_Creacion = %s
                  AND fr.Fecha BETWEEN DATE_SUB(CURDATE(), INTERVAL 30 DAY) AND CURDATE()
                  AND fr.Estado = 'Activa'
                GROUP BY fr.ID_FacturaRuta, DATE(fr.Fecha), fr.Credito_Contado{group_desc}
            ) sub
            GROUP BY sub.Dia
            ORDER BY sub.Dia
        """, (user_id,))
        ventas_diarias = cursor.fetchall()
        
        # Preparar datos para gráfico
        ventas_fechas = [v['Dia'].strftime('%Y-%m-%d') for v in ventas_diarias] if ventas_diarias else []
        ventas_contado = [float(v['Ventas_Contado']) for v in ventas_diarias] if ventas_diarias else []
        ventas_credito = [float(v['Ventas_Credito']) for v in ventas_diarias] if ventas_diarias else []
        
        # 9. Gráfico: Top 5 Productos Más Vendidos
        cursor.execute("""
            SELECT p.Descripcion as Producto, SUM(dfr.Cantidad) as Cantidad_Total,
                   SUM(dfr.Total) as Total_Vendido
            FROM detalle_facturacion_ruta dfr
            JOIN facturacion_ruta fr ON dfr.ID_FacturaRuta = fr.ID_FacturaRuta
            JOIN productos p ON dfr.ID_Producto = p.ID_Producto
            WHERE fr.ID_Usuario_Creacion = %s
              AND fr.Fecha BETWEEN DATE_SUB(CURDATE(), INTERVAL 30 DAY) AND CURDATE()
              AND fr.Estado = 'Activa'
            GROUP BY p.Descripcion
            ORDER BY Cantidad_Total DESC
            LIMIT 5
        """, (user_id,))
        top_productos = cursor.fetchall()
        
        productos_nombres = [p['Producto'] for p in top_productos] if top_productos else []
        productos_cantidades = [float(p['Cantidad_Total']) for p in top_productos] if top_productos else []
        productos_totales = [float(p['Total_Vendido']) for p in top_productos] if top_productos else []
        
        # 10. Tabla: clientes con Cartera Vencida
        cursor.execute("""
            SELECT c.ID_Cliente, c.Nombre, c.Telefono,
                   COALESCE(
                       NULLIF(TRIM(cxc.Num_Documento), ''),
                       CASE
                           WHEN cxc.ID_FacturaRuta IS NOT NULL THEN CONCAT('FAC-R', cxc.ID_FacturaRuta)
                           WHEN cxc.ID_Factura IS NOT NULL THEN CONCAT('FAC-', LPAD(cxc.ID_Factura, 5, '0'))
                           ELSE CONCAT('CXC-', cxc.ID_Movimiento)
                       END
                   ) AS Num_Documento,
                   cxc.Saldo_Pendiente, cxc.Fecha_Vencimiento,
                   DATEDIFF(CURDATE(), cxc.Fecha_Vencimiento) as Dias_Vencido
            FROM cuentas_por_cobrar cxc
            JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE c.ID_Ruta IN (
                SELECT ID_Ruta FROM asignacion_vendedores 
                WHERE ID_Usuario = %s AND Estado = 'Activa'
            )
              AND cxc.Estado IN ('Pendiente', 'Vencida')
              AND cxc.Saldo_Pendiente > 0
              AND cxc.Fecha_Vencimiento < CURDATE()
            ORDER BY cxc.Fecha_Vencimiento ASC
            LIMIT 10
        """, (user_id,))
        clientes_vencidos = cursor.fetchall()
        
        # 11. Tabla: Movimientos Recientes de Caja
        movimientos_caja = []
        if asignacion_id:
            cursor.execute("""
                SELECT ID_Movimiento, Fecha, Tipo, Concepto, Monto, Saldo_Acumulado
                FROM movimientos_caja_ruta
                WHERE ID_Usuario = %s
                  AND ID_Asignacion = %s
                  AND Estado = 'ACTIVO'
                ORDER BY Fecha DESC
                LIMIT 10
            """, (user_id, asignacion_id))
            movimientos_caja = cursor.fetchall()
        
        # 12. Tabla: Ventas Recientes
        cursor.execute(f"""
            SELECT fr.ID_FacturaRuta, fr.Fecha, c.Nombre as Cliente, 
                   fr.Credito_Contado,
                   {expr_neto_factura} as Total_Venta,
                   COUNT(dfr.ID_DetalleRuta) as Num_Productos
            FROM facturacion_ruta fr
            JOIN clientes c ON fr.ID_Cliente = c.ID_Cliente
            LEFT JOIN detalle_facturacion_ruta dfr ON fr.ID_FacturaRuta = dfr.ID_FacturaRuta
            WHERE fr.ID_Usuario_Creacion = %s
              AND fr.Estado = 'Activa'
            GROUP BY fr.ID_FacturaRuta, fr.Fecha, c.Nombre, fr.Credito_Contado{group_desc}
            ORDER BY fr.Fecha_Creacion DESC
            LIMIT 10
        """, (user_id,))
        ventas_recientes = cursor.fetchall()
        
        # 13. Resumen de Inventario en Ruta
        inventario_ruta = []
        if asignacion_id:
            cursor.execute("""
                SELECT p.ID_Producto, p.Descripcion, p.COD_Producto, 
                       ir.Cantidad, p.Stock_Minimo,
                       CASE 
                           WHEN ir.Cantidad <= p.Stock_Minimo THEN 'critico'
                           WHEN ir.Cantidad <= p.Stock_Minimo * 2 THEN 'bajo'
                           ELSE 'ok' 
                       END as Nivel_Stock
                FROM inventario_ruta ir
                JOIN productos p ON ir.ID_Producto = p.ID_Producto
                WHERE ir.ID_Asignacion = %s
                ORDER BY Nivel_Stock ASC, p.Descripcion ASC
                LIMIT 20
            """, (asignacion_id,))
            inventario_ruta = cursor.fetchall()
        
        # 14. Resumen de Cartera por Cobrar Total
        cursor.execute("""
            SELECT 
                COUNT(*) as Total_Creditos,
                COALESCE(SUM(Saldo_Pendiente), 0) as Total_Cartera,
                COALESCE(AVG(Saldo_Pendiente), 0) as Promedio_Credito
            FROM cuentas_por_cobrar cxc
            JOIN clientes c ON cxc.ID_Cliente = c.ID_Cliente
            WHERE c.ID_Ruta IN (
                SELECT ID_Ruta FROM asignacion_vendedores 
                WHERE ID_Usuario = %s AND Estado = 'Activa'
            )
              AND cxc.Estado IN ('Pendiente', 'Vencida')
              AND cxc.Saldo_Pendiente > 0
        """, (user_id,))
        resumen_cartera = cursor.fetchone()

        # Calcular alertas del vendedor
        alertas = []
        criticos_count = sum(1 for item in inventario_ruta if item.get('Nivel_Stock') == 'critico')
        if criticos_count > 0:
            alertas.append({
                'tipo': 'warning',
                'titulo': 'Stock Crítico en Ruta',
                'mensaje': f"Tienes {criticos_count} productos en tu inventario de ruta con stock crítico.",
                'icono': 'fas fa-exclamation-triangle',
                'enlace': '#seccion-inventario-ruta'
            })
            
        if len(clientes_vencidos) > 0:
            total_facturas_vencidas = len(clientes_vencidos)
            clientes_unicos = len({c['ID_Cliente'] for c in clientes_vencidos})
            txt_fact = 'factura vencida' if total_facturas_vencidas == 1 else 'facturas vencidas'
            txt_cli = 'cliente' if clientes_unicos == 1 else 'clientes'
            alertas.append({
                'tipo': 'danger',
                'titulo': 'Facturas Pendientes Vencidas',
                'mensaje': f"Hay {total_facturas_vencidas} {txt_fact} de {clientes_unicos} {txt_cli} en tus rutas asignadas.",
                'icono': 'fas fa-file-invoice-dollar',
                'enlace': '#seccion-clientes-vencidos'
            })

        if cobros_proximos and cobros_proximos > 0:
            txt_prox = 'factura pendiente vence' if cobros_proximos == 1 else 'facturas pendientes vencen'
            alertas.append({
                'tipo': 'info',
                'titulo': 'Facturas Próximas a Vencer (7 días)',
                'mensaje': f"{cobros_proximos} {txt_prox} en los próximos 7 días por un total de C$ {float(monto_proximo or 0):,.2f}.",
                'icono': 'fas fa-clock',
                'enlace': url_for('vendedor.vendedor_clientes')
            })
            
    return render_template('vendedor/dashboard.html',
                         asignacion_activa=asignacion_activa,
                         asignacion_id=asignacion_id,
                         total_ventas_hoy=total_ventas_hoy,
                         total_ventas_contado_hoy=total_ventas_contado_hoy,
                         total_ventas_credito_hoy=total_ventas_credito_hoy,
                         total_cobrado_hoy=total_cobrado_hoy,
                         saldo_caja=saldo_caja,
                         cobros_proximos=cobros_proximos,
                         monto_proximo=monto_proximo,
                         ventas_fechas=ventas_fechas,
                         ventas_contado=ventas_contado,
                         ventas_credito=ventas_credito,
                         productos_nombres=productos_nombres,
                         productos_cantidades=productos_cantidades,
                         productos_totales=productos_totales,
                         clientes_vencidos=clientes_vencidos,
                         movimientos_caja=movimientos_caja,
                         ventas_recientes=ventas_recientes,
                         inventario_ruta=inventario_ruta,
                         resumen_cartera=resumen_cartera,
                         alertas=alertas,
                         vehiculos_disponibles=vehiculos_disponibles,
                         posee_asignaciones_previas=posee_asignaciones_previas,
                         ultima_asignacion_pasada=ultima_asignacion_pasada)

@vendedor_bp.route('/vendedor/ruta/iniciar_jornada', methods=['POST'])
@vendedor_required
def iniciar_jornada_dashboard():
    """Inicia la jornada del vendedor o actualiza su vehículo asignado"""
    try:
        empresa_id = session.get('id_empresa', 1)
        usuario_id = current_user.id
        
        id_asignacion = request.form.get('id_asignacion')
        id_vehiculo = request.form.get('id_vehiculo')
        nuevo_vehiculo = int(id_vehiculo) if id_vehiculo and id_vehiculo.isdigit() else None
        
        if not id_asignacion:
            flash('ID de asignación no proporcionado', 'error')
            return redirect(url_for('vendedor.vendedor_dashboard'))
            
        with get_db_cursor(commit=True) as cursor:
            # 1. Verificar si el vendedor posee asignaciones anteriores (en un lapso de las últimas 2 semanas)
            cursor.execute("""
                SELECT COUNT(*) AS Conteo
                FROM asignacion_vendedores
                WHERE ID_Usuario = %s
                  AND Fecha_Asignacion >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
                  AND Fecha_Asignacion < CURDATE()
            """, (usuario_id,))
            res_previas = cursor.fetchone()
            posee_previas = (res_previas['Conteo'] > 0) if res_previas else False
            
            if not posee_previas:
                flash('No está autorizado para iniciar jornada o cambiar de vehículo (requiere historial de asignaciones previas).', 'error')
                return redirect(url_for('vendedor.vendedor_dashboard'))
                
            # Obtener la última asignación pasada en las últimas 2 semanas
            cursor.execute("""
                SELECT ID_Ruta, ID_Vehiculo
                FROM asignacion_vendedores
                WHERE ID_Usuario = %s
                  AND Fecha_Asignacion >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
                  AND Fecha_Asignacion < CURDATE()
                ORDER BY Fecha_Asignacion DESC, ID_Asignacion DESC
                LIMIT 1
            """, (usuario_id,))
            ultima_pasada = cursor.fetchone()
            
            if not ultima_pasada:
                flash('No se encontró ninguna asignación previa en las últimas 2 semanas.', 'error')
                return redirect(url_for('vendedor.vendedor_dashboard'))

            if id_asignacion == 'nuevo':
                # Prevenir duplicación si ya existe una asignación activa hoy por doble clic
                cursor.execute("""
                    SELECT ID_Asignacion FROM asignacion_vendedores 
                    WHERE ID_Usuario = %s AND Fecha_Asignacion = CURDATE() AND Estado = 'Activa'
                    LIMIT 1
                """, (usuario_id,))
                if cursor.fetchone():
                    flash('Ya cuentas con una jornada activa iniciada para hoy.', 'info')
                    return redirect(url_for('vendedor.vendedor_dashboard'))

                # Caso B: Crear nueva asignación activa para hoy usando la última ruta realizada
                hora_inicio = datetime.now().strftime('%H:%M')
                id_ruta = ultima_pasada['ID_Ruta']
                
                cursor.execute("""
                    INSERT INTO asignacion_vendedores 
                    (ID_Usuario, ID_Ruta, ID_Vehiculo, Fecha_Asignacion, Estado, ID_Empresa, ID_Usuario_Asigna, Hora_Inicio)
                    VALUES (%s, %s, %s, CURDATE(), 'Activa', %s, %s, %s)
                """, (usuario_id, id_ruta, nuevo_vehiculo, empresa_id, usuario_id, hora_inicio))
                
                if nuevo_vehiculo:
                    cursor.execute("UPDATE vehiculos SET Estado = 'En Ruta' WHERE ID_Vehiculo = %s", (nuevo_vehiculo,))
                
                flash('Jornada iniciada correctamente', 'success')
            else:
                # Caso A: Modificar/Iniciar asignación activa existente
                cursor.execute("""
                    SELECT ID_Asignacion, Estado, ID_Vehiculo, Hora_Inicio
                    FROM asignacion_vendedores
                    WHERE ID_Asignacion = %s AND ID_Usuario = %s AND ID_Empresa = %s
                """, (id_asignacion, usuario_id, empresa_id))
                asignacion = cursor.fetchone()
                
                if not asignacion:
                    flash('Asignación no encontrada o no le pertenece', 'error')
                    return redirect(url_for('vendedor.vendedor_dashboard'))
                    
                hora_inicio = asignacion['Hora_Inicio']
                if not hora_inicio:
                    hora_inicio = datetime.now().strftime('%H:%M')
                    
                vehiculo_anterior = asignacion['ID_Vehiculo']
                
                if vehiculo_anterior != nuevo_vehiculo:
                    if vehiculo_anterior:
                        cursor.execute("UPDATE vehiculos SET Estado = 'Disponible' WHERE ID_Vehiculo = %s", (vehiculo_anterior,))
                    if nuevo_vehiculo:
                        cursor.execute("UPDATE vehiculos SET Estado = 'En Ruta' WHERE ID_Vehiculo = %s", (nuevo_vehiculo,))
                
                cursor.execute("""
                    UPDATE asignacion_vendedores
                    SET Hora_Inicio = %s, ID_Vehiculo = %s
                    WHERE ID_Asignacion = %s
                """, (hora_inicio, nuevo_vehiculo, id_asignacion))
                
                flash('Jornada actualizada correctamente', 'success')
        
    except Exception as e:
        flash(f'Error al procesar jornada: {str(e)}', 'error')
        
    return redirect(url_for('vendedor.vendedor_dashboard'))

@vendedor_bp.route('/vendedor/mis-rutas')
@vendedor_required
def vendedor_mis_rutas():
    """Vista principal para que el vendedor vea y gestione sus rutas asignadas"""
    try:
        empresa_id = session.get('id_empresa', 1)
        usuario_id = current_user.id
        
        with get_db_cursor(commit=False) as cursor:
            # Obtener las asignaciones del vendedor actual
            cursor.execute("""
                SELECT 
                    a.ID_Asignacion,
                    r.Nombre_Ruta,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    a.Fecha_Asignacion,
                    a.Fecha_Finalizacion,
                    a.Estado,
                    a.Hora_Inicio,
                    a.Hora_Fin,
                    ua.NombreUsuario AS Asignado_Por
                FROM asignacion_vendedores a
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON a.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN usuarios ua ON a.ID_Usuario_Asigna = ua.ID_Usuario
                WHERE a.ID_Usuario = %s 
                AND a.ID_Empresa = %s
                AND a.Estado IN ('Activa', 'Finalizada', 'Suspendida')
                ORDER BY 
                    CASE 
                        WHEN a.Estado = 'Activa' THEN 1
                        WHEN a.Estado = 'Finalizada' THEN 2
                        WHEN a.Estado = 'Suspendida' THEN 3
                        ELSE 4
                    END,
                    a.Fecha_Asignacion DESC
            """, (usuario_id, empresa_id))
            asignaciones_raw = cursor.fetchall()
            
            # Procesar asignaciones para convertir horas
            asignaciones = procesar_lista_asignaciones(asignaciones_raw)
            
        return render_template(
            'vendedor/rutas/rutas.html',
            asignaciones=asignaciones,
            hoy=datetime.now().strftime('%Y-%m-%d'),
            hora_actual=datetime.now().strftime('%H:%M')
        )
        
    except Exception as e:
        flash(f'Error al cargar rutas: {str(e)}', 'error')
        return redirect(url_for('vendedor.vendedor_dashboard'))

@vendedor_bp.route('/vendedor/ruta/iniciar/<int:id>', methods=['POST'])
@vendedor_required
def vendedor_iniciar_ruta(id):
    """Permite al vendedor iniciar su ruta asignada"""
    try:
        empresa_id = session.get('id_empresa', 1)
        usuario_id = current_user.id
        
        # Verificar que la asignación pertenezca al usuario actual
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT Estado, Hora_Inicio 
                FROM asignacion_vendedores 
                WHERE ID_Asignacion = %s 
                AND ID_Usuario = %s 
                AND ID_Empresa = %s
            """, (id, usuario_id, empresa_id))
            
            asignacion = cursor.fetchone()
            
            if not asignacion:
                flash('Asignación no encontrada o no pertenece a usted', 'error')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
            
            if asignacion['Estado'] != 'Activa':
                flash('Solo puede iniciar rutas en estado "Activa"', 'error')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
            
            if asignacion['Hora_Inicio']:
                flash('La ruta ya ha sido iniciada', 'warning')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
        
        # Obtener la hora de inicio del formulario o usar la actual
        hora_inicio = request.form.get('hora_inicio')
        if not hora_inicio:
            hora_inicio = datetime.now().strftime('%H:%M')
        
        # Actualizar la asignación (solo agregar hora inicio, mantener estado "Activa")
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                UPDATE asignacion_vendedores 
                SET Hora_Inicio = %s
                WHERE ID_Asignacion = %s 
                AND ID_Usuario = %s 
                AND ID_Empresa = %s
            """, (hora_inicio, id, usuario_id, empresa_id))
            
        flash('Ruta iniciada exitosamente', 'success')
        
    except Exception as e:
        flash(f'Error al iniciar ruta: {str(e)}', 'error')
    
    return redirect(url_for('vendedor.vendedor_mis_rutas'))

@vendedor_bp.route('/vendedor/ruta/finalizar/<int:id>', methods=['POST'])
@vendedor_required
def vendedor_finalizar_ruta(id):
    """Permite al vendedor finalizar su ruta"""
    try:
        empresa_id = session.get('id_empresa', 1)
        usuario_id = current_user.id
        
        # Verificar que la asignación pertenezca al usuario actual
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT Estado, Hora_Inicio, Hora_Fin, ID_Vehiculo
                FROM asignacion_vendedores 
                WHERE ID_Asignacion = %s 
                AND ID_Usuario = %s 
                AND ID_Empresa = %s
            """, (id, usuario_id, empresa_id))
            
            asignacion = cursor.fetchone()
            
            if not asignacion:
                flash('Asignación no encontrada o no pertenece a usted', 'error')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
            
            if asignacion['Estado'] != 'Activa':
                flash('Solo puede finalizar rutas en estado "Activa"', 'error')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
            
            if asignacion['Hora_Fin']:
                flash('La ruta ya ha sido finalizada', 'warning')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
        
        # Obtener datos del formulario
        hora_fin = request.form.get('hora_fin')
        comentario = request.form.get('comentario', '')
        
        if not hora_fin:
            hora_fin = datetime.now().strftime('%H:%M')
        
        # Actualizar la asignación
        with get_db_cursor(commit=True) as cursor:
            # 1. Obtener datos de la ruta y vendedor para la caja principal
            cursor.execute("""
                SELECT r.Nombre_Ruta, u.NombreUsuario 
                FROM asignacion_vendedores a
                JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                JOIN usuarios u ON a.ID_Usuario = u.ID_Usuario
                WHERE a.ID_Asignacion = %s
            """, (id,))
            info_ruta = cursor.fetchone()
            
            nombre_ruta = info_ruta['Nombre_Ruta'] if info_ruta and info_ruta.get('Nombre_Ruta') else "Ruta"
            nombre_vendedor = (info_ruta.get('NombreUsuario') if info_ruta else None) or getattr(current_user, 'NombreUsuario', None) or getattr(current_user, 'username', None) or "Vendedor"
            
            # 2. Calcular el saldo final sumando todos los movimientos de caja de la ruta ANTES de finalizarla
            cursor.execute("""
                SELECT COALESCE(SUM(CASE 
                    WHEN Tipo = 'GASTO' THEN -Monto 
                    WHEN Tipo = 'CIERRE' THEN 0
                    ELSE Monto 
                END), 0) as Saldo_Calculado
                FROM movimientos_caja_ruta
                WHERE ID_Asignacion = %s
                  AND Estado = 'ACTIVO'
            """, (id,))
            resultado_saldo = cursor.fetchone()
            
            saldo_final = calcular_saldo_caja_ruta(cursor, id)
            
            # Consultar si ya se cerró la caja con arqueo físico previo
            cursor.execute("""
                SELECT Monto, Concepto, Saldo_Acumulado 
                FROM movimientos_caja_ruta
                WHERE ID_Asignacion = %s AND Tipo = 'CIERRE' AND Estado = 'ACTIVO'
                ORDER BY ID_Movimiento DESC
                LIMIT 1
            """, (id,))
            cierre_existente = cursor.fetchone()
            
            if cierre_existente:
                monto_transferir = float(cierre_existente['Monto'] or 0.0)
                diferencia_cierre = round(monto_transferir - saldo_final, 2)
            else:
                monto_transferir = saldo_final
                diferencia_cierre = 0.0

            # 3. Actualizar hora de fin y estado de la asignación
            cursor.execute("""
                UPDATE asignacion_vendedores 
                SET Estado = 'Finalizada',
                    Hora_Fin = %s,
                    Fecha_Finalizacion = CURDATE()
                WHERE ID_Asignacion = %s 
                AND ID_Usuario = %s 
                AND ID_Empresa = %s
            """, (hora_fin, id, usuario_id, empresa_id))
            
            # 4. Liberar el vehículo si estaba asignado
            if asignacion.get('ID_Vehiculo'):
                cursor.execute("""
                    UPDATE vehiculos 
                    SET Estado = 'Disponible' 
                    WHERE ID_Vehiculo = %s
                """, (asignacion['ID_Vehiculo'],))

            # 5. Si hay dinero acumulado, enviar a la caja principal como consolidado (si no fue depositado)
            fue_depositado = request.form.get('dinero_depositado', 'no').strip().lower() in ['si', '1', 'true', 'yes']
            
            if monto_transferir > 0 and not fue_depositado:
                cursor.execute("""
                    SELECT ID_Movimiento 
                    FROM caja_movimientos 
                    WHERE Referencia_Documento IN (%s, %s) AND Estado = 'ACTIVO'
                """, (f"RUTA-{id}", f"RUT-LIQ-{id}"))
                ya_registrado = cursor.fetchone()
                
                if not ya_registrado:
                    desc_dif = ""
                    if cierre_existente:
                        if abs(diferencia_cierre) <= 0.01:
                            desc_dif = " (Caja Cuadrada)"
                        elif diferencia_cierre > 0.01:
                            desc_dif = f" (Sobrante: +C$ {diferencia_cierre:,.2f})"
                        else:
                            desc_dif = f" (Faltante: -C$ {abs(diferencia_cierre):,.2f})"
                            
                    descripcion = f"Consolidado de Ruta: {nombre_ruta} - Vendedor: {nombre_vendedor}{desc_dif}"
                    cursor.execute("""
                        INSERT INTO caja_movimientos 
                        (Fecha, Tipo_Movimiento, Descripcion, Monto, Referencia_Documento, ID_Usuario, Estado)
                        VALUES (NOW(), 'ENTRADA', %s, %s, %s, %s, 'ACTIVO')
                    """, (descripcion, monto_transferir, f"RUTA-{id}", usuario_id))
            
        if monto_transferir > 0:
            if fue_depositado:
                flash(f'Ruta finalizada exitosamente. El dinero recaudado (C$ {monto_transferir:,.2f}) fue registrado como DEPOSITADO y no se trasladó a la caja del local.', 'success')
            elif cierre_existente and diferencia_cierre > 0.01:
                flash(f'Ruta finalizada exitosamente. Caja con SOBRANTE de C$ {diferencia_cierre:,.2f}. Se transfirieron C$ {monto_transferir:,.2f} a la caja del local.', 'success')
            elif cierre_existente and diferencia_cierre < -0.01:
                flash(f'Ruta finalizada exitosamente. Caja con FALTANTE de C$ {abs(diferencia_cierre):,.2f}. Se transfirieron C$ {monto_transferir:,.2f} a la caja del local.', 'warning')
            else:
                flash(f'Ruta finalizada exitosamente. Se transfirieron C$ {monto_transferir:,.2f} a la caja del local.', 'success')
        else:
            flash('Ruta finalizada exitosamente. No se registró traslado de efectivo (saldo de ruta en C$ 0.00).', 'info')
        
        return redirect(url_for('vendedor.vendedor_dashboard', download_pdf=id))
        
    except Exception as e:
        traceback.print_exc()
        flash(f'Error al finalizar ruta: {str(e)}', 'danger')
    
    return redirect(url_for('vendedor.vendedor_mis_rutas'))

@vendedor_bp.route('/vendedor/ruta/detalle/<int:id>')
@vendedor_required
def vendedor_detalle_ruta(id):
    """Detalle de una ruta específica del vendedor"""
    try:
        empresa_id = session.get('id_empresa', 1)
        usuario_id = current_user.id
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    a.ID_Asignacion,
                    r.Nombre_Ruta,
                    r.Descripcion AS Descripcion_Ruta,
                    v.Placa,
                    v.Marca,
                    v.Modelo,
                    a.Fecha_Asignacion,
                    a.Fecha_Finalizacion,
                    a.Estado,
                    a.Hora_Inicio,
                    a.Hora_Fin,
                    ua.NombreUsuario AS Asignado_Por,
                    a.Fecha_Creacion
                FROM asignacion_vendedores a
                LEFT JOIN rutas r ON a.ID_Ruta = r.ID_Ruta
                LEFT JOIN vehiculos v ON a.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN usuarios ua ON a.ID_Usuario_Asigna = ua.ID_Usuario
                WHERE a.ID_Asignacion = %s 
                AND a.ID_Usuario = %s 
                AND a.ID_Empresa = %s
            """, (id, usuario_id, empresa_id))
            
            asignacion_raw = cursor.fetchone()
            
            if not asignacion_raw:
                flash('Ruta no encontrada o no tiene acceso', 'error')
                return redirect(url_for('vendedor.vendedor_mis_rutas'))
            
            # Procesar la asignación para convertir horas
            asignacion = procesar_asignacion(asignacion_raw)
            
        return render_template('vendedor/rutas/detalle_ruta.html', asignacion=asignacion)
        
    except Exception as e:
        flash(f'Error al cargar detalle: {str(e)}', 'error')
        return redirect(url_for('vendedor.vendedor_mis_rutas'))

@vendedor_bp.route('/api/asignacion_actual', methods=['GET'])
@vendedor_required
def api_asignacion_actual():
    """Obtener la asignación actual del vendedor"""
    try:
        id_vendedor = int(current_user.id)
        
        with get_db_cursor() as cursor:
            cursor.execute("""
                SELECT av.ID_Asignacion, av.ID_Ruta, av.ID_Empresa,
                       r.Nombre_Ruta
                FROM asignacion_vendedores av
                INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE av.ID_Usuario = %s AND av.Estado = 'Activa'
                LIMIT 1
            """, (id_vendedor,))
            
            asignacion = cursor.fetchone()
            
            if not asignacion:
                return jsonify({'success': False, 'error': 'Sin ruta activa'}), 400
                
            return jsonify({
                'success': True,
                'asignacion_id': asignacion['ID_Asignacion'],
                'ruta_id': asignacion['ID_Ruta'],
                'ruta_nombre': asignacion['Nombre_Ruta'],
                'empresa_id': asignacion['ID_Empresa']
            })
            
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@vendedor_bp.route('/api/resumen_diario', methods=['GET'])
@vendedor_required
def resumen_diario_vendedor():
    """Resumen diario de actividades del vendedor"""
    try:
        id_vendedor = current_user.id
        
        with get_db_cursor() as cursor:
            cursor.execute("""
                SELECT 
                    DATE(m.Fecha) as Dia,
                    r.Nombre_Ruta,
                    COUNT(DISTINCT CASE WHEN m.Tipo = 'VENTA' THEN m.ID_FacturaRuta END) as Total_Ventas,
                    SUM(CASE WHEN m.Tipo = 'VENTA' AND m.Tipo_Pago = 'CONTADO' THEN m.Monto ELSE 0 END) as Ventas_Contado,
                    SUM(CASE WHEN m.Tipo = 'VENTA' AND m.Tipo_Pago = 'CREDITO' THEN 1 ELSE 0 END) as Ventas_Credito,
                    COUNT(DISTINCT CASE WHEN m.Tipo = 'ABONO' THEN m.ID_Movimiento END) as Cantidad_Abonos,
                    SUM(CASE WHEN m.Tipo = 'ABONO' THEN m.Monto ELSE 0 END) as Total_Abonado,
                    COUNT(DISTINCT CASE WHEN m.Tipo = 'ABONO' THEN m.ID_Cliente END) as clientes_Abonaron,
                    SUM(CASE WHEN m.Tipo = 'GASTO' THEN m.Monto ELSE 0 END) as Total_Gastos
                FROM movimientos_caja_ruta m
                INNER JOIN asignacion_vendedores av ON m.ID_Asignacion = av.ID_Asignacion
                INNER JOIN rutas r ON av.ID_Ruta = r.ID_Ruta
                WHERE m.ID_Usuario = %s
                AND m.Fecha >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                GROUP BY DATE(m.Fecha), r.Nombre_Ruta
                ORDER BY Dia DESC
            """, (id_vendedor,))
            
            resumen = cursor.fetchall()
            
            return jsonify({
                'success': True,
                'vendedor': current_user.NombreUsuario,
                'resumen': resumen
            })
            
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
