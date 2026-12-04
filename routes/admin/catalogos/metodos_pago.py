# -*- coding: utf-8 -*-
import logging
from flask import render_template, redirect, url_for, request, flash
from config.database import get_db_cursor
from auth.decorators import admin_required
from helpers.bitacora import bitacora_decorator
from .. import admin_bp

logger = logging.getLogger(__name__)

METODOS_PROTEGIDOS_NOMBRES = {'efectivo', 'cruce de cuentas'}


def _es_metodo_protegido(id_metodo, nombre):
    return id_metodo == 1 or (nombre or '').strip().lower() in METODOS_PROTEGIDOS_NOMBRES


@admin_bp.route('/admin/catalog/metodospagos/metodo-pagos', methods=['GET'])
@admin_required
@bitacora_decorator("METODOS-PAGO")
def admin_metodos_pago():
    try:
        with get_db_cursor(commit=False) as cursor:
            cursor.execute("""
                SELECT ID_MetodoPago, Nombre
                FROM metodos_pago
                ORDER BY ID_MetodoPago DESC
            """)
            metodos = cursor.fetchall()
            return render_template(
                'admin/catalog/metodospagos/metodo_pagos.html',
                metodos=metodos
            )
    except Exception:
        logger.exception("Error al cargar métodos de pago")
        flash("Error al cargar métodos de pago.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/admin/catalog/metodospagos/crear', methods=['POST'])
@admin_required
@bitacora_decorator("METODOS-PAGO-CREAR")
def admin_metodos_pago_crear():
    try:
        nombre = (request.form.get('nombre') or '').strip()

        if not nombre:
            flash("El nombre del método de pago es requerido", "danger")
            return redirect(url_for('admin.admin_metodos_pago'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_MetodoPago
                FROM metodos_pago
                WHERE LOWER(Nombre) = LOWER(%s)
            """, (nombre,))
            if cursor.fetchone():
                flash("Ya existe un método de pago con ese nombre.", "warning")
                return redirect(url_for('admin.admin_metodos_pago'))

            cursor.execute("""
                INSERT INTO metodos_pago (Nombre)
                VALUES (%s)
            """, (nombre,))

        flash("Método de pago creado exitosamente", "success")
    except Exception:
        logger.exception("Error al crear método de pago")
        flash("Error al crear el método de pago.", "danger")
    return redirect(url_for('admin.admin_metodos_pago'))


@admin_bp.route('/admin/catalog/metodospagos/editar/<int:id>', methods=['GET', 'POST'])
@admin_required
@bitacora_decorator("METODOS-PAGO-EDITAR")
def admin_metodos_pago_editar(id):
    try:
        if request.method == 'GET':
            with get_db_cursor(commit=False) as cursor:
                cursor.execute("""
                    SELECT ID_MetodoPago, Nombre
                    FROM metodos_pago
                    WHERE ID_MetodoPago = %s
                """, (id,))
                metodo = cursor.fetchone()

                if not metodo:
                    flash("Método de pago no encontrado.", "danger")
                    return redirect(url_for('admin.admin_metodos_pago'))

                return render_template(
                    'admin/catalog/metodospagos/editar_metodo_pago.html',
                    metodo=metodo
                )

        nombre = (request.form.get('nombre') or '').strip()

        if not nombre:
            flash("El nombre del método de pago es requerido", "danger")
            return redirect(url_for('admin.admin_metodos_pago'))

        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_MetodoPago, Nombre
                FROM metodos_pago
                WHERE ID_MetodoPago = %s
            """, (id,))
            metodo_actual = cursor.fetchone()

            if not metodo_actual:
                flash("Método de pago no encontrado.", "danger")
                return redirect(url_for('admin.admin_metodos_pago'))

            nombre_actual = (metodo_actual.get('Nombre') or '').strip()
            if _es_metodo_protegido(id, nombre_actual) and nombre.lower() != nombre_actual.lower():
                flash("No se puede renombrar este método de pago reservado del sistema.", "danger")
                return redirect(url_for('admin.admin_metodos_pago'))

            cursor.execute("""
                SELECT ID_MetodoPago
                FROM metodos_pago
                WHERE LOWER(Nombre) = LOWER(%s) AND ID_MetodoPago != %s
            """, (nombre, id))
            if cursor.fetchone():
                flash("Ya existe otro método de pago con ese nombre.", "warning")
                return redirect(url_for('admin.admin_metodos_pago'))

            cursor.execute("""
                UPDATE metodos_pago
                SET Nombre = %s
                WHERE ID_MetodoPago = %s
            """, (nombre, id))

        flash("Método de pago actualizado exitosamente", "success")
        return redirect(url_for('admin.admin_metodos_pago'))

    except Exception:
        logger.exception("Error al editar método de pago %s", id)
        flash("Error al editar el método de pago.", "danger")
        return redirect(url_for('admin.admin_metodos_pago'))


@admin_bp.route('/admin/catalog/metodospagos/eliminar/<int:id>', methods=['POST'])
@admin_required
@bitacora_decorator("METODOS-PAGO-ELIMINAR")
def admin_metodos_pago_eliminar(id):
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.execute("""
                SELECT ID_MetodoPago, Nombre
                FROM metodos_pago
                WHERE ID_MetodoPago = %s
            """, (id,))
            metodo = cursor.fetchone()

            if not metodo:
                flash("Método de pago no encontrado.", "danger")
                return redirect(url_for('admin.admin_metodos_pago'))

            if _es_metodo_protegido(id, metodo.get('Nombre')):
                flash("No se puede eliminar este método de pago reservado del sistema.", "danger")
                return redirect(url_for('admin.admin_metodos_pago'))

            cursor.execute("""
                DELETE FROM metodos_pago
                WHERE ID_MetodoPago = %s
            """, (id,))

        flash("Método de pago eliminado exitosamente", "success")

    except Exception as e:
        if getattr(e, 'errno', None) == 1451 or "foreign key constraint" in str(e).lower():
            flash("No se puede eliminar el método de pago porque está asociado a otros registros.", "danger")
        else:
            logger.exception("Error al eliminar método de pago %s", id)
            flash("Error al eliminar el método de pago.", "danger")

    return redirect(url_for('admin.admin_metodos_pago'))
