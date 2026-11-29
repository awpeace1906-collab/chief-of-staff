// Keeps the app shell available offline; data always comes fresh from the server.
const CACHE = "cos-shell-v3";
const SHELL = ["/", "/static/app.js", "/static/manifest.webmanifest", "/static/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/oauth/") || url.pathname.startsWith("/a/") || url.pathname === "/login") return;
  // network first, so updates land right away; fall back to the cached shell offline
  e.respondWith(
    fetch(e.request).then((r) => {
      if (r.ok && r.type === "basic" && !r.redirected) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request))
  );
});

// Proposal alerts (Web Push, cos/webpush.py). Approve and Decline answer through the proposal's signed link;
// a draft email, or a browser without buttons, opens the proposal instead.
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) {}
  const actions = d.approve ? [{ action: "approve", title: "Approve" }, { action: "decline", title: "Decline" }] : [];
  e.waitUntil(self.registration.showNotification(d.title || "Chief of Staff", {
    body: d.body || "", tag: d.pid || "proposal", data: d, actions, icon: "/static/icon-192.png",
  }));
});

self.addEventListener("notificationclick", (e) => {
  const d = e.notification.data || {};
  e.notification.close();
  const token = e.action === "approve" ? d.approve : e.action === "decline" ? d.decline : null;
  if (!token) {
    // the body: open the proposal's page if there is a link, else Today
    e.waitUntil(self.clients.openWindow(d.approve ? "/a/" + encodeURIComponent(d.approve) : "/#today"));
    return;
  }
  e.waitUntil(
    fetch("/a/" + encodeURIComponent(token) + "?via=webpush", { method: "POST", headers: { Accept: "application/json" } })
      .then((r) => r.ok ? r.json() : Promise.reject(r.status))
      .then((r) => self.registration.showNotification(r.status === "approved" ? "Approved" : "Declined",
        { body: d.title || "", tag: (d.pid || "proposal") + "-done" }))
      .catch(() => self.clients.openWindow("/#today"))
  );
});
