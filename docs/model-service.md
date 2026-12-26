# Zorec's model: the model service run by OpsTend

Zorec works without a language model; a model adds free-form answers, guidance and
drafted adapters. The model comes from one of three places, all under
**Settings → Zorec & AI**:

| Where | What OpsTend does |
| --- | --- |
| A cloud API with a key (Claude, OpenAI, Gemini, Mistral, OpenRouter) | sends names, states and findings there once you allow it; never secrets |
| A model server you run (Ollama, vLLM, llama.cpp, LM Studio, the model service) | talks to it in your network, with its address, key and certificate authority |
| **A model service run by OpsTend** | installs [grethel-labs/inference](https://github.com/grethel-labs/inference), or an image of your own, on a host of yours, waits for its model, checks it and lets Zorec use it |

This page is about the third. It fills the **AI model** slot of the
[system services](target-architecture.md#slots-instead-of-fixed-dependencies) with an
application OpsTend runs. The default is the curated adapter of grethel-labs that ships
with OpsTend. Any adapter that meets the
[ai-model contract](reference/interfaces.md#ai-model-run-by-opstend) can take its place;
see [your own model server](#your-own-model-server).

## Set up Inference in one step

Open **Settings → Inference** (or **Applications → Catalog → Inference → Set up
Inference**). Choose a host: OpsTend lists the models that fit it, each on the GPU or
the CPU, with about how fast it writes, the context it gets and what it reserves. One
choice prepares one job with a preview that

1. installs an **engine** for the model on that host (`inference-engine` on the CPU,
   `inference-engine-vulkan` on a GPU), sized to the host (below), and waits for its
   download and its checks;
2. installs the **AI gateway** beside it, or connects the gateway there already is to
   the new engine;
3. asks the gateway for one real answer with the model (`local:<model>`) and lets
   Zorec use it, with the context the engine serves and room to reply.

The Inference tab then shows each engine (host, GPU, GPU memory in use, the memory it
reserves, the model, its context, its checks and how fast the last answer was written)
and the gateway with the engines it connects. **Add a model** runs the same step for
another model or host: the new engine joins the same gateway.

**How a model is sized.** OpsTend estimates what the model needs as the model service
does: its files (with a draft model and an embedding table), the key and value cache
for every token of the context, and buffers; never less than the model table says. On
the GPU this must stay below **85 % of the GPU's free memory**: VRAM on a card of its
own, GTT (shared system memory) on an APU. GTT is not counted against a container's
memory limit, so an engine that took more would stop the whole host. On the CPU the
same 85 % applies to the host's free memory as placement counts it. OpsTend reads the
GPU's memory from its driver (amdgpu: `mem_info_vram_*`, `mem_info_gtt_*`); a GPU whose
driver does not say is sized against the system memory. A GPU counts as sharing the
system memory when it has less than 4 GiB of its own, or when its driver reports at
least four times as much shared memory as its own (an APU whose firmware gives it 4 GiB
or more). The context chosen is the
longest that fits, up to 262144 tokens on a GPU and 32768 on a CPU (a CPU reads some 40
tokens a second, so a longer window would take minutes to fill). The disk must hold the
download plus 2 GB.

**What Zorec is told.** `model_service.connect` takes the context the engine serves and
caps it at the longest that fits the engine's host (as if the engine itself were not
there, since it runs), and gives Zorec a reply budget of an eighth of it: at least
4096 tokens, at most 16384.

The gateway alone (**Other ways** on the same tab, "Another host or an external
provider") stays possible for subscriptions and cloud APIs. It connects every engine of
the fleet; when there is none yet, the form says so and points to the step above.

Under **Applications → System services**, read who runs the service. Under
**Settings → Zorec & AI**, review which model sources Zorec may use and the
permissions for sending fleet data to external providers.

## What ships with OpsTend

The four engine adapters in `src/opstend/catalog/` come from Inference **1.8.1**:

- `inference.yaml`: the CPU image, amd64 and arm64.
- `inference-vulkan.yaml`: the Vulkan image, for a GPU passed in as a render node (AMD or
  Intel through Mesa).
- `inference-engine.yaml` and `inference-engine-vulkan.yaml`: CPU and Vulkan engines
  for use with a separate gateway.

`inference-models.json` holds the bundled model table, with each model's size, SHA-256
and estimated memory needs.

When updating an existing engine, choose the **adapter version** update to take its new
trial settings along with the image. The test copy starts without loading or downloading
a model and leaves the model cache empty. The running engine keeps its model and cache
until the copy has passed and OpsTend switches the application.

The catalog also includes these AI gateway adapters:

- `inference-gateway.yaml`: the gateway with an engine on the CPU.
- `inference-gateway-vulkan.yaml`: the gateway with an engine on a GPU through Vulkan.
- `inference-gateway-remote.yaml`: the gateway for separate engines, subscriptions and cloud APIs.

They are offered on the card but never chosen by themselves: the gateway pays off only
when you sign in there (see [subscriptions](#subscriptions-and-the-automatic-choice)).
When you choose a gateway with an engine, its local model (the setting `local_model`)
is chosen like the model service's: from the same table, only what fits the host, the
largest model meant for work first, none when only the test model or nothing fits. The
memory counted includes the gateway's own 1024 MB beside the engine, and the card says
so. Zorec then uses the model the gateway marks as its default, the one its engine
loaded (`local:<model>`). The remote gateway discovers local models from the engines
wired to it.

All images are named by tag **and** digest; OpsTend pulls by digest and runs a system
service only from an image named that way. The table is read from the copy that ships;
nothing is downloaded to choose a model.

## Setting it up: one job

**Settings → Zorec & AI → Model service run by OpsTend**: choose the host and the
model, check the address clients use (the host's address by default; it goes into the
service's certificate) and **Prepare**. The preview lists every step; nothing changes
before you approve it.

1. **Deploy** the application with a key OpsTend makes up (sealed at once; an administrator can show it on the application's page, which is recorded).
   Only its way out is checked here: the first start downloads the model before the port
   opens.
2. **Wait for the first start.** OpsTend reads the service's log and shows on the job,
   and on the settings page, how far the download is (*Downloading Qwen3.5 4B: 1.2 of
   2.7 GB (44 %)*). It waits as long as the size of the model needs at 1 MB/s plus half
   an hour: 76 minutes for the 4B model, 7 hours for the 35B model. It stops earlier,
   with the reason, when the service says it failed, when its container is gone, or when
   the download has not moved for 30 minutes. Then the application's own checks run.
3. **Connect.** OpsTend runs the adapter's action *Show the connection data*
   (`inference connect --format json`) for the address, the service's certificate
   authority and its models, then asks the service for its models (`GET /v1/models`) and
   one short answer (`POST /v1/chat/completions`) with the key and that authority. Only
   when it answers is it added to Zorec's model sources; by default Zorec uses it from
   then on and AI is turned on, and a model Zorec used before stays as the fallback.

Until step 3 succeeds, Zorec stays as it was. If step 2 or 3 fails, the application
stays installed and the job says so; **Connect to Zorec** on the same card tries step 3
again once it runs.

**After changes.** After an [adapter update](app-updates.md#adapter-updates), a change
of settings, a restore or a move of the application Zorec uses, OpsTend runs the action
*Show the connection data* again and takes over a new address or certificate authority.
If the service no longer offers the model Zorec uses, OpsTend's log says so and Zorec
keeps the source as it was; **Connect to Zorec** connects it again.

Why not the service's one-off `inference fetch` before the start? It needs the
application's volumes and network, which exist only once the application runs, and it
would download the same file the service downloads itself at its first start.

## Choosing a model

For the host you choose, OpsTend offers each model of the table on each image that can
run it:

- **Memory.** A model fits when the memory the table says it needs, plus 512 MB, is free
  on the host, counted as placement counts it (85 % of the host's memory, minus what is
  in use and what other applications reserve). The application reserves exactly that;
  the adapter's own figure fits only its default model.
- **CPUs.** The adapter asks for 4 (8 on a GPU). On a smaller host the application
  reserves fewer: CPU time is shared, memory is not.
- **GPU.** The GPU image is offered only when the host reports a render node. For an
  AMD or Intel GPU it can be chosen first; for another render node it says *only if this
  machine has a GPU with an OpenGL/Vulkan driver* and is never chosen by itself.
- The first choice is the largest model that fits and is meant for work. The test model
  (Qwen3 0.6B) is offered too, marked as such, and never chosen by itself.

| Model | Download | Needs | Images |
| --- | --- | --- | --- |
| Qwen3 0.6B (for trying the installation) | 0.4 GB | 1 GB | CPU, GPU |
| Qwen3.5 4B | 2.7 GB | 6 GB | CPU, GPU |
| Qwen3.6 35B-A3B | 22.9 GB | 28 GB | GPU |

A larger context window than the table's needs more memory than the table says.

## Your own model server

The card lists every adapter that says `provides: [ai-model]`: the two of grethel-labs
first, then the ones in your catalog. An adapter that misses part of the
[contract](reference/interfaces.md#ai-model-run-by-opstend) is listed under *Cannot run
as Zorec's model*, with what it misses. Put the adapter into OpsTend the way you add any
of your own ([add your own service](guide/en/services.md), way B). Test it in a sandbox and approve
it; only then can it run here.

An example for llama.cpp's own server image, release b12464 of 17 November 2026.
This exact adapter was not run by OpsTend; check it in a sandbox first.

```yaml
id: llama-server
name: llama.cpp server
version: "b12464"
description: llama.cpp's OpenAI-compatible server with a model from Hugging Face.
category: ai
homepage: https://github.com/ggml-org/llama.cpp
provides: [ai-model]
services:
  - name: server
    image: ghcr.io/ggml-org/llama.cpp:server-b12464@sha256:5b43086e3ba7ea5794d72904654f6cd41224a9b1c6ac0398f4940ee380d30f23
    ports: [{container: 8080, exposure: lan}]
    volumes: [{name: cache, path: /cache, backup: false}]
    env:
      - {name: LLAMA_CACHE, value: /cache}
    health: {kind: tcp, port: 8080}
    cpus: 4
    memory_mb: 4096
settings:
  - name: model          # free text: a Hugging Face repository with GGUF files
    label: Model
    type: string
    default: ggml-org/Qwen3-1.7B-GGUF
    env: LLAMA_ARG_HF_REPO
  - name: api_key        # generated by OpsTend, sent as the Bearer key
    label: API key
    type: secret
    generate: true
    env: LLAMA_API_KEY
resources: {cpus: 4, memory_mb: 4096, storage_gb: 6}
network:
  egress: allowlist
  egress_hosts: [huggingface.co, "*.hf.co"]
tests:
  - {name: The API port accepts connections, service: server, port: 8080, path: tcp}
architectures: [amd64, arm64]
```

It has no action `connection`, so the card asks for the address of its API. The default
is `http://<host>:8080/v1`, plain HTTP in your network. It has no model table either:
the application reserves the adapter's 4 GB, and the job waits for port 8080 to open,
at most two hours. llama.cpp names the model it serves after the file it loaded, so
Zorec uses the model the server offers first.

## Subscriptions and the automatic choice

OpsTend itself talks to a cloud API only with an API key. A subscription (a ChatGPT
plan through Codex, a Google account, Ollama's cloud models) is signed in once in an
**AI gateway**, an application in your network with its own management page, which
offers every model it has behind one OpenAI-compatible API. The AI gateway of
grethel-labs/inference ships with OpsTend and is run from the same card; any other
gateway that meets the contract runs like a [model server of your own](#your-own-model-server).
Its management page (`https://<host>:9445/ui/`) opens with the password OpsTend
generated: **Generated secrets → Show** on the application's page (administrators, in the web app; each time is recorded). The sign-ins are also actions of the
application. OpsTend does not run a
subscription's command line tool on its nodes. A source of the kind `cli` from an earlier
version stays in the settings, says so on its card and is not used.

A gateway says for each model where it runs (`class`: `local`, `subscription` or
`cloud`, see the [contract](reference/interfaces.md#ai-model-run-by-opstend)). OpsTend
records this when it checks the source and counts each model on its own:

- A `local` model stays in your network.
- A `subscription` or `cloud` model sends what Zorec asks out of your network. Zorec
  uses it only with the permission *send fleet data out of your network*. A model the
  gateway did not describe counts the same way. Without the permission, Zorec's fallback
  answers, if it may.

**Automatic model search** (**Settings → Zorec & AI → Automatic model search**):
**Models from** chooses *Only my network*, *My network and subscriptions* or *Also cloud
APIs*. OpsTend asks the gateway for exactly those (`GET /v1/models?scope=…`). Without the
permission to send fleet data out, only models in your network are tried, whatever is
chosen. The search names models by their full id (for example `local:qwen3.5-4b`),
never by an alias such as `subscription:high`: it tests each model itself and decides.
It leaves out models the gateway's administrator hid or kept out of automatic choices,
and tries the models the gateway rates highest first.

## Engine and gateway on different hosts

Install **Inference Engine** (CPU) or **Inference Engine (Vulkan)** as an application
on the engine host. Set **Certificate names** to include the address OpsTend uses to
reach that host, choose the model and approve the job. Install **Inference Gateway
(remote)** on a different host. OpsTend wires the gateway to the engine, provisions
its key and certificate authority, and limits access to the engine ports to the hosts
that need them. To use the gateway for Zorec, connect it on the **Zorec & AI** settings
page when it has a model.

If you move an engine, supply certificate names for its new address before reconnecting
the gateway. The model service page separates gateway and engine status.

OpsTend gives the gateway a numbered TLS endpoint, key and certificate authority for
each engine (`OPSTEND_AI_ENGINE_<n>_…`). It updates the connection when an engine is
added or removed. The gateway's outbound proxy opens TLS tunnels to the wired engine's
API and control ports. The engine host's firewall also lets OpsTend's controllers
check whether keys are accepted. Only controllers can reach an engine with no consumers.

The engine restarts when a key is added or revoked. Its resource reservation comes
from the engine adapter. The model service page shows the engine status separately.

## Hosted model catalog

Open a gateway source under **Settings → Zorec & AI** and choose **Load model list**
to read the catalog available to that source's key without requesting an answer.
When the gateway supplies discovery details, OpsTend shows the selected model's
backend, when it was last checked, and whether the list is stale or availability
could not be checked. A public listing can leave account access unconfirmed.
You can still enter a model ID manually. Loading the list preserves the current
selection and reports when its ID is missing from a successful listing.

## The emergency path

While the local models are not available, applications you choose can be answered by a
provider of the AI gateway. It is **off** until a person allows it, on the gateway's page
under **Applications**, per application and local model or alias, with the providers in
the order they are tried. An administrator approves the preview, which says what may
leave and to whom. Only an application with a key of its own can be allowed (one whose
adapter says it uses the AI model service); Zorec cannot, and no adapter or model can.

The gateway holds the rules: it is down only by its own checks; only requests marked
`X-Data-Class: shareable`, text without files or tools, small, with no recognised secret,
within a budget, through its outbound proxy. OpsTend reads the grant back (a gateway
that does not show it gets nothing), raises an incident while the path is in use or waits
for your approval, writes its start and end to the audit log, and puts a grant in place
again when the application gets a new key. One button switches every emergency path off.
Removing the application ends its grant with its key.

Subscriptions and cloud accounts are used under their provider's terms; what is sent is
stored where the provider keeps it. Whether that is allowed for your data is your decision.
A provider can only be named when the gateway may reach it (the addresses the catalog's
gateway adapters already allow; OpsTend does not add others).

On a live Inference 1.2.0 CPU gateway, OpsTend switched the path off and on through
approved jobs and read back both settings. A deployed application acquired its own key.
A grant that named an unconfigured provider was refused. The gateway's own tests use
HTTPS stand-ins to exercise an outage, fallback and return to the local model.

## API keys for people

People in the Directory group `ai` (or an administrators' group) make their own keys for
the local models on the page **My API keys**, and an administrator can publish the
gateway's port for those keys as `ai.<domain>`. See
[People's own AI API keys](ai-keys.md).

## The model table

The models an engine can load are a table of the live instance, kept in OpsTend's
replicated store (kind `model_table`), not in a release. Each entry has the model service's
own schema (`id`, `repository`, `revision`, `file`, `size`, `sha256`, `template`,
`draft`, `artifacts`, `embedding_table`, `options`, …) and three fields of OpsTend's:

- `profiles`: **fast** (the MTP draft head, 262,144 tokens of context) and **long** (no
  draft, up to the model's most, 1,048,576 for Qwen4). Fast is the default.
- `origin`: `suggested` (from the table this release ships, `catalog/inference-models.json`)
  or `added` (by a person or Zorec), with who and when.
- `checks`: what the engine found when it downloaded the files.

When OpsTend is updated, or an engine runs a newer release whose table OpsTend fetched
(see "A new engine release and its table"), the entries of that release are added as
suggestions. Nothing
is removed, so a model in use stays choosable after a later release drops it. An entry
added by hand is never overwritten.

**Settings, Inference, Models** lists the table, which model each engine runs with which
profile, and which are downloaded. **Add from Hugging Face** takes a repository, looks it
up (commit, license, each GGUF file with size, SHA-256 and quantization, the MTP draft
heads, and the memory each profile would need on the engine's host) and prepares one job:
the engine pins the files against the Hub, downloads them into quarantine and checks them
(structure, a reviewed chat template, size, memory) while the model it runs keeps
answering. Only then is the entry kept. A finetune names the model it shares its
architecture with (**Same architecture as**): its options, context and reviewed template
are taken. The template in the file is never used.

The engine's setting `model` is only the model of a fresh installation. Once an engine
has switched models, it keeps the active model itself (`state/active.json`), and
**Change settings** refuses another `model`: the model changes through the job below.

API: `GET /api/model-table`, `GET /api/model-table/inspect`, `POST /api/model-table`,
`DELETE /api/model-table/{id}` (refused while an engine runs the model or keeps its files),
`POST /api/model-service/replace`.

## Discovered candidates

An engine whose setting `hub_catalog` names Hugging Face repositories (at most ten) lists
what it finds there. **Settings, Inference, Models** shows these candidates per engine:
repository, commit, license, last check, files and the state of their verification. Names
and licenses are the registry's words. An admin can have the engine read the repositories
again, and have it verify chosen files: it downloads them into its admission quarantine and
scans each whole file with YARA-X.

A verified candidate is added with the same job as any model. OpsTend asks the engine
again and refuses unless it reports, for this repository and commit, a passed verification
of every file the entry pins. The entry keeps the record in `checks.admission`. This is a
rule of the workflow, not a security boundary: the same files can still be added by hand,
without the YARA-X scan.

**Adding a discovered model is closed in every installation today.** Verification needs
YARA-X rules (`INFERENCE_HUB_RULESET`), and no release delivers them. Candidates are listed
and refreshed, and the page says why verification is unavailable.

The engine keeps one verification in memory: verifying other files replaces it, and a
restart forgets it. Verified files stay in the quarantine, and adding the model downloads
them again, so the volume holds them twice.

API: `POST /api/model-table/refresh`, `POST /api/model-table/admit`, and `discovered` of
`POST /api/model-table`.

## Replacing the model

**Replace the model** (or **Switch to fast/long** for the model that runs) prepares one
job with fixed steps. A person approves it, and no AI decides anything in it:

1. **Prepare.** The engine downloads and checks the new model unless it has it. The old
   one keeps answering. If a check fails, nothing has changed.
2. **Switch.** The engine unloads the old model, then loads the new one with the chosen
   profile (`POST /control/v1/active`). The AI pauses for about one to two minutes. Two
   models are never in memory at once. There is no trial on a copy: the generic change on
   a copy would load the second model beside the first. If the new one does not load, the
   old one is loaded again.
3. **Standard battery.** This is fixed code with fixed thresholds, run against the new
   model through the client and key Zorec uses:
   - the engine (through the gateway) offers the model by its id;
   - a short German question with a known answer (7 days a week);
   - a tool call: given OpsTend's tool `get_system`, a well-formed call with an `id`;
   - a reply in JSON that parses;
   - a prompt of about 32,000 tokens with one fact in the middle, which the answer names;
   - writing speed at least 80 % of the old model's remembered speed, or 20 tokens a
     second when none is remembered; the first token of a short prompt within 3 seconds;
   - the host keeps more than 12 GiB of memory available throughout (as its last report
     says; no report fails the check).
4. **Keep or go back.** If every check passed, Zorec uses the new model (by its explicit
   id, `local:<id>` through the gateway, with the profile's context) and the old model's
   files are deleted. If any check failed, the switch is undone: the new model is
   unloaded and the old one loaded with its previous profile. Zorec never left it. The new
   files stay for inspection until a person deletes them or the next replacement.

The last battery, with each value and limit, is shown under **Models**.

Switching only the profile is the same job without deleting anything, and without step 1
unless the engine is missing a file of the model (seen live: an engine that had pruned the
MTP head while it ran long); then step 1 fetches it first.

**Apply the new options** shows for the model that runs when its table entry no longer
matches what the engine loaded (OpsTend compares the engine's `entry_sha256` with the
digest of the entry it would send). It is the same job with the same model and profile:
step 1 sends the changed entry, the engine keeps the files and answers `updated` without a
download, and step 2 loads the model again with the new options. The battery decides as
for any replacement; nothing is deleted. Without new options, the same model and profile
are refused as before. An engine older than this contract reports no digest, and the
button does not show.

While an engine is newer than the release OpsTend's table is of, the button does not show:
what differs then is the engine's news, and applying it would undo it.

### A new engine release and its table

Every release of the model service ships its table (`models-table.json`). For each engine
version that runs or is offered, the leader fetches it from that release on github.com. It
takes it only if the release workflow of the model service signed the list of the
release's files (Sigstore), that list names exactly this version and the table's digest,
and the table has the form OpsTend knows. It goes into the live table once an engine runs
that version, never before; entries a person added stay as they are.

While the table of an offered version is missing, the update is not prepared by itself:
Operations says why, and OpsTend tries to fetch again after a while (10 minutes, then
longer, at most 6 hours). A person can still install it on the application's page; the
preview says what OpsTend does not know yet. With the update rule **ask**, the job is
prepared as usual and says the same.

### Through Zorec

Zorec has the same steps as tools (one registry, so external MCP clients get them too):
`model_table_list`, `model_table_inspect`, `prepare_model_table_add` and
`prepare_model_replacement`. If a request names repository, quantization and speed or
context, Zorec takes them. Otherwise it asks, in one message, at most three questions:
what the model is for (chat, voice, code), whether speed or context matters more, and
any preference on size or quantization. Then it picks by fixed rules: the largest
quantization that fits the profile, with the MTP head of the same quantization for fast.
Its proposal is a job waiting for a person. The approval card shows the files, sizes,
SHA-256, license, template, profile, the expected pause and which model is deleted on
success. Zorec never approves it; only an administrator can.

## Going back

**Stop running the model service** prepares one job: Zorec stops using it (its
fallback takes over, otherwise it answers with rules), OpsTend forgets its copy of the
key, and the application is removed with the models it downloaded.

## Sealed in

- **Network:** port 9444 on your network; outbound only through OpsTend's allowlist
  proxy to `huggingface.co` and `*.hf.co`, port 443, for model downloads.
- **Container:** read-only root filesystem, user 10001, no capabilities needed.
- **Key:** generated by OpsTend for the application (client `opstend` in the service).
  Zorec holds its own copy, sealed with the data key in OpsTend's store, whatever fills
  the secrets slot; it is deleted when Zorec stops using the service.
- **Certificate:** the service makes its own authority; OpsTend trusts exactly that
  authority for this model source. It stays the same when the server certificate is
  renewed.

## What was tried

- The service itself: its own CI starts both images under rootless Podman with the
  options OpsTend gives a container, inside a network with an allowlist proxy; one host
  installation was connected to OpsTend by hand.
- In OpsTend: the job, the choice of models, reading the log, the connection data and
  the check against recorded output and a fake API in the tests, and the whole flow in
  the demo.
- In OpsTend, also: an adapter of one's own that meets the contract (fixture
  `tests/data/own-model-server.yaml`), from the job to Zorec using it, and one adapter for
  each part of the contract it misses, refused with that reason.
- **Replacing the model, live on the lab server (2026-12-21, OpsTend 1.90.0, inference 1.9.0,
  Radeon 8060S, 128 GB shared memory):** `qwen4-35b-a3b` replaced by
  `qwen4-35b-a3b-uncensored`, profile fast, through the job, approved by a person.
  Download and check of 37.3 GB took 21 minutes while the old model answered. The switch
  unloaded the old model first; the new one answered after 7.1 seconds. The battery
  passed every check:

  | Check | Measured | Limit |
  |---|---|---|
  | Offered by the engine | `local:qwen4-35b-a3b-uncensored` | the model's id |
  | Short German question | 7 | 7 |
  | Tool call | `get_system` with the id of the lab server | `get_system` |
  | JSON | parses | – |
  | Long prompt, fact in the middle | found in 53,853 tokens | about 32,768 tokens |
  | Writing speed | 48.2 tokens a second | at least 33.3 |
  | First token | 0.12 s | under 3 s |
  | Memory the host keeps available | 64,620 MB | over 12,288 MB |

  Zorec then used the new model and the old model's files were deleted. The host never
  had less than 59 GiB available: one model was in memory at any time.
- **Updating the engine, live on the lab server (2026-12-21):** 1.5.0 to 1.9.0 through the
  ordinary update job. Its copy ran in the engine's trial mode (`INFERENCE_TRIAL=1`, an
  empty models volume: no model loaded, nothing downloaded) for about a minute; the
  whole job took five minutes.
- **Not tried yet live:** switching only the profile, a replacement whose battery fails
  (going back), and the same flow proposed by Zorec.
- **Not tried: an installation by a running OpsTend on real machines**, neither of the
  model service nor of an adapter of one's own such as the example above.
- When this was written, the image on ghcr.io could not be pulled without signing in.
  A pull that is refused stops the job at its first step, says so in plain words, and
  starts nothing.

API: [Model service](reference/api.md#model-service). Interfaces: the
[OpenAI Chat Completions](reference/interfaces.md) API of the service.
