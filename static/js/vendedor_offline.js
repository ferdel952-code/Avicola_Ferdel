/**
 * Motor Offline Unificado para el Módulo de Vendedor (FerDel PWA)
 * - Precacheo automático de todas las pantallas y datos de consulta del vendedor
 * - Cola IndexedDB para Cliente Rápido, Cobros/Abonos, Gastos en Efectivo y Combustible
 * - Sincronización ordenada (Clientes -> Ventas -> Abonos -> Gastos -> Combustible)
 * - Barra global de estado y sincronización visible en todas las pantallas del vendedor
 */
(function () {
    'use strict';

    const DB_NAME = 'FerDelOfflineQueue';
    const DB_VERSION = 1;
    const STORE_OPS = 'ops';

    const VENTAS_DB_NAME = 'VentasApp';
    const VENTAS_STORE_NAME = 'ventas_offline';

    const PRECACHE_TIMESTAMP_KEY = 'ferdel_vendedor_precache_ts';
    const PRECACHE_TTL_MS = 10 * 60 * 1000; // 10 minutos

    const VENDEDOR_PRECACHE_URLS = [
        '/vendedor/dashboard',
        '/vendedor/vendedor/mis-rutas',
        '/vendedor/vendedor/inventario',
        '/vendedor/vendedor/clientes',
        '/vendedor/vendedor/ventas',
        '/vendedor/vendedor/abonos',
        '/vendedor/caja/mis_movimientos',
        '/vendedor/vendedor/gastos?precache=1',
        '/vendedor/venta/crear?precache=1',
        '/vendedor/api/vendedor/metodos_pago',
        '/vendedor/api/vendedor/sincronizar_inventario',
        '/vendedor/api/vendedor/sincronizar_clientes_saldos',
        '/vendedor/api/vendedor/sincronizar_ultimos_precios',
        '/vendedor/api/asignacion_actual',
        '/vendedor/api/resumen_diario'
    ];

    let isSyncing = false;
    let dbPromise = null;

    function formatCurrency(val) {
        const num = parseFloat(val) || 0;
        return 'C$' + num.toLocaleString('es-NI', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        });
    }

    function escapeHtml(text) {
        return String(text || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function notify(icon, title, text) {
        if (typeof Swal !== 'undefined') {
            return Swal.fire({
                icon: icon,
                title: title,
                html: text,
                confirmButtonText: 'Entendido',
                confirmButtonColor: '#2c5e2e'
            });
        }
        alert(title + (text ? '\n' + text.replace(/<[^>]+>/g, '') : ''));
        return Promise.resolve();
    }

    function openQueueDB() {
        if (dbPromise) return dbPromise;
        dbPromise = new Promise((resolve, reject) => {
            if (!('indexedDB' in window)) {
                reject(new Error('IndexedDB no soportado'));
                return;
            }
            const req = indexedDB.open(DB_NAME, DB_VERSION);
            req.onupgradeneeded = function (event) {
                const db = event.target.result;
                if (!db.objectStoreNames.contains(STORE_OPS)) {
                    const store = db.createObjectStore(STORE_OPS, { keyPath: 'id' });
                    store.createIndex('type', 'type', { unique: false });
                    store.createIndex('status', 'status', { unique: false });
                }
            };
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
        });
        return dbPromise;
    }

    async function getAllOperations() {
        try {
            const db = await openQueueDB();
            return await new Promise((resolve, reject) => {
                const tx = db.transaction(STORE_OPS, 'readonly');
                const req = tx.objectStore(STORE_OPS).getAll();
                req.onsuccess = () => resolve(req.result || []);
                req.onerror = () => reject(req.error);
            });
        } catch (e) {
            console.warn('[FerDelOffline] Error leyendo cola:', e);
            return [];
        }
    }

    async function saveOperationRecord(record) {
        const db = await openQueueDB();
        return await new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_OPS, 'readwrite');
            tx.objectStore(STORE_OPS).put(record);
            tx.oncomplete = () => resolve(record);
            tx.onerror = () => reject(tx.error);
        });
    }

    async function deleteOperation(id) {
        const db = await openQueueDB();
        return await new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_OPS, 'readwrite');
            tx.objectStore(STORE_OPS).delete(id);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => reject(tx.error);
        });
    }

    async function getPendingOperations() {
        const all = await getAllOperations();
        return all
            .filter(op => op.status === 'pending')
            .sort((a, b) => new Date(a.createdAt) - new Date(b.createdAt));
    }

    async function queueOperation(type, payload, summary) {
        const record = {
            id: type + '_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
            type: type,
            payload: payload,
            summary: summary || '',
            status: 'pending',
            createdAt: new Date().toISOString(),
            error: null
        };
        await saveOperationRecord(record);
        window.dispatchEvent(new CustomEvent('ferdel-offline-queue-updated', { detail: record }));
        await renderGlobalSyncBar();
        return record;
    }

    // ===== Lectura / Escritura segura en IndexedDB de VentasApp (localForage) =====
    function readVentasAppKey(key) {
        return new Promise(resolve => {
            if (typeof localforage !== 'undefined') {
                try {
                    const inst = localforage.createInstance({
                        name: VENTAS_DB_NAME,
                        storeName: VENTAS_STORE_NAME
                    });
                    inst.getItem(key).then(val => resolve(val)).catch(() => resolve(null));
                    return;
                } catch (_) { /* fallback nativo */ }
            }

            if (!('indexedDB' in window)) {
                resolve(null);
                return;
            }

            try {
                const req = indexedDB.open(VENTAS_DB_NAME);
                req.onsuccess = function () {
                    const db = req.result;
                    if (!db.objectStoreNames.contains(VENTAS_STORE_NAME)) {
                        db.close();
                        resolve(null);
                        return;
                    }
                    try {
                        const tx = db.transaction(VENTAS_STORE_NAME, 'readonly');
                        const getReq = tx.objectStore(VENTAS_STORE_NAME).get(key);
                        getReq.onsuccess = () => {
                            const val = getReq.result;
                            db.close();
                            resolve(val !== undefined ? val : null);
                        };
                        getReq.onerror = () => {
                            db.close();
                            resolve(null);
                        };
                    } catch (_) {
                        db.close();
                        resolve(null);
                    }
                };
                req.onerror = () => resolve(null);
            } catch (_) {
                resolve(null);
            }
        });
    }

    function writeVentasAppKey(key, value) {
        return new Promise(resolve => {
            if (typeof localforage !== 'undefined') {
                try {
                    const inst = localforage.createInstance({
                        name: VENTAS_DB_NAME,
                        storeName: VENTAS_STORE_NAME
                    });
                    inst.setItem(key, value).then(() => resolve(true)).catch(() => resolve(false));
                    return;
                } catch (_) { /* fallback nativo */ }
            }

            if (!('indexedDB' in window)) {
                resolve(false);
                return;
            }

            try {
                const req = indexedDB.open(VENTAS_DB_NAME);
                req.onsuccess = function () {
                    const db = req.result;
                    if (!db.objectStoreNames.contains(VENTAS_STORE_NAME)) {
                        db.close();
                        resolve(false);
                        return;
                    }
                    try {
                        const tx = db.transaction(VENTAS_STORE_NAME, 'readwrite');
                        tx.objectStore(VENTAS_STORE_NAME).put(value, key);
                        tx.oncomplete = () => {
                            db.close();
                            resolve(true);
                        };
                        tx.onerror = () => {
                            db.close();
                            resolve(false);
                        };
                    } catch (_) {
                        db.close();
                        resolve(false);
                    }
                };
                req.onerror = () => resolve(false);
            } catch (_) {
                resolve(false);
            }
        });
    }

    async function getPendingVentasOffline() {
        const ventas = (await readVentasAppKey('ventas_offline')) || [];
        return Array.isArray(ventas) ? ventas.filter(v => v && v.estado === 'pendiente') : [];
    }

    async function limpiarDatosLocalesSincronizados() {
        try {
            const ventas = await readVentasAppKey('ventas_offline');
            if (Array.isArray(ventas)) {
                const soloPendientes = ventas.filter(v => v && v.estado === 'pendiente');
                if (soloPendientes.length !== ventas.length) {
                    await writeVentasAppKey('ventas_offline', soloPendientes);
                }
                if (soloPendientes.length === 0) {
                    await writeVentasAppKey('consecutivo_offline', 0);
                }
            }

            const abonosPend = await readVentasAppKey('abonos_pendientes');
            if (Array.isArray(abonosPend)) {
                const abonosRestantes = abonosPend.filter(a => a && a.estado === 'pendiente');
                if (abonosRestantes.length !== abonosPend.length) {
                    await writeVentasAppKey('abonos_pendientes', abonosRestantes);
                }
            }
        } catch (err) {
            console.warn('[FerDelOffline] Error limpiando datos locales sincronizados:', err);
        }
    }

    async function aplicarAbonoSaldoLocal(idCliente, montoAbono) {
        const cid = String(idCliente || '');
        const monto = parseFloat(montoAbono) || 0;
        if (!cid || monto <= 0) return false;

        try {
            const clientesLocal = await readVentasAppKey('clientes_saldos');
            if (!clientesLocal || typeof clientesLocal !== 'object') return false;

            let changed = false;
            const applyToObj = obj => {
                if (!obj || typeof obj !== 'object') return;
                const actual = parseFloat(obj.saldo_pendiente) || 0;
                obj.saldo_pendiente = Math.max(0, actual - monto);
                obj.ultima_actualizacion_offline = new Date().toISOString();
                changed = true;
            };

            if (clientesLocal.data && clientesLocal.data[cid]) {
                applyToObj(clientesLocal.data[cid]);
            }
            if (clientesLocal.clientes && clientesLocal.clientes[cid]) {
                applyToObj(clientesLocal.clientes[cid]);
            }
            if (Array.isArray(clientesLocal.lista)) {
                clientesLocal.lista.forEach(item => {
                    if (item && String(item.id) === cid) {
                        applyToObj(item);
                    }
                });
            }

            if (changed) {
                await writeVentasAppKey('clientes_saldos', clientesLocal);
            }
            return changed;
        } catch (err) {
            console.warn('[FerDelOffline] Error actualizando saldo local en clientes_saldos:', err);
            return false;
        }
    }

    // ===== Sincronización de Clientes Rápidos (siempre corre PRIMERO para remapear IDs) =====
    async function syncClientesRapidos() {
        if (!navigator.onLine) return { synced: 0, failed: 0, idMap: {} };

        const pending = (await getPendingOperations()).filter(op => op.type === 'cliente_rapido');
        const idMap = {};
        let synced = 0;
        let failed = 0;

        for (const op of pending) {
            try {
                const response = await fetch('/vendedor/api/vendedor/cliente/crear_rapido', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-Requested-With': 'XMLHttpRequest'
                    },
                    body: JSON.stringify({ nombre: op.payload.nombre })
                });

                const data = await response.json();
                if (response.ok && data.success && data.cliente && data.cliente.id) {
                    idMap[String(op.payload.temp_id)] = String(data.cliente.id);
                    await deleteOperation(op.id);
                    synced++;
                } else {
                    op.error = (data && data.error) || ('Error HTTP ' + response.status);
                    await saveOperationRecord(op);
                    failed++;
                }
            } catch (err) {
                op.error = err.message || 'Error de red';
                await saveOperationRecord(op);
                failed++;
            }
        }

        // Remapear temp_id -> real_id en ventas offline y en abonos pendientes
        const mappedKeys = Object.keys(idMap);
        if (mappedKeys.length > 0) {
            const ventas = await readVentasAppKey('ventas_offline');
            if (Array.isArray(ventas) && ventas.length > 0) {
                let changed = false;
                ventas.forEach(v => {
                    if (v && v.datos && v.datos.cliente && idMap[String(v.datos.cliente)]) {
                        v.datos.cliente = idMap[String(v.datos.cliente)];
                        changed = true;
                    }
                });
                if (changed) {
                    await writeVentasAppKey('ventas_offline', ventas);
                }
            }

            const restOps = await getPendingOperations();
            for (const op of restOps) {
                if (op.type === 'abono' && op.payload && idMap[String(op.payload.id_cliente)]) {
                    op.payload.id_cliente = parseInt(idMap[String(op.payload.id_cliente)], 10);
                    await saveOperationRecord(op);
                }
            }
        }

        return { synced, failed, idMap };
    }

    // ===== Sincronización de ventas offline desde cualquier pantalla fuera de venta_crear =====
    async function syncVentasOfflineGenerico() {
        const ventas = await readVentasAppKey('ventas_offline');
        if (!Array.isArray(ventas)) return { synced: 0, failed: 0 };

        let synced = 0;
        let failed = 0;
        let changed = false;

        for (let i = 0; i < ventas.length; i++) {
            const venta = ventas[i];
            if (!venta || venta.estado !== 'pendiente') continue;

            try {
                const formData = new FormData();
                formData.append('cliente', (venta.datos && venta.datos.cliente) || '');
                formData.append('tipo_venta', (venta.datos && venta.datos.tipo_venta) || '1');
                formData.append('metodo_pago', (venta.datos && venta.datos.metodo_pago) || '1');
                formData.append('observacion', (venta.datos && venta.datos.observacion) || '');
                formData.append('productos', JSON.stringify((venta.datos && venta.datos.productos) || []));
                formData.append('descuento', (venta.datos && venta.datos.descuento) || '0');
                formData.append('abono_monto', (venta.datos && venta.datos.abono_monto) || '0');
                formData.append('abono_metodo_pago', (venta.datos && venta.datos.abono_metodo_pago) || '');
                formData.append('procesar_abono', (venta.datos && venta.datos.procesar_abono) || '0');

                const response = await fetch('/vendedor/venta/crear', {
                    method: 'POST',
                    body: formData,
                    headers: { 'X-Requested-With': 'XMLHttpRequest' }
                });

                if (response.redirected && /\/vendedor\/venta\/(\d+)\/ticket/.test(response.url)) {
                    const match = response.url.match(/\/vendedor\/venta\/(\d+)\/ticket/);
                    ventas[i] = Object.assign({}, venta, {
                        estado: 'sincronizada',
                        factura_id: match[1],
                        ticket_url: response.url,
                        fecha_sincronizacion: new Date().toISOString()
                    });
                    synced++;
                    changed = true;
                } else {
                    const text = await response.text();
                    let data = null;
                    try { data = JSON.parse(text); } catch (_) {}
                    if (data && data.success) {
                        const facturaId = data.id_venta || data.factura_id || '';
                        ventas[i] = Object.assign({}, venta, {
                            estado: 'sincronizada',
                            factura_id: facturaId,
                            ticket_url: facturaId ? ('/vendedor/venta/' + facturaId + '/ticket') : '',
                            fecha_sincronizacion: new Date().toISOString()
                        });
                        synced++;
                        changed = true;
                    } else {
                        failed++;
                    }
                }
            } catch (_) {
                failed++;
            }
        }

        if (changed) {
            // Eliminar las ventas ya sincronizadas para limpiar el almacenamiento local
            const restantes = ventas.filter(v => v && v.estado !== 'sincronizada');
            await writeVentasAppKey('ventas_offline', restantes);
        }

        return { synced, failed };
    }

    async function syncSingleOp(op) {
        if (op.type === 'abono') {
            const response = await fetch('/vendedor/api/vendedor/procesar_abono', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest'
                },
                body: JSON.stringify({
                    id_cliente: parseInt(op.payload.id_cliente, 10),
                    monto_abono: parseFloat(op.payload.monto_abono),
                    id_metodo_pago: parseInt(op.payload.id_metodo_pago, 10)
                })
            });
            const data = await response.json().catch(() => ({}));
            if (response.ok && data.success) {
                return { ok: true };
            }
            return { ok: false, error: data.error || ('Error HTTP ' + response.status) };
        }

        if (op.type === 'gasto') {
            const fd = new FormData();
            fd.append('concepto', op.payload.concepto || '');
            fd.append('monto', String(op.payload.monto || '0'));
            fd.append('tipo_pago', op.payload.tipo_pago || 'CONTADO');

            const response = await fetch('/vendedor/vendedor/gastos', {
                method: 'POST',
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                body: fd
            });
            const data = await response.json().catch(() => null);
            if (response.ok && (!data || data.success !== false)) {
                return { ok: true };
            }
            return { ok: false, error: (data && data.error) || ('Error HTTP ' + response.status) };
        }

        if (op.type === 'combustible') {
            const fd = new FormData();
            fd.append('monto', String(op.payload.monto || '0'));
            if (op.payload.id_vehiculo) fd.append('id_vehiculo', String(op.payload.id_vehiculo));
            if (op.payload.tipo_combustible) fd.append('tipo_combustible', op.payload.tipo_combustible);
            if (op.payload.kilometraje) fd.append('kilometraje', String(op.payload.kilometraje));

            const response = await fetch('/vendedor/vendedor/gastos/combustible', {
                method: 'POST',
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                body: fd
            });
            const data = await response.json().catch(() => null);
            if (response.ok && (!data || data.success !== false)) {
                return { ok: true };
            }
            return { ok: false, error: (data && data.error) || ('Error HTTP ' + response.status) };
        }

        return { ok: false, error: 'Tipo de operación desconocido' };
    }

    async function syncAll(options) {
        const opts = Object.assign({ interactive: false, includeVentas: true }, options || {});

        if (!navigator.onLine) {
            if (opts.interactive) {
                notify('warning', 'Sin conexión', 'Espera a recuperar señal para sincronizar los registros pendientes.');
            }
            return { synced: 0, failed: 0 };
        }

        if (isSyncing) return { synced: 0, failed: 0 };
        isSyncing = true;

        let totalSynced = 0;
        let totalFailed = 0;
        const errores = [];

        try {
            if (opts.interactive && typeof Swal !== 'undefined') {
                Swal.fire({
                    title: 'Sincronizando registros offline...',
                    html: 'Enviando clientes, abonos, gastos y ventas pendientes al servidor.',
                    allowOutsideClick: false,
                    didOpen: () => Swal.showLoading()
                });
            }

            // 1. Clientes rápidos primero
            const cliRes = await syncClientesRapidos();
            totalSynced += cliRes.synced;
            totalFailed += cliRes.failed;

            // 2. Abonos, gastos y combustible
            const ops = (await getPendingOperations()).filter(op => op.type !== 'cliente_rapido');
            for (const op of ops) {
                try {
                    const res = await syncSingleOp(op);
                    if (res.ok) {
                        await deleteOperation(op.id);
                        totalSynced++;
                    } else {
                        op.error = res.error;
                        await saveOperationRecord(op);
                        errores.push((op.summary || op.type) + ': ' + res.error);
                        totalFailed++;
                    }
                } catch (err) {
                    op.error = err.message || 'Error de red';
                    await saveOperationRecord(op);
                    errores.push((op.summary || op.type) + ': ' + op.error);
                    totalFailed++;
                }
            }

            // 3. Ventas pendientes (solo cuando NO estamos dentro de venta_crear.html, que tiene su propio flujo con tickets)
            const isVentaCrearPage = window.location.pathname.indexOf('/vendedor/venta/crear') !== -1;
            if (opts.includeVentas && !isVentaCrearPage) {
                const vRes = await syncVentasOfflineGenerico();
                totalSynced += vRes.synced;
                totalFailed += vRes.failed;
            }

            window.dispatchEvent(new CustomEvent('ferdel-offline-queue-updated'));
            await limpiarDatosLocalesSincronizados();
            await renderGlobalSyncBar();

            if (opts.interactive && typeof Swal !== 'undefined') {
                Swal.close();
                if (totalSynced > 0 && totalFailed === 0) {
                    await Swal.fire({
                        icon: 'success',
                        title: 'Sincronización completada',
                        html: `Se sincronizaron <strong>${totalSynced}</strong> registro(s) correctamente.`,
                        confirmButtonColor: '#2c5e2e'
                    });
                    if (isVentaCrearPage && typeof window.enviarVentasPendientes === 'function') {
                        const vPend = await getPendingVentasOffline();
                        if (vPend.length > 0) {
                            window.enviarVentasPendientes();
                        }
                    } else if (totalSynced > 0) {
                        window.location.reload();
                    }
                } else if (totalFailed > 0) {
                    const errHtml = errores.length
                        ? '<ul class="text-start small mt-2 mb-0">' + errores.map(e => '<li>' + escapeHtml(e) + '</li>').join('') + '</ul>'
                        : '';
                    await Swal.fire({
                        icon: 'warning',
                        title: 'Sincronización parcial',
                        html: `Sincronizados: <strong>${totalSynced}</strong> | Con error: <strong>${totalFailed}</strong>${errHtml}`,
                        confirmButtonColor: '#2c5e2e'
                    });
                } else if (isVentaCrearPage && typeof window.enviarVentasPendientes === 'function') {
                    const vPend = await getPendingVentasOffline();
                    if (vPend.length > 0) {
                        window.enviarVentasPendientes();
                    } else {
                        notify('info', 'Todo al día', 'No hay registros pendientes por sincronizar.');
                    }
                } else {
                    notify('info', 'Todo al día', 'No hay registros pendientes por sincronizar.');
                }
            } else if (totalSynced > 0) {
                // Refrescar caché de pantallas en segundo plano tras sincronización automática
                precacheVendedorRoutes(true);
            }
        } finally {
            isSyncing = false;
        }

        return { synced: totalSynced, failed: totalFailed };
    }

    // ===== Precacheo automático de todas las pantallas del menú de Vendedor =====
    function updateOfflineReadyBadge(text, ready) {
        const badge = document.getElementById('vendedor-offline-ready-badge');
        if (!badge) return;
        badge.innerHTML = ready
            ? `<i class="bi bi-cloud-check-fill text-success me-1"></i><span>${escapeHtml(text)}</span>`
            : `<i class="bi bi-cloud-arrow-down me-1"></i><span>${escapeHtml(text)}</span>`;
    }

    async function precacheVendedorRoutes(force) {
        if (!navigator.onLine || !('serviceWorker' in navigator)) return null;

        try {
            const lastTs = parseInt(sessionStorage.getItem(PRECACHE_TIMESTAMP_KEY) || '0', 10);
            if (!force && lastTs && (Date.now() - lastTs) < PRECACHE_TTL_MS) {
                updateOfflineReadyBadge('Modo offline listo', true);
                return null;
            }

            updateOfflineReadyBadge('Preparando modo offline...', false);

            const reg = await navigator.serviceWorker.ready;
            const sw = reg.active || navigator.serviceWorker.controller;
            if (!sw) return null;

            const result = await new Promise(resolve => {
                const channel = new MessageChannel();
                const timer = setTimeout(() => resolve({ precached: 0, total: VENDEDOR_PRECACHE_URLS.length }), 25000);
                channel.port1.onmessage = event => {
                    clearTimeout(timer);
                    resolve(event.data || { precached: 0, total: VENDEDOR_PRECACHE_URLS.length });
                };
                sw.postMessage({
                    type: 'PRECACHE_VENDEDOR_ROUTES',
                    urls: VENDEDOR_PRECACHE_URLS
                }, [channel.port2]);
            });

            sessionStorage.setItem(PRECACHE_TIMESTAMP_KEY, String(Date.now()));

            // Reflejar mapa de últimos precios en IndexedDB (VentasApp) incluso antes de abrir Nueva Venta
            try {
                const preciosResp = await fetch('/vendedor/api/vendedor/sincronizar_ultimos_precios', {
                    method: 'GET',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' }
                });
                if (preciosResp.ok) {
                    const preciosData = await preciosResp.json();
                    if (preciosData && preciosData.success && preciosData.precios) {
                        await writeVentasAppKey('ultimos_precios_clientes', {
                            data: preciosData.precios,
                            ultima_sincronizacion: new Date().toISOString()
                        });
                    }
                }
            } catch (_) {}

            if (result && result.precached > 0) {
                updateOfflineReadyBadge(`Offline listo (${result.precached} vistas)`, true);
            } else {
                updateOfflineReadyBadge('Modo offline activo', true);
            }
            return result;
        } catch (err) {
            console.warn('[FerDelOffline] Error en precacheo de vendedor:', err);
            return null;
        }
    }

    // ===== Barra global de registros pendientes offline =====
    function ensureSyncBarElement() {
        let bar = document.getElementById('ferdel-offline-sync-bar');
        if (bar) return bar;

        bar = document.createElement('div');
        bar.id = 'ferdel-offline-sync-bar';
        bar.style.cssText = 'display:none; margin: 10px 16px 0; padding: 10px 14px; border-radius: 12px; background: #fff8e1; border: 1px solid #f59e0b; color: #78350f; box-shadow: 0 2px 8px rgba(0,0,0,0.06);';

        const mainContent = document.getElementById('mainContent');
        if (mainContent) {
            mainContent.insertBefore(bar, mainContent.firstChild);
        } else {
            document.body.insertBefore(bar, document.body.firstChild);
        }
        return bar;
    }

    async function renderGlobalSyncBar() {
        const ops = await getPendingOperations();
        const ventasPendientes = await getPendingVentasOffline();
        const total = ops.length + ventasPendientes.length;

        const bar = ensureSyncBarElement();
        if (total === 0) {
            bar.style.display = 'none';
            return;
        }

        const counts = {
            venta: ventasPendientes.length,
            cliente_rapido: ops.filter(o => o.type === 'cliente_rapido').length,
            abono: ops.filter(o => o.type === 'abono').length,
            gasto: ops.filter(o => o.type === 'gasto').length,
            combustible: ops.filter(o => o.type === 'combustible').length
        };

        const parts = [];
        if (counts.venta) parts.push(`${counts.venta} venta(s)`);
        if (counts.abono) parts.push(`${counts.abono} abono(s)`);
        if (counts.gasto) parts.push(`${counts.gasto} gasto(s)`);
        if (counts.combustible) parts.push(`${counts.combustible} combustible(s)`);
        if (counts.cliente_rapido) parts.push(`${counts.cliente_rapido} cliente(s) nuevo(s)`);

        const online = navigator.onLine;
        bar.style.display = 'block';
        bar.innerHTML = `
            <div class="d-flex flex-wrap align-items-center justify-content-between gap-2">
                <div class="d-flex align-items-center gap-2 small">
                    <i class="bi bi-cloud-upload-fill fs-5 text-warning"></i>
                    <div>
                        <strong>${total} registro(s) pendientes offline:</strong>
                        <span>${escapeHtml(parts.join(', '))}</span>
                    </div>
                </div>
                <div class="d-flex align-items-center gap-2">
                    <button type="button" class="btn btn-sm btn-outline-dark" id="ferdelBtnVerPendientes">
                        <i class="bi bi-list-ul me-1"></i>Ver
                    </button>
                    <button type="button" class="btn btn-sm btn-success fw-bold" id="ferdelBtnSyncNow" ${online ? '' : 'disabled'}>
                        <i class="bi bi-arrow-repeat me-1"></i>${online ? 'Sincronizar ahora' : 'Esperando señal...'}
                    </button>
                </div>
            </div>
        `;

        const btnVer = document.getElementById('ferdelBtnVerPendientes');
        const btnSync = document.getElementById('ferdelBtnSyncNow');
        if (btnVer) btnVer.addEventListener('click', openPendingModal);
        if (btnSync) btnSync.addEventListener('click', () => syncAll({ interactive: true }));
    }

    async function openPendingModal() {
        const ops = await getPendingOperations();
        const ventasPendientes = await getPendingVentasOffline();

        const labels = {
            cliente_rapido: 'Cliente nuevo',
            abono: 'Cobro / Abono',
            gasto: 'Gasto en efectivo',
            combustible: 'Carga de combustible'
        };

        let html = '<div class="text-start" style="max-height: 360px; overflow-y: auto;">';

        if (ventasPendientes.length > 0) {
            html += `<h6 class="fw-bold text-primary mb-2">Ventas pendientes (${ventasPendientes.length})</h6>`;
            ventasPendientes.forEach(v => {
                const fecha = v.fecha_creacion ? new Date(v.fecha_creacion).toLocaleString('es-NI') : '';
                html += `<div class="border rounded p-2 mb-2 bg-light small">
                    <strong>${escapeHtml((v.datos && v.datos.cliente_nombre) || 'Cliente')}</strong> —
                    <span class="text-success fw-bold">${formatCurrency((v.datos && v.datos.total) || 0)}</span>
                    <div class="text-muted">${escapeHtml(fecha)}</div>
                </div>`;
            });
        }

        if (ops.length > 0) {
            html += `<h6 class="fw-bold text-success mt-2 mb-2">Otras operaciones pendientes (${ops.length})</h6>`;
            ops.forEach(op => {
                const fecha = op.createdAt ? new Date(op.createdAt).toLocaleString('es-NI') : '';
                const printBtn = op.type === 'abono'
                    ? `<button type="button" class="btn btn-sm btn-outline-success ferdel-print-abono" data-id="${escapeHtml(op.id)}" title="Imprimir recibo"><i class="bi bi-printer"></i></button>`
                    : '';
                html += `<div class="border rounded p-2 mb-2 bg-light small d-flex justify-content-between align-items-start gap-2">
                    <div>
                        <span class="badge bg-secondary mb-1">${escapeHtml(labels[op.type] || op.type)}</span>
                        <div><strong>${escapeHtml(op.summary || '')}</strong></div>
                        <div class="text-muted">${escapeHtml(fecha)}</div>
                        ${op.error ? `<div class="text-danger mt-1">Último error: ${escapeHtml(op.error)}</div>` : ''}
                    </div>
                    <div class="d-flex gap-1">
                        ${printBtn}
                        <button type="button" class="btn btn-sm btn-outline-danger ferdel-del-op" data-id="${escapeHtml(op.id)}" title="Eliminar">
                            <i class="bi bi-trash"></i>
                        </button>
                    </div>
                </div>`;
            });
        }

        if (ops.length === 0 && ventasPendientes.length === 0) {
            html += '<p class="text-muted mb-0">No hay registros pendientes.</p>';
        }
        html += '</div>';

        if (typeof Swal !== 'undefined') {
            Swal.fire({
                title: 'Registros Pendientes Offline',
                html: html,
                width: '520px',
                showCancelButton: navigator.onLine && (ops.length + ventasPendientes.length > 0),
                confirmButtonText: 'Cerrar',
                cancelButtonText: 'Sincronizar ahora',
                cancelButtonColor: '#2c5e2e',
                didOpen: () => {
                    document.querySelectorAll('.ferdel-print-abono').forEach(btn => {
                        btn.addEventListener('click', function () {
                            const id = this.getAttribute('data-id');
                            const target = ops.find(o => o.id === id);
                            if (target && target.payload) {
                                abrirReciboAbonoOffline(Object.assign({}, target.payload, { fecha: target.createdAt }));
                            }
                        });
                    });
                    document.querySelectorAll('.ferdel-del-op').forEach(btn => {
                        btn.addEventListener('click', async function () {
                            const id = this.getAttribute('data-id');
                            if (id) {
                                await deleteOperation(id);
                                await renderGlobalSyncBar();
                                Swal.close();
                                openPendingModal();
                            }
                        });
                    });
                }
            }).then(res => {
                if (res.dismiss === Swal.DismissReason.cancel) {
                    syncAll({ interactive: true });
                }
            });
        }
    }

    // ===== Renderizar pendientes offline dentro de las páginas de Gastos y Abonos =====
    async function renderPageOfflineItems() {
        // 0. En Nueva Venta: reinyectar clientes rápidos offline si se recargó la página sin conexión
        const clienteSelect = document.getElementById('cliente');
        if (clienteSelect && window.location.pathname.indexOf('/vendedor/venta/crear') !== -1) {
            const cliOps = (await getPendingOperations()).filter(o => o.type === 'cliente_rapido');
            cliOps.forEach(op => {
                const tempId = op.payload && op.payload.temp_id;
                const nombre = op.payload && op.payload.nombre;
                if (!tempId || !nombre) return;
                const exists = Array.from(clienteSelect.options).some(opt => opt.value === String(tempId));
                if (!exists) {
                    const opt = document.createElement('option');
                    opt.value = tempId;
                    opt.text = nombre + ' (Pendiente sync)';
                    opt.dataset.nombre = nombre;
                    opt.dataset.ruc = '';
                    opt.dataset.telefono = '';
                    opt.dataset.direccion = '';
                    opt.dataset.tipo = 'Comun';
                    opt.dataset.perfil = 'Mercado';
                    opt.dataset.saldo = '0';
                    clienteSelect.add(opt);
                }
            });
        }

        // 1. En página de Gastos
        const gastoForm = document.getElementById('gastoForm');
        if (gastoForm) {
            const ops = (await getPendingOperations()).filter(o => o.type === 'gasto' || o.type === 'combustible');
            let box = document.getElementById('ferdel-gastos-offline-list');
            if (!box) {
                box = document.createElement('div');
                box.id = 'ferdel-gastos-offline-list';
                const parentCard = gastoForm.closest('.card');
                if (parentCard && parentCard.parentNode) {
                    parentCard.parentNode.insertBefore(box, parentCard.nextSibling);
                }
            }
            if (ops.length === 0) {
                box.innerHTML = '';
            } else {
                box.innerHTML = `
                    <div class="card shadow-sm border-warning mb-4">
                        <div class="card-header bg-warning bg-opacity-25 text-dark fw-bold d-flex justify-content-between align-items-center">
                            <span><i class="bi bi-cloud-arrow-up me-1"></i> Gastos / Combustible guardados sin conexión (${ops.length})</span>
                            <button type="button" class="btn btn-sm btn-success" onclick="window.FerDelOffline.syncAll({interactive:true})" ${navigator.onLine ? '' : 'disabled'}>Sincronizar</button>
                        </div>
                        <div class="list-group list-group-flush">
                            ${ops.map(o => `
                                <div class="list-group-item d-flex justify-content-between align-items-center">
                                    <div>
                                        <span class="badge ${o.type === 'combustible' ? 'bg-warning text-dark' : 'bg-danger'} me-1">${o.type === 'combustible' ? 'Combustible' : 'Gasto'}</span>
                                        <strong>${escapeHtml(o.summary)}</strong>
                                        <div class="small text-muted">${new Date(o.createdAt).toLocaleString('es-NI')} — Pendiente de sincronizar</div>
                                    </div>
                                    <span class="badge bg-secondary">Offline</span>
                                </div>
                            `).join('')}
                        </div>
                    </div>
                `;
            }
        }

        // 2. En página de Cobros y Abonos (abonos.html)
        if (window.location.pathname.indexOf('/vendedor/vendedor/abonos') !== -1) {
            const ops = (await getPendingOperations()).filter(o => o.type === 'abono');
            let box = document.getElementById('ferdel-abonos-offline-list');
            if (!box) {
                box = document.createElement('div');
                box.id = 'ferdel-abonos-offline-list';
                const container = document.querySelector('.container-fluid');
                if (container && container.children.length > 1) {
                    container.insertBefore(box, container.children[1]);
                }
            }
            if (ops.length === 0) {
                box.innerHTML = '';
            } else {
                box.innerHTML = `
                    <div class="card shadow-sm border-warning mb-4">
                        <div class="card-header bg-warning bg-opacity-25 text-dark fw-bold d-flex justify-content-between align-items-center">
                            <span><i class="bi bi-cash-coin me-1"></i> Abonos cobrados sin conexión (${ops.length})</span>
                            <button type="button" class="btn btn-sm btn-success" onclick="window.FerDelOffline.syncAll({interactive:true})" ${navigator.onLine ? '' : 'disabled'}>Sincronizar</button>
                        </div>
                        <div class="list-group list-group-flush">
                            ${ops.map(o => `
                                <div class="list-group-item d-flex justify-content-between align-items-center gap-2">
                                    <div>
                                        <strong>${escapeHtml(o.payload.cliente_nombre || 'Cliente #' + o.payload.id_cliente)}</strong>
                                        <div class="small text-muted">${escapeHtml(o.payload.metodo_pago_nombre || 'Pago')} &bull; ${new Date(o.createdAt).toLocaleString('es-NI')}</div>
                                    </div>
                                    <div class="d-flex align-items-center gap-2">
                                        <span class="fw-bold text-success">${formatCurrency(o.payload.monto_abono)}</span>
                                        <button type="button" class="btn btn-sm btn-outline-dark ferdel-reprint-abono" data-op-id="${escapeHtml(o.id)}">
                                            <i class="bi bi-printer me-1"></i>Recibo
                                        </button>
                                    </div>
                                </div>
                            `).join('')}
                        </div>
                    </div>
                `;
                box.querySelectorAll('.ferdel-reprint-abono').forEach(btn => {
                    btn.addEventListener('click', function () {
                        const id = this.getAttribute('data-op-id');
                        const target = ops.find(o => o.id === id);
                        if (target && target.payload) {
                            abrirReciboAbonoOffline(Object.assign({}, target.payload, { fecha: target.createdAt }));
                        }
                    });
                });
            }
        }
        // 3. En página de Mis Clientes: reflejar abonos offline pendientes en los saldos visibles y botones
        const clienteNodes = document.querySelectorAll('[data-cliente-card], [data-cliente-row]');
        if (clienteNodes.length > 0) {
            const abonoOps = (await getPendingOperations()).filter(o => o.type === 'abono');
            const abonadoPorCliente = {};
            abonoOps.forEach(op => {
                const cid = String((op.payload && op.payload.id_cliente) || '');
                const m = parseFloat((op.payload && op.payload.monto_abono) || 0) || 0;
                if (cid && m > 0) {
                    abonadoPorCliente[cid] = (abonadoPorCliente[cid] || 0) + m;
                }
            });

            clienteNodes.forEach(node => {
                const cid = node.getAttribute('data-cliente-card') || node.getAttribute('data-cliente-row');
                const baseSaldo = parseFloat(node.getAttribute('data-base-saldo') || '0') || 0;
                const abonadoOffline = abonadoPorCliente[String(cid)] || 0;
                const saldoActual = Math.max(0, baseSaldo - abonadoOffline);

                const saldoEl = node.querySelector('.ferdel-cliente-saldo');
                if (saldoEl) {
                    saldoEl.textContent = formatCurrency(saldoActual);
                    if (saldoActual > 0.005) {
                        saldoEl.classList.remove('text-muted');
                        saldoEl.classList.add('text-danger', 'fw-bold');
                    } else {
                        saldoEl.classList.remove('text-danger', 'fw-bold');
                        saldoEl.classList.add('text-muted');
                    }
                }

                const wrap = node.querySelector('.ferdel-cliente-saldo-wrap');
                if (wrap) {
                    let badge = wrap.querySelector('.ferdel-offline-abono-badge');
                    if (abonadoOffline > 0) {
                        if (!badge) {
                            badge = document.createElement('small');
                            badge.className = 'd-block text-success fw-semibold ferdel-offline-abono-badge';
                            wrap.appendChild(badge);
                        }
                        badge.textContent = `Abono offline: -${formatCurrency(abonadoOffline)}`;
                    } else if (badge) {
                        badge.remove();
                    }
                }

                const btnAbono = node.querySelector('.ferdel-btn-abono');
                if (btnAbono) {
                    btnAbono.dataset.saldo = saldoActual.toFixed(2);
                    if (saldoActual <= 0.005) {
                        btnAbono.disabled = true;
                        btnAbono.classList.remove('btn-success');
                        btnAbono.classList.add('btn-secondary');
                        btnAbono.innerHTML = '<i class="bi bi-check-circle me-1"></i> Saldado';
                    } else {
                        btnAbono.disabled = false;
                        btnAbono.classList.remove('btn-secondary');
                        btnAbono.classList.add('btn-success');
                        btnAbono.innerHTML = '<i class="bi bi-cash-stack me-1"></i> Abono';
                    }
                }
            });
        }
    }

    // ===== Recibo imprimible de Abono Offline (mismo formato 58mm + Bluetooth RawBT que recibo_abono.html) =====
    async function resolverLogoDataUrl() {
        const svgFallback = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 120">' +
            '<rect width="400" height="120" fill="#2c5e2e" rx="10"/>' +
            '<text x="200" y="65" font-family="Arial" font-size="36" fill="white" text-anchor="middle" font-weight="bold">FERDEL</text>' +
            '<text x="200" y="96" font-family="Arial" font-size="16" fill="#ffd966" text-anchor="middle">Granja Avícola</text>' +
            '</svg>'
        );

        try {
            let resp = null;
            if ('caches' in window) {
                resp = await caches.match('/static/ferdel.png', { ignoreSearch: true });
            }
            if (!resp) {
                resp = await fetch('/static/ferdel.png', { cache: 'force-cache' });
            }
            if (resp && resp.ok) {
                const blob = await resp.blob();
                return await new Promise(resolve => {
                    const reader = new FileReader();
                    reader.onloadend = () => resolve(reader.result || svgFallback);
                    reader.onerror = () => resolve(svgFallback);
                    reader.readAsDataURL(blob);
                });
            }
        } catch (_) {}
        return svgFallback;
    }

    async function abrirReciboAbonoOffline(datos) {
        const d = datos || {};
        const empresa = d.empresa || {};
        const empresaNombre = empresa.nombre || 'Granja Avícola FerDel';
        const empresaRuc = empresa.ruc || '';
        const empresaDir = empresa.direccion || '';
        const empresaTel = empresa.telefono || '';

        const monto = parseFloat(d.monto_abono) || 0;
        const saldoAnterior = parseFloat(d.saldo_anterior !== undefined ? d.saldo_anterior : monto) || 0;
        const nuevoSaldo = Math.max(0, parseFloat(d.nuevo_saldo !== undefined ? d.nuevo_saldo : (saldoAnterior - monto)) || 0);

        const fechaObj = d.fecha ? new Date(d.fecha) : new Date();
        const pad2 = n => String(n).padStart(2, '0');
        const fechaTexto = `${pad2(fechaObj.getDate())}/${pad2(fechaObj.getMonth() + 1)}/${fechaObj.getFullYear()} ${pad2(fechaObj.getHours())}:${pad2(fechaObj.getMinutes())}:${pad2(fechaObj.getSeconds())}`;
        const numeroRecibo = d.numero_recibo || (`OFF-${fechaObj.getFullYear()}${pad2(fechaObj.getMonth() + 1)}${pad2(fechaObj.getDate())}-${String(fechaObj.getTime()).slice(-4)}`);

        const clienteNombre = d.cliente_nombre || ('Cliente #' + (d.id_cliente || ''));
        const clienteRuc = d.cliente_ruc || 'N/A';
        const vendedorNombre = d.vendedor || 'Vendedor';
        const rutaNombre = d.ruta || 'Ruta Activa';
        const metodoPago = d.metodo_pago_nombre || 'Efectivo';
        const esCancelada = nuevoSaldo <= 0.005;

        const logoSrc = await resolverLogoDataUrl();
        const originBase = window.location.origin;

        const reciboHtml = `<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <base href="${escapeHtml(originBase)}/">
    <title>Recibo de Abono ${escapeHtml(numeroRecibo)}</title>
    <style>
        @media print {
            @page { margin: 0; size: auto; }
            body {
                margin: 0; padding: 0;
                font-family: Arial, Helvetica, sans-serif;
                font-size: 14px !important; line-height: 1.2;
                background: #fff;
                -webkit-print-color-adjust: exact !important;
                print-color-adjust: exact !important;
            }
            .no-print { display: none !important; }
            .ticket {
                width: 100% !important; max-width: 100% !important;
                margin: 0 auto !important; padding: 4px 4px 45px 4px !important;
                border: none !important; box-shadow: none !important;
                page-break-inside: avoid;
            }
            .size-9 { font-size: 12px !important; }
            .size-10 { font-size: 13.5px !important; }
            .size-11 { font-size: 14.5px !important; }
            .size-12 { font-size: 15.5px !important; }
            .size-14 { font-size: 17.5px !important; }
            .size-16 { font-size: 20px !important; }
            .saldo-row { font-size: 13.5px !important; }
            .info-row { font-size: 13px !important; }
            .total-row { font-size: 16px !important; }
            .logo-ajustada { max-width: 35% !important; width: 35% !important; }
        }
        body { font-family: Arial, Helvetica, sans-serif; font-size: 11px; margin: 0; padding: 10px; background: #f0f0f0; }
        .ticket { width: 58mm; margin: 0 auto; background: white; padding: 6px; border: 1px solid #ccc; }
        .text-center { text-align: center; }
        .bold { font-weight: bold; }
        .divider { border-top: 1px dashed #000; margin: 8px 0; }
        .double-divider { border-top: 2px solid #000; margin: 10px 0; }
        .saldo-row { display: flex; justify-content: space-between; padding: 5px 0; }
        .total-row { display: flex; justify-content: space-between; padding: 8px 0; border-top: 2px solid #000; margin-top: 5px; font-weight: bold; font-size: 13px; }
        .abono-row { color: #2e7d32; font-weight: bold; }
        .info-row { display: flex; justify-content: space-between; padding: 3px 0; font-size: 10px; gap: 6px; }
        .footer { margin-top: 15px; text-align: center; font-size: 10px; }
        .btn { background: #2e7d32; color: white; border: none; padding: 10px 18px; margin: 5px; cursor: pointer; border-radius: 6px; font-size: 13px; font-weight: bold; }
        .btn-bt { background: #ff9800; color: white; }
        .btn-secondary { background: #666; }
        .metodo-pago { background: #f0f0f0; padding: 2px 6px; border-radius: 3px; display: inline-block; font-size: 9px; }
        .offline-tag { display: inline-block; background: #fff3cd; color: #856404; border: 1px solid #ffeeba; padding: 2px 8px; border-radius: 10px; font-size: 9px; font-weight: bold; margin-top: 4px; }
        .sello-cancelada { position: relative; margin: 10px auto; text-align: center; }
        .sello-texto {
            display: inline-block; border: 3px solid #d32f2f; padding: 6px 15px;
            font-size: 14px; font-weight: bold; color: #d32f2f;
            background: rgba(211, 47, 47, 0.05); transform: rotate(-20deg);
            text-transform: uppercase; letter-spacing: 3px; font-family: 'Courier New', monospace;
        }
        .logo-ajustada { max-width: 24%; width: 24%; height: auto; display: block; margin: 0 auto 8px auto; object-fit: contain; }
        .size-9 { font-size: 9px; }
        .size-10 { font-size: 10px; }
        .size-11 { font-size: 11px; }
        .size-12 { font-size: 12px; }
        .size-14 { font-size: 14px; }
        .size-16 { font-size: 16px; }
    </style>
</head>
<body>
    <div class="ticket">
        <div class="text-center">
            <img src="${logoSrc}" alt="Logo ${escapeHtml(empresaNombre)}" class="logo-ajustada" />
            <div class="bold size-10">${escapeHtml(empresaNombre)}</div>
            ${empresaRuc ? `<div class="size-9">RUC: ${escapeHtml(empresaRuc)}</div>` : ''}
            ${empresaDir ? `<div class="size-9">${escapeHtml(empresaDir)}</div>` : ''}
            ${empresaTel ? `<div class="size-9">Tel: ${escapeHtml(empresaTel)}</div>` : ''}
        </div>

        <div class="double-divider"></div>

        <div class="text-center bold size-16">RECIBO DE ABONO</div>
        <div class="text-center size-10">N° ${escapeHtml(numeroRecibo)}</div>
        <div class="text-center size-9">${escapeHtml(fechaTexto)}</div>
        <div class="text-center"><span class="offline-tag">COMPROBANTE OFFLINE</span></div>

        <div class="divider"></div>

        <div class="info-row"><span class="bold">Cliente:</span><span>${escapeHtml(clienteNombre)}</span></div>
        <div class="info-row"><span class="bold">RUC/Cédula:</span><span>${escapeHtml(clienteRuc)}</span></div>
        <div class="info-row"><span class="bold">Recibido por:</span><span>${escapeHtml(vendedorNombre)}</span></div>
        <div class="info-row"><span class="bold">Ruta:</span><span>${escapeHtml(rutaNombre)}</span></div>
        <div class="info-row"><span class="bold">Forma de Pago:</span><span><span class="metodo-pago">${escapeHtml(metodoPago)}</span></span></div>

        <div class="divider"></div>

        <div class="saldo-row"><span>Saldo Pendiente</span><span>${escapeHtml(formatCurrency(saldoAnterior))}</span></div>
        <div class="saldo-row abono-row"><span>Abono del Cliente</span><span>${escapeHtml(formatCurrency(monto))}</span></div>

        <div class="divider"></div>

        <div class="total-row"><span>Nuevo Saldo</span><span>${escapeHtml(formatCurrency(nuevoSaldo))}</span></div>

        ${esCancelada ? '<div class="sello-cancelada"><div class="sello-texto">CANCELADA</div></div>' : ''}

        <div class="footer">
            <div class="bold">¡Gracias por su pago!</div>
            <div>Este documento es un comprobante de abono</div>
            <div class="divider"></div>
            <div>--- Original: Cliente (Offline) ---</div>
        </div>
    </div>

    <div class="no-print text-center" style="margin-top: 15px;">
        <button onclick="window.print()" class="btn">🖨️ Imprimir</button>
        <button onclick="imprimirRapidoRawBT(event)" class="btn btn-bt">⚡ Imprimir Rápido (Bluetooth)</button>
        <button onclick="volverAtras()" class="btn btn-secondary">📋 Volver</button>
    </div>

    <script src="/static/js/html2canvas.min.js"><\/script>
    <script>
        function volverAtras() {
            if (window.opener && !window.opener.closed) {
                window.close();
            } else {
                window.location.href = '/vendedor/vendedor/clientes';
            }
        }
        function imprimirRapidoRawBT(event) {
            const btn = event ? event.currentTarget : null;
            let originalText = '';
            if (btn) {
                originalText = btn.innerHTML;
                btn.disabled = true;
                btn.innerHTML = '⌛ Generando...';
            }
            const h2c = window.html2canvas || (window.opener && window.opener.html2canvas);
            const element = document.querySelector('.ticket');
            if (!element || typeof h2c !== 'function') {
                alert('No se encontró html2canvas para Bluetooth. Usa el botón Imprimir.');
                if (btn) { btn.disabled = false; btn.innerHTML = originalText; }
                return;
            }
            h2c(element, {
                scale: 2.5,
                useCORS: true,
                allowTaint: true,
                backgroundColor: '#ffffff',
                onclone: function(clonedDoc) {
                    const clonedContainer = clonedDoc.querySelector('.ticket');
                    if (clonedContainer) {
                        clonedContainer.style.setProperty('font-size', '14px', 'important');
                        const sizes = { 'size-9': '12px', 'size-10': '13.5px', 'size-11': '14.5px', 'size-12': '15.5px', 'size-14': '17.5px', 'size-16': '20px' };
                        Object.keys(sizes).forEach(cls => {
                            clonedContainer.querySelectorAll('.' + cls).forEach(el => el.style.setProperty('font-size', sizes[cls], 'important'));
                        });
                        clonedContainer.querySelectorAll('.saldo-row').forEach(el => el.style.setProperty('font-size', '13.5px', 'important'));
                        clonedContainer.querySelectorAll('.info-row').forEach(el => el.style.setProperty('font-size', '13px', 'important'));
                        clonedContainer.querySelectorAll('.total-row').forEach(el => el.style.setProperty('font-size', '16px', 'important'));
                        const logo = clonedContainer.querySelector('.logo-ajustada');
                        if (logo) { logo.style.setProperty('max-width', '35%', 'important'); logo.style.setProperty('width', '35%', 'important'); }
                        clonedContainer.style.setProperty('padding', '12px', 'important');
                    }
                }
            }).then(canvas => {
                const imgData = canvas.toDataURL('image/png');
                const base64Data = imgData.split(',')[1];
                if (btn) { btn.disabled = false; btn.innerHTML = originalText; }
                window.location.href = 'rawbt:data:image/png;base64,' + base64Data;
            }).catch(err => {
                alert('Error al generar imagen para Bluetooth: ' + (err && err.message ? err.message : err));
                if (btn) { btn.disabled = false; btn.innerHTML = originalText; }
            });
        }
        document.addEventListener('keydown', function (e) {
            if ((e.ctrlKey || e.metaKey) && e.key === 'p') {
                e.preventDefault();
                window.print();
            }
        });
    <\/script>
</body>
</html>`;

        try {
            const printWin = window.open('', '_blank');
            if (printWin) {
                printWin.document.open();
                printWin.document.write(reciboHtml);
                printWin.document.close();
                return true;
            }
        } catch (_) {}

        // Fallback si el navegador/PWA bloquea popups: renderizar en la vista actual
        const inlineHtml = reciboHtml.replace("window.location.href = '/vendedor/vendedor/clientes';", "window.location.reload();");
        document.open();
        document.write(inlineHtml);
        document.close();
        return true;
    }

    // ===== Intercepción offline automática para formularios de Gastos y Combustible =====
    function syncOfflineFormConstraints() {
        const montoGasto = document.querySelector('#gastoForm input[name="monto"]');
        if (!montoGasto) return;
        if (!montoGasto.dataset.onlineMax && montoGasto.hasAttribute('max')) {
            montoGasto.dataset.onlineMax = montoGasto.getAttribute('max');
        }
        if (!navigator.onLine) {
            montoGasto.removeAttribute('max');
        } else if (montoGasto.dataset.onlineMax) {
            montoGasto.setAttribute('max', montoGasto.dataset.onlineMax);
        }
    }

    function bindOfflineForms() {
        syncOfflineFormConstraints();
        // 1. Gasto en efectivo (#gastoForm)
        const gastoForm = document.getElementById('gastoForm');
        if (gastoForm && !gastoForm.dataset.offlineBound) {
            gastoForm.dataset.offlineBound = '1';
            gastoForm.addEventListener('submit', async function (e) {
                if (navigator.onLine) return;

                e.preventDefault();
                e.stopImmediatePropagation();

                const concepto = (gastoForm.querySelector('[name="concepto"]')?.value || '').trim();
                const monto = parseFloat(gastoForm.querySelector('[name="monto"]')?.value || '0') || 0;
                const tipoPago = gastoForm.querySelector('[name="tipo_pago"]')?.value || 'CONTADO';

                if (!concepto || monto <= 0) {
                    notify('info', 'Datos incompletos', 'Ingresa un concepto y un monto mayor a C$ 0.00.');
                    return;
                }

                await queueOperation(
                    'gasto',
                    { concepto, monto, tipo_pago: tipoPago },
                    `${concepto} (${formatCurrency(monto)})`
                );

                gastoForm.reset();
                const btn = document.getElementById('submitBtn');
                if (btn) btn.disabled = false;
                await renderPageOfflineItems();

                notify(
                    'success',
                    'Gasto guardado sin conexión',
                    `Se guardó <strong>${escapeHtml(concepto)}</strong> por <strong>${formatCurrency(monto)}</strong>. Se subirá automáticamente al volver el internet.`
                );
            }, true);
        }

        // 2. Combustible (#formCombustible y #formCombustibleDash)
        ['formCombustible', 'formCombustibleDash'].forEach(formId => {
            const formComb = document.getElementById(formId);
            if (!formComb || formComb.dataset.offlineBound) return;
            formComb.dataset.offlineBound = '1';

            formComb.addEventListener('submit', async function (e) {
                if (navigator.onLine) return;

                e.preventDefault();
                e.stopImmediatePropagation();

                const monto = parseFloat(formComb.querySelector('[name="monto"]')?.value || '0') || 0;
                const idVehiculo = formComb.querySelector('[name="id_vehiculo"]')?.value || '';
                const tipoComb = formComb.querySelector('[name="tipo_combustible"]')?.value || 'Diesel';
                const kilometraje = (formComb.querySelector('[name="kilometraje"]')?.value || '').trim();

                if (monto <= 0) {
                    notify('info', 'Monto inválido', 'Debe ingresar un monto válido para el combustible.');
                    return;
                }

                await queueOperation(
                    'combustible',
                    {
                        monto,
                        id_vehiculo: idVehiculo,
                        tipo_combustible: tipoComb,
                        kilometraje
                    },
                    `Combustible ${tipoComb} (${formatCurrency(monto)})`
                );

                formComb.reset();
                formComb.dataset.submitting = 'false';

                const modalEl = formComb.closest('.modal');
                if (modalEl && typeof bootstrap !== 'undefined') {
                    const modalInst = bootstrap.Modal.getInstance(modalEl);
                    if (modalInst) modalInst.hide();
                }

                await renderPageOfflineItems();

                notify(
                    'success',
                    'Combustible guardado sin conexión',
                    `Se registró la carga de <strong>${escapeHtml(tipoComb)}</strong> por <strong>${formatCurrency(monto)}</strong>. Se sincronizará al recuperar señal.`
                );
            }, true);
        });
    }

    // ===== Inyectar indicador discreto en sidebar del vendedor =====
    function injectSidebarOfflineControls() {
        const sidebar = document.getElementById('mainSidebar');
        if (!sidebar || document.getElementById('vendedor-offline-sidebar-box')) return;

        const box = document.createElement('div');
        box.id = 'vendedor-offline-sidebar-box';
        box.style.cssText = 'margin: 12px; padding: 10px 12px; border-radius: 10px; background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.08); font-size: 0.78rem; color: rgba(255,255,255,0.85);';
        box.innerHTML = `
            <div class="d-flex align-items-center justify-content-between gap-2">
                <div id="vendedor-offline-ready-badge" class="d-flex align-items-center text-truncate">
                    <i class="bi bi-cloud-check me-1"></i><span>Modo offline activo</span>
                </div>
                <button type="button" id="btnRefreshOfflineCache" class="btn btn-sm p-0 px-1 text-light" title="Actualizar caché offline ahora" style="border:none; background:transparent;">
                    <i class="bi bi-arrow-clockwise"></i>
                </button>
            </div>
        `;
        sidebar.appendChild(box);

        const btn = document.getElementById('btnRefreshOfflineCache');
        if (btn) {
            btn.addEventListener('click', async function () {
                if (!navigator.onLine) {
                    notify('warning', 'Sin conexión', 'Necesitas internet para actualizar la copia offline de tus pantallas.');
                    return;
                }
                const res = await precacheVendedorRoutes(true);
                if (res) {
                    notify('success', 'Pantallas actualizadas', `Se actualizaron <strong>${res.precached}</strong> vistas y datos para trabajar sin conexión.`);
                }
            });
        }
    }

    // ===== Inicialización =====
    document.addEventListener('DOMContentLoaded', function () {
        injectSidebarOfflineControls();
        bindOfflineForms();
        renderGlobalSyncBar();
        renderPageOfflineItems();

        // Precachear todas las pantallas del vendedor en segundo plano (sin bloquear render)
        if (navigator.onLine) {
            setTimeout(() => precacheVendedorRoutes(false), 1800);
        } else {
            updateOfflineReadyBadge('Trabajando sin conexión', true);
        }
    });

    window.addEventListener('online', async function () {
        syncOfflineFormConstraints();
        await renderGlobalSyncBar();
        await renderPageOfflineItems();

        const ops = await getPendingOperations();
        const ventas = await getPendingVentasOffline();
        const isVentaCrear = window.location.pathname.indexOf('/vendedor/venta/crear') !== -1;

        if (ops.length > 0 || (!isVentaCrear && ventas.length > 0)) {
            setTimeout(() => {
                syncAll({ interactive: false, includeVentas: !isVentaCrear }).then(res => {
                    if (res && res.synced > 0) {
                        notify(
                            'success',
                            'Conexión restablecida',
                            `Se sincronizaron y limpiaron <strong>${res.synced}</strong> registro(s) locales.`
                        );
                    }
                });
            }, 1500);
        } else {
            await limpiarDatosLocalesSincronizados();
            precacheVendedorRoutes(true);
        }
    });

    window.addEventListener('offline', function () {
        syncOfflineFormConstraints();
        updateOfflineReadyBadge('Trabajando sin conexión', true);
        renderGlobalSyncBar();
        renderPageOfflineItems();
    });

    window.addEventListener('ferdel-offline-queue-updated', function () {
        renderGlobalSyncBar();
        renderPageOfflineItems();
    });

    // Exponer API global
    window.FerDelOffline = {
        queueOperation,
        getPendingOperations,
        getAllOperations,
        deleteOperation,
        syncClientesRapidos,
        syncAll,
        precacheVendedorRoutes,
        renderGlobalSyncBar,
        renderPageOfflineItems,
        openPendingModal,
        abrirReciboAbonoOffline,
        aplicarAbonoSaldoLocal,
        limpiarDatosLocalesSincronizados,
        formatCurrency
    };
})();
