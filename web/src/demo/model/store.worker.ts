// The worker that downloads, checks and keeps the model file, so the page stays
// responsive while 400 MB are hashed. It answers one request at a time; the page stops
// a download by ending the worker.
import { CACHE, MODEL } from "./spec";
import { download, open, StoreError, type Progress } from "./store";

export type Request = { type: "status" } | { type: "prepare"; download: boolean } | { type: "remove" };
export type Reply =
  | { type: "status"; stored: boolean }
  | { type: "progress"; progress: Progress }
  | { type: "ready"; blob: Blob }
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
  const store = await cache();
  let blob = await open(MODEL, store, report);
  if (!blob) {
    if (!request.download) return send({ type: "missing" });
    await room();
    await download(MODEL, store, fetch, report);
    blob = await open(MODEL, store, report);
  }
  if (!blob) throw new StoreError("storage", "the file was not kept");
  send({ type: "ready", blob });
}

scope.onmessage = (e) => {
  handle(e.data).catch((err: unknown) => {
    const code = err instanceof StoreError ? err.code : "network";
    send({ type: "error", code, message: String((err as Error)?.message ?? err) });
  });
};
