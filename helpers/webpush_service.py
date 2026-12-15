# -*- coding: utf-8 -*-
"""
Servicio de Web Push (RFC 8030 / VAPID) para enviar notificaciones nativas
fuera de la aplicación (en segundo plano o con el navegador/PWA cerrado).
Almacena llaves VAPID y suscripciones en la tabla existente `config_sistema`
sin crear ni modificar tablas en la base de datos.
"""
import base64
import hashlib
import json
import logging
import os
import threading
from datetime import datetime

from config.database import get_db_cursor

logger = logging.getLogger(__name__)

try:
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid01
    from cryptography.hazmat.primitives import serialization
    WEBPUSH_DISPONIBLE = True
except Exception:
    webpush = None
    WebPushException = Exception
    Vapid01 = None
    serialization = None
    WEBPUSH_DISPONIBLE = False

VAPID_PUBLIC_KEY_NAME = 'webpush_vapid_public'
VAPID_PRIVATE_KEY_NAME = 'webpush_vapid_private'
SUB_KEY_PREFIX = 'webpush_sub_'

_vapid_cache_lock = threading.Lock()
_vapid_cache = {'public_key': None, 'private_pem': None}


def _sub_key_for_endpoint(endpoint):
    digest = hashlib.sha256(str(endpoint).encode('utf-8')).hexdigest()[:24]
    return f"{SUB_KEY_PREFIX}{digest}"


def _generar_par_vapid():
    if not WEBPUSH_DISPONIBLE:
        return None, None
    v = Vapid01()
    v.generate_keys()
    pub_bytes = v.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = base64.urlsafe_b64encode(pub_bytes).decode('ascii').rstrip('=')
    priv_pem = v.private_pem().decode('ascii')
    return pub_b64, priv_pem


def obtener_llaves_vapid():
    """
    Obtiene (o genera y persiste en `config_sistema`) el par de llaves VAPID.
    Respeta variables de entorno VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY si están definidas.
    """
    if not WEBPUSH_DISPONIBLE:
        return None, None

    env_pub = (os.environ.get('VAPID_PUBLIC_KEY') or '').strip()
    env_priv = (os.environ.get('VAPID_PRIVATE_KEY') or '').strip()
    if env_pub and env_priv:
        return env_pub, env_priv

    with _vapid_cache_lock:
        if _vapid_cache['public_key'] and _vapid_cache['private_pem']:
            return _vapid_cache['public_key'], _vapid_cache['private_pem']

        try:
            with get_db_cursor(commit=False) as cursor:
                cursor.execute(
                    "SELECT llave, valor FROM config_sistema WHERE llave IN (%s, %s)",
                    (VAPID_PUBLIC_KEY_NAME, VAPID_PRIVATE_KEY_NAME),
                )
                rows = {r['llave']: (r.get('valor') or '').strip() for r in (cursor.fetchall() or [])}
                pub = rows.get(VAPID_PUBLIC_KEY_NAME)
                priv = rows.get(VAPID_PRIVATE_KEY_NAME)
                if pub and priv:
                    _vapid_cache['public_key'] = pub
                    _vapid_cache['private_pem'] = priv
                    return pub, priv
        except Exception:
            logger.exception("Error leyendo llaves VAPID desde config_sistema")

        pub, priv = _generar_par_vapid()
        if not pub or not priv:
            return None, None

        try:
            with get_db_cursor(commit=True) as cursor:
                cursor.execute(
                    """
                    INSERT INTO config_sistema (llave, valor, descripcion)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE valor = VALUES(valor)
                    """,
                    (VAPID_PUBLIC_KEY_NAME, pub, 'Llave pública VAPID para Web Push'),
                )
                cursor.execute(
                    """
                    INSERT INTO config_sistema (llave, valor, descripcion)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE valor = VALUES(valor)
                    """,
                    (VAPID_PRIVATE_KEY_NAME, priv, 'Llave privada VAPID para Web Push'),
                )
        except Exception:
            logger.exception("No se pudieron persistir llaves VAPID en config_sistema")

        _vapid_cache['public_key'] = pub
        _vapid_cache['private_pem'] = priv
        return pub, priv


def guardar_suscripcion_push(subscription_data, user_id, rol, id_empresa):
    """Guarda o actualiza la suscripción Web Push de un navegador/dispositivo en `config_sistema`."""
    if not isinstance(subscription_data, dict):
        return False
    endpoint = (subscription_data.get('endpoint') or '').strip()
    keys = subscription_data.get('keys') or {}
    p256dh = (keys.get('p256dh') or '').strip()
    auth = (keys.get('auth') or '').strip()
    if not endpoint or not p256dh or not auth:
        return False

    llave = _sub_key_for_endpoint(endpoint)
    registro = {
        'endpoint': endpoint,
        'keys': {'p256dh': p256dh, 'auth': auth},
        'user_id': int(user_id) if user_id is not None else None,
        'rol': str(rol or ''),
        'id_empresa': int(id_empresa or 1),
        'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }

    with get_db_cursor(commit=True) as cursor:
        cursor.execute(
            """
            INSERT INTO config_sistema (llave, valor, descripcion)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE valor = VALUES(valor), descripcion = VALUES(descripcion)
            """,
            (
                llave,
                json.dumps(registro, ensure_ascii=False),
                f"Suscripción Web Push ({registro['rol']} · Emp {registro['id_empresa']})",
            ),
        )
    return True


def eliminar_suscripcion_push(endpoint):
    """Elimina una suscripción Web Push expirada o cancelada desde `config_sistema`."""
    if not endpoint:
        return False
    llave = _sub_key_for_endpoint(endpoint)
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("DELETE FROM config_sistema WHERE llave = %s", (llave,))
        return True
    except Exception:
        logger.exception("Error eliminando suscripción Web Push %s", llave)
        return False


def _obtener_suscripciones_empresa(id_empresa, roles=('Administrador', 'Bodega')):
    suscripciones = []
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute(
                "SELECT llave, valor FROM config_sistema WHERE llave LIKE %s",
                (f"{SUB_KEY_PREFIX}%",),
            )
            for row in (cursor.fetchall() or []):
                try:
                    data = json.loads(row.get('valor') or '{}')
                except Exception:
                    continue
                if int(data.get('id_empresa') or 1) != int(id_empresa or 1):
                    continue
                if roles and data.get('rol') not in roles:
                    continue
                if data.get('endpoint') and data.get('keys'):
                    suscripciones.append(data)
    except Exception:
        logger.exception("Error leyendo suscripciones Web Push de config_sistema")
    return suscripciones


def enviar_push_a_suscripcion(subscription_info, payload):
    """Envía un mensaje Web Push cifrado a una suscripción específica. Devuelve (ok, status_code)."""
    if not WEBPUSH_DISPONIBLE:
        return False, 0

    _, priv_pem = obtener_llaves_vapid()
    if not priv_pem:
        return False, 0

    vapid_subject = (os.environ.get('VAPID_SUBJECT') or 'mailto:notificaciones@ferdel.local').strip()
    try:
        vapid_obj = Vapid01.from_pem(priv_pem.encode('ascii')) if 'BEGIN' in priv_pem else priv_pem
        webpush(
            subscription_info={
                'endpoint': subscription_info['endpoint'],
                'keys': subscription_info['keys'],
            },
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=vapid_obj,
            vapid_claims={'sub': vapid_subject},
            ttl=3600,
        )
        return True, 201
    except WebPushException as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
        if status in (404, 410):
            eliminar_suscripcion_push(subscription_info.get('endpoint'))
        else:
            logger.warning("Fallo envío Web Push (status=%s): %s", status, exc)
        return False, status or 0
    except Exception:
        logger.exception("Error inesperado enviando Web Push")
        return False, 0


def enviar_push_nuevo_pedido_async(
    id_empresa,
    id_pedido,
    cliente,
    total_productos=1,
    tiene_precio_personalizado=False,
    url='/admin/dashboard',
):
    """Dispara en segundo plano notificaciones Web Push a todos los dispositivos Admin y Bodega suscritos."""
    if not WEBPUSH_DISPONIBLE:
        return

    titulo = (
        f"Pedido #{id_pedido} · Precio personalizado"
        if tiene_precio_personalizado
        else f"Nuevo Pedido #{id_pedido}"
    )
    cuerpo = f"{cliente or 'Cliente'} · {int(total_productos or 1)} producto(s) pendiente(s) de facturar"
    payload = {
        'title': titulo,
        'body': cuerpo,
        'url': url,
        'tag': f"ferdel-ped-{id_pedido}",
        'id_pedido': int(id_pedido),
    }

    def _worker():
        subs = _obtener_suscripciones_empresa(id_empresa)
        for sub in subs:
            enviar_push_a_suscripcion(sub, payload)

    t = threading.Thread(target=_worker, daemon=True, name=f"webpush-ped-{id_pedido}")
    t.start()
