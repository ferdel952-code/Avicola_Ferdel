"""
Configuración específica de base de datos
"""
import os
import sys

# Configurar encoding a UTF-8 para evitar errores de codificación con emojis en Windows
if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

import warnings
import collections.abc
import time
import threading
import logging
from mysql.connector import Error, pooling
import mysql.connector
import contextlib
from flask import g, has_app_context

# ===== INICIO - MODIFICACIONES PARA PYTHON 3.13 Y RENDER =====
# Solución para Python 3.13
if not hasattr(collections, 'Iterable'):
    collections.Iterable = collections.abc.Iterable

# Suprimir warnings de deprecación
warnings.filterwarnings('ignore', category=DeprecationWarning)
# ===== FIN DE MODIFICACIONES =====

from .settings import DB_CONFIG, DB_POOL_TIMEOUT, DB_AUTO_MIGRATE, DB_CHECK_VIEWS, RENDER_ENV, RAILWAY_ENV

logger = logging.getLogger(__name__)

# Excepciones personalizadas para el pool
class DatabasePoolExhaustedError(Exception):
    """Excepción lanzada cuando el pool de conexiones MySQL está saturado y se agotó el tiempo de espera"""
    pass

class DatabaseConnectionError(Exception):
    """Excepción lanzada cuando MySQL no está disponible o falla la conexión de red"""
    pass

# Variables globales para el pool
connection_pool = None
pool_lock = threading.Lock()
_tablas_verificadas = False


def init_pool():
    """Inicializar el pool con reintentos automáticos y soporte para Gunicorn multi-worker"""
    global connection_pool, _tablas_verificadas
    max_retries = 3
    
    for attempt in range(max_retries):
        try:
            with pool_lock:
                connection_pool = mysql.connector.pooling.MySQLConnectionPool(**DB_CONFIG)
            logger.info("✅ Conexión a la base de datos establecida correctamente en el pool.")
            
            # Solo verificar tablas si no se han verificado o si DB_AUTO_MIGRATE está activado
            if not _tablas_verificadas:
                crear_tablas_sistema()
                _tablas_verificadas = True
            return True
        except Error as e:
            logger.warning(f"❌ Intento {attempt + 1} fallado al inicializar pool MySQL: {e}")
            if attempt < max_retries - 1:
                time.sleep(1.5 * (attempt + 1))  # Espera incremental
    return False


def crear_tablas_sistema():
    """Crear tablas de configuración del sistema si no existen (optimizado para arranque rápido)"""
    conn = None
    cursor = None
    try:
        conn = _obtener_nueva_conexion(timeout=10.0)
        cursor = conn.cursor(dictionary=True)
        
        # Crear tabla config_sistema si no existe
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS config_sistema (
                llave VARCHAR(100) PRIMARY KEY,
                valor TEXT,
                descripcion VARCHAR(255),
                fecha_actualizacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
        """)
        
        # Verificar si ya existen configuraciones para evitar consultas innecesarias en cada arranque
        cursor.execute("SELECT COUNT(*) AS total FROM config_sistema")
        conteo = cursor.fetchone()
        
        if not conteo or conteo['total'] == 0:
            valores_defecto = [
                ("empresa_nombre", "FERDEL", "Nombre de la empresa para reportes y comprobantes"),
                ("empresa_ruc", "J0310000000000", "RUC/Identificación fiscal de la empresa"),
                ("empresa_direccion", "Managua, Nicaragua", "Dirección física de la empresa"),
                ("empresa_telefono", "+505 8888-8888", "Teléfono de contacto general"),
                ("iva_porcentaje", "15.0", "Porcentaje de impuesto al valor agregado (IVA)"),
                ("smtp_host", "smtp.gmail.com", "Servidor de correo SMTP"),
                ("smtp_port", "587", "Puerto del servidor SMTP (587 para TLS)"),
                ("smtp_user", "", "Usuario/Correo del servidor SMTP"),
                ("smtp_password", "", "Contraseña de aplicación o del servidor SMTP"),
                ("ultimo_backup_automatico", "", "Fecha y hora del último respaldo generado en el servidor"),
                ("backup_auto_habilitado", "1", "Habilitar respaldo automático diario cada 24 horas (1=Sí, 0=No)"),
                ("backup_auto_dias_retencion", "15", "Días de retención para copias de seguridad automáticas")
            ]
            for llave, valor, desc in valores_defecto:
                cursor.execute("""
                    INSERT IGNORE INTO config_sistema (llave, valor, descripcion) 
                    VALUES (%s, %s, %s)
                """, (llave, valor, desc))
            
        # Asegurar columnas de Descuento en arranque (nunca ejecutar ALTER TABLE en medio de requests HTTP)
        for tabla_desc in ('facturacion', 'movimientos_inventario', 'facturacion_ruta'):
            try:
                cursor.execute(f"SHOW COLUMNS FROM `{tabla_desc}` LIKE 'Descuento'")
                if not cursor.fetchone():
                    cursor.execute(f"ALTER TABLE `{tabla_desc}` ADD COLUMN Descuento DECIMAL(12,2) NOT NULL DEFAULT 0.00")
            except Exception as e_col:
                logger.warning(f"Nota al verificar columna Descuento en {tabla_desc}: {e_col}")

        # Asegurar estado 'Cargada' en asignacion_vendedores.Estado (rutas pre-cargadas en espera del vendedor)
        try:
            cursor.execute("SHOW COLUMNS FROM `asignacion_vendedores` LIKE 'Estado'")
            col_estado_av = cursor.fetchone()
            if col_estado_av and 'cargada' not in str(col_estado_av.get('Type') or '').lower():
                cursor.execute("""
                    ALTER TABLE `asignacion_vendedores`
                    MODIFY COLUMN `Estado` ENUM('Cargada','Activa','Finalizada','Suspendida') DEFAULT 'Activa'
                """)
                logger.info("Columna asignacion_vendedores.Estado actualizada con estado 'Cargada'.")
        except Exception as e_av_estado:
            logger.warning(f"Nota al verificar estado Cargada en asignacion_vendedores: {e_av_estado}")

        # Asegurar tablas de pre-carga por ruta sin vendedor asignado (cargas_ruta_pendientes)
        try:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cargas_ruta_pendientes (
                    ID_Carga_Ruta INT NOT NULL AUTO_INCREMENT,
                    ID_Ruta INT NOT NULL,
                    ID_Empresa INT NOT NULL,
                    Fecha_Carga DATE NOT NULL,
                    Observacion VARCHAR(500) DEFAULT NULL,
                    ID_Usuario_Creacion INT NOT NULL,
                    Documentos_Salida VARCHAR(120) DEFAULT NULL,
                    Total_Productos DECIMAL(12,2) NOT NULL DEFAULT 0.00,
                    Total_Items INT NOT NULL DEFAULT 0,
                    Total_Subtotal DECIMAL(12,2) NOT NULL DEFAULT 0.00,
                    Estado ENUM('PENDIENTE','APLICADA','ANULADA') NOT NULL DEFAULT 'PENDIENTE',
                    ID_Asignacion_Aplicada INT DEFAULT NULL,
                    ID_Usuario_Aplica INT DEFAULT NULL,
                    Fecha_Aplicacion DATETIME DEFAULT NULL,
                    Fecha_Creacion DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (ID_Carga_Ruta),
                    KEY idx_crp_ruta_estado (ID_Ruta, ID_Empresa, Estado),
                    KEY idx_crp_asig (ID_Asignacion_Aplicada)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cargas_ruta_pendientes_detalle (
                    ID_Detalle INT NOT NULL AUTO_INCREMENT,
                    ID_Carga_Ruta INT NOT NULL,
                    ID_Producto INT NOT NULL,
                    Cantidad DECIMAL(12,2) NOT NULL,
                    Precio_Unitario DECIMAL(12,2) NOT NULL DEFAULT 0.00,
                    Subtotal DECIMAL(12,2) NOT NULL DEFAULT 0.00,
                    ID_Movimiento_Origen INT DEFAULT NULL,
                    PRIMARY KEY (ID_Detalle),
                    KEY idx_crpd_carga (ID_Carga_Ruta),
                    KEY idx_crpd_producto (ID_Producto),
                    KEY idx_crpd_mov_origen (ID_Movimiento_Origen)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
            """)
        except Exception as e_crp:
            logger.warning(f"Nota al verificar tablas cargas_ruta_pendientes: {e_crp}")

        # Asegurar tabla maestra cruces_cuentas y columnas de trazabilidad/anulación lógica
        try:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cruces_cuentas (
                    ID_Cruce INT NOT NULL AUTO_INCREMENT,
                    ID_Empresa INT NOT NULL,
                    ID_Cliente INT NOT NULL,
                    ID_Proveedor INT NOT NULL,
                    Monto_Total DECIMAL(12,2) NOT NULL DEFAULT 0.00,
                    Origen VARCHAR(40) NOT NULL DEFAULT 'MANUAL',
                    ID_Origen INT DEFAULT NULL,
                    Observacion TEXT,
                    Fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    ID_Usuario_Creacion INT DEFAULT NULL,
                    Estado ENUM('Activo', 'Anulado') NOT NULL DEFAULT 'Activo',
                    Fecha_Anulacion DATETIME DEFAULT NULL,
                    ID_Usuario_Anula INT DEFAULT NULL,
                    Motivo_Anulacion VARCHAR(500) DEFAULT NULL,
                    PRIMARY KEY (ID_Cruce),
                    KEY idx_cruce_empresa_estado (ID_Empresa, Estado),
                    KEY idx_cruce_cliente_prov (ID_Cliente, ID_Proveedor),
                    KEY idx_cruce_origen (Origen, ID_Origen)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
            """)
        except Exception as e_cruce_tbl:
            logger.warning(f"Nota al verificar tabla cruces_cuentas: {e_cruce_tbl}")

        columnas_trazabilidad = {
            'pagos_cuentaspagar': [
                ('Estado', "ENUM('Activo','Anulado') NOT NULL DEFAULT 'Activo'"),
                ('ID_Cruce', 'INT DEFAULT NULL'),
                ('Fecha_Anulacion', 'DATETIME DEFAULT NULL'),
                ('ID_Usuario_Anula', 'INT DEFAULT NULL'),
                ('Motivo_Anulacion', 'VARCHAR(500) DEFAULT NULL'),
            ],
            'abonos_proveedores_detalle': [
                ('Estado', "ENUM('Activo','Anulado') NOT NULL DEFAULT 'Activo'"),
                ('ID_Cruce', 'INT DEFAULT NULL'),
                ('Fecha_Anulacion', 'DATETIME DEFAULT NULL'),
                ('ID_Usuario_Anula', 'INT DEFAULT NULL'),
                ('Motivo_Anulacion', 'VARCHAR(500) DEFAULT NULL'),
                ('Referencia_Caja', 'VARCHAR(120) DEFAULT NULL'),
            ],
            'pagos_cuentascobrar': [
                ('Estado', "ENUM('Activo','Anulado') NOT NULL DEFAULT 'Activo'"),
                ('ID_Cruce', 'INT DEFAULT NULL'),
                ('Fecha_Anulacion', 'DATETIME DEFAULT NULL'),
                ('ID_Usuario_Anula', 'INT DEFAULT NULL'),
                ('Motivo_Anulacion', 'VARCHAR(500) DEFAULT NULL'),
            ],
            'abonos_general': [
                ('Estado', "ENUM('Activo','Anulado') NOT NULL DEFAULT 'Activo'"),
                ('ID_Cruce', 'INT DEFAULT NULL'),
                ('Fecha_Anulacion', 'DATETIME DEFAULT NULL'),
                ('ID_Usuario_Anula', 'INT DEFAULT NULL'),
                ('Motivo_Anulacion', 'VARCHAR(500) DEFAULT NULL'),
            ],
            'abonos_detalle': [
                ('Estado', "ENUM('Activo','Anulado') NOT NULL DEFAULT 'Activo'"),
                ('Fecha_Anulacion', 'DATETIME DEFAULT NULL'),
                ('ID_Usuario_Anula', 'INT DEFAULT NULL'),
                ('Motivo_Anulacion', 'VARCHAR(500) DEFAULT NULL'),
                ('Referencia_Lote', 'VARCHAR(100) DEFAULT NULL'),
            ],
        }
        for tabla_traza, cols_def in columnas_trazabilidad.items():
            try:
                cursor.execute(f"SHOW COLUMNS FROM `{tabla_traza}`")
                existentes = {row['Field'] for row in (cursor.fetchall() or [])}
                for col_name, col_sql in cols_def:
                    if col_name not in existentes:
                        cursor.execute(f"ALTER TABLE `{tabla_traza}` ADD COLUMN `{col_name}` {col_sql}")
            except Exception as e_traza:
                logger.warning(f"Nota al verificar columnas de trazabilidad en {tabla_traza}: {e_traza}")

        # Asegurar existencia y SQL SECURITY INVOKER de la vista pagos_cxc requerida por el módulo de facturación
        try:
            cursor.execute("""
                CREATE OR REPLACE SQL SECURITY INVOKER VIEW pagos_cxc AS
                SELECT 
                    pc.ID_Pago,
                    pc.ID_Movimiento,
                    cxc.ID_Factura,
                    cxc.ID_Cliente,
                    pc.Fecha AS Fecha_Pago,
                    pc.Fecha,
                    pc.Monto,
                    COALESCE(mp.Nombre, 'Efectivo') AS Metodo_Pago,
                    pc.ID_MetodoPago,
                    pc.Comentarios,
                    pc.Detalles_Metodo,
                    pc.ID_Usuario_Creacion
                FROM pagos_cuentascobrar pc
                INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
                LEFT JOIN metodos_pago mp ON pc.ID_MetodoPago = mp.ID_MetodoPago
                WHERE COALESCE(pc.Estado, 'Activo') = 'Activo';
            """)
        except Exception as e_view:
            logger.warning(f"Nota al verificar vista pagos_cxc: {e_view}")

        # Solo inspeccionar INFORMATION_SCHEMA.VIEWS si está explícitamente activado (evita demora en cada worker)
        if DB_CHECK_VIEWS:
            try:
                cursor.execute("""
                    SELECT TABLE_NAME, VIEW_DEFINITION
                    FROM INFORMATION_SCHEMA.VIEWS
                    WHERE TABLE_SCHEMA = DATABASE()
                      AND SECURITY_TYPE = 'DEFINER'
                """)
                vistas_definer = cursor.fetchall() or []
                for v_info in vistas_definer:
                    v_name = v_info.get('TABLE_NAME')
                    v_def = v_info.get('VIEW_DEFINITION')
                    if v_name and v_def:
                        try:
                            cursor.execute(f"SELECT 1 FROM `{v_name}` LIMIT 1")
                            cursor.fetchall()
                        except Exception as err_v:
                            if '1449' in str(err_v):
                                try:
                                    cursor.execute(f"CREATE OR REPLACE SQL SECURITY INVOKER VIEW `{v_name}` AS {v_def}")
                                    logger.info(f"Vista `{v_name}` reparada automáticamente con SQL SECURITY INVOKER.")
                                except Exception as err_fix:
                                    logger.warning(f"No se pudo reparar automáticamente la vista `{v_name}`: {err_fix}")
            except Exception as e_views_check:
                logger.warning(f"Nota al verificar definers de vistas: {e_views_check}")

        conn.commit()
        logger.info("⚙️ Tablas de sistema y vistas verificadas correctamente.")
    except Exception as e:
        logger.warning(f"⚠️ Error al inicializar tablas de sistema: {e}")
    finally:
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _obtener_nueva_conexion(timeout=None):
    """
    Obtiene una conexión administrada exclusivamente desde el pool.
    Bajo alta concurrencia o saturación temporal, espera hasta 'timeout' segundos
    liberando la CPU con intervalos cortos.
    Distingue entre saturación de pool, error de servidor y conexión rota.
    Previene la creación de conexiones directas descontroladas que saturan MySQL.
    """
    global connection_pool
    if timeout is None:
        timeout = DB_POOL_TIMEOUT

    # Inicializar pool bajo demanda si aún no existe
    if connection_pool is None:
        with pool_lock:
            if connection_pool is None:
                if not init_pool():
                    raise DatabaseConnectionError("No se pudo inicializar el pool de conexiones MySQL.")

    start_time = time.monotonic()
    attempts = 0

    while True:
        attempts += 1
        try:
            conn = connection_pool.get_connection()
            # Verificar que la conexión obtenida del pool esté realmente viva
            if not conn.is_connected():
                try:
                    if hasattr(conn, '_cnx') and hasattr(conn._cnx, 'reconnect'):
                        conn._cnx.reconnect(attempts=2, delay=0.2)
                except Exception:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    # Continuar para obtener otra conexión viva del pool
                    continue
            
            # Asegurar zona horaria local de Nicaragua (UTC-6) en la sesión MySQL
            try:
                cursor_tz = conn.cursor()
                cursor_tz.execute("SET time_zone = '-06:00'")
                cursor_tz.close()
            except Exception as e_tz:
                logger.debug(f"Aviso al configurar time_zone en sesión MySQL: {e_tz}")

            return conn
            
        except pooling.PoolError as pe:
            # Pool temporalmente agotado: esperar y reintentar controladamente
            elapsed = time.monotonic() - start_time
            if elapsed >= timeout:
                logger.critical(
                    f"🚨 POOL AGOTADO: Se superó el tiempo máximo de espera ({timeout}s). "
                    f"Pool size: {DB_CONFIG.get('pool_size')}. Solicitudes concurrentes elevadas."
                )
                raise DatabasePoolExhaustedError(
                    f"El servidor de base de datos está temporalmente saturado ({timeout}s de espera). "
                    "Por favor intente nuevamente en unos instantes."
                ) from pe
            time.sleep(0.05)

        except Error as e:
            # Error de red o reconexión en pool
            elapsed = time.monotonic() - start_time
            if elapsed >= timeout:
                logger.error(f"❌ Error de conexión al obtener del pool tras {elapsed:.1f}s: {e}")
                raise DatabaseConnectionError(f"Error de comunicación con MySQL: {e}") from e
            time.sleep(0.1)


def get_db(force_new=False):
    """Obtener conexión de la base de datos para el contexto actual de Flask o proceso"""
    if has_app_context():
        if force_new or 'db' not in g or g.db is None:
            g.db = _obtener_nueva_conexion()
            g._db_verified = True
        return g.db
    else:
        return _obtener_nueva_conexion()


def close_db(exception=None):
    """Cerrar y devolver la conexión al pool al terminar cada request de Flask"""
    if has_app_context():
        db = g.pop('db', None)
        g.pop('_db_verified', None)
        if db is not None:
            if exception is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            try:
                db.close()
            except Exception:
                pass


@contextlib.contextmanager
def get_db_cursor(commit=True):
    """
    Context manager optimizado para operaciones de base de datos.
    - Valida que la conexión esté activa y se recupera limpiamente ante caídas por inactividad.
    - Solo ejecuta commit si se solicita explícitamente (commit=True).
    - Cierra cursores y conexiones garantizando retorno al pool.
    """
    en_app_context = has_app_context()
    db = get_db()
    if db is None:
        raise DatabaseConnectionError("No se pudo obtener una conexión válida a la base de datos.")

    # Verificar si la conexión sigue viva tras inactividad
    if not en_app_context or not getattr(g, '_db_verified', False):
        try:
            if not db.is_connected():
                if hasattr(db, '_cnx') and hasattr(db._cnx, 'reconnect'):
                    db._cnx.reconnect(attempts=2, delay=0.2)
                else:
                    if en_app_context:
                        try:
                            db.close()
                        except Exception:
                            pass
                        db = get_db(force_new=True)
        except Exception:
            # Si el socket expiró por inactividad, pedir una nueva conexión limpia
            if en_app_context:
                try:
                    db.close()
                except Exception:
                    pass
                db = get_db(force_new=True)

        if en_app_context:
            g._db_verified = True

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        yield cursor

        if commit:
            db.commit()

    except Exception as e:
        if commit:
            try:
                db.rollback()
            except Exception:
                pass
        raise e

    finally:
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        if not en_app_context and db:
            try:
                db.close()
            except Exception:
                pass


def test_connection():
    """Probar la conexión a la base de datos"""
    conn = None
    try:
        conn = get_db()
        if conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.fetchone()
            cursor.close()
            print("✅ Conexión a BD exitosa")
            return True
        else:
            print("❌ No se pudo establecer conexión a la BD")
            return False
    except Error as e:
        print(f"❌ Error al probar conexión a la BD: {e}")
        return False
    finally:
        if conn and not has_app_context():
            try:
                conn.close()
            except Exception:
                pass


def diagnose_db():
    """Diagnóstico completo de la base de datos"""
    print("\n=== DIAGNÓSTICO DE BASE DE DATOS ===")
    
    # Verificar variables de entorno
    print(f"📋 Variables de entorno:")
    print(f"   DB_USER: {os.environ.get('DB_USER')}")
    print(f"   DB_NAME: {os.environ.get('DB_NAME')}")
    print(f"   DB_HOST: {os.environ.get('DB_HOST')}")
    print(f"   DB_SSL_DISABLED: {os.environ.get('DB_SSL_DISABLED')}")
    print(f"   DB_SSL_CA: {os.environ.get('DB_SSL_CA')}")
    print(f"   RENDER: {RENDER_ENV}")
    print(f"   RAILWAY: {RAILWAY_ENV}")
    
    # 1. Verificar conexión
    conn = get_db()
    if not conn:
        print("❌ No se pudo conectar a la BD")
        return False
    
    try:
        # Crear cursor con dictionary=True para obtener resultados como diccionarios
        cursor = conn.cursor(buffered=True, dictionary=True)
        
        # 2. Verificar base de datos
        cursor.execute("SELECT DATABASE() as current_db")
        current_db = cursor.fetchone()['current_db']
        print(f"📊 Base de datos actual: {current_db}")
        
        # 3. Verificar tablas
        cursor.execute("SHOW TABLES")
        tables = cursor.fetchall()
        table_names = [list(table.values())[0] for table in tables] if tables else []
        print(f"📊 Tablas encontradas: {table_names}")
        
        # 4. Verificar tabla usuarios específicamente
        if 'usuarios' in table_names:
            cursor.execute("DESCRIBE usuarios")
            columns = cursor.fetchall()
            print("📋 Estructura de tabla usuarios:")
            for col in columns:
                print(f"   - {col['Field']}: {col['Type']}")
                
            # 5. Verificar datos en usuarios
            cursor.execute("SELECT COUNT(*) as count FROM usuarios")
            count_result = cursor.fetchone()
            user_count = count_result['count'] if count_result else 0
            print(f"👥 usuarios en sistema: {user_count}")
            
            # 6. Mostrar algunos usuarios de ejemplo
            if user_count > 0:
                cursor.execute("SELECT ID_Usuario, NombreUsuario, Estado, Contraseña FROM usuarios LIMIT 5")
                sample_users = cursor.fetchall()
                print("👤 Ejemplo de usuarios:")
                for user in sample_users:
                    print(f"   - {user['ID_Usuario']}: {user['NombreUsuario']} ({user['Estado']})")
                    print(f"     Contraseña: {user['Contraseña'][:20]}...")  # Mostrar solo parte
        else:
            print("❌ Tabla 'usuarios' no encontrada")
        
        # 7. Verificar tabla roles
        if 'roles' in table_names:
            cursor.execute("SELECT * FROM roles")
            roles = cursor.fetchall()
            print("🎭 roles disponibles:")
            for role in roles:
                print(f"   - {role['ID_Rol']}: {role['Nombre_Rol']}")
        
        cursor.close()
        return True
        
    except Error as e:
        print(f"❌ Error en diagnóstico: {e}")
        return False
    finally:
        if conn:
            conn.close()