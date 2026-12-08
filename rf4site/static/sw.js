// 서비스워커 (D-61) — 웹 푸시 수신 전용. 오프라인 캐시는 하지 않는다(데이터가 10분마다 바뀌는 서비스라
// 낡은 화면을 보여주는 것보다 네트워크 오류가 낫다). /sw.js 경로로 서빙돼야 사이트 전체(scope /)를 맡는다.
self.addEventListener('push', (event) => {
  const msg = event.data ? event.data.json() : {};
  event.waitUntil(self.registration.showNotification(msg.title || 'RF4 트렌드', {
    body: msg.body,
    tag: msg.tag,
    icon: '/static/icon-192.png',
    badge: '/static/badge-96.png',
    data: { url: msg.url || '/' },
  }));
});

// 알림을 누르면 열려 있는 창이 있으면 그 창에서, 없으면 새 창으로 어종 상세를 연다.
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const url = event.notification.data.url;
  event.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    for (const client of list) {
      if ('navigate' in client) return client.navigate(url).then((c) => c && c.focus());
    }
    return clients.openWindow(url);
  }));
});
