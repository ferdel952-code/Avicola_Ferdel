const CACHE_NAME = 'vendedor-cache-v21'; // v21: limpieza automática de datos locales sincronizados al recuperar conexión
const OFFLINE_URL = '/offline';

// Recursos estáticos públicos propios que no requieren autenticación y garantizan status 200
const STATIC_PRECACHE_URLS = [
  OFFLINE_URL,
  '/manifest.json',
  '/static/ferdel.png',
  '/static/icon/icon-192.png',
  '/static/icon/icon-512.png',
  '/static/css/styles.css',
  '/static/css/styles.css?v=2.2',
  '/static/css/ferdel-ui.css?v=1.0',
  '/static/js/html2canvas.min.js',
  '/static/js/main.js',
  '/static/js/vendedor_offline.js',
  '/static/js/vendedor_offline.js?v=1.4'
];

// Librerías externas críticas para el módulo offline (se precachean en modo best-effort)
const CDN_PRECACHE_URLS = [
  'https://cdn.jsdelivr.net/npm/bootstrap@5.1.3/dist/css/bootstrap.min.css',
  'https://cdn.jsdelivr.net/npm/bootstrap-icons@1.8.1/font/bootstrap-icons.css',
  'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.2/css/all.min.css',
  'https://code.jquery.com/jquery-3.6.0.min.js',
  'https://cdn.jsdelivr.net/npm/bootstrap@5.1.3/dist/js/bootstrap.bundle.min.js',
  'https://cdn.jsdelivr.net/npm/sweetalert2@11',
  'https://cdn.jsdelivr.net/npm/localforage@1.10.0/dist/localforage.min.js'
];

const TRUSTED_CDN_HOSTS = new Set([
  'cdn.jsdelivr.net',
  'cdnjs.cloudflare.com',
  'code.jquery.com',
  'fonts.googleapis.com',
  'fonts.gstatic.com'
]);

const VENDEDOR_OFFLINE_FALLBACKS = [
  '/vendedor/dashboard',
  '/vendedor/vendedor/dashboard',
  '/vendedor/venta/crear'
];

function buildEmergencyOfflineResponse() {
  return new Response(
    `<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Sin conexión — FerDel</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; background: #f2f4f1; color: #1e293b; padding: 16px; }
    .box { max-width: 400px; width: 100%; background: #fff; border-radius: 16px; padding: 24px; text-align: center; box-shadow: 0 10px 25px rgba(0,0,0,.08); }
    h1 { font-size: 1.25rem; margin: 0 0 8px; color: #2c5e2e; }
    p { font-size: .92rem; color: #526056; margin: 0 0 16px; }
    button { width: 100%; padding: 12px; border: 0; border-radius: 10px; background: #2c5e2e; color: #fff; font-weight: 600; font-size: .95rem; cursor: pointer; }
  </style>
</head>
<body>
  <div class="box">
    <h1>Sin conexión a internet</h1>
    <p>No fue posible conectar con el servidor de FerDel. Verifica tu señal e intenta nuevamente.</p>
    <button onclick="window.location.href='/'">Reintentar</button>
  </div>
</body>
</html>`,
    {
      status: 200,
      headers: { 'Content-Type': 'text/html; charset=utf-8' }
    }
  );
}

// Fetch con timeout sin clonar ni alterar Request de navegación (evita errores de mode: 'navigate')
function fetchWithTimeout(request, timeoutMs) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error('NETWORK_TIMEOUT'));
    }, timeoutMs);

    fetch(request)
      .then(response => {
        clearTimeout(timer);
        resolve(response);
      })
      .catch(error => {
        clearTimeout(timer);
        reject(error);
      });
  });
}

function isGatewayOrServerOffline(response) {
  return Boolean(response && (response.status === 502 || response.status === 503 || response.status === 504));
}

async function getOfflineNavigationResponse(request, url, preferVendedorEntry) {
  const isEntryRedirect = (
    url.pathname === '/' ||
    url.pathname === '/index.html' ||
    url.pathname === '/dashboard'
  );

  // 1. Intentar coincidencia exacta en caché para rutas que no son redirecciones de entrada
  if (!isEntryRedirect) {
    const exactMatch = await caches.match(request);
    if (exactMatch) {
      return exactMatch;
    }

    if (url.pathname.startsWith('/vendedor/')) {
      const pathMatch = await caches.match(url.pathname, { ignoreSearch: true });
      if (pathMatch) {
        return pathMatch;
      }
    }
  }

  // 2. Al abrir la PWA offline desde '/' o '/dashboard', abrir la vista del vendedor si está cacheada
  if (preferVendedorEntry) {
    for (const candidate of VENDEDOR_OFFLINE_FALLBACKS) {
      const cachedVendedor = await caches.match(candidate, { ignoreSearch: true });
      if (cachedVendedor) {
        console.log('[Service Worker] 📦 Redirigiendo entrada offline a caché:', candidate);
        return cachedVendedor;
      }
    }
  }

  // 3. Respaldo garantizado: página /offline precacheada
  const offlinePage = await caches.match(OFFLINE_URL, { ignoreSearch: true });
  if (offlinePage) {
    return offlinePage;
  }

  // 4. Último recurso embebido: nunca devolver undefined (evita ERR_FAILED)
  return buildEmergencyOfflineResponse();
}

async function clearVendedorCachedPages() {
  try {
    const cache = await caches.open(CACHE_NAME);
    const keys = await cache.keys();
    await Promise.all(
      keys
        .filter(req => new URL(req.url).pathname.startsWith('/vendedor/'))
        .map(req => cache.delete(req))
    );
  } catch (error) {
    console.warn('[Service Worker] No se pudo limpiar caché de vendedor al cerrar sesión:', error);
  }
}

// Instalación: precachea recursos estáticos propios y CDNs críticos de forma tolerante a fallos
self.addEventListener('install', event => {
  console.log('[Service Worker] Instalando v16...');
  event.waitUntil(
    caches.open(CACHE_NAME).then(async cache => {
      await Promise.all(
        STATIC_PRECACHE_URLS.map(url =>
          cache.add(url).catch(error => {
            console.warn('[Service Worker] No se pudo precachear estático:', url, error);
          })
        )
      );

      await Promise.all(
        CDN_PRECACHE_URLS.map(url =>
          fetch(url)
            .then(response => {
              if (response && (response.status === 200 || response.type === 'opaque')) {
                return cache.put(url, response);
              }
            })
            .catch(error => {
              console.warn('[Service Worker] No se pudo precachear CDN:', url, error);
            })
        )
      );
    })
  );
  self.skipWaiting();
});

// Activación: limpia cachés antiguos y toma control inmediato
self.addEventListener('activate', event => {
  console.log('[Service Worker] Activando v16...');
  event.waitUntil(
    caches.keys()
      .then(keys =>
        Promise.all(
          keys.map(key => {
            if (key !== CACHE_NAME) {
              console.log('[Service Worker] Eliminando caché antiguo:', key);
              return caches.delete(key);
            }
          })
        )
      )
      .then(() => self.clients.claim())
      .then(() => console.log('[Service Worker] Activado y controlando clientes'))
  );
});

// Estrategia de caché para las peticiones
self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);

  // 1. Solo interceptar peticiones GET (POST/PUT/DELETE pasan directo a la red)
  if (request.method !== 'GET') {
    return;
  }

  // Si el usuario cierra sesión con internet, limpiar vistas cacheadas de vendedor por privacidad
  if (url.pathname === '/auth/logout' && self.navigator.onLine) {
    event.waitUntil(clearVendedorCachedPages());
    return;
  }

  // 2. Bypassear rutas de administración, bodega, autenticación y diagnósticos
  // Al retornar directamente sin llamar a event.respondWith(), el navegador usa su stack
  // nativo de red con 0ms de retraso por IPC.
  if (url.pathname.startsWith('/admin/') ||
      url.pathname.startsWith('/bodega/') ||
      url.pathname.startsWith('/auth/') ||
      url.pathname === '/health' ||
      url.pathname === '/debug-db' ||
      url.pathname === '/diagnostico' ||
      url.pathname === '/sw.js') {
    return;
  }

  // 🔧 Estrategia 0: Página /offline siempre disponible desde caché
  if (url.pathname === OFFLINE_URL) {
    event.respondWith(
      caches.match(OFFLINE_URL, { ignoreSearch: true }).then(cached => {
        if (cached) {
          return cached;
        }
        return fetch(request)
          .then(networkResponse => {
            if (networkResponse && networkResponse.status === 200 && !networkResponse.redirected) {
              const clone = networkResponse.clone();
              caches.open(CACHE_NAME).then(cache => cache.put(OFFLINE_URL, clone));
            }
            return networkResponse;
          })
          .catch(() => buildEmergencyOfflineResponse());
      })
    );
    return;
  }

  // 🔧 Estrategia 1: Entrada principal de la PWA ('/', '/index.html', '/dashboard')
  // Network First respetando redirecciones 302 online, y respaldo offline garantizado (sin ERR_FAILED)
  if (url.pathname === '/' || url.pathname === '/index.html' || url.pathname === '/dashboard') {
    const timeoutMs = self.navigator.onLine ? 10000 : 1500;
    event.respondWith(
      fetchWithTimeout(request, timeoutMs)
        .then(networkResponse => {
          if (isGatewayOrServerOffline(networkResponse)) {
            throw new Error('SERVER_UNAVAILABLE_' + networkResponse.status);
          }
          return networkResponse;
        })
        .catch(error => {
          console.warn('[Service Worker] Entrada principal sin red, usando respaldo offline:', url.pathname, error);
          return getOfflineNavigationResponse(request, url, true);
        })
    );
    return;
  }

  // 🔧 Estrategia 2: Imágenes (Cache First con respaldo de red y fallback SVG)
  if (url.pathname.match(/\.(jpg|jpeg|png|gif|webp|svg|bmp|ico)$/i)) {
    event.respondWith(
      caches.match(request)
        .then(cachedResponse => cachedResponse || caches.match(request, { ignoreSearch: true }))
        .then(cachedResponse => {
          if (cachedResponse) {
            return cachedResponse;
          }

          return fetch(request)
            .then(networkResponse => {
              if (!networkResponse || networkResponse.status !== 200 || networkResponse.redirected) {
                return networkResponse;
              }

              const responseToCache = networkResponse.clone();
              caches.open(CACHE_NAME)
                .then(cache => cache.put(request, responseToCache))
                .catch(error => console.error('[Service Worker] Error guardando imagen en caché:', error));

              return networkResponse;
            })
            .catch(() => {
              if (url.pathname.includes('ferdel.png')) {
                return new Response(
                  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 120">
                    <rect width="400" height="120" fill="#2c5e2e"/>
                    <rect x="10" y="10" width="380" height="100" fill="#3c8c3c" rx="5"/>
                    <text x="200" y="55" font-family="Arial" font-size="28" fill="white" text-anchor="middle" font-weight="bold">FERDEL</text>
                    <text x="200" y="85" font-family="Arial" font-size="14" fill="#f0f0f0" text-anchor="middle">Granja Avícola</text>
                    <text x="200" y="102" font-family="Arial" font-size="11" fill="#ffd966" text-anchor="middle">Sistema de Ventas</text>
                  </svg>`,
                  { headers: { 'Content-Type': 'image/svg+xml' } }
                );
              }
              return new Response(
                `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
                  <rect width="100" height="100" fill="#cccccc"/>
                  <text x="50" y="55" font-family="Arial" font-size="14" fill="#666" text-anchor="middle">📷</text>
                </svg>`,
                { headers: { 'Content-Type': 'image/svg+xml' } }
              );
            });
        })
    );
    return;
  }

  // 🔧 Estrategia 3: Páginas y APIs del vendedor (Network First con timeout y respaldo garantizado)
  if (url.pathname.startsWith('/vendedor/')) {
    const timeoutMs = self.navigator.onLine ? 10000 : 1500;
    event.respondWith(
      fetchWithTimeout(request, timeoutMs)
        .then(networkResponse => {
          if (isGatewayOrServerOffline(networkResponse)) {
            throw new Error('SERVER_UNAVAILABLE_' + networkResponse.status);
          }

          if (networkResponse && networkResponse.status === 200 && !networkResponse.redirected) {
            const responseToCache = networkResponse.clone();
            caches.open(CACHE_NAME)
              .then(cache => cache.put(request, responseToCache))
              .catch(error => console.error('[Service Worker] Error guardando ruta del vendedor en caché:', error));
          }
          return networkResponse;
        })
        .catch(async () => {
          console.log('[Service Worker] 📦 Ruta del vendedor desde caché (offline):', url.pathname);

          if (request.mode === 'navigate') {
            return getOfflineNavigationResponse(request, url, false);
          }

          const cachedApi = await caches.match(request);
          if (cachedApi) {
            return cachedApi;
          }

          return new Response(
            JSON.stringify({
              success: false,
              offline: true,
              message: 'Sin conexión a internet'
            }),
            {
              status: 503,
              headers: { 'Content-Type': 'application/json; charset=utf-8' }
            }
          );
        })
    );
    return;
  }

  // 🔧 Estrategia 4: Recursos estáticos locales (CSS, JS, fuentes) y CDNs confiables
  const isStaticAsset = Boolean(url.pathname.match(/\.(css|js|woff2?|ttf|eot|otf)$/i));
  const isTrustedCdn = TRUSTED_CDN_HOSTS.has(url.hostname);

  if (request.mode !== 'navigate' && (isStaticAsset || isTrustedCdn)) {
    const isSameOrigin = url.origin === self.location.origin;

    event.respondWith(
      caches.match(request)
        .then(cachedResponse => {
          if (cachedResponse) {
            return cachedResponse;
          }
          if (isSameOrigin) {
            return caches.match(request, { ignoreSearch: true });
          }
          return undefined;
        })
        .then(cachedResponse => {
          const networkPromise = fetch(request)
            .then(networkResponse => {
              const cacheable = networkResponse && (
                (networkResponse.status === 200 && (isTrustedCdn || !networkResponse.redirected)) ||
                (isTrustedCdn && networkResponse.type === 'opaque')
              );

              if (cacheable) {
                const responseToCache = networkResponse.clone();
                caches.open(CACHE_NAME)
                  .then(cache => cache.put(request, responseToCache))
                  .catch(() => {});
              }

              return networkResponse;
            });

          if (cachedResponse) {
            // Revalidación en segundo plano sin bloquear la respuesta
            networkPromise.catch(() => {});
            return cachedResponse;
          }

          return networkPromise.catch(() => new Response('', { status: 504, statusText: 'Offline' }));
        })
    );
    return;
  }

  // 🔧 Cualquier otra ruta dinámica: retorno directo a la red sin interceptar
});

// Mensajes desde la página principal
self.addEventListener('message', event => {
  if (event.data && (event.data.type === 'SKIP_WAITING' || event.data.action === 'skipWaiting')) {
    self.skipWaiting();
    console.log('[Service Worker] Skip waiting ejecutado');
  }

  if (event.data && event.data.type === 'CLEAR_CACHE') {
    event.waitUntil(
      caches.delete(CACHE_NAME).then(() => {
        console.log('[Service Worker] 🗑️ Caché eliminado manualmente');
        if (event.ports && event.ports[0]) {
          event.ports[0].postMessage({ success: true });
        }
      })
    );
  }

  if (event.data && event.data.type === 'PRECACHE_VENDEDOR_ROUTES' && Array.isArray(event.data.urls)) {
    const urls = event.data.urls.filter(u => typeof u === 'string' && u.startsWith('/vendedor/'));
    event.waitUntil(
      (async () => {
        const cache = await caches.open(CACHE_NAME);
        let precached = 0;

        // Procesar en lotes de 2 para no saturar el pool de base de datos
        const BATCH_SIZE = 2;
        for (let i = 0; i < urls.length; i += BATCH_SIZE) {
          const batch = urls.slice(i, i + BATCH_SIZE);
          await Promise.all(
            batch.map(async rawUrl => {
              try {
                const resp = await fetch(rawUrl, { credentials: 'same-origin' });
                if (resp && resp.status === 200 && !resp.redirected) {
                  const parsed = new URL(rawUrl, self.location.origin);
                  // Guardar bajo la URL limpia sin ?precache=1 para coincidencia exacta al navegar offline
                  parsed.searchParams.delete('precache');
                  const cleanKey = parsed.pathname + (parsed.search ? parsed.search : '');
                  await cache.put(cleanKey, resp.clone());
                  precached++;
                }
              } catch (_) {
                // Ignorar fallos puntuales de red durante precacheo en segundo plano
              }
            })
          );
        }

        if (event.ports && event.ports[0]) {
          event.ports[0].postMessage({ precached, total: urls.length });
        }
      })()
    );
  }

  if (event.data && event.data.type === 'CHECK_IMAGE_CACHE' && event.data.url) {
    event.waitUntil(
      caches.match(event.data.url).then(response => {
        if (event.ports && event.ports[0]) {
          event.ports[0].postMessage({
            cached: !!response,
            url: event.data.url
          });
        }
      })
    );
  }
});

self.addEventListener('updatefound', () => {
  console.log('[Service Worker] Nueva versión encontrada');
});

self.addEventListener('push', event => {
  let payload = {
    title: 'FerDel Sistema',
    body: 'Tienes un nuevo pedido pendiente por facturar.',
    url: '/admin/dashboard',
    tag: 'ferdel-pedido'
  };

  if (event.data) {
    try {
      const parsed = event.data.json();
      if (parsed && typeof parsed === 'object') {
        payload = Object.assign(payload, parsed);
      }
    } catch (_) {
      const txt = event.data.text();
      if (txt) payload.body = txt;
    }
  }

  const options = {
    body: payload.body,
    icon: '/static/icon/icon-192.png',
    badge: '/static/icon/icon-192.png',
    vibrate: [200, 100, 200],
    tag: payload.tag || 'ferdel-pedido',
    renotify: true,
    data: { url: payload.url || '/admin/dashboard' }
  };

  event.waitUntil(
    self.registration.showNotification(payload.title || 'FerDel Sistema', options)
  );
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const targetUrl = (event.notification && event.notification.data && event.notification.data.url) || '/admin/dashboard';
  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then(windowClients => {
      for (const client of windowClients) {
        if ('focus' in client) {
          client.focus();
          if ('navigate' in client) {
            return client.navigate(targetUrl);
          }
          return client;
        }
      }
      if (clients.openWindow) {
        return clients.openWindow(targetUrl);
      }
    })
  );
});
