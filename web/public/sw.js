// OpsTend service worker: installable app shell and a read-only offline view.
// State-changing requests always go to the network; nothing is queued offline.
const VERSION = "opstend-v2"; // the app itself
const ANSWERS = "opstend-answers-v2"; // the offline view: the last answers, of one session
const SHELL = ["/", "/manifest.webmanifest", "/brand/opstend.svg", "/icons/icon-192.png"];

// The answers the offline view is made of. Only these are stored: whatever can show a
// secret, a log, a session, a token or a person's own entries is not on the list.
// `tests/test_offline_list.py` asks of every address of the API which side it is on.
const KEPT = [
  /^\/api\/i18n(\/[^/?]+)?$/,
  /^\/api\/(overview|hosts|guests|services|network|security|jobs|workloads|updates)$/,
  /^\/api\/(app-updates|catalog|catalog-template|publications|public-entry|vpn|policy|cluster)$/,
  /^\/api\/(first-steps|island|system-services|relocation|proxmox|vulnerability-data|web-apps)$/,
  /^\/api\/(kept-data|model-service|model-table|adoptable-guests|onboarding|disaster)$/,
  /^\/api\/(apps\/overview|apps\/update-default|zorec\/status|jobs\/waiting|cluster\/ca)$/,
  /^\/api\/(publications\/targets|publications\/sign-in-groups|public-entry\/routes)$/,
  /^\/api\/(disaster\/inventory|disaster\/drills|onboarding\/vpn-plan)$/,
  /^\/api\/(network\/modules|network\/sources|network\/source-types)$/,
  /^\/api\/(proxmox\/firewall-outcomes|proxmox\/firewall-waiting|proxmox\/firewall\/[^/?]+)$/,
  /^\/api\/proxmox\/guests\/[^?]+\/ha$/,
  /^\/api\/(web-certificate|web-certificate\/authority(\?scope=[^&]*)?)$/,
  /^\/api\/hosts\/[^?]+$/,
  /^\/api\/guests\/[^?]+$/,
  /^\/api\/images\/[^?]+\/licenses$/,
  /^\/api\/jobs\/[^/?]+$/,
  /^\/api\/jobs\?open=true$/,
  /^\/api\/network\/topology(\?[^/]*)?$/,
  /^\/api\/model-service\/choices(\?host=[^&]*)?$/,
  /^\/api\/apps\/programs\/[^/?]+(\/fit)?$/,
  /^\/api\/catalog\/(?!look$|discovery$)[^/?]+(\/yaml)?$/,
  /^\/api\/cluster\/nodes\/[^/?]+\/(port|removal|controller(\?may=[^&]*)?)$/,
  /^\/api\/workloads\/[^/?]+(\/(backups|updates|recovery|firewall|publications|move-targets|relocate))?$/,
  /^\/api\/workloads\/[^/?]+\/reviews(\/[^/?]+)?$/,
];

// Every write to the offline copy and every end of it run one after the other. An answer
// asked for before the copy ended (`ended` counts) is not written after it.
let ended = 0;
let writes = Promise.resolve();
const inTurn = (work) => (writes = writes.then(work).catch(() => undefined));
function forget() {
  ended += 1;
  return inTurn(() => caches.delete(ANSWERS));
}
function store(request, response, asked) {
  return inTurn(async () => {
    if (asked === ended) await (await caches.open(ANSWERS)).put(request, response);
  });
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  // Also what an earlier version of this file stored goes, once.
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION && k !== ANSWERS).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

// Who is signed in decides whose copy it is: it ends with the session and with another
// account or role. Returns once the copy is as it has to be.
async function session(request, response, asked) {
  const said = await response.clone().json().catch(() => null);
  if (!said || !said.user) return forget();
  const before = await caches.match(request, { cacheName: ANSWERS });
  const who = before ? await before.json().catch(() => null) : null;
  if (who && (who.user !== said.user || who.role !== said.role)) {
    await forget();
    asked = ended;
  }
  // Without the key for changes: offline nothing can be changed anyway.
  return store(request, new Response(JSON.stringify({ ...said, csrf: "" }), {
    status: response.status, headers: { "content-type": "application/json" },
  }), asked);
}

async function offline(key) {
  const hit = await caches.match(key);
  if (hit) {
    const headers = new Headers(hit.headers);
    headers.set("x-opstend-offline", "1");
    return new Response(await hit.blob(), { status: hit.status, headers });
  }
  return new Response(JSON.stringify({ detail: "offline" }), {
    status: 503, headers: { "content-type": "application/json", "x-opstend-offline": "1" },
  });
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.method !== "GET") {
    // Signing out or in ends the copy, also when the server cannot be reached. Once
    // before and once after: another tab may have asked in between.
    if (url.pathname === "/api/session") event.respondWith(forget().then(() => fetch(req)).finally(forget));
    return;
  }
  if (url.pathname === "/api/stream") return;
  if (url.pathname.startsWith("/assets/")) {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
      const copy = res.clone();
      caches.open(VERSION).then((c) => c.put(req, copy));
      return res;
    })));
    return;
  }
  const api = url.pathname.startsWith("/api/");
  const page = !api && req.mode === "navigate";
  const asked = ended;
  // Network first; the last good answer serves as offline fallback.
  event.respondWith(fetch(req).then(async (res) => {
    if (res.status === 401) await forget();
    else if (url.pathname === "/api/session" && res.ok) await session(req, res, asked);
    else if (api && res.ok && KEPT.some((one) => one.test(url.pathname + url.search))
      && !(res.headers.get("cache-control") || "").includes("no-store")) {
      event.waitUntil(store(req, res.clone(), asked));
    } else if (page && res.ok && (res.headers.get("content-type") || "").startsWith("text/html")) {
      const copy = res.clone();
      event.waitUntil(caches.open(VERSION).then((c) => c.put("/", copy)));
    }
    return res;
  }).catch(() => offline(page ? "/" : req)));
});

self.addEventListener("push", (event) => {
  const data = event.data ? event.data.json() : { title: "OpsTend", body: "" };
  event.waitUntil(self.registration.showNotification(data.title, {
    body: data.body, icon: "/icons/icon-192.png", badge: "/icons/icon-192.png",
    data: { url: data.url || "/" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow(event.notification.data.url));
});
