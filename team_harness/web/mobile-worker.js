"use strict";

self.addEventListener("push", event => {
  const notice = event.data?.json() || {};
  const path = /^\/workbench\?task=[0-9a-f]{32}$/.test(notice.path) ? notice.path : "/workbench";
  event.waitUntil(self.registration.showNotification("Team Harness", {
    body: notice.body || "你有一条新的任务提醒。",
    tag: notice.tag,
    data: {path},
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const path = event.notification.data?.path;
  const target = /^\/workbench\?task=[0-9a-f]{32}$/.test(path) ? path : "/workbench";
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    const workbench = windows.find(client => new URL(client.url).pathname === "/workbench");
    if (workbench) {
      try {
        const opened = await workbench.navigate(target);
        if (opened) return opened.focus();
      } catch {
        // A closing window can race with notification delivery.
      }
    }
    return self.clients.openWindow(target);
  })());
});
