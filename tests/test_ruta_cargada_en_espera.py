"""
Pruebas unitarias para el flujo de Ruta en Estado 'Cargada' (en espera de inicio):
- Pre-carga desde bodega (modo nueva_cargada) crea asignación en estado 'Cargada' sin activar vehículo
- Carga adicional a asignación existente en estado 'Cargada' mantiene estado 'Cargada'
- Bloqueo de asignación duplicada si el vendedor ya tiene una ruta 'Cargada' o 'Activa'
- Bloqueo de inicio de jornada vacía ('nuevo') si el vendedor ya tiene una ruta 'Cargada'
- Transición 'Cargada' -> 'Activa' desde Dashboard y desde Mis Rutas (con Fecha_Asignacion = CURDATE() y vehículo 'En Ruta')
- Bloqueo de eliminación de asignación 'Cargada' con stock cargado en inventario_ruta
"""
import contextlib
import inspect
import json
import os
import sys
import unittest
from unittest.mock import patch

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from flask import Flask
from flask_login import LoginManager, UserMixin

import routes.bodega as bodega_mod
import routes.vendedor.dashboard as vend_dash_mod
import routes.admin.ventas.rutas as admin_rutas_mod
from routes.vendedor.utils import obtener_asignacion_activa
from helpers.cargas_ruta_pendientes import (
    aplicar_cargas_pendientes_a_asignacion,
    anular_carga_pendiente_por_movimiento,
)


class DummyUser(UserMixin):
    def __init__(self, user_id, role='Administrador', nombre='Tester'):
        self.id = user_id
        self.role = role
        self.rol = role
        self.Nombre_Rol = role
        self.NombreUsuario = nombre
        self.username = nombre
        self.id_empresa = 1


class FakeCursor:
    """Cursor simulado secuencial para probar SQL sin tocar BD real."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []
        self._lastrowid = 100
        self.rowcount = 1
        self._current = None

    @property
    def lastrowid(self):
        return self._lastrowid

    def execute(self, sql, params=None):
        self.executed.append((sql.strip(), params))
        sql_up = sql.strip().upper()
        if sql_up.startswith('INSERT'):
            self._lastrowid += 1
            self._current = None
        elif sql_up.startswith('SELECT') or sql_up.startswith('SHOW'):
            self._current = self.responses.pop(0) if self.responses else None
        else:
            self._current = None

    def fetchone(self):
        if isinstance(self._current, list):
            return self._current[0] if self._current else None
        return self._current

    def fetchall(self):
        if self._current is None:
            return []
        if isinstance(self._current, list):
            return self._current
        return [self._current]


def _make_cursor_cm(fake_cursor):
    @contextlib.contextmanager
    def _cm(commit=False):
        yield fake_cursor
    return _cm


def _build_test_app():
    app = Flask(__name__)
    app.secret_key = 'test-secret-key'
    app.config['TESTING'] = True
    login_manager = LoginManager(app)

    @login_manager.user_loader
    def load_user(uid):
        return DummyUser(int(uid))

    app.register_blueprint(bodega_mod.bodega_bp, url_prefix='/bodega')
    from routes.vendedor import vendedor_bp
    from routes.admin import admin_bp
    app.register_blueprint(vendedor_bp)
    app.register_blueprint(admin_bp)
    return app


class TestRutaCargadaEnEspera(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _build_test_app()

    def test_obtener_asignacion_activa_filtra_solo_activa(self):
        cur = FakeCursor([None])
        res = obtener_asignacion_activa(cur, id_usuario=7)
        self.assertIsNone(res)
        sql, params = cur.executed[0]
        self.assertIn("av.Estado = 'Activa'", sql)
        self.assertNotIn('Cargada', sql)
        self.assertEqual(params, (7,))

    def test_bodega_precarga_nueva_ruta_en_estado_cargada(self):
        cur = FakeCursor([
            # 1. Validar vendedor activo
            {'ID_Usuario': 7, 'NombreUsuario': 'Carlos'},
            # 2. Verificar duplicado Activa/Cargada -> None
            None,
            # 3. Validar ruta activa
            {'ID_Ruta': 3, 'Nombre_Ruta': 'Ruta Norte'},
            # 4. Validar vehículo disponible
            {'ID_Vehiculo': 2, 'Estado': 'Disponible'},
            # 5. Validar productos activos
            [{'ID_Producto': 10, 'Descripcion': 'Huevo Mediano', 'Precio_Ruta': 150.0, 'COD_Producto': 'HM-1'}],
            # 6. Stock en bodegas
            [{'ID_Producto': 10, 'ID_Bodega': 1, 'Stock': 50.0}],
        ])

        bodeguero = DummyUser(2, role='Bodega', nombre='Bodega1')
        with self.app.test_request_context(
            '/bodega/bodega/movimientos/carga-ruta/procesar',
            method='POST',
            data={
                'fecha': '2026-12-25',
                'modo_destino': 'nueva_cargada',
                'id_usuario_vendedor': '7',
                'id_ruta': '3',
                'id_vehiculo': '2',
                'observacion': 'Carga para mañana',
                'productos': json.dumps([{'id_producto': 10, 'cantidad': 12}]),
            },
        ):
            with patch.object(bodega_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch.object(bodega_mod, '_obtener_ultimos_costos_batch', return_value={10: bodega_mod.Decimal('120')}), \
                 patch('routes.bodega.current_user', bodeguero), \
                 patch('helpers.bitacora.registrar_bitacora', lambda *a, **kw: None):
                from flask import session
                session['id_empresa'] = 1
                session['user_role'] = 'Bodega'
                resp = inspect.unwrap(bodega_mod.bodega_procesar_carga_ruta)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        # Debe insertar asignación en estado 'Cargada' (no 'Activa')
        inserts_asig = [(s, p) for s, p in cur.executed if 'INSERT INTO asignacion_vendedores' in s]
        self.assertEqual(len(inserts_asig), 1)
        self.assertIn("'Cargada'", inserts_asig[0][0])
        self.assertIn('NULL, NULL', inserts_asig[0][0])
        # No debe marcar el vehículo como 'En Ruta' todavía
        self.assertFalse(any("UPDATE vehiculos" in s for s in sqls))
        # Sí debe insertar en inventario_ruta y descontar inventario_bodega
        self.assertTrue(any('INSERT INTO inventario_ruta' in s for s in sqls))
        self.assertTrue(any('UPDATE inventario_bodega' in s for s in sqls))

    def test_bodega_bloquea_duplicado_si_vendedor_ya_tiene_cargada(self):
        cur = FakeCursor([
            # 1. Validar vendedor activo
            {'ID_Usuario': 7, 'NombreUsuario': 'Carlos'},
            # 2. Ya tiene asignación en estado Cargada
            {'ID_Asignacion': 44, 'Estado': 'Cargada'},
        ])
        bodeguero = DummyUser(2, role='Bodega', nombre='Bodega1')
        with self.app.test_request_context(
            '/bodega/bodega/movimientos/carga-ruta/procesar',
            method='POST',
            data={
                'fecha': '2026-12-25',
                'modo_destino': 'nueva_cargada',
                'id_usuario_vendedor': '7',
                'id_ruta': '3',
                'productos': json.dumps([{'id_producto': 10, 'cantidad': 5}]),
            },
        ):
            with patch.object(bodega_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch('routes.bodega.current_user', bodeguero):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(bodega_mod.bodega_procesar_carga_ruta)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertFalse(any('INSERT INTO asignacion_vendedores' in s for s in sqls))
        self.assertFalse(any('INSERT INTO inventario_ruta' in s for s in sqls))

    def test_bodega_carga_adicional_a_asignacion_cargada_mantiene_estado(self):
        cur = FakeCursor([
            # 1. Validar asignación existente (Cargada)
            {'ID_Asignacion': 44, 'ID_Usuario': 7, 'Estado': 'Cargada', 'NombreUsuario': 'Carlos', 'Nombre_Ruta': 'Ruta Norte'},
            # 2. Productos
            [{'ID_Producto': 10, 'Descripcion': 'Huevo Mediano', 'Precio_Ruta': 150.0, 'COD_Producto': 'HM-1'}],
            # 3. Stock bodega
            [{'ID_Producto': 10, 'ID_Bodega': 1, 'Stock': 30.0}],
        ])

        bodeguero = DummyUser(2, role='Bodega', nombre='Bodega1')
        with self.app.test_request_context(
            '/bodega/bodega/movimientos/carga-ruta/procesar',
            method='POST',
            data={
                'fecha': '2026-12-25',
                'modo_destino': 'asignacion',
                'id_asignacion': '44',
                'productos': json.dumps([{'id_producto': 10, 'cantidad': 5}]),
            },
        ):
            with patch.object(bodega_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch.object(bodega_mod, '_obtener_ultimos_costos_batch', return_value={10: bodega_mod.Decimal('120')}), \
                 patch('routes.bodega.current_user', bodeguero), \
                 patch('helpers.bitacora.registrar_bitacora', lambda *a, **kw: None):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(bodega_mod.bodega_procesar_carga_ruta)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertFalse(any('INSERT INTO asignacion_vendedores' in s for s in sqls))
        self.assertFalse(any('UPDATE asignacion_vendedores' in s for s in sqls))
        inv_inserts = [(s, p) for s, p in cur.executed if 'INSERT INTO inventario_ruta' in s]
        self.assertEqual(len(inv_inserts), 1)
        self.assertEqual(inv_inserts[0][1][0], 44)

    def test_vendedor_no_puede_crear_jornada_nueva_si_tiene_cargada(self):
        cur = FakeCursor([
            # Existe una ruta en estado Cargada
            {'ID_Asignacion': 44},
        ])
        vendedor = DummyUser(7, role='Vendedor', nombre='Carlos')
        with self.app.test_request_context(
            '/vendedor/ruta/iniciar_jornada',
            method='POST',
            data={'id_asignacion': 'nuevo', 'id_vehiculo': '2'},
        ):
            with patch.object(vend_dash_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch('routes.vendedor.dashboard.current_user', vendedor):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(vend_dash_mod.iniciar_jornada_dashboard)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertFalse(any('INSERT INTO asignacion_vendedores' in s for s in sqls))

    def test_bodega_precarga_solo_a_ruta_sin_vendedor(self):
        cur = FakeCursor([
            # 1. Validar ruta de la empresa (incluso si está Inactiva en catálogo o sin vendedor)
            {'ID_Ruta': 2, 'Nombre_Ruta': 'Ruta Managua', 'Estado': 'Inactiva'},
            # 2. Productos activos
            [{'ID_Producto': 10, 'Descripcion': 'Huevo Mediano', 'Precio_Ruta': 150.0, 'COD_Producto': 'HM-1'}],
            # 3. Stock bodega
            [{'ID_Producto': 10, 'ID_Bodega': 1, 'Stock': 40.0}],
        ])
        bodeguero = DummyUser(2, role='Bodega', nombre='Bodega1')
        with self.app.test_request_context(
            '/bodega/bodega/movimientos/carga-ruta/procesar',
            method='POST',
            data={
                'fecha': '2026-12-29',
                'modo_destino': 'ruta_pendiente',
                'id_ruta_pendiente': '2',
                'observacion': 'Pre-carga sin vendedor',
                'productos': json.dumps([{'id_producto': 10, 'cantidad': 15}]),
            },
        ):
            with patch.object(bodega_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch.object(bodega_mod, '_obtener_ultimos_costos_batch', return_value={10: bodega_mod.Decimal('120')}), \
                 patch('routes.bodega.current_user', bodeguero):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(bodega_mod.bodega_procesar_carga_ruta)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertTrue(any('INSERT INTO cargas_ruta_pendientes' in s for s in sqls))
        self.assertTrue(any('INSERT INTO cargas_ruta_pendientes_detalle' in s for s in sqls))
        self.assertTrue(any('UPDATE inventario_bodega' in s for s in sqls))
        # No debe crear asignación ni tocar inventario_ruta hasta que un vendedor inicie
        self.assertFalse(any('INSERT INTO asignacion_vendedores' in s for s in sqls))
        self.assertFalse(any('INSERT INTO inventario_ruta' in s for s in sqls))

    def test_herencia_automatica_multiples_precargas_al_iniciar_asignacion(self):
        cur = FakeCursor([
            # 1. Dos pre-cargas PENDIENTE acumuladas para Ruta 2
            [
                {'ID_Carga_Ruta': 5, 'ID_Usuario_Creacion': 2, 'Documentos_Salida': 'TS-501', 'Total_Productos': 10, 'Total_Items': 1, 'Total_Subtotal': 1500},
                {'ID_Carga_Ruta': 6, 'ID_Usuario_Creacion': 2, 'Documentos_Salida': 'TS-502', 'Total_Productos': 8, 'Total_Items': 1, 'Total_Subtotal': 1200},
            ],
            # 2. Detalles de carga #5
            [{'ID_Producto': 10, 'Cantidad': 10, 'Precio_Unitario': 150, 'Subtotal': 1500, 'ID_Movimiento_Origen': 501}],
            # 3. Detalles de carga #6
            [{'ID_Producto': 11, 'Cantidad': 8, 'Precio_Unitario': 150, 'Subtotal': 1200, 'ID_Movimiento_Origen': 502}],
        ])
        res = aplicar_cargas_pendientes_a_asignacion(cur, id_asignacion=88, id_ruta=2, id_usuario_aplica=7, id_empresa=1)
        self.assertEqual(res['cargas_aplicadas'], 2)
        self.assertEqual(res['total_items'], 2)
        self.assertAlmostEqual(res['total_unidades'], 18.0)

        sqls = [s for s, _ in cur.executed]
        self.assertEqual(sum(1 for s in sqls if 'INSERT INTO movimientos_ruta_cabecera' in s), 2)
        self.assertEqual(sum(1 for s in sqls if 'INSERT INTO inventario_ruta' in s), 2)
        self.assertEqual(sum(1 for s in sqls if "SET Estado = 'APLICADA'" in s), 2)

    def test_vendedor_inicia_jornada_nueva_y_hereda_precarga_pendiente(self):
        cur = FakeCursor([
            # 1. No tiene asignación Cargada
            None,
            # 2. Última asignación pasada en Ruta 2
            {'ID_Ruta': 2, 'ID_Vehiculo': 1},
            # 3. Sin asignación Activa actual
            None,
            # 4. Vehículo disponible
            {'Estado': 'Disponible'},
            # 5. Pre-carga pendiente en Ruta 2
            [{'ID_Carga_Ruta': 9, 'ID_Usuario_Creacion': 2, 'Documentos_Salida': 'TS-700', 'Total_Productos': 20, 'Total_Items': 1, 'Total_Subtotal': 3000}],
            # 6. Detalle de la pre-carga #9
            [{'ID_Producto': 10, 'Cantidad': 20, 'Precio_Unitario': 150, 'Subtotal': 3000, 'ID_Movimiento_Origen': 700}],
        ])
        vendedor = DummyUser(7, role='Vendedor', nombre='Carlos')
        with self.app.test_request_context(
            '/vendedor/ruta/iniciar_jornada',
            method='POST',
            data={'id_asignacion': 'nuevo', 'id_vehiculo': '1'},
        ):
            with patch.object(vend_dash_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch('routes.vendedor.dashboard.current_user', vendedor):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(vend_dash_mod.iniciar_jornada_dashboard)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertTrue(any('INSERT INTO asignacion_vendedores' in s for s in sqls))
        self.assertTrue(any('INSERT INTO inventario_ruta' in s for s in sqls))
        self.assertTrue(any("SET Estado = 'APLICADA'" in s for s in sqls))

    def test_admin_crea_asignacion_activa_y_hereda_precarga_pendiente(self):
        cur = FakeCursor([
            # 1. Vendedor válido
            {'ID_Usuario': 7},
            # 2. Ruta activa válida
            {'ID_Ruta': 2},
            # 3. Sin asignación Activa/Cargada previa
            None,
            # 4. Pre-carga pendiente en Ruta 2
            [{'ID_Carga_Ruta': 12, 'ID_Usuario_Creacion': 2, 'Documentos_Salida': 'TS-810', 'Total_Productos': 6, 'Total_Items': 1, 'Total_Subtotal': 900}],
            # 5. Detalle de pre-carga #12
            [{'ID_Producto': 10, 'Cantidad': 6, 'Precio_Unitario': 150, 'Subtotal': 900, 'ID_Movimiento_Origen': 810}],
        ])
        admin = DummyUser(1, role='Administrador', nombre='Admin')
        with self.app.test_request_context(
            '/admin/catalogos/rutas/asignacion/crear',
            method='POST',
            data={
                'id_usuario': '7',
                'id_ruta': '2',
                'id_vehiculo': '',
                'fecha_asignacion': '2026-12-29',
                'estado_inicial': 'Activa',
            },
        ):
            with patch.object(admin_rutas_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch.object(admin_rutas_mod, 'get_empresa_id', return_value=1), \
                 patch('routes.admin.ventas.rutas.current_user', admin):
                resp = inspect.unwrap(admin_rutas_mod.crear_asignacion_ruta)()
                self.assertEqual(resp.status_code, 302)

        sqls = [s for s, _ in cur.executed]
        self.assertTrue(any('INSERT INTO asignacion_vendedores' in s for s in sqls))
        self.assertTrue(any('INSERT INTO inventario_ruta' in s for s in sqls))
        self.assertTrue(any("SET Estado = 'APLICADA'" in s for s in sqls))

    def test_anular_ts_en_bodega_cancela_precarga_pendiente(self):
        cur = FakeCursor([
            # 1. Pre-carga asociada al TS #700
            [{'ID_Carga_Ruta': 9}],
            # 2. Tras eliminar sus líneas, quedan 0 unidades
            {'items_restantes': 0, 'unidades_restantes': 0, 'subtotal_restante': 0},
        ])
        anuladas = anular_carga_pendiente_por_movimiento(cur, id_movimiento_bodega=700, id_empresa=1, motivo='Error de digitación')
        self.assertEqual(anuladas, 1)
        sqls = [s for s, _ in cur.executed]
        self.assertTrue(any("SET Estado = 'ANULADA'" in s for s in sqls))

    def test_vendedor_inicia_ruta_cargada_desde_dashboard(self):
        cur = FakeCursor([
            # 1. Asignación Cargada encontrada
            {'ID_Asignacion': 44, 'ID_Ruta': 2, 'Estado': 'Cargada', 'ID_Vehiculo': 2, 'Hora_Inicio': None},
            # 2. Sin otra asignación Activa
            None,
            # 3. Vehículo disponible
            {'Estado': 'Disponible'},
            # 4. Sin pre-cargas adicionales pendientes
            [],
        ])
        vendedor = DummyUser(7, role='Vendedor', nombre='Carlos')
        with self.app.test_request_context(
            '/vendedor/ruta/iniciar_jornada',
            method='POST',
            data={'id_asignacion': '44', 'id_vehiculo': '2'},
        ):
            with patch.object(vend_dash_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch('routes.vendedor.dashboard.current_user', vendedor):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(vend_dash_mod.iniciar_jornada_dashboard)()
                self.assertEqual(resp.status_code, 302)

        updates_av = [(s, p) for s, p in cur.executed if 'UPDATE asignacion_vendedores' in s]
        self.assertEqual(len(updates_av), 1)
        self.assertIn("Estado = 'Activa'", updates_av[0][0])
        self.assertIn('Fecha_Asignacion = CURDATE()', updates_av[0][0])
        self.assertTrue(any("UPDATE vehiculos SET Estado = 'En Ruta'" in s for s, _ in cur.executed))

    def test_vendedor_inicia_ruta_cargada_desde_mis_rutas(self):
        cur = FakeCursor([
            # 1. Asignación Cargada con vehículo 2
            {'ID_Ruta': 2, 'Estado': 'Cargada', 'Hora_Inicio': None, 'ID_Vehiculo': 2},
            # 2. Sin otra Activa
            None,
            # 3. Vehículo disponible
            {'Estado': 'Disponible'},
            # 4. Sin pre-cargas adicionales pendientes
            [],
        ])
        vendedor = DummyUser(7, role='Vendedor', nombre='Carlos')
        with self.app.test_request_context(
            '/vendedor/ruta/iniciar/44',
            method='POST',
            data={'hora_inicio': '06:30'},
        ):
            with patch.object(vend_dash_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch('routes.vendedor.dashboard.current_user', vendedor):
                from flask import session
                session['id_empresa'] = 1
                resp = inspect.unwrap(vend_dash_mod.vendedor_iniciar_ruta)(44)
                self.assertEqual(resp.status_code, 302)

        updates_av = [(s, p) for s, p in cur.executed if 'UPDATE asignacion_vendedores' in s]
        self.assertEqual(len(updates_av), 1)
        self.assertIn("Estado = 'Activa'", updates_av[0][0])
        self.assertIn('Fecha_Asignacion = CURDATE()', updates_av[0][0])
        self.assertEqual(updates_av[0][1][0], '06:30')
        self.assertTrue(any("UPDATE vehiculos SET Estado = 'En Ruta'" in s for s, _ in cur.executed))

    def test_admin_no_puede_eliminar_asignacion_cargada_con_stock(self):
        cur = FakeCursor([
            # 1. Asignación en estado Cargada
            {'ID_Vehiculo': None, 'Estado': 'Cargada'},
            # 2. Inventario cargado > 0
            {'stock_cargado': 15.0},
        ])
        admin = DummyUser(1, role='Administrador', nombre='Admin')
        with self.app.test_request_context('/admin/catalogos/rutas/asignacion/eliminar/44', method='POST'):
            with patch.object(admin_rutas_mod, 'get_db_cursor', _make_cursor_cm(cur)), \
                 patch.object(admin_rutas_mod, 'get_empresa_id', return_value=1), \
                 patch('routes.admin.ventas.rutas.current_user', admin):
                resp = inspect.unwrap(admin_rutas_mod.eliminar_asignacion_ruta)(44)
                self.assertEqual(resp.status_code, 302)

        self.assertFalse(any('DELETE FROM asignacion_vendedores' in s for s, _ in cur.executed))


if __name__ == '__main__':
    unittest.main()
