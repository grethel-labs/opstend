// The real backend: the storage worker keeps and checks the file, wllama (loaded only
// when the visitor starts the model) runs it.
import type { Backend, Step } from "./session";
import type { Reply, Request } from "./store.worker";

/** One request to a fresh storage worker; stopping ends the worker and its download. */
function ask(request: Request, report: (step: Step) => void, signal?: AbortSignal): Promise<Reply> {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL("./store.worker.ts", import.meta.url), { type: "module" });
    const stop = () => {
      worker.terminate();
      reject(Object.assign(new Error("stopped"), { code: "aborted" }));
    };
    if (signal?.aborted) return stop();
    signal?.addEventListener("abort", stop, { once: true });
    const end = () => {
      signal?.removeEventListener("abort", stop);
      worker.terminate();
    };
    worker.onmessage = (e: MessageEvent<Reply>) => {
      const reply = e.data;
      if (reply.type === "progress") return report(reply.progress);
      end();
      if (reply.type === "error") reject(Object.assign(new Error(reply.message), { code: reply.code }));
      else resolve(reply);
    };
    worker.onerror = (e) => {
      end();
      reject(Object.assign(new Error(e.message || "the worker failed"), { code: "engine" }));
    };
    worker.postMessage(request);
  });
}

async function stored(signal?: AbortSignal) {
  const reply = await ask({ type: "status" }, () => undefined, signal);
  return reply.type === "status" && reply.stored;
}

export function realBackend(): Backend {
  let engine: Awaited<ReturnType<typeof import("./wllama").load>> | null = null;
  return {
    stored,
    async prepare(download, report, signal) {
      if (engine) return undefined;
      const reply = await ask({ type: "prepare", download }, report, signal);
      if (reply.type !== "ready") throw Object.assign(new Error("the model is not stored"), { code: "missing" });
      // A fresh worker must be able to read a file before the UI says it was kept.
      const kept = reply.kept && await stored(signal).catch(() => false);
      if (signal.aborted) throw Object.assign(new Error("stopped"), { code: "aborted" });
      report({ phase: "load" });
      const { load } = await import("./wllama");
      const loaded = await load(reply.blob);
      if (signal.aborted) {
        await loaded.exit();
        throw Object.assign(new Error("stopped"), { code: "aborted" });
      }
      engine = loaded;
      return { kept, why: kept ? "" : reply.why || "the browser cache did not retain the file" };
    },
    async generate(prompt, onText, signal) {
      if (!engine) throw Object.assign(new Error("the model is not loaded"), { code: "engine" });
      await engine.generate(prompt, onText, signal);
    },
    async remove() {
      await engine?.exit();
      engine = null;
      await ask({ type: "remove" }, () => undefined);
    },
  };
}
