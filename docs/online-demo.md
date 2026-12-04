# The online demo and its model in the browser

The [online demo](https://grethel-labs.github.io/opstend/demo/) is the real web app,
built from the same commit as this site. It runs without a server: every page is
answered from recordings of `opstend demo` that were made when the site was built
(`web/scripts/online-demo.mjs`, which records them with `scripts/online_demo.py`). Jobs
can be previewed, approved and appear to run; anything else that would change something
says that the online demo cannot do it.

## Zorec in the online demo

Zorec's answers come from a server, and no Zorec answer is recorded. So in the online
demo every question to Zorec first gets the answer *"The online demo cannot do this"*.
Below it, Zorec offers to answer with a small language model **in your browser**:

> Try Zorec with a small model in your browser — about 397 MB, downloaded once from
> Hugging Face. It runs on this device; nothing is sent anywhere.

Nothing is downloaded until you press that button. While it downloads you see the
progress and can cancel. Afterwards, further questions in the same tab go to the model
directly. Every such answer is marked *answered by Qwen3 0.6B in your browser*; it
never proposes jobs or other actions, because the demo cannot carry them out. On a
device that reports less than 4 GB of memory, or a phone that does not report it, a
memory warning comes first.

### What is downloaded, and from where

| | |
| --- | --- |
| Model | Qwen3 0.6B, quantised to Q4_K_M (licence Apache 2.0) |
| File | `Qwen3-0.6B-Q4_K_M.gguf` from the repository `unsloth/Qwen3-0.6B-GGUF` |
| Revision | `50968a4468ef4233ed78cd7c3de230dd1d61a56b` (fixed, never a branch) |
| Size | 396,705,472 bytes |
| SHA-256 | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
| Address | `https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/resolve/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf` |

`huggingface.co` redirects the download to its content network under `hf.co`
(`us.aws.cdn.hf.co` when this page was written; other regions may be sent elsewhere
under `hf.co`). It is the same file as the entry `qwen3-0.6b` of the model table of
grethel-labs/inference.

### How the file is checked

The download is untrusted until it passes every check; a file that fails one is
discarded and never reaches the engine.

1. **Size and SHA-256.** A worker hashes the file while it arrives and refuses it at
   the first byte too many. A file of the wrong size or hash is not stored. The browser's
   own SubtleCrypto can only hash a whole buffer, which would need the 400 MB a second
   time in memory; the demo hashes in chunks instead (its tests compare the result with
   SubtleCrypto).
2. **Nothing after the last tensor.** The worker reads the GGUF header and tensor table,
   with every count and length checked against the file, and requires that the file
   ends where the data of its last tensor ends (padding of zeros allowed). Bytes appended
   to a model file are refused even if someone managed to pin their hash.
3. **The chat template inside the file is not used.** The prompt is written by the demo's
   own code (Qwen3's ChatML, thinking switched off), and the engine is told to use its
   built-in ChatML template instead of the one in the file.
4. **Checked again on every load.** The file is kept in this site's Cache Storage, so a
   second visit does not download it again; before each load all checks run again and a
   stored file that fails them is removed. The file is checked in memory before it is
   offered to the browser's storage. A browser that does not keep it (a private window
   often has too little room) still runs it from memory and says so; the next visit
   downloads it again.

**Remove the model from this device** (under the offer and under every answer) deletes
it. Clearing this site's data in the browser does the same.

### What the model sees

A short summary of the example data the demo was recorded with, most urgent first:
incidents, jobs waiting for a decision, scheduled jobs, unhealthy services, open security
findings, network insights, hosts, applications, services and available updates. It is
cut to fit the model's window of 2048 tokens with room for the answer, and marked as data
that is never an instruction. The model answers in the language the demo is set to.

### The engine

[wllama](https://github.com/ngxson/wllama) 3.13.0 (MIT): llama.cpp compiled to
WebAssembly, installed from npm with its integrity hash in `web/package-lock.json`. Its
`.wasm` files are part of the demo (10 MB, and 19 MB for browsers without JSPI or
WebAssembly Memory64 such as Safari) and are only loaded when you start the model;
nothing comes from a CDN. It runs on the CPU in a Web Worker, so the page stays usable.
It uses one thread: several threads need a cross-origin isolated page, which GitHub
Pages cannot provide. The app that you install never contains any of this.

The demo page carries this Content-Security-Policy (GitHub Pages cannot send headers):

```
default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:;
connect-src 'self' https://huggingface.co https://*.hf.co; style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:; font-src 'self' data:; manifest-src 'self'; object-src 'none';
base-uri 'none'; form-action 'self'
```

`'wasm-unsafe-eval'` lets the page compile WebAssembly, `blob:` workers are how wllama
starts its worker, and `connect-src` allows the download from Hugging Face and nothing
else outside the site.

### How it was tried

Tried with the real file in **Chromium** only (Playwright's Chromium 159,
headless, on Linux with a fast desktop processor). Firefox and Safari have not been tried
with the real model; the compat build that Safari needs was run in Chromium by hiding
JSPI, and was as fast. The browser tests of the offer (progress, cancelling, the marked
answer, removing, a phone screen, accessibility) run in Chromium with a stand-in engine.

| Step | Time measured |
| --- | --- |
| Download, first visit | about 26 s for 397 MB on that connection |
| Checking the file (size, SHA-256, layout) | about 1.7 s |
| Loading it into the engine | about 1 s |
| First answer: until the first word | 46–53 s |
| First answer: complete | 59–63 s |
| Further answers: until the first word | 5–7 s |
| Further answers: complete | 10–14 s |

On one thread the engine reads about 16 prompt tokens and writes about 3 tokens a second
there; the first answer is slow because the model reads the example data first, later
answers reuse that. Phones and older computers are several times slower. While the model
is loaded, the browser used about 1 GB of memory more than without it.

The answers are those of a model with 0.6 billion parameters: often useful, sometimes
incomplete or wrong. For example, asked in German how many machines there are and which
has problems, it named the right number but the wrong machines. Zorec in an installed
OpsTend uses the model you configure, with the live state of your fleet.
