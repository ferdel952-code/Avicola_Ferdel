"""
Pruebas unitarias de Trazabilidad Contable:
- Clasificación de pagos/abonos/cruces en anulación de compras (_analizar_pagos_cxp_compra)
- Anulación lógica de Cruces de Cuentas registrados (ID_Cruce) e históricos (ID_Cruce IS NULL)
- Recálculo exacto de estados de cuentas_por_pagar y cuentas_por_cobrar
- Garantía de cero DELETE sobre tablas de pagos/abonos/cruces
- Registro de nuevas rutas sin colisiones
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from helpers.cruce_cuentas import (
    CruceValidationError,
    recalcular_estado_cuenta_pagar,
    recalcular_estado_cuenta_cobrar,
    anular_cruce_cuentas,
    anular_cruce_historico,
    _extraer_sufijo_observacion_cruce,
)
from routes.admin.compras import _analizar_pagos_cxp_compra


class FakeCursor:
    """Cursor simulado secuencial para validar SQL y lógica de negocio sin alterar BD real."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []
        self.lastrowid = 999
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


class TestTrazabilidadComprasCruces(unittest.TestCase):
    def test_extraer_sufijo_observacion_cruce(self):
        c = "Cruce de Cuentas con Cliente: Agro Norte (ID #12). Compensación automática por Compra #88"
        self.assertEqual(
            _extraer_sufijo_observacion_cruce(c),
            "Compensación automática por Compra #88",
        )

    def test_recalcular_estado_cuenta_pagar_parcial_y_pendiente_y_vencida(self):
        # Caso 1: restaura parcialmente -> Parcial
        cur = FakeCursor([{
            'ID_Cuenta': 10,
            'Num_Documento': 'F-001',
            'Monto_Movimiento': 1000.0,
            'Saldo_Pendiente': 0.0,
            'Fecha_Vencimiento': date.today() + timedelta(days=10),
            'Estado': 'Pagada',
        }])
        res = recalcular_estado_cuenta_pagar(cur, 10, 1, delta_restaurar=400.0)
        self.assertEqual(res['saldo_nuevo'], 400.0)
        self.assertEqual(res['estado_nuevo'], 'Parcial')

        # Caso 2: restaura total y fecha vencida -> Vencida
        cur2 = FakeCursor([{
            'ID_Cuenta': 11,
            'Num_Documento': 'F-002',
            'Monto_Movimiento': 500.0,
            'Saldo_Pendiente': 0.0,
            'Fecha_Vencimiento': date.today() - timedelta(days=5),
            'Estado': 'Pagada',
        }])
        res2 = recalcular_estado_cuenta_pagar(cur2, 11, 1, delta_restaurar=500.0)
        self.assertEqual(res2['saldo_nuevo'], 500.0)
        self.assertEqual(res2['estado_nuevo'], 'Vencida')

    def test_recalcular_estado_cuenta_cobrar_respeta_enum_sin_parcial(self):
        cur = FakeCursor([{
            'ID_Movimiento': 20,
            'Num_Documento': 'FAC-00020',
            'Monto_Movimiento': 1000.0,
            'Saldo_Pendiente': 0.0,
            'Fecha_Vencimiento': date.today() + timedelta(days=15),
            'Estado': 'Pagada',
        }])
        res = recalcular_estado_cuenta_cobrar(cur, 20, 1, delta_restaurar=300.0)
        self.assertEqual(res['saldo_nuevo'], 300.0)
        self.assertEqual(res['estado_nuevo'], 'Pendiente')

    def test_analizar_pagos_compra_abono_inicial_no_bloquea(self):
        cur = FakeCursor([
            None,  # SELECT ID_Cruce FROM cruces_cuentas
            [],    # inspeccionar_cruce_historico_compra -> apd
            [],    # inspeccionar_cruce_historico_compra -> pcp
            [{     # pagos_cuentaspagar activos
                'ID_Pago': 50,
                'ID_Cuenta': 100,
                'Fecha': datetime(2026, 12, 23, 10, 0, 0),
                'Monto': 250.0,
                'Metodo_Pago': 'Efectivo',
                'Detalles_Metodo': 'Efectivo',
                'Comentarios': 'Abono inicial registrado al crear compra',
                'ID_Cruce': None,
            }],
            [],    # abonos_proveedores_detalle activos
        ])
        res = _analizar_pagos_cxp_compra(cur, 77, 1, [100], 5)
        self.assertTrue(res['puede_anular_directo'])
        self.assertEqual(len(res['abonos_iniciales']), 1)
        self.assertEqual(res['abonos_iniciales'][0]['id_pago'], 50)
        self.assertEqual(len(res['pagos_bloqueantes']), 0)
        self.assertIsNone(res['cruce_automatico'])

    def test_analizar_pagos_compra_pago_posterior_si_bloquea(self):
        cur = FakeCursor([
            None,  # cruces_cuentas
            [],    # hist apd
            [],    # hist pcp
            [{     # pago manual posterior en CxP
                'ID_Pago': 51,
                'ID_Cuenta': 100,
                'Fecha': datetime(2026, 12, 23, 11, 0, 0),
                'Monto': 300.0,
                'Metodo_Pago': 'Transferencia',
                'Detalles_Metodo': 'BAC #999',
                'Comentarios': 'Pago parcial posterior',
                'ID_Cruce': None,
            }],
            [],
        ])
        res = _analizar_pagos_cxp_compra(cur, 77, 1, [100], 5)
        self.assertFalse(res['puede_anular_directo'])
        self.assertEqual(len(res['pagos_bloqueantes']), 1)
        self.assertEqual(res['pagos_bloqueantes'][0]['id'], 51)

    def test_anular_cruce_cuentas_es_logico_y_nunca_ejecuta_delete(self):
        cur = FakeCursor([
            {   # cruces_cuentas FOR UPDATE
                'ID_Cruce': 15,
                'ID_Empresa': 1,
                'ID_Cliente': 3,
                'ID_Proveedor': 7,
                'Monto_Total': 600.0,
                'Estado': 'Activo',
                'Cliente_Nombre': 'Cliente Test',
                'Proveedor_Nombre': 'Proveedor Test',
            },
            {'ID_Cliente': 3},       # lock cliente
            {'ID_Proveedor': 7},     # lock proveedor
            [{'id_cuenta': 100, 'monto': 600.0}],      # apd deltas
            [{'id_movimiento': 200, 'monto': 600.0}],  # ag deltas
            {   # recalcular_estado_cuenta_pagar
                'ID_Cuenta': 100,
                'Num_Documento': 'COMP-100',
                'Monto_Movimiento': 600.0,
                'Saldo_Pendiente': 0.0,
                'Fecha_Vencimiento': date.today() + timedelta(days=20),
                'Estado': 'Pagada',
            },
            {   # recalcular_estado_cuenta_cobrar
                'ID_Movimiento': 200,
                'Num_Documento': 'FAC-00200',
                'Monto_Movimiento': 600.0,
                'Saldo_Pendiente': 0.0,
                'Fecha_Vencimiento': date.today() + timedelta(days=20),
                'Estado': 'Pagada',
            },
            {'Saldo_Real': 600.0},   # saldo proveedor
            {'Saldo_Real': 600.0},   # saldo cliente
        ])

        res = anular_cruce_cuentas(cur, 15, 1, 1, 'Error en digitación de compra vinculada')
        self.assertTrue(res['success'])
        self.assertEqual(res['id_cruce'], 15)
        self.assertEqual(res['nuevo_saldo_proveedor'], 600.0)
        self.assertEqual(res['nuevo_saldo_cliente'], 600.0)

        # Garantía absoluta de trazabilidad: CERO sentencias DELETE
        for sql, _ in cur.executed:
            self.assertFalse(sql.upper().startswith('DELETE'), f"No debe ejecutar DELETE: {sql}")

        # Debe actualizar Estado = 'Anulado' en las 4 tablas de detalle + cruces_cuentas
        tablas_anuladas = [
            sql for sql, _ in cur.executed
            if sql.upper().startswith('UPDATE') and "Estado = 'Anulado'" in sql
        ]
        self.assertEqual(len(tablas_anuladas), 5)

    def test_anular_cruce_historico_crea_registro_audit_y_no_borra(self):
        ts = datetime(2026, 12, 10, 14, 30, 0)
        cur = FakeCursor([
            {   # resolver contraparte por proveedor
                'ID_Proveedor': 7,
                'Proveedor_Nombre': 'Proveedor Hist',
                'ID_Cliente': 3,
                'Cliente_Nombre': 'Cliente Hist',
            },
            {'ID_Proveedor': 7},  # lock prov
            {'ID_Cliente': 3},    # lock cli
            [{                    # apd históricas
                'ID_Detalle': 10,
                'ID_CuentaPagar': 100,
                'Monto_Aplicado': 450.0,
                'Fecha': ts,
                'Comentarios': 'Cruce de Cuentas con Cliente: Cliente Hist (ID #3). Compensación automática por Compra #77',
            }],
            [{                    # pcp históricas
                'ID_Pago': 20,
                'ID_Cuenta': 100,
                'Monto': 450.0,
                'Fecha': ts,
                'Comentarios': 'Cruce de Cuentas con Cliente: Cliente Hist (ID #3). Compensación automática por Compra #77',
            }],
            [{                    # pcc históricas espejo
                'ID_Pago': 30,
                'ID_Movimiento': 200,
                'Monto': 450.0,
                'Fecha': ts,
                'Comentarios': 'Cruce de Cuentas con Proveedor: Proveedor Hist (ID #7). Compensación automática por Compra #77',
            }],
            [{                    # ag históricas espejo
                'ID_Detalle': 40,
                'ID_CuentaCobrar': 200,
                'Monto_Aplicado': 450.0,
                'Fecha': ts,
            }],
            {   # recalcular CxP
                'ID_Cuenta': 100,
                'Num_Documento': 'F-HIST',
                'Monto_Movimiento': 450.0,
                'Saldo_Pendiente': 0.0,
                'Fecha_Vencimiento': date.today() + timedelta(days=5),
                'Estado': 'Pagada',
            },
            {   # recalcular CxC
                'ID_Movimiento': 200,
                'Num_Documento': 'FAC-00200',
                'Monto_Movimiento': 450.0,
                'Saldo_Pendiente': 0.0,
                'Fecha_Vencimiento': date.today() + timedelta(days=5),
                'Estado': 'Pagada',
            },
            {'Saldo_Real': 450.0},  # proveedor
            {'Saldo_Real': 450.0},  # cliente
        ])

        res = anular_cruce_historico(
            cursor=cur,
            id_empresa=1,
            id_usuario=1,
            motivo='Anulación por error al registrar compra #77',
            id_proveedor=7,
            id_movimiento_compra=77,
            cxp_ids_filtro=[100],
        )
        self.assertTrue(res['success'])
        self.assertTrue(res['es_historico'])
        self.assertEqual(res['id_cruce'], 999)
        self.assertEqual(res['monto_revertido'], 450.0)
        self.assertEqual(len(res['cxp_restauradas']), 1)
        self.assertEqual(len(res['cxc_restauradas']), 1)

        for sql, _ in cur.executed:
            self.assertFalse(sql.upper().startswith('DELETE'), f"No debe ejecutar DELETE: {sql}")

    def test_validacion_motivo_corto_falla(self):
        cur = FakeCursor([])
        with self.assertRaises(CruceValidationError):
            anular_cruce_cuentas(cur, 1, 1, 1, 'no')


if __name__ == '__main__':
    unittest.main()
