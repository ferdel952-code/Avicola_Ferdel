"""
Archivo principal de la aplicación Flask
Inicializa la app, configura middleware, y registra blueprints
"""
import os
import time
import sys
import datetime

# Importar configuraciones primero para aplicar el parche global de zona horaria (Nicaragua UTC-6)
import config.settings


# Configurar encoding a UTF-8 para evitar errores de codificación con emojis en Windows
if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from flask import Flask, jsonify, request, render_template, g
from flask_cors import CORS
from flask_session import Session
from werkzeug.middleware.proxy_fix import ProxyFix
import os
import logging
from logging.handlers import RotatingFileHandler

# Importar configuraciones
from config.settings import SECRET_KEY, SESSION_CONFIG, CORS_CONFIG, RENDER_ENV, RAILWAY_ENV, ENABLE_INAPP_SCHEDULER, print_db_config
from config.database import init_pool, close_db, DatabasePoolExhaustedError, DatabaseConnectionError

# Importar autenticación
from auth import setup_login_manager

# Importar helpers
from helpers.formatters import apply_filters

# Importar blueprints
from routes import auth_bp, main_bp, admin_bp, vendedor_bp, bodega_bp



def create_app():
    """Factory function para crear la aplicación Flask"""
    
    # ===== INICIALIZAR APLICACIÓN =====
    app = Flask(__name__)
    
    # ===== CONFIGURACIÓN FLASK =====
    app.secret_key = SECRET_KEY
    app.config['CORS_HEADERS'] = CORS_CONFIG['CORS_HEADERS']
    app.config['TEMPLATES_AUTO_RELOAD'] = SESSION_CONFIG['TEMPLATES_AUTO_RELOAD']
    app.config['SESSION_PERMANENT'] = SESSION_CONFIG['PERMANENT']
    app.config['SESSION_TYPE'] = SESSION_CONFIG['TYPE']
    app.config['PERMANENT_SESSION_LIFETIME'] = SESSION_CONFIG['PERMANENT_LIFETIME']
    
    app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 31536000
    
    # ===== EXTENSIONES =====
    CORS(app)
    if app.config['SESSION_TYPE'] is not None:
        Session(app)
    
    # Resolver la IP real del cliente detrás de proxies inversos (como Railway/Render)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)
    
    # Optimización de entrega de estáticos con WhiteNoise (compresión y caché persistente)
    try:
        from whitenoise import WhiteNoise
        static_folder = os.path.join(app.root_path, 'static')
        app.wsgi_app = WhiteNoise(app.wsgi_app, root=static_folder, prefix='static/', max_age=31536000)
    except Exception:
        pass
    
    # ===== AUTENTICACIÓN =====
    setup_login_manager(app)
    
    # ===== FILTROS JINJA2 =====
    apply_filters(app)

    # ===== CONTEXT PROCESSOR: BADGES Y POLÍTICA DE PRECIOS BODEGA =====
    @app.context_processor
    def inject_bodega_context():
        from flask_login import current_user
        from flask import session
        from config.database import get_db_cursor

        badges = {'cargas_pendientes': 0, 'pedidos_pendientes': 0}
        rol = getattr(current_user, 'rol', '') if current_user.is_authenticated else ''
        puede_ver_precios_bodega = (rol == 'Administrador')

        if current_user.is_authenticated and rol == 'Bodega':
            # Evitar consulta en rutas estáticas o API JSON
            path = request.path or ''
            if not path.startswith('/static/') and '/api/' not in path:
                try:
                    id_empresa = session.get('id_empresa', 1)
                    with get_db_cursor(commit=False) as cursor:
                        cursor.execute("""
                            SELECT
                                (SELECT COUNT(*)
                                 FROM cargas_pendientes_recepcion cp
                                 LEFT JOIN proveedores pr ON cp.ID_Proveedor = pr.ID_Proveedor
                                 LEFT JOIN movimientos_inventario mi ON cp.ID_Movimiento = mi.ID_Movimiento
                                 WHERE cp.Estado = 'PENDIENTE'
                                   AND (pr.ID_Empresa = %s OR mi.ID_Empresa = %s)) AS cargas_pendientes,
                                (SELECT COUNT(*)
                                 FROM pedidos p
                                 WHERE p.Estado IN ('Pendiente', 'Aprobado')
                                   AND p.ID_Empresa = %s) AS pedidos_pendientes
                        """, (id_empresa, id_empresa, id_empresa))
                        row = cursor.fetchone()
                        if row:
                            badges['cargas_pendientes'] = int(row.get('cargas_pendientes') or 0)
                            badges['pedidos_pendientes'] = int(row.get('pedidos_pendientes') or 0)
                except Exception:
                    pass

        return {
            'bodega_badges': badges,
            'puede_ver_precios_bodega': puede_ver_precios_bodega,
        }
    
    # ===== BASE DE DATOS =====
    # Inicializar pool de conexiones
    init_pool()
    print_db_config()
    
    # Cerrar conexión al terminar cada request
    app.teardown_appcontext(close_db)
    
    # ===== REGISTRAR BLUEPRINTS =====
    app.register_blueprint(auth_bp)      # /auth
    app.register_blueprint(main_bp)      # /
    app.register_blueprint(admin_bp)     # /admin
    app.register_blueprint(vendedor_bp)  # /vendedor
    app.register_blueprint(bodega_bp)    # /bodega
    
    # ===== CONFIGURAR LOGGING ROTATIVO =====
    if not os.path.exists('logs'):
        os.makedirs('logs')
    
    file_handler = RotatingFileHandler('logs/app.log', maxBytes=10240000, backupCount=5, encoding='utf-8')
    file_handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
    ))
    file_handler.setLevel(logging.INFO)
    app.logger.addHandler(file_handler)
    logging.getLogger('werkzeug').addHandler(file_handler)
    app.logger.info('Ferdel Startup')

    # ===== OBSERVABILIDAD Y MÉTRICAS DE RESPUESTA =====
    @app.before_request
    def _start_request_timer():
        g._req_start_time = time.perf_counter()

    @app.after_request
    def _log_request_metrics(response):
        if hasattr(g, '_req_start_time'):
            duracion = time.perf_counter() - g._req_start_time
            response.headers['X-Response-Time'] = f"{duracion * 1000:.2f}ms"
            # Registrar solicitudes lentas (> 800ms)
            if duracion > 0.8 and not request.path.startswith('/static/'):
                app.logger.warning(
                    f"⚠️ LENTITUD: {request.method} {request.path} tomó {duracion * 1000:.1f}ms (Status: {response.status_code})"
                )
        return response

    # ===== CONTROL DE ERRORES GLOBAL =====
    @app.errorhandler(DatabasePoolExhaustedError)
    def pool_exhausted_error(error):
        app.logger.error(f"503 Pool agotado: {error}")
        accept = request.headers.get('Accept', '')
        if request.path.startswith('/api/') or \
           request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
           ('application/json' in accept and 'text/html' not in accept):
            return jsonify({
                'status': 'error',
                'message': 'El servicio se encuentra temporalmente ocupado. Por favor intente en unos segundos.'
            }), 503
        return render_template('errors/500.html'), 503

    @app.errorhandler(401)
    def unauthorized_error(error):
        app.logger.warning(f"401 No Autorizado: {request.path}")
        accept = request.headers.get('Accept', '')
        if request.path.startswith('/api/') or \
           request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
           ('application/json' in accept and 'text/html' not in accept):
            return jsonify({
                'status': 'error', 
                'message': 'Sesión expirada. Inicie sesión nuevamente.',
                'redirect': '/auth/login'
            }), 401
        
        from flask import redirect, url_for, flash
        flash("Tu sesión ha expirado o necesitas iniciar sesión para acceder.", "warning")
        return redirect(url_for('auth.login'))

    @app.errorhandler(404)
    def not_found_error(error):
        app.logger.warning(f"404 No Encontrado: {request.path}")
        accept = request.headers.get('Accept', '')
        if request.path.startswith('/api/') or \
           request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
           ('application/json' in accept and 'text/html' not in accept):
            return jsonify({'status': 'error', 'message': 'Recurso no encontrado'}), 404
        return render_template('errors/404.html'), 404

    @app.errorhandler(500)
    def internal_error(error):
        app.logger.error(f"500 Error Interno del Servidor: {error}", exc_info=True)
        db = getattr(g, 'db', None)
        if db is not None:
            try:
                db.rollback()
            except Exception as rollback_err:
                app.logger.error(f"Error al hacer rollback tras error 500: {rollback_err}")
                
        accept = request.headers.get('Accept', '')
        if request.path.startswith('/api/') or \
           request.headers.get('X-Requested-With') == 'XMLHttpRequest' or \
           ('application/json' in accept and 'text/html' not in accept):
            return jsonify({'status': 'error', 'message': 'Error interno del servidor'}), 500
        return render_template('errors/500.html'), 500
    
    # ===== MENSAJES DE INICIALIZACIÓN =====
    from datetime import datetime
    print("📋 Configuración de aplicación:")
    print(f"   Hora local del servidor: {datetime.now()}")
    print(f"   Secret Key: {'✅ Configurado' if SECRET_KEY else '❌ No configurado'}")
    print(f"   CORS: ✅ Habilitado")
    print(f"   Autenticación: ✅ Flask-Login configurado")
    # ===== PROGRAMADOR DE RESPALDOS AUTOMÁTICOS (24 HORAS) =====
    try:
        from helpers.backup_service import iniciar_scheduler_backup
        iniciar_scheduler_backup(app)
        print("   Respaldo automático: ✅ Scheduler activo (cada 24 horas)")
    except Exception as sched_err:
        print(f"   Respaldo automático: ⚠️ No se pudo iniciar el scheduler ({sched_err})")

    print("✅ Aplicación inicializada correctamente")
    
    return app

# ===== INSTANCIA GLOBAL PARA GUNICORN (PRODUCCIÓN) =====
app = create_app()

if __name__ == '__main__':
    app.run(debug=False, host='0.0.0.0', port=5000, threaded=True)