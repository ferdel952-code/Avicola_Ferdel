"""
Pruebas unitarias para Reporte General Consolidado en PDF:
- Registro de ruta admin.reporte_general_consolidado y protección @admin_required
- Generación real de PDF con ReportLab (exportar_pdf_general_consolidado)
- Descarga PDF desde endpoint con secciones seleccionadas y datos simulados
"""
import os
import sys
import unittest
from contextlib import contextmanager
from datetime import date, datetime
from unittest.mock import patch

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app import app as flask_app
from helpers.export import exportar_pdf_general_consolidado


class FakeCursor:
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
    def __init__(self, user_id=1, rol='Administrador'):
        self.id = user_id
        self.ID_Usuario = user_id
        self.Rol = rol
        self.rol = rol
        self.NombreUsuario = 'admin_test'
        self.is_authenticated = True
        self.is_active = True
        self.is_anonymous = False

    def get_id(self):
        return str(self.id)


class TestReporteGeneralConsolidado(unittest.TestCase):
    def setUp(self):
        flask_app.config['TESTING'] = True
        self.client = flask_app.test_client()

    def test_ruta_registrada(self):
        rules = [r for r in flask_app.url_map.iter_rules() if r.endpoint == 'admin.reporte_general_consolidado']
        self.assertEqual(len(rules), 1)

    def test_rechaza_usuario_no_admin(self):
        vendedor = _FakeUser(user_id=5, rol='Vendedor')
        with patch('flask_login.utils._get_user', return_value=vendedor):
            resp = self.client.get('/admin/admin/reporte/general_consolidado?formato=pdf')
        self.assertIn(resp.status_code, (302, 403))

    def test_exportar_pdf_general_consolidado_genera_pdf_valido(self):
        with flask_app.app_context():
            resp = exportar_pdf_general_consolidado({
                'empresa_nombre': 'FerDel Test',
                'periodo_texto': '01/12/2026 al 30/12/2026',
                'secciones': {
                    'resumen': True,
                    'clientes': True,
                    'ventas': True,
                    'vendedores': True,
                    'proveedores_caja': True,
                    'cruces': True,
                },
                'resumen': {
                    'total_ventas': 15000.0,
                    'ventas_contado': 5000.0,
                    'ventas_credito': 10000.0,
                    'total_cobros': 4000.0,
                    'total_gastos': 1200.0,
                    'saldo_cxc_total': 7000.0,
                    'saldo_cxp_total': 3000.0,
                    'total_cruces': 1500.0,
                },
                'clientes': [{'Nombre': 'Cliente A', 'Telefono': '8888-0000', 'Perfil': 'Ruta', 'Docs_Pendientes': 2, 'Monto_Vencido': 1000.0, 'Saldo_Actual': 7000.0}],
                'ventas': [{'Fecha': date(2026, 12, 30), 'Origen': 'OFICINA', 'Factura_Numero': 'FAC-1', 'Cliente': 'Cliente A', 'Vendedor': 'Juan', 'Tipo_Venta': 'CREDITO', 'Total_Venta': 10000.0}],
                'vendedores': [{'Vendedor': 'Juan', 'Facturas': 1, 'Contado': 0.0, 'Credito': 10000.0, 'Total_Vendido': 10000.0, 'Total_Cobrado': 4000.0}],
                'proveedores': [{'Nombre': 'Proveedor X', 'Docs_Pendientes': 1, 'Monto_Vencido': 0.0, 'Saldo_Pendiente': 3000.0}],
                'caja': {'entradas': 9000.0, 'salidas': 1200.0, 'neto': 7800.0},
                'cruces': [{'ID_Cruce': 1, 'Fecha': datetime(2026, 12, 30, 10, 0), 'Cliente': 'Cliente A', 'Proveedor': 'Proveedor X', 'Origen': 'MANUAL', 'Estado': 'Activo', 'Monto_Total': 1500.0}],
            })
        self.assertEqual(resp.mimetype, 'application/pdf')
        self.assertTrue(resp.data.startswith(b'%PDF-'))

    def test_endpoint_descarga_pdf_con_datos_simulados(self):
        admin = _FakeUser(user_id=1, rol='Administrador')
        fake_cur = FakeCursor([
            {'Nombre_Empresa': 'FerDel'},
            [{'ID_Cliente': 1, 'Nombre': 'Cliente 1', 'Telefono': '8888', 'Perfil': 'Ruta', 'Saldo_Actual': 4000.0, 'Docs_Pendientes': 1, 'Monto_Vencido': 0.0}],
            [{'Fecha': date(2026, 12, 30), 'Tipo_Venta': 'CONTADO', 'ID_Usuario': 2, 'Vendedor': 'Vendedor 1', 'Cliente': 'Cliente 1', 'Factura_Numero': 'FAC-10', 'Total_Venta': 2500.0, 'Origen': 'OFICINA'}],
            [{'Vendedor': 'Vendedor 1', 'Total_Cobrado': 1000.0}],
            [{'Nombre': 'Prov 1', 'Docs_Pendientes': 1, 'Saldo_Pendiente': 1500.0, 'Monto_Vencido': 0.0}],
            {'entradas': 3500.0, 'salidas': 500.0},
            {'Total_Gastos': 500.0},
            [{'ID_Cruce': 5, 'Fecha': datetime(2026, 12, 30, 9, 0), 'Monto_Total': 800.0, 'Origen': 'MANUAL', 'Estado': 'Activo', 'Cliente': 'Cliente 1', 'Proveedor': 'Prov 1'}],
        ])

        @contextmanager
        def _fake_cursor(commit=False):
            yield fake_cur

        with patch('flask_login.utils._get_user', return_value=admin), \
             patch('routes.admin.reportes.get_empresa_id', return_value=1), \
             patch('routes.admin.reportes.get_db_cursor', _fake_cursor), \
             patch('helpers.bitacora.registrar_bitacora'):
            resp = self.client.get(
                '/admin/admin/reporte/general_consolidado?aplicar=1&sec_resumen=1&sec_clientes=1&sec_cruces=1&formato=pdf'
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, 'application/pdf')
        self.assertTrue(resp.data.startswith(b'%PDF-'))


if __name__ == '__main__':
    unittest.main()
