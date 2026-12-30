"""
Pruebas unitarias para anulación lógica de pagos y abonos en Cuentas por Cobrar (Clientes):
- Validación de permisos (@admin_required) y parámetros de entrada (tipo, id_pago, motivo >= 10 chars)
- Anulación lógica de pago directo (pagos_cuentascobrar) y reversión en caja_movimientos
- Anulación lógica en lote de abono global (abonos_general) y reversión de caja ADMIN-<id>
- Anulación lógica de abono en ruta (abonos_detalle) y reversión en movimientos_caja_ruta
- Garantía de cero DELETE sobre tablas de pagos/abonos
"""
import os
import sys
import unittest
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app import app as flask_app


class FakeCursor:
    """Cursor simulado secuencial para validar SQL y lógica de negocio sin alterar BD real."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []
        self._current = None

    def execute(self, sql, params=None):
        self.executed.append((sql.strip(), params))
        sql_up = sql.strip().upper()
        if sql_up.startswith('SELECT'):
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


class _FakeUser:
    def __init__(self, user_id=1, rol='Administrador', authenticated=True):
        self.id = user_id
        self.ID_Usuario = user_id
        self.Rol = rol
        self.rol = rol
        self.NombreUsuario = 'admin_test'
        self.is_authenticated = authenticated
        self.is_active = True
        self.is_anonymous = False

    def get_id(self):
        return str(self.id)


class TestAnulacionAbonosCxC(unittest.TestCase):
    def setUp(self):
        flask_app.config['TESTING'] = True
        self.client = flask_app.test_client()

    def test_ruta_registrada(self):
        rules = [r for r in flask_app.url_map.iter_rules() if r.endpoint == 'admin.anular_pago_cuenta_por_cobrar']
        self.assertEqual(len(rules), 1)
        self.assertIn('POST', rules[0].methods)

    def test_rechaza_usuario_no_admin(self):
        vendedor = _FakeUser(user_id=5, rol='Vendedor')
        with patch('flask_login.utils._get_user', return_value=vendedor):
            resp = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'pago', 'id_pago': 1, 'motivo': 'Motivo válido de prueba'},
            )
        self.assertIn(resp.status_code, (302, 403))

    def test_validaciones_basicas(self):
        admin = _FakeUser(user_id=1, rol='Administrador')
        with patch('flask_login.utils._get_user', return_value=admin), \
             patch('routes.admin.ventas.cxcobrar.get_empresa_id', return_value=1), \
             patch('helpers.bitacora.registrar_bitacora'):
            # Motivo corto
            r1 = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'pago', 'id_pago': 10, 'motivo': 'corto'},
            )
            self.assertEqual(r1.status_code, 400)

            # Tipo inválido
            r2 = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'invalido', 'id_pago': 10, 'motivo': 'Motivo suficientemente largo'},
            )
            self.assertEqual(r2.status_code, 400)

            # ID inválido
            r3 = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'abono', 'id_pago': 'abc', 'motivo': 'Motivo suficientemente largo'},
            )
            self.assertEqual(r3.status_code, 400)

    def test_anular_pago_directo_cxc(self):
        admin = _FakeUser(user_id=1, rol='Administrador')
        fake_cur = FakeCursor([
            # 1. SELECT pagos_cuentascobrar ... FOR UPDATE
            {
                'ID_Pago': 12,
                'ID_Movimiento': 50,
                'Fecha': datetime(2026, 12, 30, 10, 0),
                'Monto': Decimal('250.00'),
                'Detalles_Metodo': 'Efectivo',
                'Comentarios': 'Pago parcial',
                'Estado_Pago': 'Activo',
                'ID_Cruce': None,
                'ID_Cliente': 8,
                'ID_Empresa': 1,
                'Num_Documento': 'FAC-00050',
                'Cliente_Nombre': 'Cliente Prueba',
            },
            # 2. recalcular_estado_cuenta_cobrar -> SELECT cuentas_por_cobrar
            {
                'ID_Movimiento': 50,
                'Num_Documento': 'FAC-00050',
                'Monto_Movimiento': Decimal('500.00'),
                'Saldo_Pendiente': Decimal('0.00'),
                'Fecha_Vencimiento': None,
                'Estado': 'Pagada',
            },
            # 3. recalcular_saldo_cliente -> SELECT SUM(Saldo_Pendiente)
            {'Saldo_Real': 250.0},
        ])

        @contextmanager
        def _fake_cursor(commit=False):
            yield fake_cur

        with patch('flask_login.utils._get_user', return_value=admin), \
             patch('routes.admin.ventas.cxcobrar.get_empresa_id', return_value=1), \
             patch('routes.admin.ventas.cxcobrar.get_db_cursor', _fake_cursor), \
             patch('routes.admin.ventas.cxcobrar.registrar_bitacora'), \
             patch('helpers.bitacora.registrar_bitacora'):
            resp = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'pago', 'id_pago': 12, 'motivo': 'Error al digitar el monto recibido'},
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['nuevo_saldo_cliente'], 250.0)

        sqls = [s for s, _ in fake_cur.executed]
        self.assertFalse(any(s.upper().startswith('DELETE') for s in sqls))
        self.assertTrue(any('UPDATE pagos_cuentascobrar' in s and "Estado = 'Anulado'" in s for s in sqls))
        self.assertTrue(any('UPDATE caja_movimientos' in s and "Estado = 'ANULADO'" in s for s in sqls))

    def test_anular_abono_global_en_lote(self):
        admin = _FakeUser(user_id=1, rol='Administrador')
        fake_cur = FakeCursor([
            # 1. SELECT abonos_general ... FOR UPDATE
            {
                'ID_Detalle': 31,
                'ID_Cliente': 9,
                'ID_CuentaCobrar': 101,
                'Monto_Aplicado': Decimal('100.00'),
                'Fecha': datetime(2026, 12, 30, 11, 0),
                'caja_movimientos': 'ADMIN-77',
                'Estado_Pago': 'Activo',
                'ID_Cruce': None,
                'Cliente_Nombre': 'Agro Test',
                'ID_Empresa': 1,
            },
            # 2. SELECT lote abonos_general WHERE caja_movimientos = 'ADMIN-77'
            [
                {'ID_Detalle': 31, 'ID_CuentaCobrar': 101, 'Monto_Aplicado': Decimal('100.00')},
                {'ID_Detalle': 32, 'ID_CuentaCobrar': 102, 'Monto_Aplicado': Decimal('150.00')},
            ],
            # 3. recalcular_estado_cuenta_cobrar(101)
            {
                'ID_Movimiento': 101,
                'Num_Documento': 'FAC-00101',
                'Monto_Movimiento': Decimal('100.00'),
                'Saldo_Pendiente': Decimal('0.00'),
                'Fecha_Vencimiento': None,
                'Estado': 'Pagada',
            },
            # 4. recalcular_estado_cuenta_cobrar(102)
            {
                'ID_Movimiento': 102,
                'Num_Documento': 'FAC-00102',
                'Monto_Movimiento': Decimal('300.00'),
                'Saldo_Pendiente': Decimal('50.00'),
                'Fecha_Vencimiento': None,
                'Estado': 'Pendiente',
            },
            # 5. recalcular_saldo_cliente
            {'Saldo_Real': 300.0},
        ])

        @contextmanager
        def _fake_cursor(commit=False):
            yield fake_cur

        with patch('flask_login.utils._get_user', return_value=admin), \
             patch('routes.admin.ventas.cxcobrar.get_empresa_id', return_value=1), \
             patch('routes.admin.ventas.cxcobrar.get_db_cursor', _fake_cursor), \
             patch('routes.admin.ventas.cxcobrar.registrar_bitacora'), \
             patch('helpers.bitacora.registrar_bitacora'):
            resp = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'abono', 'id_pago': 31, 'motivo': 'Abono aplicado al cliente equivocado'},
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['nuevo_saldo_cliente'], 300.0)

        sqls = [s for s, _ in fake_cur.executed]
        self.assertFalse(any(s.upper().startswith('DELETE') for s in sqls))
        self.assertTrue(any('UPDATE abonos_general' in s and "Estado = 'Anulado'" in s for s in sqls))
        self.assertTrue(any('UPDATE caja_movimientos' in s and "Estado = 'ANULADO'" in s for s in sqls))

    def test_anular_abono_ruta(self):
        admin = _FakeUser(user_id=1, rol='Administrador')
        fake_cur = FakeCursor([
            # 1. SELECT abonos_detalle ... FOR UPDATE
            {
                'ID_Detalle': 45,
                'ID_Movimiento_Caja': 88,
                'ID_Asignacion': 3,
                'ID_Usuario': 7,
                'ID_Cliente': 14,
                'ID_CuentaCobrar': 200,
                'Monto_Aplicado': Decimal('1500.00'),
                'Fecha': datetime(2026, 12, 30, 12, 0),
                'Referencia_Lote': 'RUTA-3-20261230120000-14',
                'Estado_Pago': 'Activo',
                'Cliente_Nombre': 'Pulpería Central',
                'ID_Empresa': 1,
            },
            # 2. SELECT lote abonos_detalle por Referencia_Lote (C$ 4,000 repartido en 2 facturas)
            [
                {'ID_Detalle': 45, 'ID_CuentaCobrar': 200, 'Monto_Aplicado': Decimal('1500.00')},
                {'ID_Detalle': 46, 'ID_CuentaCobrar': 201, 'Monto_Aplicado': Decimal('2500.00')},
            ],
            # 3. recalcular_estado_cuenta_cobrar(200)
            {
                'ID_Movimiento': 200,
                'Num_Documento': 'RUTA-00200',
                'Monto_Movimiento': Decimal('1500.00'),
                'Saldo_Pendiente': Decimal('0.00'),
                'Fecha_Vencimiento': None,
                'Estado': 'Pagada',
            },
            # 4. recalcular_estado_cuenta_cobrar(201)
            {
                'ID_Movimiento': 201,
                'Num_Documento': 'RUTA-00201',
                'Monto_Movimiento': Decimal('9500.00'),
                'Saldo_Pendiente': Decimal('7000.00'),
                'Fecha_Vencimiento': None,
                'Estado': 'Pendiente',
            },
            # 5. recalcular_saldo_cliente
            {'Saldo_Real': 11000.0},
        ])

        @contextmanager
        def _fake_cursor(commit=False):
            yield fake_cur

        with patch('flask_login.utils._get_user', return_value=admin), \
             patch('routes.admin.ventas.cxcobrar.get_empresa_id', return_value=1), \
             patch('routes.admin.ventas.cxcobrar.get_db_cursor', _fake_cursor), \
             patch('routes.admin.ventas.cxcobrar.registrar_bitacora'), \
             patch('helpers.bitacora.registrar_bitacora'):
            resp = self.client.post(
                '/admin/admin/ventas/cxcobrar/anular-pago',
                json={'tipo': 'abono_ruta', 'id_pago': 45, 'motivo': 'Vendedor registró abono duplicado'},
            )

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['nuevo_saldo_cliente'], 11000.0)
        self.assertIn('4,000.00', data['message'])
        self.assertIn('2 aplicación(es)', data['message'])

        sqls = [s for s, _ in fake_cur.executed]
        self.assertFalse(any(s.upper().startswith('DELETE') for s in sqls))
        self.assertTrue(any('UPDATE abonos_detalle' in s and "Estado = 'Anulado'" in s for s in sqls))
        self.assertTrue(any('UPDATE movimientos_caja_ruta' in s and "Estado = 'ANULADO'" in s for s in sqls))


if __name__ == '__main__':
    unittest.main()
