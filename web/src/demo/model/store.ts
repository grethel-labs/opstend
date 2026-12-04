// Downloading, checking and keeping the model file. Nothing reaches the engine unless
// its size, its SHA-256 and its GGUF layout match the pinned file. Runs in a worker
// (store.worker.ts); the functions take what they need so tests can run them anywhere.
import { checkGguf, GgufError } from "./gguf";
import { Sha256 } from "./sha256";
import type { ModelSpec } from "./spec";

export type Phase = "download" | "verify";
export type Progress = { phase: Phase; done: number; total: number };
/** Why a file was refused or could not be kept; each has its own text in the app. */
export type Failure = "size" | "hash" | "layout" | "network" | "storage" | "keep" | "private" | "aborted";

export class StoreError extends Error {
  constructor(public code: Failure, message: string) {
    super(message);
  }
}

type Store = Pick<Cache, "match" | "put" | "delete">;

/** A store that holds the file in memory only: for browsers that will not keep it. */
export function memoryStore(): Store {
  const held = new Map<string, Blob>();
  const key = (request: RequestInfo | URL) => String(request instanceof Request ? request.url : request);
  return {
    async match(request) {
      const blob = held.get(key(request));
      return blob ? new Response(blob) : undefined;
    },
    async put(request, response) {
      held.set(key(request), await response.blob());
    },
    async delete(request) {
      return held.delete(key(request));
    },
  };
}
type Report = (progress: Progress) => void;

const CHUNK = 4 << 20;

/** Hashes a stream chunk by chunk and refuses it at the first byte too many. */
function hashing(source: ReadableStream<Uint8Array>, spec: ModelSpec, phase: Phase, report: Report) {
  const hash = new Sha256();
  let done = 0;
  let last = 0;
  let failure: StoreError | null = null;
  const fail = (controller: ReadableStreamDefaultController<Uint8Array>, error: StoreError) => {
    failure = error;
    controller.error(error);
  };
  const reader = source.getReader();
  const stream = new ReadableStream<Uint8Array>({
    async pull(controller) {
      const { value, done: end } = await reader.read();
      if (end) {
        report({ phase, done, total: spec.size });
        if (done !== spec.size) return fail(controller, new StoreError("size", `${done} bytes instead of ${spec.size}`));
        const digest = hash.hex();
        if (digest !== spec.sha256) return fail(controller, new StoreError("hash", `SHA-256 ${digest} instead of ${spec.sha256}`));
        return controller.close();
      }
      done += value.length;
      if (done > spec.size) {
        await reader.cancel();
        return fail(controller, new StoreError("size", `more than ${spec.size} bytes`));
      }
      hash.update(value);
      if (done - last >= CHUNK) {
        last = done;
        report({ phase, done, total: spec.size });
      }
      controller.enqueue(value);
    },
    cancel(reason) {
      return reader.cancel(reason);
    },
  });
  return { stream, failure: () => failure };
}

/** Reads a stream to its end, for checking a file that is already stored. */
async function drain(stream: ReadableStream<Uint8Array>) {
  const reader = stream.getReader();
  for (;;) if ((await reader.read()).done) return;
}

/** Checks a stored or given file completely: size, SHA-256, GGUF layout. */
export async function verify(blob: Blob, spec: ModelSpec, report: Report = () => undefined): Promise<void> {
  if (blob.size !== spec.size) throw new StoreError("size", `${blob.size} bytes instead of ${spec.size}`);
  const checked = hashing(blob.stream(), spec, "verify", report);
  try {
    await drain(checked.stream);
  } catch (e) {
    throw checked.failure() ?? e;
  }
  try {
    await checkGguf(async (offset, length) => new Uint8Array(await blob.slice(offset, offset + length).arrayBuffer()), blob.size);
  } catch (e) {
    if (e instanceof GgufError) throw new StoreError("layout", e.message);
    throw e;
  }
}

/**
 * Downloads the pinned file into the store, hashing while it streams. A file of the
 * wrong size or hash fails the stream, so the store never keeps it.
 */
export async function download(spec: ModelSpec, store: Store, fetcher: typeof fetch, report: Report, signal?: AbortSignal): Promise<void> {
  let response: Response;
  try {
    response = await fetcher(spec.url, { signal, credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store" });
  } catch (e) {
    throw signal?.aborted ? new StoreError("aborted", "stopped") : new StoreError("network", String((e as Error).message ?? e));
  }
  if (!response.ok || !response.body) throw new StoreError("network", `HTTP ${response.status}`);
  const length = response.headers.get("content-length");
  if (length !== null && Number(length) !== spec.size) {
    await response.body.cancel();
    throw new StoreError("size", `${length} bytes announced instead of ${spec.size}`);
  }
  report({ phase: "download", done: 0, total: spec.size });
  const checked = hashing(response.body, spec, "download", report);
  try {
    await store.put(spec.url, new Response(checked.stream, {
      headers: { "content-type": "application/octet-stream", "content-length": String(spec.size) },
    }));
  } catch (e) {
    await store.delete(spec.url).catch(() => undefined);
    const failure = checked.failure();
    if (failure) throw failure;
    if (e instanceof StoreError) throw e;
    if (signal?.aborted) throw new StoreError("aborted", "stopped");
    if ((e as Error)?.name === "QuotaExceededError") throw new StoreError("storage", String((e as Error).message));
    // The stream ended well, so the browser refused to keep the file (private windows
    // often have little room).
    throw new StoreError("keep", String((e as Error)?.message ?? e));
  }
}

/** The stored file, checked again; anything that fails the check is removed. */
export async function open(spec: ModelSpec, store: Store, report: Report = () => undefined): Promise<Blob | null> {
  const found = await store.match(spec.url);
  if (!found) return null;
  const blob = await found.blob();
  try {
    await verify(blob, spec, report);
  } catch (e) {
    await store.delete(spec.url).catch(() => undefined);
    throw e;
  }
  return blob;
}
