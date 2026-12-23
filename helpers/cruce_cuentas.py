import logging
import re
from datetime import date, datetime
from decimal import Decimal

logger = logging.getLogger(__name__)


class CruceValidationError(ValueError):
    """Error controlado de validación de negocio en operaciones de Cruce de Cuentas."""


def _to_date(val):
    if val is None:
        return None
    if hasattr(val, 'year') and hasattr(val, 'month') and hasattr(val, 'day'):
        return date(val.year, val.month, val.day)
    if isinstance(val, str) and val.strip():
        try:
            dt_parsed = datetime.strptime(val.strip()[:10], '%Y-%m-%d')
            return date(dt_parsed.year, dt_parsed.month, dt_parsed.day)
        except Exception:
            return None
    return None


def _to_dec(val):
    return Decimal(str(val if val is not None else '0'))


def obtener_o_crear_metodo_pago_cruce(cursor):
    """
    Obtiene el ID_MetodoPago válido para 'Cruce de Cuentas'.
    Si no existe, intenta crearlo en la tabla metodos_pago.
    Si no se puede crear, busca cualquier método existente para nunca violar Foreign Key.
    """
    try:
        cursor.execute("SELECT ID_MetodoPago FROM metodos_pago WHERE Nombre = 'Cruce de Cuentas' LIMIT 1")
        mp = cursor.fetchone()
        if mp and mp.get('ID_MetodoPago'):
            return mp['ID_MetodoPago']

        cursor.execute("SELECT ID_MetodoPago FROM metodos_pago WHERE Nombre LIKE '%Cruce%' OR Nombre LIKE '%Compensaci%' LIMIT 1")
        mp = cursor.fetchone()
        if mp and mp.get('ID_MetodoPago'):
            return mp['ID_MetodoPago']

        cursor.execute("INSERT INTO metodos_pago (Nombre) VALUES ('Cruce de Cuentas')")
        return cursor.lastrowid
    except Exception as e:
        logger.warning(f"Aviso al obtener/crear 'Cruce de Cuentas': {e}")
        try:
            cursor.execute("SELECT ID_MetodoPago FROM metodos_pago ORDER BY ID_MetodoPago ASC LIMIT 1")
            first_mp = cursor.fetchone()
            if first_mp and first_mp.get('ID_MetodoPago'):
                return first_mp['ID_MetodoPago']
        except Exception:
            pass
        return 1


def crear_registro_cruce(
    cursor,
    id_empresa,
    id_cliente,
    id_proveedor,
    monto_total,
    origen='MANUAL',
    id_origen=None,
    observacion='',
    id_usuario=1,
    estado='Activo',
    id_usuario_anula=None,
    motivo_anulacion=None,
    fecha=None,
):
    """Inserta un encabezado maestro en `cruces_cuentas` y retorna su ID_Cruce."""
    if estado == 'Anulado':
        cursor.execute(
            """
            INSERT INTO cruces_cuentas (
                ID_Empresa, ID_Cliente, ID_Proveedor, Monto_Total,
                Origen, ID_Origen, Observacion, Fecha, ID_Usuario_Creacion,
                Estado, Fecha_Anulacion, ID_Usuario_Anula, Motivo_Anulacion
            ) VALUES (
                %s, %s, %s, %s,
                %s, %s, %s, COALESCE(%s, NOW()), %s,
                'Anulado', NOW(), %s, %s
            )
            """,
            (
                id_empresa,
                id_cliente,
                id_proveedor,
                float(_to_dec(monto_total)),
                (origen or 'MANUAL')[:40],
                id_origen,
                observacion or '',
                fecha,
                id_usuario,
                id_usuario_anula or id_usuario,
                (motivo_anulacion or '')[:500] or None,
            ),
        )
    else:
        cursor.execute(
            """
            INSERT INTO cruces_cuentas (
                ID_Empresa, ID_Cliente, ID_Proveedor, Monto_Total,
                Origen, ID_Origen, Observacion, Fecha, ID_Usuario_Creacion, Estado
            ) VALUES (
                %s, %s, %s, %s,
                %s, %s, %s, COALESCE(%s, NOW()), %s, 'Activo'
            )
            """,
            (
                id_empresa,
                id_cliente,
                id_proveedor,
                float(_to_dec(monto_total)),
                (origen or 'MANUAL')[:40],
                id_origen,
                observacion or '',
                fecha,
                id_usuario,
            ),
        )
    return cursor.lastrowid


def recalcular_estado_cuenta_pagar(cursor, id_cuenta, id_empresa, delta_restaurar=None):
    """
    Restaura saldo (si delta_restaurar > 0) y recalcula el Estado exacto de una cuenta por pagar.
    Retorna el dict actualizado o None si estaba Anulada/no existe.
    """
    cursor.execute(
        """
        SELECT ID_Cuenta, Num_Documento, Monto_Movimiento, Saldo_Pendiente, Fecha_Vencimiento, Estado
        FROM cuentas_por_pagar
        WHERE ID_Cuenta = %s AND ID_Empresa = %s
        FOR UPDATE
        """,
        (id_cuenta, id_empresa),
    )
    row = cursor.fetchone()
    if not row or row.get('Estado') == 'Anulada':
        return None

    monto_mov = _to_dec(row.get('Monto_Movimiento'))
    saldo_actual = _to_dec(row.get('Saldo_Pendiente'))
    nuevo_saldo = saldo_actual + _to_dec(delta_restaurar) if delta_restaurar is not None else saldo_actual

    if nuevo_saldo < Decimal('0.00'):
        nuevo_saldo = Decimal('0.00')
    if monto_mov > Decimal('0.00') and nuevo_saldo > monto_mov:
        nuevo_saldo = monto_mov

    hoy = date.today()
    fecha_v = _to_date(row.get('Fecha_Vencimiento'))

    if nuevo_saldo <= Decimal('0.005'):
        nuevo_saldo = Decimal('0.00')
        nuevo_estado = 'Pagada'
    elif monto_mov > Decimal('0.00') and nuevo_saldo < monto_mov - Decimal('0.005'):
        nuevo_estado = 'Parcial'
    elif fecha_v and fecha_v < hoy:
        nuevo_estado = 'Vencida'
    else:
        nuevo_estado = 'Pendiente'

    cursor.execute(
        """
        UPDATE cuentas_por_pagar
        SET Saldo_Pendiente = %s, Estado = %s
        WHERE ID_Cuenta = %s AND ID_Empresa = %s
        """,
        (float(nuevo_saldo), nuevo_estado, id_cuenta, id_empresa),
    )
    return {
        'id_cuenta': id_cuenta,
        'documento': row.get('Num_Documento') or f'CxP #{id_cuenta}',
        'saldo_anterior': float(saldo_actual),
        'saldo_nuevo': float(nuevo_saldo),
        'estado_nuevo': nuevo_estado,
    }


def recalcular_estado_cuenta_cobrar(cursor, id_movimiento_cxc, id_empresa, delta_restaurar=None):
    """
    Restaura saldo (si delta_restaurar > 0) y recalcula el Estado exacto de una cuenta por cobrar.
    Nota: `cuentas_por_cobrar.Estado` solo admite ('Pendiente','Pagada','Anulada','Vencida').
    """
    cursor.execute(
        """
        SELECT ID_Movimiento, Num_Documento, Monto_Movimiento, Saldo_Pendiente, Fecha_Vencimiento, Estado
        FROM cuentas_por_cobrar
        WHERE ID_Movimiento = %s AND ID_Empresa = %s
        FOR UPDATE
        """,
        (id_movimiento_cxc, id_empresa),
    )
    row = cursor.fetchone()
    if not row or row.get('Estado') == 'Anulada':
        return None

    monto_mov = _to_dec(row.get('Monto_Movimiento'))
    saldo_actual = _to_dec(row.get('Saldo_Pendiente'))
    nuevo_saldo = saldo_actual + _to_dec(delta_restaurar) if delta_restaurar is not None else saldo_actual

    if nuevo_saldo < Decimal('0.00'):
        nuevo_saldo = Decimal('0.00')
    if monto_mov > Decimal('0.00') and nuevo_saldo > monto_mov:
        nuevo_saldo = monto_mov

    hoy = date.today()
    fecha_v = _to_date(row.get('Fecha_Vencimiento'))

    if nuevo_saldo <= Decimal('0.005'):
        nuevo_saldo = Decimal('0.00')
        nuevo_estado = 'Pagada'
    elif fecha_v and fecha_v < hoy:
        nuevo_estado = 'Vencida'
    else:
        nuevo_estado = 'Pendiente'

    cursor.execute(
        """
        UPDATE cuentas_por_cobrar
        SET Saldo_Pendiente = %s, Estado = %s
        WHERE ID_Movimiento = %s AND ID_Empresa = %s
        """,
        (float(nuevo_saldo), nuevo_estado, id_movimiento_cxc, id_empresa),
    )
    return {
        'id_movimiento': id_movimiento_cxc,
        'documento': row.get('Num_Documento') or f'CxC #{id_movimiento_cxc}',
        'saldo_anterior': float(saldo_actual),
        'saldo_nuevo': float(nuevo_saldo),
        'estado_nuevo': nuevo_estado,
    }


def recalcular_saldo_proveedor(cursor, id_proveedor, id_empresa):
    """Sincroniza `proveedores.Saldo_Pendiente` desde la suma real de CxP abiertas."""
    if not id_proveedor:
        return 0.0
    cursor.execute(
        """
        SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Real
        FROM cuentas_por_pagar
        WHERE ID_Proveedor = %s
          AND ID_Empresa = %s
          AND Estado IN ('Pendiente', 'Parcial', 'Vencida')
        """,
        (id_proveedor, id_empresa),
    )
    saldo_real = float((cursor.fetchone() or {}).get('Saldo_Real') or 0.0)
    cursor.execute(
        """
        UPDATE proveedores
        SET Saldo_Pendiente = %s
        WHERE ID_Proveedor = %s AND (ID_Empresa = %s OR ID_Empresa IS NULL)
        """,
        (saldo_real, id_proveedor, id_empresa),
    )
    return saldo_real


def recalcular_saldo_cliente(cursor, id_cliente, id_empresa):
    """Sincroniza `clientes.Saldo_Pendiente_Total` desde la suma real de CxC abiertas."""
    if not id_cliente:
        return 0.0
    cursor.execute(
        """
        SELECT COALESCE(SUM(Saldo_Pendiente), 0) AS Saldo_Real
        FROM cuentas_por_cobrar
        WHERE ID_Cliente = %s
          AND ID_Empresa = %s
          AND Estado IN ('Pendiente', 'Vencida')
        """,
        (id_cliente, id_empresa),
    )
    saldo_real = float((cursor.fetchone() or {}).get('Saldo_Real') or 0.0)
    cursor.execute(
        """
        UPDATE clientes
        SET Saldo_Pendiente_Total = %s, Fecha_Ultimo_Movimiento = NOW()
        WHERE ID_Cliente = %s AND ID_Empresa = %s
        """,
        (saldo_real, id_cliente, id_empresa),
    )
    return saldo_real


def procesar_compensacion_vinculada(
    cursor,
    id_cliente=None,
    id_proveedor=None,
    id_empresa=1,
    id_usuario=1,
    monto_especifico=None,
    observacion="Cruce automático de cuentas",
    id_cuenta_pagar=None,
    origen="MANUAL",
    id_origen=None,
):
    """
    Compensa automáticamente o por monto específico los saldos pendientes
    entre un cliente y un proveedor vinculados, registrando un encabezado
    maestro en `cruces_cuentas` (ID_Cruce) vinculado a las 4 tablas de detalle.
    """
    try:
        # 1. Identificar cliente y proveedor vinculados (búsqueda bidireccional tolerante)
        if id_cliente and not id_proveedor:
            cursor.execute(
                """
                SELECT c.ID_Cliente, c.Nombre as Nombre_Cliente, c.Saldo_Pendiente_Total, c.ID_Proveedor_Vinculado,
                       p.ID_Proveedor, p.Nombre as Nombre_Proveedor, p.Saldo_Pendiente as Saldo_PXP
                FROM clientes c
                INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                LIMIT 1
                """,
                (id_cliente, id_empresa, id_empresa),
            )
            datos = cursor.fetchone()
        elif id_proveedor and not id_cliente:
            cursor.execute(
                """
                SELECT p.ID_Proveedor, p.Nombre as Nombre_Proveedor, p.Saldo_Pendiente as Saldo_PXP, p.ID_Cliente_Vinculado,
                       c.ID_Cliente, c.Nombre as Nombre_Cliente, c.Saldo_Pendiente_Total
                FROM proveedores p
                INNER JOIN clientes c ON (p.ID_Cliente_Vinculado = c.ID_Cliente OR c.ID_Proveedor_Vinculado = p.ID_Proveedor)
                WHERE p.ID_Proveedor = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL) AND c.ID_Empresa = %s
                LIMIT 1
                """,
                (id_proveedor, id_empresa, id_empresa),
            )
            datos = cursor.fetchone()
        elif id_cliente and id_proveedor:
            cursor.execute(
                """
                SELECT c.ID_Cliente, c.Nombre as Nombre_Cliente, c.Saldo_Pendiente_Total, c.ID_Proveedor_Vinculado,
                       p.ID_Proveedor, p.Nombre as Nombre_Proveedor, p.Saldo_Pendiente as Saldo_PXP
                FROM clientes c
                INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
                WHERE c.ID_Cliente = %s AND p.ID_Proveedor = %s AND c.ID_Empresa = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
                LIMIT 1
                """,
                (id_cliente, id_proveedor, id_empresa, id_empresa),
            )
            datos = cursor.fetchone()
        else:
            return {'success': False, 'monto_compensado': 0.0, 'mensaje': 'No se especificó cliente ni proveedor.'}

        if not datos:
            return {'success': False, 'monto_compensado': 0.0, 'mensaje': 'No existe contraparte vinculada.'}

        id_cli = datos['ID_Cliente']
        id_prov = datos['ID_Proveedor']

        # Asegurar vinculación bidireccional en base de datos si faltaba en alguno
        cursor.execute(
            "UPDATE clientes SET ID_Proveedor_Vinculado = %s WHERE ID_Cliente = %s AND (ID_Proveedor_Vinculado IS NULL OR ID_Proveedor_Vinculado != %s)",
            (id_prov, id_cli, id_prov),
        )
        cursor.execute(
            "UPDATE proveedores SET ID_Cliente_Vinculado = %s WHERE ID_Proveedor = %s AND (ID_Cliente_Vinculado IS NULL OR ID_Cliente_Vinculado != %s)",
            (id_cli, id_prov, id_cli),
        )
        nombre_cli = datos['Nombre_Cliente']
        nombre_prov = datos['Nombre_Proveedor']
        saldo_cxc = float(datos.get('Saldo_Pendiente_Total') or 0)
        saldo_cxp = float(datos.get('Saldo_PXP') or 0)

        if saldo_cxc <= 0.001 or saldo_cxp <= 0.001:
            return {
                'success': True,
                'monto_compensado': 0.0,
                'saldo_cxc_anterior': saldo_cxc,
                'saldo_cxc_nuevo': saldo_cxc,
                'saldo_cxp_anterior': saldo_cxp,
                'saldo_cxp_nuevo': saldo_cxp,
                'mensaje': 'No hay saldos mutuos pendientes que compensar.',
            }

        max_compensable = min(saldo_cxc, saldo_cxp)
        if monto_especifico is not None:
            monto_cruce = min(float(monto_especifico), max_compensable)
        else:
            monto_cruce = max_compensable

        if monto_cruce <= 0.001:
            return {
                'success': True,
                'monto_compensado': 0.0,
                'saldo_cxc_anterior': saldo_cxc,
                'saldo_cxc_nuevo': saldo_cxc,
                'saldo_cxp_anterior': saldo_cxp,
                'saldo_cxp_nuevo': saldo_cxp,
                'mensaje': 'Monto de compensación calculado es cero.',
            }

        id_metodo_pago = obtener_o_crear_metodo_pago_cruce(cursor)

        # Inferir origen automático si el llamador no lo pasó explícitamente
        origen_final = origen
        id_origen_final = id_origen
        if origen_final == 'MANUAL' and observacion:
            m_comp = re.search(r'Compra\s*#(\d+)', observacion, re.IGNORECASE)
            if m_comp and 'autom' in observacion.lower():
                origen_final = 'COMPRA'
                id_origen_final = int(m_comp.group(1))
            elif 'auto-compensaci' in observacion.lower() or 'autom' in observacion.lower():
                origen_final = 'AUTO'

        # Crear registro maestro de cruce para trazabilidad bilateral exacta
        id_cruce = crear_registro_cruce(
            cursor=cursor,
            id_empresa=id_empresa,
            id_cliente=id_cli,
            id_proveedor=id_prov,
            monto_total=monto_cruce,
            origen=origen_final,
            id_origen=id_origen_final,
            observacion=observacion,
            id_usuario=id_usuario,
        )

        nota_cxc = f"Cruce de Cuentas #{id_cruce} con Proveedor: {nombre_prov} (ID #{id_prov}). {observacion}".strip()
        nota_cxp = f"Cruce de Cuentas #{id_cruce} con Cliente: {nombre_cli} (ID #{id_cli}). {observacion}".strip()

        # -------------------------------------------------------------
        # 1. APLICAR FIFO EN CUENTAS POR COBRAR (CxC) DEL CLIENTE
        # -------------------------------------------------------------
        cursor.execute(
            """
            SELECT ID_Movimiento, Num_Documento, Saldo_Pendiente, Fecha_Vencimiento
            FROM cuentas_por_cobrar
            WHERE ID_Cliente = %s AND ID_Empresa = %s AND Estado IN ('Pendiente', 'Vencida') AND Saldo_Pendiente > 0
            ORDER BY Fecha_Vencimiento ASC, ID_Movimiento ASC
            FOR UPDATE
            """,
            (id_cli, id_empresa),
        )
        cuentas_cxc = cursor.fetchall()

        remanente_cxc = monto_cruce
        for cxc in cuentas_cxc:
            if remanente_cxc <= 0.0001:
                break
            saldo_inv = float(cxc['Saldo_Pendiente'] or 0)
            abono_aplicar = min(remanente_cxc, saldo_inv)
            nuevo_saldo_inv = max(0.0, round(saldo_inv - abono_aplicar, 2))
            nuevo_estado_inv = 'Pagada' if nuevo_saldo_inv <= 0.005 else 'Pendiente'
            if nuevo_estado_inv == 'Pagada':
                nuevo_saldo_inv = 0.0

            cursor.execute(
                """
                INSERT INTO pagos_cuentascobrar
                (ID_Movimiento, Monto, ID_MetodoPago, Comentarios, Detalles_Metodo, ID_Usuario_Creacion, Estado, ID_Cruce)
                VALUES (%s, %s, %s, %s, %s, %s, 'Activo', %s)
                """,
                (cxc['ID_Movimiento'], abono_aplicar, id_metodo_pago, nota_cxc, 'Cruce de Cuentas Contable', id_usuario, id_cruce),
            )

            cursor.execute(
                """
                INSERT INTO abonos_general
                (ID_Usuario, ID_Cliente, ID_CuentaCobrar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, caja_movimientos, Estado, ID_Cruce)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                """,
                (id_usuario, id_cli, cxc['ID_Movimiento'], abono_aplicar, saldo_inv, nuevo_saldo_inv, id_metodo_pago, 'Cruce de Cuentas', id_cruce),
            )

            cursor.execute(
                """
                UPDATE cuentas_por_cobrar
                SET Saldo_Pendiente = %s, Estado = %s
                WHERE ID_Movimiento = %s
                """,
                (nuevo_saldo_inv, nuevo_estado_inv, cxc['ID_Movimiento']),
            )

            remanente_cxc -= abono_aplicar

        nuevo_saldo_cxc = max(0.0, saldo_cxc - monto_cruce)
        cursor.execute(
            """
            UPDATE clientes
            SET Saldo_Pendiente_Total = %s, Fecha_Ultimo_Pago = NOW(), Fecha_Ultimo_Movimiento = NOW()
            WHERE ID_Cliente = %s AND ID_Empresa = %s
            """,
            (nuevo_saldo_cxc, id_cli, id_empresa),
        )

        # -------------------------------------------------------------
        # 2. APLICAR FIFO EN CUENTAS POR PAGAR (CxP) DEL PROVEEDOR
        # -------------------------------------------------------------
        if id_cuenta_pagar is not None:
            cursor.execute(
                """
                SELECT ID_Cuenta, Num_Documento, Saldo_Pendiente, Fecha_Vencimiento
                FROM cuentas_por_pagar
                WHERE ID_Proveedor = %s AND ID_Empresa = %s AND Estado IN ('Pendiente', 'Vencida', 'Parcial') AND Saldo_Pendiente > 0
                ORDER BY (ID_Cuenta = %s) DESC, Fecha_Vencimiento ASC, ID_Cuenta ASC
                FOR UPDATE
                """,
                (id_prov, id_empresa, id_cuenta_pagar),
            )
        else:
            cursor.execute(
                """
                SELECT ID_Cuenta, Num_Documento, Saldo_Pendiente, Fecha_Vencimiento
                FROM cuentas_por_pagar
                WHERE ID_Proveedor = %s AND ID_Empresa = %s AND Estado IN ('Pendiente', 'Vencida', 'Parcial') AND Saldo_Pendiente > 0
                ORDER BY Fecha_Vencimiento ASC, ID_Cuenta ASC
                FOR UPDATE
                """,
                (id_prov, id_empresa),
            )
        cuentas_cxp = cursor.fetchall()

        if not cuentas_cxp and saldo_cxp > 0:
            cursor.execute(
                """
                INSERT INTO cuentas_por_pagar
                (Fecha, ID_Proveedor, Num_Documento, Observacion, Tipo_Movimiento, Monto_Movimiento, ID_Empresa, Saldo_Pendiente, ID_Usuario_Creacion, Estado)
                VALUES (NOW(), %s, 'SALDO-INICIAL', 'Saldo inicial adeudado a proveedor', 1, %s, %s, %s, %s, 'Pendiente')
                """,
                (id_prov, saldo_cxp, id_empresa, saldo_cxp, id_usuario),
            )
            id_cxp_creada = cursor.lastrowid
            cuentas_cxp = [{
                'ID_Cuenta': id_cxp_creada,
                'Num_Documento': 'SALDO-INICIAL',
                'Saldo_Pendiente': saldo_cxp,
                'Fecha_Vencimiento': None,
            }]

        remanente_cxp = monto_cruce
        for cxp in cuentas_cxp:
            if remanente_cxp <= 0.0001:
                break
            saldo_inv_cxp = float(cxp['Saldo_Pendiente'] or 0)
            abono_aplicar_cxp = min(remanente_cxp, saldo_inv_cxp)
            nuevo_saldo_cxp = max(0.0, round(saldo_inv_cxp - abono_aplicar_cxp, 2))
            nuevo_estado_cxp = 'Pagada' if nuevo_saldo_cxp <= 0.005 else 'Parcial'
            if nuevo_estado_cxp == 'Pagada':
                nuevo_saldo_cxp = 0.0

            cursor.execute(
                """
                INSERT INTO pagos_cuentaspagar
                (ID_Cuenta, Fecha, Monto, ID_MetodoPago, Detalles_Metodo, Comentarios, ID_Usuario_Creacion, Estado, ID_Cruce)
                VALUES (%s, NOW(), %s, %s, %s, %s, %s, 'Activo', %s)
                """,
                (cxp['ID_Cuenta'], abono_aplicar_cxp, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp, id_usuario, id_cruce),
            )

            cursor.execute(
                """
                INSERT INTO abonos_proveedores_detalle
                (ID_Usuario, ID_Proveedor, ID_CuentaPagar, Monto_Aplicado, Saldo_Anterior, Saldo_Nuevo, ID_MetodoPago, Detalles_Metodo, Comentarios, Estado, ID_Cruce)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Activo', %s)
                """,
                (id_usuario, id_prov, cxp['ID_Cuenta'], abono_aplicar_cxp, saldo_inv_cxp, nuevo_saldo_cxp, id_metodo_pago, 'Cruce de Cuentas Contable', nota_cxp, id_cruce),
            )

            cursor.execute(
                """
                UPDATE cuentas_por_pagar
                SET Saldo_Pendiente = %s, Estado = %s
                WHERE ID_Cuenta = %s
                """,
                (nuevo_saldo_cxp, nuevo_estado_cxp, cxp['ID_Cuenta']),
            )

            remanente_cxp -= abono_aplicar_cxp

        nuevo_saldo_cxp = max(0.0, saldo_cxp - monto_cruce)
        cursor.execute(
            """
            UPDATE proveedores
            SET Saldo_Pendiente = %s
            WHERE ID_Proveedor = %s AND (ID_Empresa = %s OR ID_Empresa IS NULL)
            """,
            (nuevo_saldo_cxp, id_prov, id_empresa),
        )

        logger.info(
            "Cruce de cuentas #%s aplicado: Cliente #%s y Proveedor #%s por monto C$ %,.2f",
            id_cruce, id_cli, id_prov, monto_cruce,
        )

        return {
            'success': True,
            'id_cruce': id_cruce,
            'monto_compensado': monto_cruce,
            'saldo_cxc_anterior': saldo_cxc,
            'saldo_cxc_nuevo': nuevo_saldo_cxc,
            'saldo_cxp_anterior': saldo_cxp,
            'saldo_cxp_nuevo': nuevo_saldo_cxp,
            'mensaje': f'Se compensaron exitosamente C$ {monto_cruce:,.2f} entre {nombre_cli} y {nombre_prov} (Cruce #{id_cruce}).',
        }

    except Exception as e:
        logger.error(f"Error procesando compensación vinculada: {e}", exc_info=True)
        raise e


def auto_compensar_saldos_mutuos(cursor, id_empresa=1, id_usuario=1):
    """
    Busca automáticamente todas las parejas de clientes y proveedores vinculados
    que tengan saldos mutuos pendientes (ambos > 0) y ejecuta el cruce
    de cuentas inmediato sin intervención del usuario.
    """
    try:
        cursor.execute(
            """
            SELECT c.ID_Cliente, p.ID_Proveedor
            FROM clientes c
            INNER JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
            WHERE c.Saldo_Pendiente_Total > 0.001
              AND p.Saldo_Pendiente > 0.001
              AND c.Estado = 'ACTIVO'
              AND p.Estado = 'ACTIVO'
              AND c.ID_Empresa = %s
              AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
            """,
            (id_empresa, id_empresa),
        )
        parejas = cursor.fetchall()
        total_compensados = 0
        for par in parejas:
            res = procesar_compensacion_vinculada(
                cursor,
                id_cliente=par['ID_Cliente'],
                id_proveedor=par['ID_Proveedor'],
                id_empresa=id_empresa,
                id_usuario=id_usuario,
                observacion="Auto-compensación automática del sistema",
                origen="AUTO",
            )
            if res.get('success') and res.get('monto_compensado', 0) > 0:
                total_compensados += 1
        return total_compensados
    except Exception as e:
        logger.error(f"Error en auto_compensar_saldos_mutuos: {e}", exc_info=True)
        return 0


def inspeccionar_cruce_por_id(cursor, id_cruce, id_empresa):
    """Devuelve el detalle completo de un cruce registrado en `cruces_cuentas`."""
    cursor.execute(
        """
        SELECT
            cc.*,
            c.Nombre AS Cliente_Nombre,
            p.Nombre AS Proveedor_Nombre,
            u_crea.NombreUsuario AS Usuario_Creacion,
            u_anula.NombreUsuario AS Usuario_Anulacion
        FROM cruces_cuentas cc
        LEFT JOIN clientes c ON cc.ID_Cliente = c.ID_Cliente
        LEFT JOIN proveedores p ON cc.ID_Proveedor = p.ID_Proveedor
        LEFT JOIN usuarios u_crea ON cc.ID_Usuario_Creacion = u_crea.ID_Usuario
        LEFT JOIN usuarios u_anula ON cc.ID_Usuario_Anula = u_anula.ID_Usuario
        WHERE cc.ID_Cruce = %s AND cc.ID_Empresa = %s
        LIMIT 1
        """,
        (id_cruce, id_empresa),
    )
    cruce = cursor.fetchone()
    if not cruce:
        return None

    # Detalle lado CxC (priorizando abonos_general; fallback a pagos_cuentascobrar)
    cursor.execute(
        """
        SELECT
            ag.ID_CuentaCobrar AS id_movimiento,
            COALESCE(cxc.Num_Documento, CONCAT('CxC #', ag.ID_CuentaCobrar)) AS documento,
            SUM(ag.Monto_Aplicado) AS monto,
            cxc.Estado AS estado_actual,
            cxc.Saldo_Pendiente AS saldo_actual
        FROM abonos_general ag
        LEFT JOIN cuentas_por_cobrar cxc ON ag.ID_CuentaCobrar = cxc.ID_Movimiento
        WHERE ag.ID_Cruce = %s
        GROUP BY ag.ID_CuentaCobrar, cxc.Num_Documento, cxc.Estado, cxc.Saldo_Pendiente
        """,
        (id_cruce,),
    )
    cxc_rows = cursor.fetchall() or []
    if not cxc_rows:
        cursor.execute(
            """
            SELECT
                pc.ID_Movimiento AS id_movimiento,
                COALESCE(cxc.Num_Documento, CONCAT('CxC #', pc.ID_Movimiento)) AS documento,
                SUM(pc.Monto) AS monto,
                cxc.Estado AS estado_actual,
                cxc.Saldo_Pendiente AS saldo_actual
            FROM pagos_cuentascobrar pc
            LEFT JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
            WHERE pc.ID_Cruce = %s
            GROUP BY pc.ID_Movimiento, cxc.Num_Documento, cxc.Estado, cxc.Saldo_Pendiente
            """,
            (id_cruce,),
        )
        cxc_rows = cursor.fetchall() or []

    # Detalle lado CxP (priorizando abonos_proveedores_detalle; fallback a pagos_cuentaspagar)
    cursor.execute(
        """
        SELECT
            apd.ID_CuentaPagar AS id_cuenta,
            COALESCE(cpp.Num_Documento, CONCAT('CxP #', apd.ID_CuentaPagar)) AS documento,
            cpp.ID_Movimiento AS id_movimiento_compra,
            SUM(apd.Monto_Aplicado) AS monto,
            cpp.Estado AS estado_actual,
            cpp.Saldo_Pendiente AS saldo_actual
        FROM abonos_proveedores_detalle apd
        LEFT JOIN cuentas_por_pagar cpp ON apd.ID_CuentaPagar = cpp.ID_Cuenta
        WHERE apd.ID_Cruce = %s
        GROUP BY apd.ID_CuentaPagar, cpp.Num_Documento, cpp.ID_Movimiento, cpp.Estado, cpp.Saldo_Pendiente
        """,
        (id_cruce,),
    )
    cxp_rows = cursor.fetchall() or []
    if not cxp_rows:
        cursor.execute(
            """
            SELECT
                pcp.ID_Cuenta AS id_cuenta,
                COALESCE(cpp.Num_Documento, CONCAT('CxP #', pcp.ID_Cuenta)) AS documento,
                cpp.ID_Movimiento AS id_movimiento_compra,
                SUM(pcp.Monto) AS monto,
                cpp.Estado AS estado_actual,
                cpp.Saldo_Pendiente AS saldo_actual
            FROM pagos_cuentaspagar pcp
            LEFT JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
            WHERE pcp.ID_Cruce = %s
            GROUP BY pcp.ID_Cuenta, cpp.Num_Documento, cpp.ID_Movimiento, cpp.Estado, cpp.Saldo_Pendiente
            """,
            (id_cruce,),
        )
        cxp_rows = cursor.fetchall() or []

    return {
        'id_cruce': cruce['ID_Cruce'],
        'es_historico': False,
        'id_cliente': cruce['ID_Cliente'],
        'cliente_nombre': cruce.get('Cliente_Nombre') or f"Cliente #{cruce['ID_Cliente']}",
        'id_proveedor': cruce['ID_Proveedor'],
        'proveedor_nombre': cruce.get('Proveedor_Nombre') or f"Proveedor #{cruce['ID_Proveedor']}",
        'monto_total': float(cruce.get('Monto_Total') or 0.0),
        'origen': cruce.get('Origen') or 'MANUAL',
        'id_origen': cruce.get('ID_Origen'),
        'observacion': cruce.get('Observacion') or '',
        'fecha': cruce['Fecha'].strftime('%d/%m/%Y %H:%M') if cruce.get('Fecha') else 'N/A',
        'estado': cruce.get('Estado') or 'Activo',
        'usuario_creacion': cruce.get('Usuario_Creacion') or 'Sistema',
        'fecha_anulacion': cruce['Fecha_Anulacion'].strftime('%d/%m/%Y %H:%M') if cruce.get('Fecha_Anulacion') else None,
        'usuario_anulacion': cruce.get('Usuario_Anulacion'),
        'motivo_anulacion': cruce.get('Motivo_Anulacion'),
        'cxc_afectadas': [
            {
                'id_movimiento': r['id_movimiento'],
                'documento': r['documento'],
                'monto': float(r.get('monto') or 0.0),
                'estado_actual': r.get('estado_actual') or '',
                'saldo_actual': float(r.get('saldo_actual') or 0.0),
            }
            for r in cxc_rows
        ],
        'cxp_afectadas': [
            {
                'id_cuenta': r['id_cuenta'],
                'documento': r['documento'],
                'id_movimiento_compra': r.get('id_movimiento_compra'),
                'monto': float(r.get('monto') or 0.0),
                'estado_actual': r.get('estado_actual') or '',
                'saldo_actual': float(r.get('saldo_actual') or 0.0),
            }
            for r in cxp_rows
        ],
    }


def _extraer_sufijo_observacion_cruce(comentario):
    """
    Extrae el sufijo común de un comentario de cruce histórico generado por `procesar_compensacion_vinculada`:
    Ej: 'Cruce de Cuentas con Cliente: X (ID #5). Compensación automática por Compra #42'
      -> 'Compensación automática por Compra #42'
    """
    txt = (comentario or '').strip()
    m = re.search(r'\(ID\s*#\d+\)\.\s*(.+)$', txt)
    if m:
        return m.group(1).strip()
    return txt


def inspeccionar_cruce_historico_compra(cursor, id_movimiento_compra, id_empresa, cxp_ids, id_proveedor):
    """
    Detecta un cruce de cuentas histórico (previo a la columna ID_Cruce) originado automáticamente
    por `Compra #<id_movimiento_compra>`, devolviendo el detalle de ambos lados (CxP y CxC).
    """
    if not cxp_ids:
        return None
    placeholders = ','.join(['%s'] * len(cxp_ids))
    patron_compra = f"%Compra #{id_movimiento_compra}%"

    cursor.execute(
        f"""
        SELECT apd.ID_Detalle, apd.ID_CuentaPagar, apd.Monto_Aplicado, apd.Fecha, apd.Comentarios, apd.Detalles_Metodo,
               cpp.Num_Documento
        FROM abonos_proveedores_detalle apd
        LEFT JOIN cuentas_por_pagar cpp ON apd.ID_CuentaPagar = cpp.ID_Cuenta
        WHERE apd.ID_CuentaPagar IN ({placeholders})
          AND COALESCE(apd.Estado, 'Activo') = 'Activo'
          AND apd.ID_Cruce IS NULL
          AND (COALESCE(apd.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(apd.Comentarios, '') LIKE '%%Cruce de Cuentas%%')
          AND COALESCE(apd.Comentarios, '') LIKE %s
        """,
        tuple(cxp_ids) + (patron_compra,),
    )
    apd_rows = cursor.fetchall() or []

    cursor.execute(
        f"""
        SELECT pcp.ID_Pago, pcp.ID_Cuenta, pcp.Monto, pcp.Fecha, pcp.Comentarios, pcp.Detalles_Metodo,
               cpp.Num_Documento
        FROM pagos_cuentaspagar pcp
        LEFT JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
        WHERE pcp.ID_Cuenta IN ({placeholders})
          AND COALESCE(pcp.Estado, 'Activo') = 'Activo'
          AND pcp.ID_Cruce IS NULL
          AND (COALESCE(pcp.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(pcp.Comentarios, '') LIKE '%%Cruce de Cuentas%%')
          AND COALESCE(pcp.Comentarios, '') LIKE %s
        """,
        tuple(cxp_ids) + (patron_compra,),
    )
    pcp_rows = cursor.fetchall() or []

    if not apd_rows and not pcp_rows:
        return None

    ref_rows = apd_rows if apd_rows else pcp_rows
    monto_cxp = sum(float(r.get('Monto_Aplicado' if apd_rows else 'Monto') or 0.0) for r in ref_rows)
    fecha_ref = ref_rows[0].get('Fecha')
    comentario_ref = ref_rows[0].get('Comentarios') or ''

    # Identificar cliente vinculado
    cursor.execute(
        """
        SELECT p.ID_Proveedor, p.Nombre AS Proveedor_Nombre,
               c.ID_Cliente, c.Nombre AS Cliente_Nombre
        FROM proveedores p
        LEFT JOIN clientes c ON (p.ID_Cliente_Vinculado = c.ID_Cliente OR c.ID_Proveedor_Vinculado = p.ID_Proveedor)
        WHERE p.ID_Proveedor = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
        LIMIT 1
        """,
        (id_proveedor, id_empresa),
    )
    vinc = cursor.fetchone() or {}
    id_cli = vinc.get('ID_Cliente')
    cxc_afectadas = []

    if id_cli:
        cursor.execute(
            """
            SELECT
                pc.ID_Movimiento AS id_movimiento,
                COALESCE(cxc.Num_Documento, CONCAT('CxC #', pc.ID_Movimiento)) AS documento,
                SUM(pc.Monto) AS monto,
                cxc.Estado AS estado_actual,
                cxc.Saldo_Pendiente AS saldo_actual
            FROM pagos_cuentascobrar pc
            INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
            WHERE cxc.ID_Cliente = %s
              AND cxc.ID_Empresa = %s
              AND COALESCE(pc.Estado, 'Activo') = 'Activo'
              AND pc.ID_Cruce IS NULL
              AND (COALESCE(pc.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(pc.Comentarios, '') LIKE '%%Cruce de Cuentas%%')
              AND COALESCE(pc.Comentarios, '') LIKE %s
            GROUP BY pc.ID_Movimiento, cxc.Num_Documento, cxc.Estado, cxc.Saldo_Pendiente
            """,
            (id_cli, id_empresa, patron_compra),
        )
        for r in cursor.fetchall() or []:
            cxc_afectadas.append({
                'id_movimiento': r['id_movimiento'],
                'documento': r['documento'],
                'monto': float(r.get('monto') or 0.0),
                'estado_actual': r.get('estado_actual') or '',
                'saldo_actual': float(r.get('saldo_actual') or 0.0),
            })

    return {
        'id_cruce': None,
        'es_historico': True,
        'id_cliente': id_cli,
        'cliente_nombre': vinc.get('Cliente_Nombre') or 'Cliente vinculado',
        'id_proveedor': id_proveedor,
        'proveedor_nombre': vinc.get('Proveedor_Nombre') or f'Proveedor #{id_proveedor}',
        'monto_total': round(monto_cxp, 2),
        'origen': 'COMPRA',
        'id_origen': id_movimiento_compra,
        'observacion': comentario_ref,
        'fecha': fecha_ref.strftime('%d/%m/%Y %H:%M') if fecha_ref else 'N/A',
        'estado': 'Activo',
        'cxc_afectadas': cxc_afectadas,
        'cxp_afectadas': [
            {
                'id_cuenta': r.get('ID_CuentaPagar' if apd_rows else 'ID_Cuenta'),
                'documento': r.get('Num_Documento') or f"CxP #{r.get('ID_CuentaPagar' if apd_rows else 'ID_Cuenta')}",
                'monto': float(r.get('Monto_Aplicado' if apd_rows else 'Monto') or 0.0),
            }
            for r in ref_rows
        ],
    }


def anular_cruce_cuentas(cursor, id_cruce, id_empresa, id_usuario, motivo):
    """
    Anula lógicamente un Cruce de Cuentas registrado en `cruces_cuentas` (ID_Cruce),
    marcando como 'Anulado' todos sus registros en las 4 tablas (sin DELETE),
    restaurando saldos de CxP y CxC afectadas y recalculando los saldos maestros.
    """
    motivo_limpio = (motivo or '').strip()
    if len(motivo_limpio) < 5:
        raise CruceValidationError('Debe ingresar un motivo válido para anular el cruce de cuentas.')

    cursor.execute(
        """
        SELECT cc.*, c.Nombre AS Cliente_Nombre, p.Nombre AS Proveedor_Nombre
        FROM cruces_cuentas cc
        LEFT JOIN clientes c ON cc.ID_Cliente = c.ID_Cliente
        LEFT JOIN proveedores p ON cc.ID_Proveedor = p.ID_Proveedor
        WHERE cc.ID_Cruce = %s AND cc.ID_Empresa = %s
        FOR UPDATE
        """,
        (id_cruce, id_empresa),
    )
    cruce = cursor.fetchone()
    if not cruce:
        raise CruceValidationError(f'El Cruce de Cuentas #{id_cruce} no existe o no pertenece a su empresa.')
    if cruce.get('Estado') != 'Activo':
        raise CruceValidationError(f'El Cruce de Cuentas #{id_cruce} ya se encuentra anulado.')

    id_cli = cruce['ID_Cliente']
    id_prov = cruce['ID_Proveedor']

    # Bloquear cliente y proveedor
    cursor.execute("SELECT ID_Cliente FROM clientes WHERE ID_Cliente = %s AND ID_Empresa = %s FOR UPDATE", (id_cli, id_empresa))
    cursor.execute("SELECT ID_Proveedor FROM proveedores WHERE ID_Proveedor = %s AND (ID_Empresa = %s OR ID_Empresa IS NULL) FOR UPDATE", (id_prov, id_empresa))

    # 1. Calcular montos exactos a restaurar en CxP SIN duplicar (apd tiene prioridad sobre pcp)
    cursor.execute(
        """
        SELECT ID_CuentaPagar AS id_cuenta, SUM(Monto_Aplicado) AS monto
        FROM abonos_proveedores_detalle
        WHERE ID_Cruce = %s AND COALESCE(Estado, 'Activo') = 'Activo'
        GROUP BY ID_CuentaPagar
        """,
        (id_cruce,),
    )
    cxp_deltas = cursor.fetchall() or []
    if not cxp_deltas:
        cursor.execute(
            """
            SELECT ID_Cuenta AS id_cuenta, SUM(Monto) AS monto
            FROM pagos_cuentaspagar
            WHERE ID_Cruce = %s AND COALESCE(Estado, 'Activo') = 'Activo'
            GROUP BY ID_Cuenta
            """,
            (id_cruce,),
        )
        cxp_deltas = cursor.fetchall() or []

    # 2. Calcular montos exactos a restaurar en CxC SIN duplicar (ag tiene prioridad sobre pc)
    cursor.execute(
        """
        SELECT ID_CuentaCobrar AS id_movimiento, SUM(Monto_Aplicado) AS monto
        FROM abonos_general
        WHERE ID_Cruce = %s AND COALESCE(Estado, 'Activo') = 'Activo'
        GROUP BY ID_CuentaCobrar
        """,
        (id_cruce,),
    )
    cxc_deltas = cursor.fetchall() or []
    if not cxc_deltas:
        cursor.execute(
            """
            SELECT ID_Movimiento AS id_movimiento, SUM(Monto) AS monto
            FROM pagos_cuentascobrar
            WHERE ID_Cruce = %s AND COALESCE(Estado, 'Activo') = 'Activo'
            GROUP BY ID_Movimiento
            """,
            (id_cruce,),
        )
        cxc_deltas = cursor.fetchall() or []

    # 3. Marcar encabezado y las 4 tablas como 'Anulado' (trazabilidad intacta, cero DELETE)
    cursor.execute(
        """
        UPDATE cruces_cuentas
        SET Estado = 'Anulado',
            Fecha_Anulacion = NOW(),
            ID_Usuario_Anula = %s,
            Motivo_Anulacion = %s
        WHERE ID_Cruce = %s AND ID_Empresa = %s
        """,
        (id_usuario, motivo_limpio[:500], id_cruce, id_empresa),
    )

    for tabla in ('pagos_cuentaspagar', 'abonos_proveedores_detalle', 'pagos_cuentascobrar', 'abonos_general'):
        cursor.execute(
            f"""
            UPDATE `{tabla}`
            SET Estado = 'Anulado',
                Fecha_Anulacion = NOW(),
                ID_Usuario_Anula = %s,
                Motivo_Anulacion = %s
            WHERE ID_Cruce = %s AND COALESCE(Estado, 'Activo') = 'Activo'
            """,
            (id_usuario, motivo_limpio[:500], id_cruce),
        )

    # 4. Restaurar saldos y estados en cuentas_por_pagar y cuentas_por_cobrar
    cxp_restauradas = []
    for item in cxp_deltas:
        res_cxp = recalcular_estado_cuenta_pagar(cursor, item['id_cuenta'], id_empresa, delta_restaurar=item['monto'])
        if res_cxp:
            res_cxp['monto_revertido'] = float(item['monto'] or 0.0)
            cxp_restauradas.append(res_cxp)

    cxc_restauradas = []
    for item in cxc_deltas:
        res_cxc = recalcular_estado_cuenta_cobrar(cursor, item['id_movimiento'], id_empresa, delta_restaurar=item['monto'])
        if res_cxc:
            res_cxc['monto_revertido'] = float(item['monto'] or 0.0)
            cxc_restauradas.append(res_cxc)

    # 5. Recalcular saldos totales exactos de proveedor y cliente
    nuevo_saldo_prov = recalcular_saldo_proveedor(cursor, id_prov, id_empresa)
    nuevo_saldo_cli = recalcular_saldo_cliente(cursor, id_cli, id_empresa)

    return {
        'success': True,
        'id_cruce': id_cruce,
        'es_historico': False,
        'monto_revertido': float(cruce.get('Monto_Total') or 0.0),
        'cliente_nombre': cruce.get('Cliente_Nombre') or f'Cliente #{id_cli}',
        'proveedor_nombre': cruce.get('Proveedor_Nombre') or f'Proveedor #{id_prov}',
        'cxp_restauradas': cxp_restauradas,
        'cxc_restauradas': cxc_restauradas,
        'nuevo_saldo_proveedor': nuevo_saldo_prov,
        'nuevo_saldo_cliente': nuevo_saldo_cli,
    }


def anular_cruce_historico(
    cursor,
    id_empresa,
    id_usuario,
    motivo,
    id_cliente=None,
    id_proveedor=None,
    comentario_ref=None,
    fecha_minuto=None,
    id_movimiento_compra=None,
    cxp_ids_filtro=None,
):
    """
    Revierte lógicamente un Cruce de Cuentas HISTÓRICO (creado antes de existir `cruces_cuentas.ID_Cruce`),
    creando un registro retroactivo en `cruces_cuentas` (Estado='Anulado') para dejar trazabilidad completa.
    """
    motivo_limpio = (motivo or '').strip()
    if len(motivo_limpio) < 5:
        raise CruceValidationError('Debe ingresar un motivo válido para anular el cruce histórico.')

    # Resolver contraparte vinculada
    if id_proveedor and not id_cliente:
        cursor.execute(
            """
            SELECT p.ID_Proveedor, p.Nombre AS Proveedor_Nombre, c.ID_Cliente, c.Nombre AS Cliente_Nombre
            FROM proveedores p
            LEFT JOIN clientes c ON (p.ID_Cliente_Vinculado = c.ID_Cliente OR c.ID_Proveedor_Vinculado = p.ID_Proveedor)
            WHERE p.ID_Proveedor = %s AND (p.ID_Empresa = %s OR p.ID_Empresa IS NULL)
            LIMIT 1
            """,
            (id_proveedor, id_empresa),
        )
        vinc = cursor.fetchone() or {}
        id_cliente = vinc.get('ID_Cliente')
        prov_nombre = vinc.get('Proveedor_Nombre') or f'Proveedor #{id_proveedor}'
        cli_nombre = vinc.get('Cliente_Nombre') or (f'Cliente #{id_cliente}' if id_cliente else 'N/A')
    else:
        cursor.execute(
            """
            SELECT c.ID_Cliente, c.Nombre AS Cliente_Nombre, p.ID_Proveedor, p.Nombre AS Proveedor_Nombre
            FROM clientes c
            LEFT JOIN proveedores p ON (c.ID_Proveedor_Vinculado = p.ID_Proveedor OR p.ID_Cliente_Vinculado = c.ID_Cliente)
            WHERE c.ID_Cliente = %s AND c.ID_Empresa = %s
            LIMIT 1
            """,
            (id_cliente, id_empresa),
        )
        vinc = cursor.fetchone() or {}
        if not id_proveedor:
            id_proveedor = vinc.get('ID_Proveedor')
        cli_nombre = vinc.get('Cliente_Nombre') or f'Cliente #{id_cliente}'
        prov_nombre = vinc.get('Proveedor_Nombre') or (f'Proveedor #{id_proveedor}' if id_proveedor else 'N/A')

    if not id_proveedor:
        raise CruceValidationError('No se pudo identificar el proveedor del cruce histórico.')

    # Bloquear proveedor y cliente
    cursor.execute("SELECT ID_Proveedor FROM proveedores WHERE ID_Proveedor = %s AND (ID_Empresa = %s OR ID_Empresa IS NULL) FOR UPDATE", (id_proveedor, id_empresa))
    if id_cliente:
        cursor.execute("SELECT ID_Cliente FROM clientes WHERE ID_Cliente = %s AND ID_Empresa = %s FOR UPDATE", (id_cliente, id_empresa))

    # 1. Localizar filas históricas en abonos_proveedores_detalle y pagos_cuentaspagar
    conds_apd = [
        "apd.ID_Proveedor = %s",
        "COALESCE(apd.Estado, 'Activo') = 'Activo'",
        "apd.ID_Cruce IS NULL",
        "(COALESCE(apd.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(apd.Comentarios, '') LIKE '%%Cruce de Cuentas%%')",
    ]
    params_apd = [id_proveedor]

    conds_pcp = [
        "cpp.ID_Proveedor = %s",
        "cpp.ID_Empresa = %s",
        "COALESCE(pcp.Estado, 'Activo') = 'Activo'",
        "pcp.ID_Cruce IS NULL",
        "(COALESCE(pcp.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(pcp.Comentarios, '') LIKE '%%Cruce de Cuentas%%')",
    ]
    params_pcp = [id_proveedor, id_empresa]

    if id_movimiento_compra is not None:
        patron = f"%Compra #{id_movimiento_compra}%"
        conds_apd.append("COALESCE(apd.Comentarios, '') LIKE %s")
        params_apd.append(patron)
        conds_pcp.append("COALESCE(pcp.Comentarios, '') LIKE %s")
        params_pcp.append(patron)
    if cxp_ids_filtro:
        ph = ','.join(['%s'] * len(cxp_ids_filtro))
        conds_apd.append(f"apd.ID_CuentaPagar IN ({ph})")
        params_apd.extend(cxp_ids_filtro)
        conds_pcp.append(f"pcp.ID_Cuenta IN ({ph})")
        params_pcp.extend(cxp_ids_filtro)
    if comentario_ref:
        conds_apd.append("COALESCE(apd.Comentarios, '') = %s")
        params_apd.append(comentario_ref)
        conds_pcp.append("COALESCE(pcp.Comentarios, '') = %s")
        params_pcp.append(comentario_ref)
    if fecha_minuto:
        conds_apd.append("DATE_FORMAT(apd.Fecha, '%Y-%m-%d %H:%i') = %s")
        params_apd.append(fecha_minuto)
        conds_pcp.append("DATE_FORMAT(pcp.Fecha, '%Y-%m-%d %H:%i') = %s")
        params_pcp.append(fecha_minuto)

    cursor.execute(
        f"""
        SELECT apd.ID_Detalle, apd.ID_CuentaPagar, apd.Monto_Aplicado, apd.Fecha, apd.Comentarios
        FROM abonos_proveedores_detalle apd
        WHERE {' AND '.join(conds_apd)}
        FOR UPDATE
        """,
        tuple(params_apd),
    )
    apd_rows = cursor.fetchall() or []

    cursor.execute(
        f"""
        SELECT pcp.ID_Pago, pcp.ID_Cuenta, pcp.Monto, pcp.Fecha, pcp.Comentarios
        FROM pagos_cuentaspagar pcp
        INNER JOIN cuentas_por_pagar cpp ON pcp.ID_Cuenta = cpp.ID_Cuenta
        WHERE {' AND '.join(conds_pcp)}
        FOR UPDATE
        """,
        tuple(params_pcp),
    )
    pcp_rows = cursor.fetchall() or []

    if not apd_rows and not pcp_rows:
        raise CruceValidationError('No se encontraron registros activos para este cruce histórico.')

    ref_cxp_rows = apd_rows if apd_rows else pcp_rows
    fecha_origen = ref_cxp_rows[0].get('Fecha')
    comentario_origen = ref_cxp_rows[0].get('Comentarios') or ''
    sufijo_obs = _extraer_sufijo_observacion_cruce(comentario_origen)
    monto_cxp_total = sum(_to_dec(r.get('Monto_Aplicado' if apd_rows else 'Monto')) for r in ref_cxp_rows)

    # 2. Localizar filas espejo en lado CxC (excepto si fue un 'Compensación contable por compra ya cruzada' unilateral)
    es_saldar_unilateral = 'compra ya cruzada contra saldo de cliente' in comentario_origen.lower()
    pcc_rows = []
    ag_rows = []

    if id_cliente and not es_saldar_unilateral:
        conds_pcc = [
            "cxc.ID_Cliente = %s",
            "cxc.ID_Empresa = %s",
            "COALESCE(pc.Estado, 'Activo') = 'Activo'",
            "pc.ID_Cruce IS NULL",
            "(COALESCE(pc.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(pc.Comentarios, '') LIKE '%%Cruce de Cuentas%%')",
        ]
        params_pcc = [id_cliente, id_empresa]

        if id_movimiento_compra is not None:
            conds_pcc.append("COALESCE(pc.Comentarios, '') LIKE %s")
            params_pcc.append(f"%Compra #{id_movimiento_compra}%")
        elif sufijo_obs:
            conds_pcc.append("COALESCE(pc.Comentarios, '') LIKE %s")
            params_pcc.append(f"%{sufijo_obs}%")

        if fecha_origen:
            conds_pcc.append("ABS(TIMESTAMPDIFF(SECOND, pc.Fecha, %s)) <= 60")
            params_pcc.append(fecha_origen)

        cursor.execute(
            f"""
            SELECT pc.ID_Pago, pc.ID_Movimiento, pc.Monto, pc.Fecha, pc.Comentarios
            FROM pagos_cuentascobrar pc
            INNER JOIN cuentas_por_cobrar cxc ON pc.ID_Movimiento = cxc.ID_Movimiento
            WHERE {' AND '.join(conds_pcc)}
            FOR UPDATE
            """,
            tuple(params_pcc),
        )
        pcc_rows = cursor.fetchall() or []

        # Buscar filas pareadas en abonos_general
        if pcc_rows:
            cxc_mov_ids = list({r['ID_Movimiento'] for r in pcc_rows})
            ph_cxc = ','.join(['%s'] * len(cxc_mov_ids))
            cursor.execute(
                f"""
                SELECT ag.ID_Detalle, ag.ID_CuentaCobrar, ag.Monto_Aplicado, ag.Fecha
                FROM abonos_general ag
                WHERE ag.ID_Cliente = %s
                  AND ag.ID_CuentaCobrar IN ({ph_cxc})
                  AND COALESCE(ag.Estado, 'Activo') = 'Activo'
                  AND ag.ID_Cruce IS NULL
                  AND (ag.caja_movimientos = 'Cruce de Cuentas' OR ag.caja_movimientos LIKE '%%Cruce%%')
                  AND ABS(TIMESTAMPDIFF(SECOND, ag.Fecha, %s)) <= 60
                FOR UPDATE
                """,
                (id_cliente,) + tuple(cxc_mov_ids) + (fecha_origen,),
            )
            ag_rows = cursor.fetchall() or []

    # 3. Crear registro maestro retroactivo en cruces_cuentas (Estado='Anulado') para auditoría total
    id_cruce_audit = crear_registro_cruce(
        cursor=cursor,
        id_empresa=id_empresa,
        id_cliente=id_cliente or 0,
        id_proveedor=id_proveedor,
        monto_total=float(monto_cxp_total),
        origen='COMPRA_HIST' if id_movimiento_compra is not None else 'HISTORICO',
        id_origen=id_movimiento_compra,
        observacion=f"[HISTÓRICO] {comentario_origen}"[:1000],
        id_usuario=id_usuario,
        estado='Anulado',
        id_usuario_anula=id_usuario,
        motivo_anulacion=motivo_limpio,
        fecha=fecha_origen,
    )

    # 4. Marcar las filas encontradas como 'Anulado' y enlazarlas a id_cruce_audit (cero DELETE)
    if apd_rows:
        apd_ids = [r['ID_Detalle'] for r in apd_rows]
        ph = ','.join(['%s'] * len(apd_ids))
        cursor.execute(
            f"""
            UPDATE abonos_proveedores_detalle
            SET Estado = 'Anulado', ID_Cruce = %s, Fecha_Anulacion = NOW(),
                ID_Usuario_Anula = %s, Motivo_Anulacion = %s
            WHERE ID_Detalle IN ({ph})
            """,
            (id_cruce_audit, id_usuario, motivo_limpio[:500]) + tuple(apd_ids),
        )
    if pcp_rows:
        pcp_ids = [r['ID_Pago'] for r in pcp_rows]
        ph = ','.join(['%s'] * len(pcp_ids))
        cursor.execute(
            f"""
            UPDATE pagos_cuentaspagar
            SET Estado = 'Anulado', ID_Cruce = %s, Fecha_Anulacion = NOW(),
                ID_Usuario_Anula = %s, Motivo_Anulacion = %s
            WHERE ID_Pago IN ({ph})
            """,
            (id_cruce_audit, id_usuario, motivo_limpio[:500]) + tuple(pcp_ids),
        )
    if pcc_rows:
        pcc_ids = [r['ID_Pago'] for r in pcc_rows]
        ph = ','.join(['%s'] * len(pcc_ids))
        cursor.execute(
            f"""
            UPDATE pagos_cuentascobrar
            SET Estado = 'Anulado', ID_Cruce = %s, Fecha_Anulacion = NOW(),
                ID_Usuario_Anula = %s, Motivo_Anulacion = %s
            WHERE ID_Pago IN ({ph})
            """,
            (id_cruce_audit, id_usuario, motivo_limpio[:500]) + tuple(pcc_ids),
        )
    if ag_rows:
        ag_ids = [r['ID_Detalle'] for r in ag_rows]
        ph = ','.join(['%s'] * len(ag_ids))
        cursor.execute(
            f"""
            UPDATE abonos_general
            SET Estado = 'Anulado', ID_Cruce = %s, Fecha_Anulacion = NOW(),
                ID_Usuario_Anula = %s, Motivo_Anulacion = %s
            WHERE ID_Detalle IN ({ph})
            """,
            (id_cruce_audit, id_usuario, motivo_limpio[:500]) + tuple(ag_ids),
        )

    # 5. Restaurar saldos exactos en CxP (sin duplicar entre apd y pcp)
    deltas_cxp = {}
    for r in ref_cxp_rows:
        cid = r.get('ID_CuentaPagar' if apd_rows else 'ID_Cuenta')
        m_val = _to_dec(r.get('Monto_Aplicado' if apd_rows else 'Monto'))
        deltas_cxp[cid] = deltas_cxp.get(cid, Decimal('0.00')) + m_val

    cxp_restauradas = []
    for cid, monto_d in deltas_cxp.items():
        res_cxp = recalcular_estado_cuenta_pagar(cursor, cid, id_empresa, delta_restaurar=monto_d)
        if res_cxp:
            res_cxp['monto_revertido'] = float(monto_d)
            cxp_restauradas.append(res_cxp)

    # 6. Restaurar saldos exactos en CxC (sin duplicar entre ag y pcc)
    ref_cxc_rows = pcc_rows if pcc_rows else ag_rows
    deltas_cxc = {}
    for r in ref_cxc_rows:
        mid = r.get('ID_Movimiento' if pcc_rows else 'ID_CuentaCobrar')
        m_val = _to_dec(r.get('Monto' if pcc_rows else 'Monto_Aplicado'))
        deltas_cxc[mid] = deltas_cxc.get(mid, Decimal('0.00')) + m_val

    cxc_restauradas = []
    for mid, monto_d in deltas_cxc.items():
        res_cxc = recalcular_estado_cuenta_cobrar(cursor, mid, id_empresa, delta_restaurar=monto_d)
        if res_cxc:
            res_cxc['monto_revertido'] = float(monto_d)
            cxc_restauradas.append(res_cxc)

    # 7. Recalcular saldos totales exactos
    nuevo_saldo_prov = recalcular_saldo_proveedor(cursor, id_proveedor, id_empresa)
    nuevo_saldo_cli = recalcular_saldo_cliente(cursor, id_cliente, id_empresa) if id_cliente else 0.0

    return {
        'success': True,
        'id_cruce': id_cruce_audit,
        'es_historico': True,
        'monto_revertido': float(monto_cxp_total),
        'cliente_nombre': cli_nombre,
        'proveedor_nombre': prov_nombre,
        'cxp_restauradas': cxp_restauradas,
        'cxc_restauradas': cxc_restauradas,
        'nuevo_saldo_proveedor': nuevo_saldo_prov,
        'nuevo_saldo_cliente': nuevo_saldo_cli,
    }


def listar_cruces_contraparte(cursor, id_cliente, id_proveedor, id_empresa):
    """
    Lista todos los cruces de una contraparte para el panel de Cruce de Cuentas:
    - Cruces maestros registrados en `cruces_cuentas` (Activos y Anulados, con detalle de auditoría).
    - Cruces históricos previos a la migración (`ID_Cruce IS NULL` y `Estado = 'Activo'`).
    """
    resultado = []

    cursor.execute(
        """
        SELECT
            cc.ID_Cruce,
            cc.Monto_Total,
            cc.Origen,
            cc.ID_Origen,
            cc.Observacion,
            cc.Fecha,
            cc.Estado,
            cc.Fecha_Anulacion,
            cc.Motivo_Anulacion,
            COALESCE(u_crea.NombreUsuario, 'Sistema') AS Usuario_Creacion,
            COALESCE(u_anula.NombreUsuario, '') AS Usuario_Anulacion
        FROM cruces_cuentas cc
        LEFT JOIN usuarios u_crea ON cc.ID_Usuario_Creacion = u_crea.ID_Usuario
        LEFT JOIN usuarios u_anula ON cc.ID_Usuario_Anula = u_anula.ID_Usuario
        WHERE cc.ID_Empresa = %s
          AND cc.ID_Cliente = %s
          AND cc.ID_Proveedor = %s
        ORDER BY cc.Fecha DESC, cc.ID_Cruce DESC
        LIMIT 100
        """,
        (id_empresa, id_cliente, id_proveedor),
    )
    for row in cursor.fetchall() or []:
        f_dt = row.get('Fecha')
        resultado.append({
            'id_cruce': row['ID_Cruce'],
            'es_historico': False,
            'fecha': f_dt.strftime('%d/%m/%Y %H:%M') if f_dt else 'N/A',
            '_sort_ts': f_dt.timestamp() if hasattr(f_dt, 'timestamp') else 0,
            'monto': float(row.get('Monto_Total') or 0.0),
            'origen': row.get('Origen') or 'MANUAL',
            'id_origen': row.get('ID_Origen'),
            'observacion': row.get('Observacion') or '',
            'usuario': row.get('Usuario_Creacion') or 'Sistema',
            'estado': row.get('Estado') or 'Activo',
            'fecha_anulacion': row['Fecha_Anulacion'].strftime('%d/%m/%Y %H:%M') if row.get('Fecha_Anulacion') else '',
            'usuario_anulacion': row.get('Usuario_Anulacion') or '',
            'motivo_anulacion': row.get('Motivo_Anulacion') or '',
            'comentario_ref': '',
            'fecha_minuto': '',
        })

    # Cruces históricos aún activos sin ID_Cruce
    cursor.execute(
        """
        SELECT
            DATE_FORMAT(apd.Fecha, '%Y-%m-%d %H:%i') AS fecha_minuto,
            MAX(apd.Fecha) AS Fecha_Max,
            COALESCE(apd.Comentarios, '') AS Comentarios,
            SUM(apd.Monto_Aplicado) AS Monto_Total,
            COUNT(*) AS Filas,
            COALESCE(MAX(u.NombreUsuario), 'Sistema') AS Usuario_Creacion
        FROM abonos_proveedores_detalle apd
        LEFT JOIN usuarios u ON apd.ID_Usuario = u.ID_Usuario
        WHERE apd.ID_Proveedor = %s
          AND COALESCE(apd.Estado, 'Activo') = 'Activo'
          AND apd.ID_Cruce IS NULL
          AND (COALESCE(apd.Detalles_Metodo, '') LIKE '%%Cruce de Cuentas%%' OR COALESCE(apd.Comentarios, '') LIKE '%%Cruce de Cuentas%%')
        GROUP BY DATE_FORMAT(apd.Fecha, '%Y-%m-%d %H:%i'), COALESCE(apd.Comentarios, '')
        ORDER BY Fecha_Max DESC
        LIMIT 100
        """,
        (id_proveedor,),
    )
    for row in cursor.fetchall() or []:
        f_dt = row.get('Fecha_Max')
        coment = row.get('Comentarios') or ''
        m_comp = re.search(r'Compra\s*#(\d+)', coment, re.IGNORECASE)
        resultado.append({
            'id_cruce': None,
            'es_historico': True,
            'fecha': f_dt.strftime('%d/%m/%Y %H:%M') if f_dt else row.get('fecha_minuto') or 'N/A',
            '_sort_ts': f_dt.timestamp() if hasattr(f_dt, 'timestamp') else 0,
            'monto': float(row.get('Monto_Total') or 0.0),
            'origen': 'COMPRA_HIST' if m_comp else 'HISTORICO',
            'id_origen': int(m_comp.group(1)) if m_comp else None,
            'observacion': coment,
            'usuario': row.get('Usuario_Creacion') or 'Sistema',
            'estado': 'Activo',
            'fecha_anulacion': '',
            'usuario_anulacion': '',
            'motivo_anulacion': '',
            'comentario_ref': coment,
            'fecha_minuto': row.get('fecha_minuto') or '',
        })

    resultado.sort(key=lambda x: (x['_sort_ts'], x['id_cruce'] or 0), reverse=True)
    for r in resultado:
        r.pop('_sort_ts', None)
    return resultado
