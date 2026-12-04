// The worker that downloads, checks and keeps the model file, so the page stays
// responsive while 400 MB are hashed. It answers one request at a time; the page stops
// a download by ending the worker.
import { CACHE, MODEL } from "./spec";
import { download, memoryStore, open, StoreError, type Progress } from "./store";

export type Request = { type: "status" } | { type: "prepare"; download: boolean } | { type: "remove" };
export type Reply =
  | { type: "status"; stored: boolean }
  | { type: "progress"; progress: Progress }
  | { type: "ready"; blob: Blob; kept: boolean; why: string }
  | { type: "missing" }
  | { type: "removed" }
  | { type: "error"; code: StoreError["code"]; message: string };

const scope = self as unknown as { postMessage(reply: Reply): void; onmessage: ((e: MessageEvent<Request>) => void) | null };
const send = (reply: Reply) => scope.postMessage(reply);
const report = (progress: Progress) => send({ type: "progress", progress });

async function cache(): Promise<Cache> {
  if (!("caches" in self)) throw new StoreError("private", "Cache Storage is not available");
  try {
    return await caches.open(CACHE);
  } catch (e) {
    throw new StoreError("private", String((e as Error).message));
  }
}

async function room() {
  const estimate = await navigator.storage?.estimate?.().catch(() => undefined);
  if (estimate?.quota !== undefined && estimate.quota - (estimate.usage ?? 0) < MODEL.size) {
    throw new StoreError("storage", `${estimate.quota - (estimate.usage ?? 0)} bytes free`);
  }
}

async function handle(request: Request) {
  if (request.type === "status") {
    const store = "caches" in self ? await caches.open(CACHE).catch(() => null) : null;
    return send({ type: "status", stored: !!(await store?.match(MODEL.url)) });
  }
  if (request.type === "remove") {
    if ("caches" in self) await caches.delete(CACHE);
    return send({ type: "removed" });
  }
  // A browser that will not keep the file (a private window, too little room) still
  // runs it: the file is downloaded into memory, checked, and only then offered to the
  // browser's storage.
  let store: Cache | null = null;
  let why = "";
  try {
    store = await cache();
  } catch (e) {
    why = String((e as Error).message ?? e);
  }
  const found = store ? await open(MODEL, store, report) : null;
  if (found) return send({ type: "ready", blob: found, kept: true, why: "" });
  if (!request.download) return send({ type: "missing" });
  const held = memoryStore();
  await download(MODEL, held, fetch, report);
  const blob = await open(MODEL, held, report);
  if (!blob) throw new StoreError("storage", "the file was not kept");
  let kept = false;
  if (store) {
    try {
      await room();
      await store.put(MODEL.url, new Response(blob, { headers: { "content-type": "application/octet-stream", "content-length": String(MODEL.size) } }));
      kept = true;
    } catch (e) {
      await store.delete(MODEL.url).catch(() => undefined);
      why = String((e as Error).message ?? e);
    }
  }
  send({ type: "ready", blob, kept, why });
}

scope.onmessage = (e) => {
  // Only the page that started this worker can post to it: its messages carry no origin
  // (an empty string) or the page's own. Anything else is not a request of this app.
  if (e.origin !== "" && e.origin !== self.location.origin) return;
  handle(e.data).catch((err: unknown) => {
    const code = err instanceof StoreError ? err.code : "network";
    send({ type: "error", code, message: String((err as Error)?.message ?? err) });
  });
};
