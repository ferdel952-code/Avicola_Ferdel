import csv
import io
import logging
import math
import os
import re
from datetime import datetime

from flask import make_response, render_template, redirect, url_for, request, flash, send_from_directory
from config.database import get_db_cursor
from auth.decorators import admin_required
from . import admin_bp
from .utils import get_empresa_id
from helpers.bitacora import registrar_bitacora
from helpers.backup_service import (
    generar_script_sql,
    ejecutar_backup_servidor,
    listar_backups_servidor,
    eliminar_backup_servidor,
    obtener_directorio_backups
)

logger = logging.getLogger(__name__)
MAX_BACKUP_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB


def _sanitizar_celda_csv(valor):
    """Previene CSV Formula Injection anteponiendo apóstrofe a prefijos peligrosos."""
    texto = '' if valor is None else str(valor)
    if texto and texto[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + texto
    return texto


def _es_nombre_backup_valido(filename):
    """Valida que el archivo pertenezca al formato oficial de backups del servidor."""
    base = os.path.basename(filename or '')
    return bool(base and base == filename and base.startswith('backup_ferdel_') and base.endswith('.sql'))


def _parsear_sentencias_sql(sql_content):
    """Parsea sentencias SQL preservando saltos de línea dentro de literales."""
    statements = []
    current_stmt = []
    for line in sql_content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('--') or (stripped.startswith('/*') and not stripped.startswith('/*!')):
            continue
        current_stmt.append(line)
        if stripped.endswith(';'):
            statements.append("\n".join(current_stmt))
            current_stmt = []
    if current_stmt:
        statements.append("\n".join(current_stmt))
    return statements


def _ejecutar_restauracion_sql(statements):
    """Ejecuta sentencias SQL restaurando siempre FOREIGN_KEY_CHECKS en finally."""
    exitosas = 0
    errores = 0
    with get_db_cursor(commit=True) as cursor:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0;")
        try:
            for stmt in statements:
                stmt_strip = stmt.strip()
                if not stmt_strip:
                    continue
                try:
                    cursor.execute(stmt_strip)
                    exitosas += 1
                except Exception as stmt_err:
                    errores += 1
                    logger.warning("Error al ejecutar sentencia de backup: %s | %.150s", stmt_err, stmt_strip)
        finally:
            try:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1;")
            except Exception:
                logger.exception("Error reactivando FOREIGN_KEY_CHECKS")
    return exitosas, errores


#============================
#=== MODULO HERRAMIENTAS ====
#============================
@admin_bp.route('/admin/bitacora')
@admin_required
def admin_bitacora():
    """Vista principal de la bitácora del sistema"""
    try:
        id_empresa = get_empresa_id()
        modulo = request.args.get('modulo')
        fecha_desde = request.args.get('fecha_desde')
        fecha_hasta = request.args.get('fecha_hasta')
        
        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT b.*, u.NombreUsuario 
                FROM bitacora b 
                LEFT JOIN usuarios u ON b.ID_Usuario = u.ID_Usuario 
                WHERE (u.ID_Empresa = %s OR b.ID_Usuario IS NULL)
            """
            params = [id_empresa]
            
            if modulo:
                query += " AND b.Modulo = %s"
                params.append(modulo)
                
            if fecha_desde:
                query += " AND b.Fecha >= %s"
                params.append(f"{fecha_desde} 00:00:00")
                
            if fecha_hasta:
                query += " AND b.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
                params.append(fecha_hasta)
            
            query += " ORDER BY b.Fecha DESC LIMIT 200"
            
            cursor.execute(query, params)
            registros = cursor.fetchall()
            
            cursor.execute("""
                SELECT DISTINCT b.Modulo
                FROM bitacora b
                LEFT JOIN usuarios u ON b.ID_Usuario = u.ID_Usuario
                WHERE b.Modulo IS NOT NULL
                  AND (u.ID_Empresa = %s OR b.ID_Usuario IS NULL)
                ORDER BY b.Modulo
            """, (id_empresa,))
            modulos = cursor.fetchall()
            
            return render_template('admin/bitacora.html', 
                                 registros=registros, 
                                 modulos=modulos)
            
    except Exception:
        logger.exception("Error al cargar bitácora")
        flash("Error al cargar bitácora.", "danger")
        return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/admin/bitacora/limpiar', methods=['POST'])
@admin_required
def limpiar_bitacora():
    """Política de protección de auditoría: no se permite eliminar registros de la bitácora"""
    registrar_bitacora(modulo="BITACORA", accion="INTENTO_BLOQUEADO_LIMPIAR_BITACORA (Protección de Auditoría Fiscal)")
    flash("Por políticas de auditoría y cumplimiento fiscal, los registros de la bitácora son inmutables y no pueden eliminarse. Puede exportarlos a CSV para respaldo externo.", "warning")
    return redirect(url_for('admin.admin_bitacora'))

@admin_bp.route('/admin/bitacora/exportar')
@admin_required
def exportar_bitacora():
    """Exportar bitácora a CSV con límite seguro y protección contra CSV Injection"""
    try:
        id_empresa = get_empresa_id()
        fecha_desde = request.args.get('fecha_desde')
        fecha_hasta = request.args.get('fecha_hasta')

        with get_db_cursor(commit=False) as cursor:
            query = """
                SELECT b.Fecha, u.NombreUsuario, b.Modulo, b.Accion, b.IP_Acceso
                FROM bitacora b 
                LEFT JOIN usuarios u ON b.ID_Usuario = u.ID_Usuario 
                WHERE (u.ID_Empresa = %s OR b.ID_Usuario IS NULL)
            """
            params = [id_empresa]
            if fecha_desde:
                query += " AND b.Fecha >= %s"
                params.append(f"{fecha_desde} 00:00:00")
            if fecha_hasta:
                query += " AND b.Fecha < DATE_ADD(%s, INTERVAL 1 DAY)"
                params.append(fecha_hasta)
            query += " ORDER BY b.Fecha DESC LIMIT 10000"

            cursor.execute(query, params)
            registros = cursor.fetchall()
            
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['Fecha', 'Usuario', 'Módulo', 'Acción', 'IP'])
        
        for registro in registros:
            fecha_val = registro['Fecha'].strftime('%Y-%m-%d %H:%M:%S') if registro.get('Fecha') else 'N/A'
            writer.writerow([
                fecha_val,
                _sanitizar_celda_csv(registro.get('NombreUsuario') or 'Sistema'),
                _sanitizar_celda_csv(registro.get('Modulo') or 'N/A'),
                _sanitizar_celda_csv(registro.get('Accion') or 'N/A'),
                _sanitizar_celda_csv(registro.get('IP_Acceso') or 'N/A')
            ])
        
        registrar_bitacora(modulo="BITACORA", accion="EXPORTAR_BITACORA_CSV")
        
        response = make_response(output.getvalue())
        response.headers["Content-Disposition"] = "attachment; filename=bitacora_sistema.csv"
        response.headers["Content-type"] = "text/csv; charset=utf-8"
        return response
            
    except Exception:
        logger.exception("Error al exportar bitácora")
        flash("Error al exportar bitácora.", "danger")
        return redirect(url_for('admin.admin_bitacora'))

@admin_bp.route('/admin/config/visibilidad', methods=['GET', 'POST'])
@admin_required
def config_visibilidad():
    """Configurar visibilidad de categorías y bodegas"""
    id_empresa = get_empresa_id()
    
    if request.method == 'POST':
        try:
            with get_db_cursor(commit=True) as cursor:
                cursor.execute("SELECT ID_Categoria FROM categorias_producto")
                todas_categorias = cursor.fetchall()
                
                cat_rows = []
                for cat in todas_categorias:
                    categoria_id = cat['ID_Categoria']
                    visible_comun = 1 if f"cat_{categoria_id}_Comun" in request.form else 0
                    visible_especial = 1 if f"cat_{categoria_id}_Especial" in request.form else 0
                    cat_rows.append(('Comun', categoria_id, visible_comun, visible_comun))
                    cat_rows.append(('Especial', categoria_id, visible_especial, visible_especial))
                if cat_rows:
                    cursor.executemany("""
                        INSERT INTO config_visibilidad_categorias 
                        (tipo_cliente, ID_Categoria, visible) 
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE visible = %s
                    """, cat_rows)

                cursor.execute(
                    "SELECT ID_Bodega FROM bodegas WHERE LOWER(Estado) = 'activa' AND ID_Empresa = %s",
                    (id_empresa,)
                )
                todas_bodegas = cursor.fetchall()
                
                bod_rows = []
                for bodega in todas_bodegas:
                    bodega_id = bodega['ID_Bodega']
                    visible_comun_bod = 1 if f"bod_{bodega_id}_Comun" in request.form else 0
                    visible_especial_bod = 1 if f"bod_{bodega_id}_Especial" in request.form else 0
                    bod_rows.append(('Comun', bodega_id, visible_comun_bod, visible_comun_bod))
                    bod_rows.append(('Especial', bodega_id, visible_especial_bod, visible_especial_bod))
                if bod_rows:
                    cursor.executemany("""
                        INSERT INTO config_visibilidad_bodegas 
                        (tipo_cliente, ID_Bodega, visible) 
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE visible = %s
                    """, bod_rows)
                
                flash('✅ Configuración guardada exitosamente', 'success')
                return redirect(url_for('admin.config_visibilidad'))
                
        except Exception:
            logger.exception("Error al guardar configuración de visibilidad")
            flash('❌ Error al guardar la configuración.', 'danger')
    
    # GET: Mostrar formulario
    with get_db_cursor(commit=False) as cursor:
        cursor.execute("""
            SELECT 
                c.ID_Categoria,
                c.Descripcion as nombre,
                COALESCE(cfg_comun.visible, 0) as comun_visible,
                COALESCE(cfg_especial.visible, 0) as especial_visible
            FROM categorias_producto c
            LEFT JOIN config_visibilidad_categorias cfg_comun 
                ON c.ID_Categoria = cfg_comun.ID_Categoria 
                AND cfg_comun.tipo_cliente = 'Comun'
            LEFT JOIN config_visibilidad_categorias cfg_especial 
                ON c.ID_Categoria = cfg_especial.ID_Categoria 
                AND cfg_especial.tipo_cliente = 'Especial'
            ORDER BY c.Descripcion
        """)
        categorias = cursor.fetchall()

        cursor.execute("""
            SELECT 
                b.ID_Bodega,
                b.Nombre as nombre,
                COALESCE(cfg_comun.visible, 0) as comun_visible,
                COALESCE(cfg_especial.visible, 0) as especial_visible
            FROM bodegas b
            LEFT JOIN config_visibilidad_bodegas cfg_comun 
                ON b.ID_Bodega = cfg_comun.ID_Bodega 
                AND cfg_comun.tipo_cliente = 'Comun'
            LEFT JOIN config_visibilidad_bodegas cfg_especial 
                ON b.ID_Bodega = cfg_especial.ID_Bodega 
                AND cfg_especial.tipo_cliente = 'Especial'
            WHERE LOWER(b.Estado) = 'activa'
              AND b.ID_Empresa = %s
            ORDER BY b.Nombre
        """, (id_empresa,))
        bodegas = cursor.fetchall()
    
    return render_template('admin/config/visibilidad.html', categorias=categorias, bodegas=bodegas)


#==================================
#=== MODULO CONFIGURACION GENERAL =
#==================================
@admin_bp.route('/admin/config/general', methods=['GET', 'POST'])
@admin_required
def config_general():
    """Vista y procesamiento de la configuración general del sistema"""
    if request.method == 'POST':
        try:
            llaves_config = [
                'empresa_nombre', 'empresa_ruc', 'empresa_direccion', 'empresa_telefono',
                'iva_porcentaje', 'ticket_reparto_firma',
                'smtp_host', 'smtp_port', 'smtp_user', 'smtp_password'
            ]
            valores_preparados = {}
            for llave in llaves_config:
                if llave == 'ticket_reparto_firma':
                    valores_preparados[llave] = '1' if request.form.get(llave) == '1' else '0'
                else:
                    valores_preparados[llave] = request.form.get(llave, '').strip()

            # Validar IVA ANTES de iniciar cualquier escritura en BD (evita commits parciales)
            try:
                iva_val = float(valores_preparados['iva_porcentaje'])
                if not math.isfinite(iva_val) or iva_val < 0 or iva_val > 100:
                    raise ValueError("IVA fuera de rango")
            except ValueError:
                flash("❌ El porcentaje del IVA debe ser un número válido entre 0 y 100.", "danger")
                return redirect(url_for('admin.config_general'))

            with get_db_cursor(commit=True) as cursor:
                for llave, valor in valores_preparados.items():
                    # No sobrescribir smtp_password si viene vacío (no se reenvía en GET por seguridad)
                    if llave == 'smtp_password' and not valor:
                        continue
                    cursor.execute("""
                        INSERT INTO config_sistema (llave, valor) 
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE valor = %s
                    """, (llave, valor, valor))
            
            registrar_bitacora(modulo="CONFIGURACION", accion="ACTUALIZAR_CONFIGURACION_GENERAL")
            flash("✅ Configuración guardada exitosamente.", "success")
            return redirect(url_for('admin.config_general'))
            
        except Exception:
            logger.exception("Error al guardar configuración general")
            flash("❌ Error al guardar la configuración.", "danger")
            return redirect(url_for('admin.config_general'))
            
    # GET: Obtener configuraciones actuales
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("SELECT llave, valor FROM config_sistema")
            rows = cursor.fetchall()
            config = {row['llave']: row['valor'] for row in rows}
            
            llaves_esperadas = [
                'empresa_nombre', 'empresa_ruc', 'empresa_direccion', 'empresa_telefono',
                'iva_porcentaje', 'ticket_reparto_firma',
                'smtp_host', 'smtp_port', 'smtp_user', 'smtp_password'
            ]
            for llave in llaves_esperadas:
                if llave not in config:
                    config[llave] = "1" if llave == 'ticket_reparto_firma' else ""
            # Nunca exponer la contraseña SMTP en texto plano en el HTML
            config['smtp_password_configurada'] = bool(config.get('smtp_password'))
            config['smtp_password'] = ''
                    
            return render_template('admin/config/general.html', config=config)
    except Exception:
        logger.exception("Error al cargar configuración general")
        flash("❌ Error al cargar configuración.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


#==================================
#=== MODULO RESPALDOS DE BD =======
#==================================
@admin_bp.route('/backup')
@admin_bp.route('/admin/backup')
@admin_required
def admin_backup():
    """Vista principal de la gestión de respaldos con copias automáticas y manuales"""
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("SELECT DATABASE() as db_name")
            db_name_res = cursor.fetchone()
            db_name = db_name_res['db_name'] if db_name_res else 'ferdel'
            
            cursor.execute("""
                SELECT SUM(data_length + index_length) / 1024 / 1024 AS size_mb 
                FROM information_schema.TABLES 
                WHERE table_schema = %s
            """, (db_name,))
            res_size = cursor.fetchone()
            size_mb = res_size['size_mb'] if res_size and res_size['size_mb'] else 0.0
            
            cursor.execute("""
                SELECT TABLE_NAME AS table_name, 
                       COALESCE(TABLE_ROWS, 0) AS table_rows, 
                       COALESCE((DATA_LENGTH + INDEX_LENGTH) / 1024, 0.0) AS size_kb 
                FROM information_schema.TABLES 
                WHERE table_schema = %s
                ORDER BY TABLE_NAME
            """, (db_name,))
            tablas_raw = cursor.fetchall()
            tablas = [{k.lower(): v for k, v in row.items()} for row in tablas_raw]

            cursor.execute("""
                SELECT llave, valor FROM config_sistema 
                WHERE llave IN ('ultimo_backup_automatico', 'backup_auto_habilitado', 'backup_auto_dias_retencion')
            """)
            cfg_rows = cursor.fetchall()
            cfg = {r['llave']: r['valor'] for r in cfg_rows}
            
            config_respaldo = {
                'ultimo_backup': cfg.get('ultimo_backup_automatico', 'Ninguno registrado'),
                'habilitado': cfg.get('backup_auto_habilitado', '1') == '1',
                'dias_retencion': cfg.get('backup_auto_dias_retencion', '15')
            }
            
            backups_guardados = listar_backups_servidor()
            
            return render_template('admin/herramientas/backup.html', 
                                 db_name=db_name, 
                                 size_mb=round(float(size_mb), 2), 
                                 tablas=tablas,
                                 config_respaldo=config_respaldo,
                                 backups_guardados=backups_guardados)
    except Exception:
        logger.exception("Error al cargar información de respaldos")
        flash("❌ Error al cargar información de respaldos.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/backup/generar', methods=['POST'])
@admin_bp.route('/admin/backup/generar', methods=['POST'])
@admin_required
def generar_backup():
    """Generar y descargar en el navegador un archivo .sql del respaldo de la base de datos"""
    try:
        sql_content = generar_script_sql()
        filename = f"backup_ferdel_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sql"
        response = make_response(sql_content)
        response.headers["Content-Disposition"] = f"attachment; filename={filename}"
        response.headers["Content-type"] = "application/sql"
        
        registrar_bitacora(modulo="RESPALDO", accion=f"GENERAR_BACKUP_DESCARGA: {filename}")
        return response
        
    except Exception:
        logger.exception("Error al generar respaldo")
        flash("❌ Error al generar respaldo.", "danger")
        return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/ejecutar-servidor', methods=['POST'])
@admin_bp.route('/admin/backup/ejecutar-servidor', methods=['POST'])
@admin_required
def backup_ejecutar_servidor():
    """Ejecutar respaldo inmediato y guardarlo en el servidor"""
    try:
        resultado = ejecutar_backup_servidor(es_automatico=False)
        if not resultado or not resultado.get('success'):
            flash(f"⚠️ {resultado.get('message', 'Ya hay un respaldo en curso. Intente nuevamente en unos segundos.') if isinstance(resultado, dict) else 'No se pudo completar el respaldo.'}", "warning")
        else:
            flash(f"✅ Copia de seguridad guardada con éxito en el servidor: {resultado['filename']} ({resultado['size_mb']} MB)", "success")
    except Exception:
        logger.exception("Error al generar respaldo en servidor")
        flash("❌ Error al generar respaldo en el servidor.", "danger")
    return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/descargar/<filename>')
@admin_bp.route('/admin/backup/descargar/<filename>')
@admin_required
def descargar_backup_servidor(filename):
    """Descargar un archivo de respaldo específico almacenado en el servidor"""
    try:
        if not _es_nombre_backup_valido(filename):
            flash("❌ Nombre de archivo de respaldo inválido.", "danger")
            return redirect(url_for('admin.admin_backup'))
        directorio = obtener_directorio_backups()
        return send_from_directory(directorio, filename, as_attachment=True)
    except Exception:
        logger.exception("Error al descargar respaldo %s", filename)
        flash("❌ No se pudo descargar el archivo.", "danger")
        return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/eliminar/<filename>', methods=['POST'])
@admin_bp.route('/admin/backup/eliminar/<filename>', methods=['POST'])
@admin_required
def eliminar_backup_archivo(filename):
    """Eliminar un archivo de respaldo guardado en el servidor"""
    try:
        if not _es_nombre_backup_valido(filename):
            flash("❌ Nombre de archivo de respaldo inválido.", "danger")
            return redirect(url_for('admin.admin_backup'))
        if eliminar_backup_servidor(filename):
            flash(f"🗑️ Archivo de respaldo '{filename}' eliminado correctamente.", "success")
        else:
            flash(f"⚠️ El archivo '{filename}' no fue encontrado.", "warning")
    except Exception:
        logger.exception("Error al eliminar respaldo %s", filename)
        flash("❌ Error al eliminar el respaldo.", "danger")
    return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/config', methods=['POST'])
@admin_bp.route('/admin/backup/config', methods=['POST'])
@admin_required
def guardar_config_backup():
    """Actualizar configuración de copias automáticas (habilitar/deshabilitar, días de retención)"""
    try:
        habilitado = '1' if 'backup_auto_habilitado' in request.form else '0'
        dias_retencion = request.form.get('backup_auto_dias_retencion', '15').strip()
        
        try:
            dias_val = int(dias_retencion)
            if dias_val < 1:
                dias_retencion = '15'
        except ValueError:
            dias_retencion = '15'

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                INSERT INTO config_sistema (llave, valor)
                VALUES ('backup_auto_habilitado', %s)
                ON DUPLICATE KEY UPDATE valor = %s
            """, (habilitado, habilitado))

            cursor.execute("""
                INSERT INTO config_sistema (llave, valor)
                VALUES ('backup_auto_dias_retencion', %s)
                ON DUPLICATE KEY UPDATE valor = %s
            """, (dias_retencion, dias_retencion))

        registrar_bitacora(
            modulo="RESPALDO", 
            accion=f"ACTUALIZAR_CONFIG_BACKUP: habilitado={habilitado}, retencion={dias_retencion}d"
        )
        flash("✅ Configuración de respaldo automático actualizada.", "success")
    except Exception:
        logger.exception("Error al guardar configuración de backup")
        flash("❌ Error al guardar configuración.", "danger")
    return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/restaurar-servidor/<filename>', methods=['POST'])
@admin_bp.route('/admin/backup/restaurar-servidor/<filename>', methods=['POST'])
@admin_required
def restaurar_backup_servidor(filename):
    """Restaurar la base de datos directamente desde un archivo guardado en el servidor"""
    try:
        if not _es_nombre_backup_valido(filename):
            flash("❌ Nombre de archivo de respaldo inválido.", "danger")
            return redirect(url_for('admin.admin_backup'))

        directorio = obtener_directorio_backups()
        filepath = os.path.join(directorio, os.path.basename(filename))
        
        if not os.path.exists(filepath):
            flash("❌ Archivo de respaldo no encontrado en el servidor.", "danger")
            return redirect(url_for('admin.admin_backup'))
            
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            sql_content = f.read()

        statements = _parsear_sentencias_sql(sql_content)
        exitosas, errores = _ejecutar_restauracion_sql(statements)

        registrar_bitacora(
            modulo="RESPALDO",
            accion=f"RESTAURAR_BACKUP_SERVIDOR: {filename} ({exitosas} sentencias, {errores} errores)"
        )

        if errores == 0:
            flash(f"✅ Base de datos restaurada con éxito desde '{filename}'. ({exitosas} sentencias ejecutadas)", "success")
        else:
            flash(f"⚠️ Base de datos restaurada con advertencias ({exitosas} exitosas, {errores} fallidas).", "warning")

    except Exception:
        logger.exception("Error al restaurar respaldo del servidor %s", filename)
        flash("❌ Error al restaurar respaldo.", "danger")

    return redirect(url_for('admin.admin_backup'))


@admin_bp.route('/backup/restaurar', methods=['POST'])
@admin_bp.route('/admin/backup/restaurar', methods=['POST'])
@admin_required
def restaurar_backup():
    """Restaurar base de datos desde un archivo .sql subido con validaciones de seguridad"""
    try:
        file = request.files.get('backup_file')
        if not file or not (file.filename or '').lower().endswith('.sql'):
            flash("❌ Por favor seleccione un archivo .sql válido", "danger")
            return redirect(url_for('admin.admin_backup'))

        raw_bytes = file.read(MAX_BACKUP_UPLOAD_BYTES + 1)
        if len(raw_bytes) > MAX_BACKUP_UPLOAD_BYTES:
            flash("❌ El archivo excede el tamaño máximo permitido (50 MB).", "danger")
            return redirect(url_for('admin.admin_backup'))

        sql_content = raw_bytes.decode('utf-8', errors='ignore')
        statements = _parsear_sentencias_sql(sql_content)

        # Proteger auditoría fiscal e impedir comandos privilegiados arbitrarios
        patron_bloqueado = re.compile(
            r'\b(DROP\s+DATABASE|CREATE\s+USER|GRANT\s+|REVOKE\s+|INTO\s+OUTFILE|LOAD_FILE|TRUNCATE\s+(?:TABLE\s+)?`?bitacora`?|DELETE\s+FROM\s+`?bitacora`?)\b',
            re.IGNORECASE
        )
        for stmt in statements:
            if patron_bloqueado.search(stmt):
                flash("❌ El archivo SQL contiene sentencias restringidas por política de seguridad/auditoría.", "danger")
                return redirect(url_for('admin.admin_backup'))

        exitosas, errores = _ejecutar_restauracion_sql(statements)
        registrar_bitacora(modulo="RESPALDO", accion=f"RESTAURAR_BACKUP: {exitosas} sentencias ejecutadas, {errores} errores")

        if errores == 0:
            flash(f"✅ Base de datos restaurada con éxito. Se ejecutaron {exitosas} sentencias sin errores.", "success")
        else:
            flash(f"⚠️ Base de datos restaurada con advertencias. {exitosas} exitosas, {errores} fallidas. Revisa los logs para más detalles.", "warning")
                
    except Exception:
        logger.exception("Error al restaurar base de datos")
        flash("❌ Error al restaurar base de datos.", "danger")
        
    return redirect(url_for('admin.admin_backup'))

