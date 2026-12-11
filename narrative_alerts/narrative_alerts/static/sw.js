// Narrative Alerts service worker: shows push alerts (even with the app closed) and opens the token when tapped.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: 'Narrative Alerts', body: e.data && e.data.text() }; }
  const veryHigh = d.tier === 'very_high';
  e.waitUntil(self.registration.showNotification(d.title || 'Narrative Alerts', {
    body: d.body || '', tag: d.tag, renotify: true, icon: '/icon-192.png', badge: '/icon-192.png',
    data: { url: d.url || '/', pump: d.pump_url },
    actions: d.pump_url ? [{ action: 'pump', title: '💊 See on pump' }, { action: 'open', title: 'Details' }] : [], requireInteraction: veryHigh, vibrate: veryHigh ? [200, 100, 200, 100, 400] : [150, 80, 150],
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const data = e.notification.data || {};
  if (e.action === 'pump' && data.pump) { e.waitUntil(self.clients.openWindow(data.pump)); return; }
  const url = data.url || '/';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) { if ('focus' in c) { c.navigate(url); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
