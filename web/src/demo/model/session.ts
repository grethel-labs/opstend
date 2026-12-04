// The browser model of one tab: whether it is stored, loading or ready, shared by every
// Zorec message that offers it. Pages subscribe with useBrowserModel().
import { useSyncExternalStore } from "react";
import { buildContext, buildPrompt, cleanAnswer } from "./context";
import type { Progress } from "./store";

export type Step = Progress | { phase: "load" };
export type Failure = "size" | "hash" | "layout" | "network" | "storage" | "keep" | "private" | "aborted" | "engine" | "missing";

export interface Backend {
  stored(): Promise<boolean>;
  /** Says whether the browser kept the file; nothing means it did (or it was kept before). */
  prepare(download: boolean, report: (step: Step) => void, signal: AbortSignal): Promise<{ kept: boolean; why: string } | undefined | void>;
  generate(prompt: string, onText: (text: string) => void, signal: AbortSignal): Promise<void>;
  remove(): Promise<void>;
}

export type State = {
  /** null while it is not known yet whether the file is stored. */
  stored: boolean | null;
  phase: "idle" | "preparing" | "ready" | "failed" | "removed";
  step: Step | null;
  failure: Failure | null;
  detail: string;
  /** Why the browser did not keep a model that runs from memory now; "" if it did. */
  notKept: string;
};

type Recorded = Record<string, { status: number; body: unknown }>;

let backend: Backend | null = null;
let state: State = { stored: null, phase: "idle", step: null, failure: null, detail: "", notKept: "" };
let stopping: AbortController | null = null;
const listeners = new Set<() => void>();

function set(patch: Partial<State>) {
  state = { ...state, ...patch };
  listeners.forEach((l) => l());
}

/**
 * The engine: wllama, or the stand-in a browser test puts on the window before the page
 * loads (`opstendBrowserModel`), so tests never download 400 MB.
 */
async function engine(): Promise<Backend> {
  if (backend) return backend;
  const stand = (window as unknown as { opstendBrowserModel?: Backend }).opstendBrowserModel;
  backend = stand ?? (await import("./engine")).realBackend();
  return backend;
}

async function check() {
  try {
    set({ stored: await (await engine()).stored() });
  } catch {
    set({ stored: false });
  }
}

export function useBrowserModel(): State {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      if (state.stored === null && listeners.size === 1) void check();
      return () => listeners.delete(listener);
    },
    () => state,
  );
}

/** Downloads (if allowed and needed), checks and loads the model. */
export async function prepare(download: boolean): Promise<boolean> {
  if (state.phase === "ready") return true;
  if (state.phase === "preparing") return false;
  stopping = new AbortController();
  set({ phase: "preparing", step: null, failure: null, detail: "" });
  try {
    const result = await (await engine()).prepare(download, (step) => set({ step }), stopping.signal);
    const kept = !result || result.kept;
    set({ phase: "ready", stored: kept, step: null, notKept: kept ? "" : result.why || "?" });
    return true;
  } catch (e) {
    const code = ((e as { code?: Failure }).code ?? "engine") as Failure;
    set({ phase: code === "aborted" ? "idle" : "failed", failure: code === "aborted" ? null : code, detail: String((e as Error).message ?? e), step: null });
    if (code !== "aborted") void check();
    return false;
  } finally {
    stopping = null;
  }
}

export function cancel() {
  stopping?.abort();
}

export async function remove() {
  stopping?.abort();
  await (await engine()).remove();
  set({ stored: false, phase: "removed", step: null, failure: null, detail: "", notKept: "" });
}

/** Streams an answer to `question` from the recorded data, in the demo's language. */
export async function answer(question: string, lang: string, recorded: Recorded, onText: (text: string) => void, signal: AbortSignal) {
  const prompt = buildPrompt(lang, question, buildContext(recorded));
  let text = "";
  await (await engine()).generate(prompt, (piece) => {
    text += piece;
    onText(cleanAnswer(text));
  }, signal);
  return cleanAnswer(text);
}
