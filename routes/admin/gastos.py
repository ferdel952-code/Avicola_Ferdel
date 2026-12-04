import os
import logging
from decimal import Decimal, InvalidOperation
from werkzeug.utils import secure_filename
from flask import current_app, render_template, redirect, url_for, request, flash, jsonify
from flask_login import current_user
from datetime import datetime, timedelta
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from .utils import get_empresa_id
from helpers.bitacora import bitacora_decorator

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'pdf', 'webp'}
MAX_COMPROBANTE_BYTES = 5 * 1024 * 1024  # 5 MB


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _preparar_comprobante(files):
    """
    Valida extensión y tamaño (<= 5 MB) del archivo adjunto sin guardarlo aún en disco.
    Retorna (archivo, nombre_archivo, error_msg).
    """
    if 'comprobante' not in files:
        return None, None, None
    archivo = files['comprobante']
    if not archivo or not archivo.filename:
        return None, None, None
    if not allowed_file(archivo.filename):
        return None, None, 'Formato de comprobante no permitido. Use PNG, JPG, JPEG, WEBP o PDF.'

    archivo.stream.seek(0, os.SEEK_END)
    file_size = archivo.stream.tell()
    archivo.stream.seek(0)
    if file_size > MAX_COMPROBANTE_BYTES:
        return None, None, 'El comprobante excede el tamaño máximo permitido de 5 MB.'

    ext = archivo.filename.rsplit('.', 1)[1].lower()
    nombre_limpio = secure_filename(archivo.filename.rsplit('.', 1)[0]) or 'comprobante'
    comprobante_nombre = f"gasto_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{nombre_limpio}.{ext}"
    return archivo, comprobante_nombre, None


def _guardar_comprobante_en_disco(archivo, comprobante_nombre):
    """Guarda el comprobante en static/uploads/gastos una vez confirmada la transacción en BD."""
    if not archivo or not comprobante_nombre:
        return
    upload_folder = os.path.join(current_app.root_path, 'static', 'uploads', 'gastos')
    os.makedirs(upload_folder, exist_ok=True)
    archivo.save(os.path.join(upload_folder, comprobante_nombre))


def _parse_optional_int(valor):
    """Convierte un valor opcional a int positivo o None; lanza ValueError si no es entero válido."""
    if valor is None:
        return None
    val_str = str(valor).strip()
    if not val_str:
        return None
    parsed = int(val_str)
    if parsed <= 0:
        raise ValueError("El identificador debe ser mayor a cero.")
    return parsed


def _parse_kilometraje(valor):
    """Valida que el kilometraje opcional sea numérico y no negativo."""
    if valor is None:
        return None
    val_str = str(valor).strip()
    if not val_str:
        return None
    km = float(val_str)
    if km < 0:
        raise ValueError("El kilometraje no puede ser negativo.")
    return km


def _validar_entidades_gasto(cursor, id_empresa, id_tipo_gasto, id_subcategoria, id_proveedor, id_vehiculo):
    """
    Valida que tipo de gasto, subcategoría, proveedor y vehículo pertenezcan a la empresa.
    Retorna (tipo_gasto_nombre, error_msg).
    """
    cursor.execute("""
        SELECT ID_Tipo_Gasto, Nombre
        FROM tipos_gasto
        WHERE ID_Tipo_Gasto = %s AND ID_Empresa = %s
    """, [id_tipo_gasto, id_empresa])
    tipo_row = cursor.fetchone()
    if not tipo_row:
        return None, 'El tipo de gasto seleccionado no existe o no pertenece a su empresa.'

    if id_subcategoria is not None:
        cursor.execute("""
            SELECT sg.ID_Subcategoria
            FROM subcategorias_gasto sg
            INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
            WHERE sg.ID_Subcategoria = %s
              AND sg.ID_Tipo_Gasto = %s
              AND tg.ID_Empresa = %s
        """, [id_subcategoria, id_tipo_gasto, id_empresa])
        if not cursor.fetchone():
            return None, 'La subcategoría seleccionada no corresponde al tipo de gasto o a su empresa.'

    if id_proveedor is not None:
        cursor.execute("""
            SELECT ID_Proveedor
            FROM proveedores
            WHERE ID_Proveedor = %s AND ID_Empresa = %s
        """, [id_proveedor, id_empresa])
        if not cursor.fetchone():
            return None, 'El proveedor seleccionado no existe o no pertenece a su empresa.'

    if id_vehiculo is not None:
        cursor.execute("""
            SELECT ID_Vehiculo
            FROM vehiculos
            WHERE ID_Vehiculo = %s AND ID_Empresa = %s
        """, [id_vehiculo, id_empresa])
        if not cursor.fetchone():
            return None, 'El vehículo seleccionado no existe o no pertenece a su empresa.'

    return tipo_row['Nombre'], None

# ==========================================
# GASTOS OPERATIVOS
# ==========================================

@admin_bp.route('/gastos-operativos', methods=['GET'])
@admin_required
@bitacora_decorator("GASTOS")
def admin_gastos_operativos():
    try:
        ahora = datetime.now()
        iso_actual = ahora.isocalendar()

        # ========== PARÁMETROS DE FILTRO ==========
        filtro_periodo = request.args.get('filtro_periodo', 'mes')
        fecha_especifica = request.args.get('fecha', ahora.strftime('%Y-%m-%d')).strip()
        fecha_inicio = request.args.get('fecha_inicio', '').strip()
        fecha_fin = request.args.get('fecha_fin', '').strip()
        semana_num = request.args.get('semana', str(iso_actual[1])).strip()
        anio_semana = request.args.get('anio_semana', str(iso_actual[0])).strip()
        mes_filtro = request.args.get('mes', ahora.strftime('%Y-%m')).strip()
        anio_filtro = request.args.get('anio', ahora.strftime('%Y')).strip()
        
        if (fecha_inicio and fecha_fin and not request.args.get('filtro_periodo')) or filtro_periodo == 'personalizado':
            filtro_periodo = 'personalizado'
        
        # Filtros adicionales
        tipo_gasto_id = request.args.get('tipo_gasto', '').strip()
        subcategoria_filtro = request.args.get('subcategoria', '').strip()
        origen = request.args.get('origen', '').strip()
        proveedor_id = request.args.get('proveedor', '').strip()
        
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            # ========== 1. CONSULTA UNIFICADA DIRECTA (SOLO LECTURA) ==========
            vista_gastos_sql = """
            (
                SELECT 
                    'INVENTARIO' AS origen,
                    COALESCE(tg.Nombre, CONCAT('Compra ', cp.Descripcion)) AS tipo_gasto,
                    cp.Descripcion AS subcategoria,
                    DATE(mi.Fecha) AS fecha,
                    GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - COALESCE(mi.Descuento, 0)) AS monto,
                    mi.N_Factura_Externa AS factura,
                    pr.Nombre AS proveedor,
                    NULL AS vehiculo,
                    mi.ID_Movimiento AS id_gasto,
                    tg.ID_Tipo_Gasto AS id_tipo,
                    mi.ID_Proveedor AS id_proveedor,
                    cp.ID_Categoria AS id_categoria_inv,
                    mi.ID_Empresa AS ID_Empresa
                FROM movimientos_inventario mi
                INNER JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                INNER JOIN productos p ON dmi.ID_Producto = p.ID_Producto
                INNER JOIN categorias_producto cp ON p.ID_Categoria = cp.ID_Categoria
                LEFT JOIN tipos_gasto tg ON tg.ID_Categoria_Inventario = cp.ID_Categoria 
                    AND tg.ID_Empresa = mi.ID_Empresa 
                    AND tg.Origen = 'INVENTARIO'
                LEFT JOIN proveedores pr ON mi.ID_Proveedor = pr.ID_Proveedor
                WHERE mi.Estado = 'Activa'
                  AND mi.ID_TipoMovimiento = 1
                  AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')
                GROUP BY mi.ID_Movimiento, mi.Fecha, mi.N_Factura_Externa, mi.ID_Proveedor, 
                         pr.Nombre, mi.ID_Empresa, mi.Descuento, cp.ID_Categoria, cp.Descripcion, 
                         tg.ID_Tipo_Gasto, tg.Nombre

                UNION ALL

                SELECT 
                    'GASTO_DIRECTO' AS origen,
                    tg.Nombre AS tipo_gasto,
                    sg.Nombre AS subcategoria,
                    DATE(gg.Fecha) AS fecha,
                    gg.Monto AS monto,
                    gg.N_Factura AS factura,
                    pr.Nombre AS proveedor,
                    CASE 
                        WHEN v.ID_Vehiculo IS NOT NULL THEN CONCAT(v.Placa, ' - ', v.Marca, ' ', v.Modelo)
                        ELSE NULL 
                    END AS vehiculo,
                    gg.ID_Gasto AS id_gasto,
                    gg.ID_Tipo_Gasto AS id_tipo,
                    gg.ID_Proveedor AS id_proveedor,
                    NULL AS id_categoria_inv,
                    gg.ID_Empresa AS ID_Empresa
                FROM gastos_generales gg
                INNER JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
                LEFT JOIN proveedores pr ON gg.ID_Proveedor = pr.ID_Proveedor
                LEFT JOIN vehiculos v ON gg.ID_Vehiculo = v.ID_Vehiculo
                WHERE gg.Estado = 'Activo'
            ) AS vista_gastos_unificados
            """

            select_fields = [
                'origen', 'tipo_gasto', 'subcategoria', 'fecha', 'monto',
                'factura', 'proveedor', 'vehiculo', 'id_gasto', 'id_tipo',
                'id_proveedor', 'id_categoria_inv'
            ]
            
            query_base = f"""
            SELECT {', '.join(select_fields)}
            FROM {vista_gastos_sql}
            WHERE ID_Empresa = %s
            """
            
            params = [id_empresa]
            meses_es = [
                "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
                "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
            ]
            
            # Filtro de período con validación segura de parámetros
            if filtro_periodo == 'personalizado':
                try:
                    dt_ini = datetime.strptime(fecha_inicio, '%Y-%m-%d').date() if fecha_inicio else ahora.replace(day=1).date()
                except ValueError:
                    dt_ini = ahora.replace(day=1).date()
                try:
                    dt_fin = datetime.strptime(fecha_fin, '%Y-%m-%d').date() if fecha_fin else ahora.date()
                except ValueError:
                    dt_fin = ahora.date()
                if dt_ini > dt_fin:
                    dt_ini, dt_fin = dt_fin, dt_ini
                fecha_inicio = dt_ini.strftime('%Y-%m-%d')
                fecha_fin = dt_fin.strftime('%Y-%m-%d')
                query_base += " AND fecha BETWEEN %s AND %s"
                params.extend([fecha_inicio, fecha_fin])
                titulo_periodo = f"Gastos del {dt_ini.strftime('%d/%m/%Y')} al {dt_fin.strftime('%d/%m/%Y')}"
                
            elif filtro_periodo == 'dia':
                try:
                    dt_dia = datetime.strptime(fecha_especifica, '%Y-%m-%d').date()
                except ValueError:
                    dt_dia = ahora.date()
                    fecha_especifica = dt_dia.strftime('%Y-%m-%d')
                query_base += " AND fecha = %s"
                params.append(fecha_especifica)
                titulo_periodo = f"Gastos del día {dt_dia.strftime('%d/%m/%Y')}"
                
            elif filtro_periodo == 'semana':
                try:
                    anio_iso = int(anio_semana)
                    semana_iso = int(semana_num)
                    fecha_inicio_semana = datetime.strptime(f'{anio_iso}-W{semana_iso:02d}-1', '%G-W%V-%u').date()
                except (ValueError, TypeError):
                    anio_iso, semana_iso = iso_actual[0], iso_actual[1]
                    anio_semana = str(anio_iso)
                    semana_num = str(semana_iso)
                    fecha_inicio_semana = datetime.strptime(f'{anio_iso}-W{semana_iso:02d}-1', '%G-W%V-%u').date()
                fecha_fin_semana = fecha_inicio_semana + timedelta(days=6)
                query_base += " AND fecha BETWEEN %s AND %s"
                params.extend([fecha_inicio_semana, fecha_fin_semana])
                titulo_periodo = f"Gastos de la semana {semana_num} ({fecha_inicio_semana.strftime('%d/%m')} - {fecha_fin_semana.strftime('%d/%m/%Y')})"
                
            elif filtro_periodo == 'mes':
                try:
                    dt_mes = datetime.strptime(mes_filtro, '%Y-%m')
                    anio_m, mes_m = dt_mes.year, dt_mes.month
                except ValueError:
                    anio_m, mes_m = ahora.year, ahora.month
                    mes_filtro = ahora.strftime('%Y-%m')
                query_base += " AND YEAR(fecha) = %s AND MONTH(fecha) = %s"
                params.extend([anio_m, mes_m])
                titulo_periodo = f"Gastos de {meses_es[mes_m]} {anio_m}"
                
            elif filtro_periodo == 'acumulado':
                try:
                    anio_val = int(anio_filtro)
                    if anio_val < 2000 or anio_val > 2100:
                        raise ValueError()
                except (ValueError, TypeError):
                    anio_val = ahora.year
                    anio_filtro = str(anio_val)
                query_base += " AND YEAR(fecha) = %s AND fecha <= CURDATE()"
                params.append(anio_val)
                mes_actual_nombre = meses_es[ahora.month]
                titulo_periodo = f"Gastos Acumulados {anio_filtro} (Enero - {mes_actual_nombre})"
                
            elif filtro_periodo == 'anual':
                try:
                    anio_val = int(anio_filtro)
                    if anio_val < 2000 or anio_val > 2100:
                        raise ValueError()
                except (ValueError, TypeError):
                    anio_val = ahora.year
                    anio_filtro = str(anio_val)
                query_base += " AND YEAR(fecha) = %s"
                params.append(anio_val)
                titulo_periodo = f"Gastos del año {anio_filtro}"
                
            elif filtro_periodo == 'todo':
                query_base += " AND fecha >= '2020-01-01'"
                titulo_periodo = "Todos los Gastos Registrados"
            else:
                titulo_periodo = "Gastos Operativos"
            
            # Filtros adicionales
            if tipo_gasto_id and tipo_gasto_id.isdigit():
                query_base += " AND id_tipo = %s"
                params.append(int(tipo_gasto_id))
            
            if subcategoria_filtro:
                query_base += " AND subcategoria = %s"
                params.append(subcategoria_filtro)
            
            if origen:
                query_base += " AND origen = %s"
                params.append(origen)
            
            if proveedor_id and proveedor_id.isdigit():
                query_base += " AND id_proveedor = %s"
                params.append(int(proveedor_id))
            
            # Orden
            query_base += " ORDER BY fecha DESC, monto DESC"
            
            cursor.execute(query_base, params)
            resultados = cursor.fetchall()
            
            # Calcular totales del período
            total_periodo = sum(float(r['monto'] or 0) for r in resultados)
            total_inventario_periodo = sum(float(r['monto'] or 0) for r in resultados if r.get('origen') == 'INVENTARIO')
            total_directo_periodo = sum(float(r['monto'] or 0) for r in resultados if r.get('origen') == 'GASTO_DIRECTO')
            conteo_gastos = len(resultados)
            
            # ========== 2. TOTALES ACUMULADOS HISTÓRICOS ==========
            query_totales = """
            SELECT 
                'total_compras' AS concepto,
                COALESCE(SUM(sub.monto_compra), 0) AS total
            FROM (
                SELECT
                    mi.ID_Movimiento,
                    GREATEST(0, COALESCE(SUM(dmi.Subtotal), 0) - COALESCE(mi.Descuento, 0)) AS monto_compra
                FROM movimientos_inventario mi
                LEFT JOIN detalle_movimientos_inventario dmi ON mi.ID_Movimiento = dmi.ID_Movimiento
                WHERE mi.Estado = 'Activa'
                  AND mi.ID_TipoMovimiento = 1
                  AND (mi.ID_Factura_venta IS NULL OR mi.ID_Factura_venta = '')
                  AND mi.ID_Empresa = %s
                GROUP BY mi.ID_Movimiento, mi.Descuento
            ) sub
            
            UNION ALL
            
            SELECT 
                'total_gastos' AS concepto,
                COALESCE(SUM(gg.Monto), 0) AS total
            FROM gastos_generales gg
            WHERE gg.Estado = 'Activo' AND gg.ID_Empresa = %s
            """
            cursor.execute(query_totales, [id_empresa, id_empresa])
            totales_acumulados = {row['concepto']: float(row['total'] or 0) for row in cursor.fetchall()}
            
            # ========== 3. LISTAS PARA FILTROS DESDE CATÁLOGOS ==========
            cursor.execute("""
                SELECT ID_Tipo_Gasto AS id_tipo, Nombre AS tipo_gasto
                FROM tipos_gasto
                WHERE ID_Empresa = %s AND Estado = 'Activo'
                ORDER BY Nombre
            """, [id_empresa])
            tipos_gasto_disponibles = cursor.fetchall()
            
            cursor.execute("""
                SELECT DISTINCT sg.Nombre AS subcategoria
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE tg.ID_Empresa = %s AND sg.Estado = 'Activo' AND sg.Nombre IS NOT NULL AND sg.Nombre != ''
                UNION
                SELECT DISTINCT cp.Descripcion AS subcategoria
                FROM categorias_producto cp
                WHERE cp.Descripcion IS NOT NULL AND cp.Descripcion != ''
                ORDER BY subcategoria
            """, [id_empresa])
            subcategorias_disponibles = [r['subcategoria'] for r in cursor.fetchall()]
            
            cursor.execute("""
                SELECT ID_Proveedor AS id_proveedor, Nombre AS proveedor
                FROM proveedores
                WHERE ID_Empresa = %s AND Estado = 'ACTIVO'
                ORDER BY Nombre
            """, [id_empresa])
            proveedores_lista = cursor.fetchall()
            
            años_disponibles = range(2020, ahora.year + 2)
            semanas_disponibles = range(1, 54)
            
            return render_template(
                'admin/gastos/gastos_operativos.html',
                # Filtros actuales
                filtro_periodo=filtro_periodo,
                fecha_especifica=fecha_especifica,
                fecha_inicio=fecha_inicio,
                fecha_fin=fecha_fin,
                semana_num=semana_num,
                anio_semana=anio_semana,
                mes_filtro=mes_filtro,
                anio_filtro=anio_filtro,
                tipo_gasto_id=tipo_gasto_id,
                subcategoria_filtro=subcategoria_filtro,
                origen=origen,
                proveedor_id=proveedor_id,
                # Datos principales
                resultados=resultados,
                total_periodo=total_periodo,
                total_inventario_periodo=total_inventario_periodo,
                total_directo_periodo=total_directo_periodo,
                conteo_gastos=conteo_gastos,
                titulo_periodo=titulo_periodo,
                totales_acumulados=totales_acumulados,
                # Listas para filtros
                tipos_gasto_disponibles=tipos_gasto_disponibles,
                subcategorias_disponibles=subcategorias_disponibles,
                proveedores_lista=proveedores_lista,
                años_disponibles=años_disponibles,
                semanas_disponibles=semanas_disponibles,
                titulo="Control de Gastos - Compras y Egresos Operativos"
            )
            
    except Exception:
        logger.exception("Error en gastos operativos")
        flash('Error al cargar los gastos operativos.', 'danger')
        return redirect(url_for('admin.admin_dashboard'))

# ==========================================
# REGISTRAR GASTO
# ==========================================

@admin_bp.route('/gastos/registrar', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("REGISTRO_GASTO")
def registrar_gasto():
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_Tipo_Gasto, Nombre 
                    FROM tipos_gasto 
                    WHERE Estado = 'Activo' AND ID_Empresa = %s
                    ORDER BY Nombre
                """, [id_empresa])
                tipos_gasto = cursor.fetchall()
                
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre 
                    FROM proveedores 
                    WHERE Estado = 'ACTIVO' AND ID_Empresa = %s
                    ORDER BY Nombre
                """, [id_empresa])
                proveedores = cursor.fetchall()
                
                cursor.execute("""
                    SELECT ID_Vehiculo, Placa, Marca, Modelo 
                    FROM vehiculos 
                    WHERE ID_Empresa = %s AND Estado != 'Inactivo'
                    ORDER BY Placa
                """, [id_empresa])
                vehiculos = cursor.fetchall()

            return render_template(
                'admin/gastos/registrar_gastos.html',
                tipos_gasto=tipos_gasto,
                proveedores=proveedores,
                vehiculos=vehiculos,
                hoy=datetime.now().strftime('%Y-%m-%d'),
                titulo="Registrar Nuevo Gasto Operativo"
            )

        # POST
        try:
            id_tipo_gasto = _parse_optional_int(request.form.get('id_tipo_gasto'))
            id_subcategoria = _parse_optional_int(request.form.get('id_subcategoria'))
            id_proveedor = _parse_optional_int(request.form.get('id_proveedor'))
            id_vehiculo = _parse_optional_int(request.form.get('id_vehiculo'))
        except ValueError:
            flash('Uno o más identificadores seleccionados no son válidos.', 'danger')
            return redirect(url_for('admin.registrar_gasto'))

        fecha = (request.form.get('fecha') or '').strip()
        monto_raw = (request.form.get('monto') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip()
        n_factura = (request.form.get('n_factura') or '').strip() or None
        metodo_pago = (request.form.get('metodo_pago') or 'EFECTIVO').strip().upper()

        if not id_tipo_gasto:
            flash('Debe seleccionar una categoría o tipo de gasto.', 'danger')
            return redirect(url_for('admin.registrar_gasto'))

        if not fecha:
            flash('Debe ingresar la fecha del egreso.', 'danger')
            return redirect(url_for('admin.registrar_gasto'))
        try:
            datetime.strptime(fecha, '%Y-%m-%d')
        except ValueError:
            flash('La fecha ingresada no tiene un formato válido (YYYY-MM-DD).', 'danger')
            return redirect(url_for('admin.registrar_gasto'))

        try:
            monto = Decimal(monto_raw)
            if monto <= Decimal('0'):
                raise ValueError()
        except (InvalidOperation, ValueError, TypeError):
            flash('Debe ingresar un monto válido y mayor a 0.', 'danger')
            return redirect(url_for('admin.registrar_gasto'))

        kilometraje = None
        tipo_mantenimiento = None
        taller = None
        if id_vehiculo is not None:
            try:
                kilometraje = _parse_kilometraje(request.form.get('kilometraje'))
            except ValueError:
                flash('El kilometraje debe ser un número válido mayor o igual a 0.', 'danger')
                return redirect(url_for('admin.registrar_gasto'))
            tipo_mantenimiento = (request.form.get('tipo_mantenimiento') or '').strip() or None
            taller = (request.form.get('taller') or '').strip() or None

        archivo_pendiente, comprobante_nombre, error_archivo = _preparar_comprobante(request.files)
        if error_archivo:
            flash(error_archivo, 'danger')
            return redirect(url_for('admin.registrar_gasto'))

        with get_db_cursor(commit=True) as cursor:
            tipo_nombre, error_entidad = _validar_entidades_gasto(
                cursor, id_empresa, id_tipo_gasto, id_subcategoria, id_proveedor, id_vehiculo
            )
            if error_entidad:
                flash(error_entidad, 'danger')
                return redirect(url_for('admin.registrar_gasto'))

            # Insertar gasto general
            cursor.execute("""
                INSERT INTO gastos_generales (
                    ID_Tipo_Gasto, ID_Subcategoria, Fecha, Monto, Descripcion,
                    N_Factura, ID_Proveedor, ID_Vehiculo, Metodo_Pago, 
                    Comprobante, ID_Empresa, Estado, Fecha_Registro, ID_Usuario_Registro
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'Activo', NOW(), %s)
            """, (
                id_tipo_gasto, id_subcategoria, fecha, float(monto), descripcion,
                n_factura, id_proveedor, id_vehiculo, metodo_pago,
                comprobante_nombre, id_empresa, id_usuario
            ))
            
            id_gasto = cursor.lastrowid
            
            # Si es gasto asociado a vehículo, registrar detalle adicional
            if id_vehiculo is not None:
                cursor.execute("""
                    INSERT INTO gastos_vehiculo_detalle (
                        ID_Gasto, ID_Vehiculo, Kilometraje, Tipo_Mantenimiento, Taller
                    ) VALUES (%s, %s, %s, %s, %s)
                """, (id_gasto, id_vehiculo, kilometraje, tipo_mantenimiento, taller))

            # Integrar egresos en efectivo con caja_movimientos en la misma transacción
            if metodo_pago == 'EFECTIVO':
                desc_caja = (
                    f"Gasto Operativo #{id_gasto} ({tipo_nombre}): {descripcion[:180]}"
                    if descripcion else f"Gasto Operativo #{id_gasto} ({tipo_nombre})"
                )
                cursor.execute("""
                    INSERT INTO caja_movimientos (
                        Fecha, Tipo_Movimiento, Descripcion, Monto,
                        Referencia_Documento, ID_Usuario, Estado
                    ) VALUES (NOW(), 'SALIDA', %s, %s, %s, %s, 'ACTIVO')
                """, (desc_caja, float(monto), f"GASTO-{id_gasto}", id_usuario))

        # Guardar comprobante en disco únicamente después de confirmar en BD
        if archivo_pendiente and comprobante_nombre:
            try:
                _guardar_comprobante_en_disco(archivo_pendiente, comprobante_nombre)
            except Exception:
                logger.exception("Error al guardar comprobante del gasto #%s en disco", id_gasto)
                flash('Gasto registrado, pero no se pudo almacenar el archivo de comprobante.', 'warning')
                return redirect(url_for('admin.admin_gastos_operativos'))

        flash(f'Gasto registrado exitosamente. Total: C$ {monto:,.2f}', 'success')
        return redirect(url_for('admin.admin_gastos_operativos'))
            
    except Exception:
        logger.exception("Error al registrar gasto")
        flash('Error al registrar el gasto operativo.', 'danger')
        return redirect(url_for('admin.admin_gastos_operativos'))

# ==========================================
# EDITAR GASTO
# ==========================================

@admin_bp.route('/gastos/editar/<int:id_gasto>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("EDITAR_GASTO")
def editar_gasto(id_gasto):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id

        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT 
                        gg.*,
                        tg.Nombre AS tipo_gasto_nombre,
                        sg.Nombre AS subcategoria_nombre
                    FROM gastos_generales gg
                    LEFT JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                    LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
                    WHERE gg.ID_Gasto = %s AND gg.ID_Empresa = %s
                """, [id_gasto, id_empresa])
                gasto = cursor.fetchone()
                
                if not gasto:
                    flash('Gasto no encontrado o no pertenece a su empresa.', 'danger')
                    return redirect(url_for('admin.admin_gastos_operativos'))
                
                if gasto.get('Estado') == 'Anulado':
                    flash('No se puede editar un gasto que ya ha sido anulado.', 'warning')
                    return redirect(url_for('admin.ver_gasto', id_gasto=id_gasto))
                
                cursor.execute("""
                    SELECT ID_Tipo_Gasto, Nombre 
                    FROM tipos_gasto 
                    WHERE Estado = 'Activo' AND ID_Empresa = %s
                    ORDER BY Nombre
                """, [id_empresa])
                tipos_gasto = cursor.fetchall()
                
                cursor.execute("""
                    SELECT sg.ID_Subcategoria, sg.Nombre 
                    FROM subcategorias_gasto sg
                    INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                    WHERE sg.ID_Tipo_Gasto = %s AND tg.ID_Empresa = %s AND sg.Estado = 'Activo'
                    ORDER BY sg.Nombre
                """, [gasto['ID_Tipo_Gasto'], id_empresa])
                subcategorias = cursor.fetchall()
                
                cursor.execute("""
                    SELECT ID_Proveedor, Nombre 
                    FROM proveedores 
                    WHERE Estado = 'ACTIVO' AND ID_Empresa = %s
                    ORDER BY Nombre
                """, [id_empresa])
                proveedores = cursor.fetchall()
                
                cursor.execute("""
                    SELECT ID_Vehiculo, Placa, Marca, Modelo 
                    FROM vehiculos 
                    WHERE ID_Empresa = %s AND Estado != 'Inactivo'
                    ORDER BY Placa
                """, [id_empresa])
                vehiculos = cursor.fetchall()
                
                cursor.execute("""
                    SELECT * FROM gastos_vehiculo_detalle WHERE ID_Gasto = %s
                """, [id_gasto])
                detalle_vehiculo = cursor.fetchone()

            return render_template(
                'admin/gastos/editar_gasto.html',
                gasto=gasto,
                tipos_gasto=tipos_gasto,
                subcategorias=subcategorias,
                proveedores=proveedores,
                vehiculos=vehiculos,
                detalle_vehiculo=detalle_vehiculo,
                titulo=f"Editar Gasto #{id_gasto}"
            )

        # POST
        try:
            id_tipo_gasto = _parse_optional_int(request.form.get('id_tipo_gasto'))
            id_subcategoria = _parse_optional_int(request.form.get('id_subcategoria'))
            id_proveedor = _parse_optional_int(request.form.get('id_proveedor'))
            id_vehiculo = _parse_optional_int(request.form.get('id_vehiculo'))
        except ValueError:
            flash('Uno o más identificadores seleccionados no son válidos.', 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

        fecha = (request.form.get('fecha') or '').strip()
        monto_raw = (request.form.get('monto') or '').strip()
        descripcion = (request.form.get('descripcion') or '').strip()
        n_factura = (request.form.get('n_factura') or '').strip() or None
        metodo_pago = (request.form.get('metodo_pago') or 'EFECTIVO').strip().upper()

        if not id_tipo_gasto:
            flash('Debe seleccionar un tipo de gasto.', 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

        if not fecha:
            flash('Debe ingresar la fecha del egreso.', 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))
        try:
            datetime.strptime(fecha, '%Y-%m-%d')
        except ValueError:
            flash('La fecha ingresada no tiene un formato válido (YYYY-MM-DD).', 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

        try:
            monto = Decimal(monto_raw)
            if monto <= Decimal('0'):
                raise ValueError()
        except (InvalidOperation, ValueError, TypeError):
            flash('Debe ingresar un monto válido y mayor a 0.', 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

        kilometraje = None
        tipo_mantenimiento = None
        taller = None
        if id_vehiculo is not None:
            try:
                kilometraje = _parse_kilometraje(request.form.get('kilometraje'))
            except ValueError:
                flash('El kilometraje debe ser un número válido mayor o igual a 0.', 'danger')
                return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))
            tipo_mantenimiento = (request.form.get('tipo_mantenimiento') or '').strip() or None
            taller = (request.form.get('taller') or '').strip() or None

        archivo_pendiente, nuevo_comprobante, error_archivo = _preparar_comprobante(request.files)
        if error_archivo:
            flash(error_archivo, 'danger')
            return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_Gasto, Estado, Comprobante, Metodo_Pago, Monto
                FROM gastos_generales
                WHERE ID_Gasto = %s AND ID_Empresa = %s
                FOR UPDATE
            """, [id_gasto, id_empresa])
            gasto = cursor.fetchone()

            if not gasto:
                flash('Gasto no encontrado o no pertenece a su empresa.', 'danger')
                return redirect(url_for('admin.admin_gastos_operativos'))

            if gasto.get('Estado') == 'Anulado':
                flash('No se puede editar un gasto que ya ha sido anulado.', 'warning')
                return redirect(url_for('admin.ver_gasto', id_gasto=id_gasto))

            tipo_nombre, error_entidad = _validar_entidades_gasto(
                cursor, id_empresa, id_tipo_gasto, id_subcategoria, id_proveedor, id_vehiculo
            )
            if error_entidad:
                flash(error_entidad, 'danger')
                return redirect(url_for('admin.editar_gasto', id_gasto=id_gasto))

            comprobante_final = nuevo_comprobante or gasto.get('Comprobante')

            cursor.execute("""
                UPDATE gastos_generales SET
                    ID_Tipo_Gasto = %s,
                    ID_Subcategoria = %s,
                    Fecha = %s,
                    Monto = %s,
                    Descripcion = %s,
                    N_Factura = %s,
                    ID_Proveedor = %s,
                    ID_Vehiculo = %s,
                    Metodo_Pago = %s,
                    Comprobante = %s
                WHERE ID_Gasto = %s AND ID_Empresa = %s
            """, (
                id_tipo_gasto, id_subcategoria, fecha, float(monto), descripcion,
                n_factura, id_proveedor, id_vehiculo, metodo_pago,
                comprobante_final, id_gasto, id_empresa
            ))

            cursor.execute("SELECT ID_Gasto FROM gastos_vehiculo_detalle WHERE ID_Gasto = %s", [id_gasto])
            detalle_vehiculo = cursor.fetchone()

            if id_vehiculo is not None:
                if detalle_vehiculo:
                    cursor.execute("""
                        UPDATE gastos_vehiculo_detalle SET
                            ID_Vehiculo = %s,
                            Kilometraje = %s,
                            Tipo_Mantenimiento = %s,
                            Taller = %s
                        WHERE ID_Gasto = %s
                    """, (id_vehiculo, kilometraje, tipo_mantenimiento, taller, id_gasto))
                else:
                    cursor.execute("""
                        INSERT INTO gastos_vehiculo_detalle (
                            ID_Gasto, ID_Vehiculo, Kilometraje, Tipo_Mantenimiento, Taller
                        ) VALUES (%s, %s, %s, %s, %s)
                    """, (id_gasto, id_vehiculo, kilometraje, tipo_mantenimiento, taller))
            elif detalle_vehiculo:
                cursor.execute("DELETE FROM gastos_vehiculo_detalle WHERE ID_Gasto = %s", [id_gasto])

            # Sincronizar movimiento de caja física asociado al gasto
            ref_doc = f"GASTO-{id_gasto}"
            cursor.execute("""
                SELECT ID_Movimiento
                FROM caja_movimientos
                WHERE Referencia_Documento = %s AND Estado = 'ACTIVO'
                FOR UPDATE
            """, (ref_doc,))
            caja_row = cursor.fetchone()

            desc_caja = (
                f"Gasto Operativo #{id_gasto} ({tipo_nombre}): {descripcion[:180]}"
                if descripcion else f"Gasto Operativo #{id_gasto} ({tipo_nombre})"
            )

            if metodo_pago == 'EFECTIVO':
                if caja_row:
                    cursor.execute("""
                        UPDATE caja_movimientos
                        SET Monto = %s, Descripcion = %s
                        WHERE ID_Movimiento = %s
                    """, (float(monto), desc_caja, caja_row['ID_Movimiento']))
                else:
                    cursor.execute("""
                        INSERT INTO caja_movimientos (
                            Fecha, Tipo_Movimiento, Descripcion, Monto,
                            Referencia_Documento, ID_Usuario, Estado
                        ) VALUES (NOW(), 'SALIDA', %s, %s, %s, %s, 'ACTIVO')
                    """, (desc_caja, float(monto), ref_doc, id_usuario))
            elif caja_row:
                cursor.execute("""
                    UPDATE caja_movimientos
                    SET Estado = 'ANULADO',
                        Fecha_Anulacion = NOW(),
                        ID_Usuario_Anula = %s,
                        Comentario_Ajuste = %s
                    WHERE ID_Movimiento = %s AND Estado = 'ACTIVO'
                """, (id_usuario, f"Cambio de método de pago en gasto #{id_gasto} a {metodo_pago}", caja_row['ID_Movimiento']))

        if archivo_pendiente and nuevo_comprobante:
            try:
                _guardar_comprobante_en_disco(archivo_pendiente, nuevo_comprobante)
            except Exception:
                logger.exception("Error al guardar nuevo comprobante del gasto #%s en disco", id_gasto)
                flash('Gasto actualizado, pero no se pudo almacenar el archivo de comprobante.', 'warning')
                return redirect(url_for('admin.ver_gasto', id_gasto=id_gasto))

        flash(f'Gasto #{id_gasto} actualizado exitosamente.', 'success')
        return redirect(url_for('admin.ver_gasto', id_gasto=id_gasto))
            
    except Exception:
        logger.exception("Error al editar gasto #%s", id_gasto)
        flash('Error al actualizar el gasto operativo.', 'danger')
        return redirect(url_for('admin.admin_gastos_operativos'))

# ==========================================
# AJAX: OBTENER SUBCATEGORÍAS
# ==========================================

@admin_bp.route('/gastos/get_subcategorias', methods=['GET'])
@admin_required
def get_subcategorias():
    try:
        id_empresa = get_empresa_id()
        id_tipo_gasto = request.args.get('id_tipo_gasto', type=int)
        if not id_tipo_gasto:
            return jsonify({'success': True, 'subcategorias': []})
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT sg.ID_Subcategoria, sg.Nombre 
                FROM subcategorias_gasto sg
                INNER JOIN tipos_gasto tg ON sg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                WHERE sg.ID_Tipo_Gasto = %s
                  AND tg.ID_Empresa = %s
                  AND sg.Estado = 'Activo'
                ORDER BY sg.Nombre
            """, [id_tipo_gasto, id_empresa])
            subcategorias = cursor.fetchall()
            
        return jsonify({'success': True, 'subcategorias': subcategorias})
        
    except Exception:
        logger.exception("Error al obtener subcategorías de gasto")
        return jsonify({'success': False, 'error': 'Error al obtener subcategorías.'}), 500

# ==========================================
# VER GASTO DETALLE
# ==========================================

@admin_bp.route('/gastos/ver/<int:id_gasto>', methods=['GET'])
@admin_required
def ver_gasto(id_gasto):
    try:
        id_empresa = get_empresa_id()
        
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT 
                    gg.*,
                    tg.Nombre AS tipo_gasto_nombre,
                    sg.Nombre AS subcategoria_nombre,
                    pr.Nombre AS proveedor_nombre,
                    v.Placa AS vehiculo_placa,
                    v.Marca AS vehiculo_marca,
                    v.Modelo AS vehiculo_modelo,
                    u.NombreUsuario AS usuario_registro_nombre
                FROM gastos_generales gg
                LEFT JOIN tipos_gasto tg ON gg.ID_Tipo_Gasto = tg.ID_Tipo_Gasto
                LEFT JOIN subcategorias_gasto sg ON gg.ID_Subcategoria = sg.ID_Subcategoria
                LEFT JOIN proveedores pr ON gg.ID_Proveedor = pr.ID_Proveedor
                LEFT JOIN vehiculos v ON gg.ID_Vehiculo = v.ID_Vehiculo
                LEFT JOIN usuarios u ON gg.ID_Usuario_Registro = u.ID_Usuario
                WHERE gg.ID_Gasto = %s AND gg.ID_Empresa = %s
            """, [id_gasto, id_empresa])
            gasto = cursor.fetchone()
            
            if not gasto:
                flash('Gasto no encontrado.', 'danger')
                return redirect(url_for('admin.admin_gastos_operativos'))
            
            # Obtener detalle de vehículo si aplica
            detalle_vehiculo = None
            if gasto['ID_Vehiculo']:
                cursor.execute("""
                    SELECT * FROM gastos_vehiculo_detalle WHERE ID_Gasto = %s
                """, [id_gasto])
                detalle_vehiculo = cursor.fetchone()
            
            return render_template(
                'admin/gastos/ver_gasto.html',
                gasto=gasto,
                detalle_vehiculo=detalle_vehiculo,
                titulo=f"Detalle del Gasto #{id_gasto}"
            )
            
    except Exception:
        logger.exception("Error al ver gasto #%s", id_gasto)
        flash('Error al consultar el detalle del gasto.', 'danger')
        return redirect(url_for('admin.admin_gastos_operativos'))

# ==========================================
# ANULAR GASTO
# ==========================================

@admin_bp.route('/gastos/anular/<int:id_gasto>', methods=['POST'])
@admin_required
@bitacora_decorator("ANULAR_GASTO")
def anular_gasto(id_gasto):
    try:
        id_empresa = get_empresa_id()
        id_usuario = current_user.id
        
        with get_db_cursor(commit=True) as cursor:
            # Validar que el gasto exista y no esté ya anulado
            cursor.execute("""
                SELECT ID_Gasto, Estado, Monto 
                FROM gastos_generales 
                WHERE ID_Gasto = %s AND ID_Empresa = %s
                FOR UPDATE
            """, [id_gasto, id_empresa])
            gasto = cursor.fetchone()
            
            if not gasto:
                flash('Gasto no encontrado.', 'danger')
                return redirect(url_for('admin.admin_gastos_operativos'))
            
            if gasto['Estado'] == 'Anulado':
                flash('Este gasto ya se encuentra anulado.', 'info')
                return redirect(url_for('admin.ver_gasto', id_gasto=id_gasto))
            
            # Actualizar estado a Anulado y registrar nota en Descripcion
            cursor.execute("""
                UPDATE gastos_generales 
                SET Estado = 'Anulado', 
                    Descripcion = CONCAT(IFNULL(Descripcion, ''), '\n[ANULADO por usuario ID ', %s, ' en ', NOW(), ']')
                WHERE ID_Gasto = %s AND ID_Empresa = %s
            """, [id_usuario, id_gasto, id_empresa])
            
            if cursor.rowcount > 0:
                # Anular también la salida de caja física asociada en la misma transacción
                cursor.execute("""
                    UPDATE caja_movimientos
                    SET Estado = 'ANULADO',
                        Fecha_Anulacion = NOW(),
                        ID_Usuario_Anula = %s,
                        Comentario_Ajuste = %s
                    WHERE Referencia_Documento = %s AND Estado = 'ACTIVO'
                """, [id_usuario, f"Anulación de gasto #{id_gasto}", f"GASTO-{id_gasto}"])
                flash(f'Gasto #{id_gasto} anulado correctamente.', 'success')
            else:
                flash('No se pudo anular el gasto.', 'danger')
                
    except Exception:
        logger.exception("Error al anular gasto #%s", id_gasto)
        flash('Error al anular el gasto.', 'danger')
    
    return redirect(url_for('admin.admin_gastos_operativos'))
