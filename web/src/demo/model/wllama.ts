// llama.cpp compiled to WebAssembly (wllama), on the CPU. Its .wasm files are part of
// the online demo build, so nothing is loaded from a CDN. Browsers without JSPI or
// Memory64 (Safari) use wllama's compat build, also bundled.
import { LoggerWithoutDebug, Wllama } from "@wllama/wllama";
import wasm from "@wllama/wllama/esm/wasm/wllama.wasm?url";
import compatWasm from "@wllama/wllama-compat/wasm/wllama.wasm?url";
import compatWorker from "@wllama/wllama-compat/wasm/wllama.js?raw";
import { WINDOW } from "./context";

export async function load(blob: Blob) {
  const engine = new Wllama({ default: wasm }, { logger: LoggerWithoutDebug, suppressNativeLog: true });
  engine.setCompat({ wasm: compatWasm, worker: { code: compatWorker } });
  try {
    await engine.loadModel([blob], {
      n_ctx: WINDOW.context,
      // CPU only: the same path in every browser. Threads only where the page is
      // cross-origin isolated; GitHub Pages is not, so it runs on one thread there.
      n_gpu_layers: 0,
      n_parallel: 1,
      // The template inside the file is never used; prompts are written by context.ts.
      jinja: false,
      chat_template: "chatml",
    });
  } catch (e) {
    await engine.exit().catch(() => undefined);
    throw Object.assign(new Error(String((e as Error)?.message ?? e)), { code: "engine" });
  }
  return {
    async generate(prompt: string, onText: (text: string) => void, signal: AbortSignal) {
      await engine.createCompletion({
        prompt,
        stream: true,
        abortSignal: signal,
        max_tokens: WINDOW.answer,
        // Lower than Qwen3's 0.7 for chat: the answers should repeat facts, not vary them.
        temperature: 0.3,
        top_p: 0.8,
        top_k: 20,
        stop: ["<|im_end|>", "<|im_start|>"],
        onData: (chunk) => onText(chunk.choices?.[0]?.text ?? ""),
      });
    },
    exit: () => engine.exit().catch(() => undefined),
  };
}
