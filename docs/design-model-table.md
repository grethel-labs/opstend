# Design: a live model table and a clean model replacement

Status: approved by the owner on 2026-12-19. OpsTend side built (see docs/model-service.md); names in OpsTend follow its conventions (API under `/api/...`, tool names without dots, changing tools start with `prepare_`).

## Why

The owner wants Zorec to run on another model,
[OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF)
in 4 bit with its n-gram embedding table, as fast as possible. Doing that today shows
three gaps:

1. **The model table is code.** The models a person can choose come from
   `models/table.json` in the inference repository, baked into its image, and from
   OpsTend's vendored copy `catalog/inference-models.json`. A model that is not in a
   release cannot be chosen. The owner's ruling: the table belongs to the live OpsTend
   instance, not to the code.
2. **A change of model is not clean.** Changing the setting `model` restarts the
   container, and the new model is downloaded only then: with 36 GB the AI is gone for a
   long time. And the generic change path (`workloads/update_ops.py`, `change`) proves a
   change on a copy while the application keeps running, which for a model means two
   models in memory at once. On the lab server that does not fit (GTT allocations bypass the
   container's limit, see the 2026-12-05 host OOM). **Two models must never be loaded at
   the same time.**
3. **Zorec cannot do it.** There is no tool for it, and no rule for when a new model is
   good enough to delete the old one.

The owner's wanted procedure: download the new model first while the old one keeps
answering; switch without the AI deciding anything; delete the old model only if the
new one meets the standards. Zorec may start the same procedure, with the same
information the owner gave, or after a short question-and-answer round with the person
who asked.

## Goals

- The model table lives in OpsTend's replicated state and is edited in the web app, the
  API and through Zorec's tools.
- A new entry comes only through the existing checks (pins, GGUF structure, reviewed
  chat template, size, memory fit).
- Replacing the model is one job with fixed steps: prepare (download + check, old model
  answering), switch (old unloaded, new loaded), prove (standard battery), then delete
  the old files, or go back.
- Speed profiles per model, switchable in the app: **fast** (MTP draft head, 262,144
  tokens of context) and **long** (no MTP, up to the model's maximum, 1,048,576 for
  Qwen4). Default: fast.
- Zorec can propose a replacement; a person approves it; the job then runs without AI.
- First use: replace `qwen4-35b-a3b` on the lab server by the uncensored Q4_K_M with the
  Q4_K_M MTP head, profile fast.

## Non-goals

- No automatic search for "better" models. Zorec acts when someone asks.
- No hot standby. There is a short gap (unload, load: about one to two minutes for a
  35 GB model) in which the AI does not answer; the job says so before it starts.
- No change to how the engine checks files (`inference/screen.py`, `gguf.py`); it is
  reused as it is.
- Cloud and gateway models are out of scope; this is about the local engine.

## Anti-goals

- Two models loaded at once, ever, including in a trial or a rollback.
- The AI approving its own switch, or the AI judging whether the new model is good
  enough. The battery is fixed code with fixed thresholds.
- Deleting the old model before the new one has passed.
- A table entry that skipped a check because it came from Zorec or from a person.

## Constraints

- One engine container per host keeps `--models-max 1`: llama.cpp's router has at most
  one model loaded.
- The engine's control API (`/control/v1/*`, port `INFERENCE_CONTROL_PORT`, the
  application's own key) is already reachable from OpsTend; it adds Hugging Face files
  pinned and checked (`add_from_hub`) and deletes models (`DELETE /control/v1/models/{id}`).
- The engine already reads a table from a file (`INFERENCE_TABLE`) and keeps models
  added at run time in `state/custom.json` and `state/added.json`.
- A model id is explicit; OpsTend never addresses aliases (owner rule, 2026-12-04).
- The shipped template for Qwen4 (`qwen4`) is reviewed; the uncensored files are the
  same architecture and get the same reviewed template, never the one in the file.
- Memory: model weights on the GPU, the embedding table on the CPU (mmap, lazy), KV
  cache, draft head and draft KV must fit the budget (`INFERENCE_MEMORY_BUDGET_MIB`) and
  leave the host at least 12 GiB available.

## Approaches considered

- **A. The table lives in OpsTend (chosen by the owner).** OpsTend keeps the table in its
  replicated store and hands each engine the entries it needs through the control API.
  The release tables become a catalog of suggestions. One source for every engine, for
  sizing and for Zorec. Without OpsTend an engine still works from its shipped table or
  a mounted file.
- **B. The table lives in each engine.** Each engine keeps its own in its state volume;
  OpsTend reads it. Engines drift apart, and sizing and Zorec need to ask each engine.
  Not chosen.

## The design

### 1. The live table (OpsTend)

- New store document `model_table`: a list of entries in the engine's table schema
  (`id`, `repository`, `revision`, `file`, `size`, `sha256`, `quantization`, `template`,
  `license`, `context`, `context_max`, `needs`, `artifacts`, `draft`, `embedding_table`,
  `options`, `tools`), plus OpsTend's own fields:
  - `profiles`: `{"fast": {"context": 262144, "draft": true}, "long": {"context":
    1048576, "draft": false}}`; the options of each profile (spec-type, draft n-max)
    come from the entry.
  - `origin`: `suggested` (from a release), `added` (by a person or Zorec through the
    checks), with who and when.
  - `checks`: the engine's admission record (pins, structure, template, Hugging Face's
    scan) once it has been downloaded somewhere.
- On upgrade, the entries of the vendored `catalog/inference-models.json` are imported
  as `suggested`; entries in use are kept even when a later release drops them.
- `model_sizing.py` and `model_service.py` read the live table instead of the file.
- The adapter setting `model` stops being a fixed `select`: its options come from the
  live table (the catalog's `options` stays as the fallback for a fresh install and
  for the engine's own validation).
- Web app: the Inference page gets a "Models" list (suggested and added, size, profile,
  where downloaded) and "Add from Hugging Face" (repository, file, optional revision,
  draft file, template). Adding pins the files through the engine and stores the entry
  only when the engine's checks pass.
- API and MCP: `GET/POST/DELETE /api/model-table` (OpsTend has no `/api/v1` prefix), `GET /api/model-table/inspect`, `POST /api/model-service/replace`, and the same as Zorec tools.

### 2. The engine side (inference repo)

The engine gets entries from OpsTend; it does not need its own table for that.

- `POST /control/v1/models` accepts a full table entry (with `draft`,
  `embedding_table`, `options`, `artifacts`), validated by `table.check`, pinned from the
  Hub's API (the given pins must match it), then downloaded into quarantine and checked
  like today. Today's Hub form stays.
- New `POST /control/v1/active {"id", "profile"}`: re-render the presets with only that
  model marked `load-on-startup` and with the profile's context and draft, and restart
  llama-server (not the container). The router unloads the old model before it loads
  the new one; the endpoint answers when the new one is loaded or failed. The choice is
  kept in `state/active.json`, so a container restart loads the same model.
- Disk check before a download: free space in the models volume must hold the new files
  plus 5 % (both models sit on disk until the old one is deleted).
- Memory check before loading: the engine's estimate for model, KV, draft head and its
  KV against the budget (`validate_model_settings`) and, with unified memory, against
  the host's available memory less 12 GiB. A model that does not fit is refused before
  anything is unloaded.

### 3. The replacement job (OpsTend, no AI in it)

One job `model_service.replace {from, to, profile}`, approved by a person:

1. **Prepare.** Check disk and memory. Ask the engine to download and check `to`. The
   old model keeps answering. Progress on the job like today's first start. If a check
   fails, the job ends here; nothing has changed.
2. **Switch.** Say on the job that the AI pauses now. `POST /control/v1/active {to,
   profile}`. The old model is unloaded before the new one loads.
3. **Prove.** The standard battery against the new model, through the same client and
   key Zorec uses:
   - health and `GET /v1/models` names `to`;
   - a short German question with a known answer;
   - a tool call: given one OpsTend tool schema, the reply is a well-formed call to it
     with valid arguments;
   - a reply in JSON that parses;
   - a long prompt (32k tokens) with one fact in the middle, which the answer contains;
   - speed: generation at least 80 % of the old model's remembered speed
     (`remember_speed`), or an absolute floor of 20 tokens/s when none is remembered;
     time to first token on a short prompt under 3 s;
   - memory: host available memory stays above 12 GiB during the battery.
4. **Keep or go back.**
   - All passed: Zorec's provider points at `to` (explicit id), the old model's files are
     deleted through `DELETE /control/v1/models/{from}`, and the job reports the numbers.
   - Anything failed: `POST /control/v1/active {from, previous profile}` (the new one is
     unloaded first), Zorec stays on `from`, and the new files are kept for inspection
     until a person deletes them or the next replacement. The job reports which check
     failed.

Switching the profile alone (fast ↔ long) is the same job without step 1 and without
deleting anything.

### 4. Zorec's part

- New tools (one registry, so external MCP clients get them too):
  `model_table_list`, `model_table_inspect {repository, revision?}` (lists the GGUF
  files, sizes, quantizations, MTP heads, license and the memory each would need on
  this host), `prepare_model_table_add {...}`, `prepare_model_replacement {to, profile}`.
  Tool names have no dots (OpenAI function names allow none), and tools that prepare a
  job start with `prepare_`, as every other one does.
- Procedure in Zorec's runbook:
  1. If the request names repository, quantization and speed or context (as the owner's
     did), take them. Otherwise ask the person, in one message, at most three questions:
     what the model is for (chat, voice, code), whether speed or context matters more,
     and any preference on size or quantization. Zorec then proposes the files by fixed
     rules: largest quantization that fits with the profile, the MTP head of the same
     quantization when "fast".
  2. `model_table_inspect`, then `prepare_model_table_add` (the checks run).
  3. `prepare_model_replacement`: an approval card for a person with repository,
     revision, files, sizes, SHA-256, license, template, profile, expected memory, the
     expected pause, and which model will be deleted on success.
  4. After the approval the job runs as above; Zorec only reports its result.
- Zorec never approves the card itself (existing rule).

### 5. First use

Entry `qwen4-35b-a3b-uncensored`: repository `OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF`,
revision `81a0b3d826fcfb27cdc3a04ee91df94218a451d7`, file
`Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf` (36,007,915,296 bytes, SHA-256 `15de1f95…9e05`; the
n-gram table is inside it, Q5_0), draft `mtp-Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf`
(1,288,913,056 bytes, `81a51bab…a780`), template `qwen4`, license apache-2.0, embedding
table on the CPU (mmap, lazy), options as the current Qwen4 entry, `reasoning off`.
Replace `qwen4-35b-a3b` on the lab server with profile fast, through the job, and run it
once more as Zorec to prove the Zorec path.

## Interfaces (contract between the two builders)

Engine control API (`INFERENCE_CONTROL_PORT`, the application's key):

- `POST /control/v1/models` with a full table entry `{"entry": {...}}` (schema of
  `models/table.json`, incl. `draft`, `artifacts`, `embedding_table`, `options`, plus
  `profiles`) → `202 {"id", "state": "downloading", "pinned"}`; the engine re-reads every
  pin from the Hub's API and refuses a mismatch (`409`). Refused before any download:
  not enough disk (`507`), does not fit the memory budget in any profile (`422`).
  Adding does **not** restart or unload anything.
- `GET /control/v1/models`: as today (`fits` stays a bool), plus `active {"id",
  "profile"} | null` and per model `profiles {fast|long: {context, draft, fits,
  memory_mb}}`.
- `POST /control/v1/active {"id", "profile"}` → `200 {"id", "profile", "loaded_s"}` once
  the model answers. Refused before anything is unloaded: `400` unknown profile, `404`
  unknown id, `409` not downloaded, busy or a mounted configuration, `422 {stage: "fit"}`.
  After an unload: `502 {stage: "files"|"start"|"answer", restored}`, where `restored`
  says whether the previous model runs again (if false, the caller loads it). The previous
  model is unloaded before the new one loads; kept in `state/active.json`, which from then
  on wins over `INFERENCE_MODELS` (the setting `model` is only a seed).
- A model added by entry is kept but offered only once it is active; after a switch the
  engine offers only the active model, the previous one stays on disk until `DELETE`,
  also with `INFERENCE_PRUNE=1`.
- `DELETE /control/v1/models/{id}` as today; refused (`409`) for the active model.

OpsTend calls these through the engine application's control port with the key it
already holds (`api_key`).

## Decided by the owner

- Approach A: the table belongs to the live instance.
- Profile fast (MTP, 262,144 tokens) by default, long (1M, no MTP) selectable.
- Download first, switch without AI, delete the old model only after it passed.
- Never two models in memory at once.

## My calls (correct me)

- The battery's thresholds (80 % speed, 20 tokens/s floor, 3 s first token, 12 GiB free).
- On failure the new files stay on disk until deleted by a person or the next replace.
- Release tables become suggestions, imported on upgrade.
- Zorec asks at most three questions, in one message.
- A deleted model's files go, its table entry stays (it can be chosen again later and
  downloads again).
- At a container start `state/active.json` wins over `INFERENCE_MODELS`; the setting is
  only the seed of a fresh install.
- The gateway keeps using the control API as today; entries it adds land in the live
  table through OpsTend's next read of `GET /control/v1/models`.
- Uncensored weights do not change what Zorec may do: OpsTend's permissions and
  approvals stay the guard.

## Left to the builder

- How the engine restarts llama-server for a new active model without restarting the
  container (the router process, presets re-render, readiness).
- Whether llama.cpp b13146 takes the MTP head with `model-draft` plus
  `spec-type = draft-mtp`, and whether the embedded n-gram tensor carries the same name
  for the CPU override. Both must be checked on the lab server before the entry is written.
- Migration of the store and of existing installations whose setting `model` names a
  table id.
- Docs: `docs/model-service.md`, the German operate docs, the inference README.
