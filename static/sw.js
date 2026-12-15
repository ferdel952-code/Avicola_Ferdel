const CACHE_NAME = 'vendedor-cache-v15'; // v15: soporte Web Push real (evento push + notificationclick)

// Recursos estáticos públicos que no requieren autenticación y garantizan status 200
const urlsToCache = [
  '/static/css/styles.css',
  '/static/icon/icon-192.png',
  '/static/icon/icon-512.png',
  '/static/ferdel.png',
  '/manifest.json',
  '/static/js/html2canvas.min.js'
];

// Instalación: precachea SOLO los recursos estáticos públicos
self.addEventListener('install', event => {
  console.log('[Service Worker] Instalando...');
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => {
        console.log('[Service Worker] Cacheando recursos estáticos públicos');
        return cache.addAll(urlsToCache);
      })
      .catch(error => {
        console.log('[Service Worker] Error en instalación:', error);
      })
  );
  // Activar inmediatamente
  self.skipWaiting();
});

// Activación: limpia cachés antiguos
self.addEventListener('activate', event => {
  console.log('[Service Worker] Activando...');
  event.waitUntil(
    caches.keys().then(keys => {
      return Promise.all(
        keys.map(key => {
          if (key !== CACHE_NAME) {
            console.log('[Service Worker] Eliminando caché antiguo:', key);
            return caches.delete(key);
          }
        })
      );
    })
  );
  // Tomar control de las páginas abiertas inmediatamente
  event.waitUntil(clients.claim());
  console.log('[Service Worker] Activado y controlando clientes');
});

// Estrategia de caché para las peticiones
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  const request = event.request;

  // 1. Solo interceptar peticiones GET (POST/PUT/DELETE pasan directo a la red)
  if (request.method !== 'GET') {
    return;
  }

  // 2. Bypassear rutas de administración, bodega, autenticación, dashboard y diagnósticos
  // Al retornar directamente sin llamar a event.respondWith(), el navegador usa su stack
  // nativo C++ de red con 0ms de retraso por IPC, garantizando máxima velocidad.
  if (url.pathname.startsWith('/admin/') ||
      url.pathname.startsWith('/bodega/') ||
      url.pathname.startsWith('/auth/') || 
      url.pathname === '/dashboard' ||
      url.pathname === '/health' ||
      url.pathname === '/debug-db' ||
      url.pathname === '/diagnostico' ||
      url.pathname === '/sw.js') {
    return;
  }

  // 🔧 Estrategia 1: Imágenes (Cache First con respaldo de red)
  if (url.pathname.match(/\.(jpg|jpeg|png|gif|webp|svg|bmp|ico)$/i)) {
    event.respondWith(
      caches.match(request)
        .then(cachedResponse => {
          if (cachedResponse) {
            console.log('[Service Worker] ✅ Imagen desde caché:', url.pathname);
            return cachedResponse;
          }

          console.log('[Service Worker] 🌐 Imagen desde red:', url.pathname);
          return fetch(request)
            .then(networkResponse => {
              if (!networkResponse || networkResponse.status !== 200 || networkResponse.redirected) {
                return networkResponse;
              }

              const responseToCache = networkResponse.clone();
              caches.open(CACHE_NAME)
                .then(cache => {
                  cache.put(request, responseToCache);
                  console.log('[Service Worker] 💾 Imagen guardada en caché:', url.pathname);
                })
                .catch(error => {
                  console.error('[Service Worker] Error guardando imagen en caché:', error);
                });

              return networkResponse;
            })
            .catch(error => {
              console.error('[Service Worker] ❌ Error fetching imagen:', url.pathname, error);
              if (url.pathname.includes('ferdel.png')) {
                console.log('[Service Worker] 🖼️ Usando fallback para logo');
                return new Response(
                  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 120">
                    <rect width="400" height="120" fill="#2c5e2e"/>
                    <rect x="10" y="10" width="380" height="100" fill="#3c8c3c" rx="5"/>
                    <text x="200" y="55" font-family="Arial" font-size="28" fill="white" text-anchor="middle" font-weight="bold">FERDEL</text>
                    <text x="200" y="85" font-family="Arial" font-size="14" fill="#f0f0f0" text-anchor="middle">Granja Avícola</text>
                    <text x="200" y="102" font-family="Arial" font-size="11" fill="#ffd966" text-anchor="middle">Sistema de Ventas</text>
                  </svg>`,
                  {
                    headers: { 'Content-Type': 'image/svg+xml' }
                  }
                );
              }
              return new Response(
                `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
                  <rect width="100" height="100" fill="#cccccc"/>
                  <text x="50" y="55" font-family="Arial" font-size="14" fill="#666" text-anchor="middle">📷</text>
                </svg>`,
                {
                  headers: { 'Content-Type': 'image/svg+xml' }
                }
              );
            });
        })
    );
  }

  // 🔧 Estrategia 2: API de vendedores y páginas del vendedor (Network First para soporte offline)
  else if (url.pathname.startsWith('/vendedor/')) {
    event.respondWith(
      fetch(request)
        .then(networkResponse => {
          if (networkResponse && networkResponse.status === 200 && !networkResponse.redirected) {
            const responseToCache = networkResponse.clone();
            caches.open(CACHE_NAME)
              .then(cache => {
                cache.put(request, responseToCache);
              })
              .catch(error => {
                console.error('[Service Worker] Error guardando ruta del vendedor en caché:', error);
              });
          }
          return networkResponse;
        })
        .catch(() => {
          console.log('[Service Worker] 📦 Ruta del vendedor desde caché (offline):', url.pathname);
          return caches.match(request);
        })
    );
  }

  // 🔧 Estrategia 3: Recursos estáticos (CSS, JS, Fuentes) y landing principal (Cache First con revalidación)
  else if (url.pathname.match(/\.(html|css|js|woff2?|ttf|eot|otf)$/i) ||
    url.pathname === '/' ||
    url.pathname === '/index.html') {
    event.respondWith(
      caches.match(request)
        .then(cachedResponse => {
          if (cachedResponse) {
            // Revalidación en segundo plano
            fetch(request)
              .then(networkResponse => {
                if (networkResponse && networkResponse.status === 200 && !networkResponse.redirected) {
                  const responseToCache = networkResponse.clone();
                  caches.open(CACHE_NAME)
                    .then(cache => {
                      cache.put(request, responseToCache);
                      console.log('[Service Worker] 🔄 Revalidado:', url.pathname);
                    });
                }
              })
              .catch(error => {
                console.error('[Service Worker] Error revalidando recurso:', error);
              });

            return cachedResponse;
          }

          return fetch(request)
            .then(networkResponse => {
              if (!networkResponse || networkResponse.status !== 200 || networkResponse.redirected) {
                return networkResponse;
              }

              const responseToCache = networkResponse.clone();
              caches.open(CACHE_NAME)
                .then(cache => {
                  cache.put(request, responseToCache);
                  console.log('[Service Worker] 💾 Cacheado:', url.pathname);
                });

              return networkResponse;
            })
            .catch(error => {
              console.error('[Service Worker] ❌ Falló fetch de recurso offline:', url.pathname, error);
              return caches.match(request);
            });
        })
    );
  }

  // 🔧 Cualquier otra ruta dinámica: retorno directo a la red sin interceptar
  else {
    return;
  }
});

// Mensajes desde la página principal
self.addEventListener('message', event => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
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