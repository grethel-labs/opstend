// The service worker's offline copy (public/sw.js), run in Node with a cache and a network
// of its own: what is stored, and when the copy ends.
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { expect, test } from "@playwright/test";

const ORIGIN = "https://opstend.test";
const url = (of: string | { url: string }) => new URL(typeof of === "string" ? of : of.url, ORIGIN).href;

type Ask = { url: string; method: string; mode: string; headers: Headers };

function worker() {
  const stores = new Map<string, Map<string, Response>>();
  const open = (name: string) => {
    if (!stores.has(name)) stores.set(name, new Map());
    const held = stores.get(name)!;
    return {
      put: async (key: string | Ask, value: Response) => void held.set(url(key), value),
      addAll: async () => undefined,
    };
  };
  const caches = {
    open: async (name: string) => open(name),
    delete: async (name: string) => stores.delete(name),
    keys: async () => [...stores.keys()],
    match: async (key: string | Ask, options?: { cacheName?: string }) => {
      for (const [name, held] of stores) {
        if (options?.cacheName && options.cacheName !== name) continue;
        const hit = held.get(url(key));
        if (hit) return hit.clone();
      }
      return undefined;
    },
  };
  const on: Record<string, (event: unknown) => void> = {};
  let network: (ask: Ask) => Promise<Response> = async () => new Response("{}");
  vm.runInNewContext(readFileSync(new URL("../public/sw.js", import.meta.url), "utf8"), {
    self: { location: { origin: ORIGIN }, addEventListener: (type: string, run: (e: unknown) => void) => (on[type] = run), skipWaiting: async () => undefined, clients: { claim: async () => undefined } },
    caches, Response, Headers, URL,
    fetch: (ask: Ask) => network(ask),
  });
  const waiting: Promise<unknown>[] = [];
  const settle = async () => {
    for (let i = 0; i < 5; i++) await Promise.all(waiting);
    await new Promise((r) => setTimeout(r, 0));
  };
  return {
    stores,
    serve: (next: (ask: Ask) => Promise<Response>) => (network = next),
    async ask(path: string, method = "GET", mode = "cors") {
      let answer: Promise<Response> | undefined;
      on.fetch({
        request: { url: url(path), method, mode, headers: new Headers() },
        respondWith: (p: Promise<Response>) => (answer = p),
        waitUntil: (p: Promise<unknown>) => waiting.push(p),
      });
      try {
        return await answer;
      } finally {
        await settle();
      }
    },
    async activate() {
      on.activate({ waitUntil: (p: Promise<unknown>) => waiting.push(p) });
      await settle();
    },
    /** The addresses of the API whose answers are stored. */
    stored: () => [...stores.values()].flatMap((held) => [...held.keys()]).map((k) => k.slice(ORIGIN.length)).filter((k) => k.startsWith("/api/")).sort(),
  };
}

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const signedIn = (user = "anna", role = "admin") => ({ user, role, csrf: "key-for-changes" });
const server = (who: unknown = signedIn()) => async (ask: Ask) =>
  json(new URL(ask.url).pathname === "/api/session" ? who : { of: ask.url });
const unreachable = async () => {
  throw new TypeError("offline");
};

/** A worker that holds the copy of a signed-in person. */
async function filled() {
  const sw = worker();
  sw.serve(server());
  for (const path of ["/api/session", "/api/overview", "/api/security", "/api/jobs?open=true", "/api/hosts/pve:home:one"]) await sw.ask(path);
  return sw;
}

const PAGES = ["/api/hosts/pve:home:one", "/api/jobs?open=true", "/api/overview", "/api/security", "/api/session"];

test("the pages' answers are stored and read back without a connection", async () => {
  const sw = await filled();
  expect(sw.stored()).toEqual(PAGES);
  sw.serve(unreachable);
  const answer = (await sw.ask("/api/security"))!;
  expect(answer.status).toBe(200);
  expect(answer.headers.get("x-opstend-offline")).toBe("1");
  expect(await answer.json()).toEqual({ of: `${ORIGIN}/api/security` });
});

test("an unchanged answer (304) neither ends the copy nor takes its place", async () => {
  const sw = await filled();
  sw.serve(async () => new Response(null, { status: 304, headers: { etag: 'W/"1"' } }));
  expect((await sw.ask("/api/security"))!.status).toBe(304);
  expect(sw.stored()).toEqual(PAGES);
  sw.serve(unreachable);
  const answer = (await sw.ask("/api/security"))!;
  expect(answer.status).toBe(200);
  expect(await answer.json()).toEqual({ of: `${ORIGIN}/api/security` });
});

test("the stored session has no key for changes", async () => {
  const sw = await filled();
  sw.serve(unreachable);
  expect(await (await sw.ask("/api/session"))!.json()).toEqual({ user: "anna", role: "admin", csrf: "" });
});

test("only what is on the list is stored", async () => {
  const sw = worker();
  sw.serve(server());
  for (const path of [
    "/api/secrets/apps", "/api/secrets/apps/one/values", "/api/data-key", "/api/account/security", "/api/ai-keys",
    "/api/tokens/settings", "/api/users", "/api/people/mine", "/api/events?limit=200", "/api/audit/archive",
    "/api/approval-links/abc", "/api/integrations", "/api/subscriptions/vault", "/api/push", "/api/zorec/settings",
    "/api/workloads/one/config", "/api/workloads/one/config/export", "/api/workloads/one/panel",
    "/api/jobs/one/panel-result", "/api/catalog/look", "/api/identity/oidc", "/api/storage",
    "/api/something-new",
  ]) await sw.ask(path);
  expect(sw.stored()).toEqual([]);
});

test("an answer that says no-store is not stored", async () => {
  const sw = worker();
  sw.serve(async () => json({}, 200, { "cache-control": "no-store" }));
  await sw.ask("/api/overview");
  expect(sw.stored()).toEqual([]);
});

for (const [what, method] of [["signing out", "DELETE"], ["signing in", "POST"]]) {
  test(`${what} ends the copy`, async () => {
    const sw = await filled();
    sw.serve(async () => json({}));
    await sw.ask("/api/session", method);
    expect(sw.stored()).toEqual([]);
  });
}

test("signing out without a connection ends the copy", async () => {
  const sw = await filled();
  sw.serve(unreachable);
  await expect(sw.ask("/api/session", "DELETE")).rejects.toThrow("offline");
  expect(sw.stored()).toEqual([]);
});

test("a session that ran out or was revoked ends the copy", async () => {
  const sw = await filled();
  sw.serve(async () => json({ detail: "Please sign in." }, 401));
  expect((await sw.ask("/api/overview"))!.status).toBe(401);
  expect(sw.stored()).toEqual([]);
});

test("a session that says nobody is signed in ends the copy", async () => {
  const sw = await filled();
  sw.serve(server({ user: null }));
  await sw.ask("/api/session");
  expect(sw.stored()).toEqual([]);
});

for (const [what, who] of [["account", signedIn("bert", "admin")], ["role", signedIn("anna", "viewer")]] as const) {
  test(`another ${what} ends the copy and begins its own`, async () => {
    const sw = await filled();
    sw.serve(server(who));
    await sw.ask("/api/session");
    expect(sw.stored()).toEqual(["/api/session"]);
  });
}

test("an answer asked for before the end of the copy is not written after it", async () => {
  const sw = await filled();
  let arrive!: (answer: Response) => void;
  sw.serve((ask) => (ask.method === "GET" ? new Promise((r) => (arrive = r)) : Promise.resolve(json({}))));
  const late = sw.ask("/api/services");
  await sw.ask("/api/session", "DELETE");
  arrive(json({ old: true }));
  await late;
  expect(sw.stored()).toEqual([]);
});

test("what an earlier version stored is removed", async () => {
  const sw = worker();
  sw.stores.set("opstend-v1", new Map([[`${ORIGIN}/api/users`, json([])]]));
  await sw.activate();
  expect(sw.stored()).toEqual([]);
  expect([...sw.stores.keys()]).toEqual([]);
});

test("a download from the API never takes the place of the app's page", async () => {
  const sw = worker();
  sw.serve(async (ask) => new Response("x", { headers: { "content-type": ask.url.includes("/api/") ? "application/json" : "text/html" } }));
  await sw.ask("/", "GET", "navigate");
  await sw.ask("/api/workloads/one/config/export", "GET", "navigate");
  sw.serve(unreachable);
  expect((await sw.ask("/", "GET", "navigate"))!.headers.get("content-type")).toBe("text/html");
});
