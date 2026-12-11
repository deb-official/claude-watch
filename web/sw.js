'use strict';
// Claude Watch service worker: shows pushes, and keeps the app shell so it opens offline.
const CACHE = 'claude-watch-v3';
const SHELL = ['/', '/app.js', '/app.css', '/markdown.js', '/doc.css', '/theme.js', '/manifest.webmanifest', '/icon-192.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k !== CACHE) await caches.delete(k);
    await self.clients.claim();
  })());
});

// A file opened as the app's own page would leave you stuck (a Home Screen app has no Back button):
// show it under a link back to the app instead. Only whole-page visits; frames inside the app pass.
function wrapPage(url) {
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  const p = url.searchParams;
  const back = '/#/s/' + encodeURIComponent(p.get('id') || '') + '/f/' + encodeURIComponent(p.get('path') || '');
  return '<!doctype html><html><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">' +
    '<meta name="color-scheme" content="light dark"><title>' + esc((p.get('path') || '').split('/').pop()) + '</title><style>' +
    'html,body{margin:0;height:100%;font:16px -apple-system,system-ui,sans-serif;background:#f4f3ee;color:#1d1c1a}' +
    'body{display:flex;flex-direction:column}a{color:#2f6bd0;text-decoration:none;font-size:17px}' +
    'header{flex:none;padding:calc(12px + env(safe-area-inset-top)) 16px 12px;border-bottom:1px solid rgba(128,128,128,.3)}' +
    'main{flex:1;min-height:0;overflow:auto;-webkit-overflow-scrolling:touch}' +
    'iframe{display:block;width:100%;height:100%;border:0;background:#fff}' +
    '@media (prefers-color-scheme: dark){html,body{background:#1b1a18;color:#f2f0e9}a{color:#82aefc}}' +
    '</style></head><body><header><a href="' + esc(back) + '">‹ Back to Claude Watch</a></header>' +
    '<main><iframe src="' + esc(url.pathname + url.search) + '" title="File"></iframe></main></body></html>';
}

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.mode === 'navigate' && e.request.destination === 'document' && url.origin === location.origin &&
      url.pathname === '/api/raw') {
    e.respondWith(new Response(wrapPage(url), { headers: { 'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'" } }));
    return;
  }
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/')) return;
  e.respondWith(
    fetch(e.request)
      .then((r) => {
        if (r.ok) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); }
        return r;
      })
      .catch(() => caches.match(e.request).then((r) => r || caches.match('/')))
  );
});

self.addEventListener('push', (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  const jobs = [self.registration.showNotification(d.title || 'Claude Watch', {
    body: d.body || '',
    tag: d.tag || undefined,
    renotify: Boolean(d.tag),
    icon: '/icon-192.png',
    timestamp: d.ts ? d.ts * 1000 : Date.now(),
    data: { url: /^[0-9a-f-]{8,64}$/i.test(d.tag || '') ? '/#/s/' + encodeURIComponent(d.tag) : '/' },
  })];
  if (typeof d.badge === 'number' && self.navigator.setAppBadge) {
    jobs.push((d.badge ? self.navigator.setAppBadge(d.badge) : self.navigator.clearAppBadge()).catch(() => {}));
  }
  e.waitUntil(Promise.all(jobs));
});

// Tapping a notification opens the app on that session (where you can answer it).
self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const w of wins) {
      if ('focus' in w) {
        await w.focus();
        w.postMessage({ open: url });
        return;
      }
    }
    return self.clients.openWindow(url);
  })());
});
