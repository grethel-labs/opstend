# Zorec's model: the model service run by OpsTend

Zorec works without a language model; a model adds free-form answers, guidance and
drafted adapters. The model comes from one of three places, all under
**Settings → Zorec & AI**:

| Where | What OpsTend does |
| --- | --- |
| A cloud API (Claude, OpenAI, Gemini, Mistral, OpenRouter) or a subscription | sends names, states and findings there once you allow it; never secrets |
| A model server you run (Ollama, vLLM, llama.cpp, LM Studio, the model service) | talks to it in your network, with its address, key and certificate authority |
| **The model service run by OpsTend** | installs [grethel-labs/inference](https://github.com/grethel-labs/inference) on a host of yours, waits for its model, checks it and lets Zorec use it |

This page is about the third. It fills the **AI model** slot of the
[system services](target-architecture.md#slots-instead-of-fixed-dependencies) with an
application OpsTend runs, from a curated adapter that ships with OpsTend - not one a
model wrote.

## What ships with OpsTend

Release **0.1.0** of the service, vendored unchanged into `src/opstend/catalog/`:

- `inference.yaml`: the CPU image, amd64 and arm64.
- `inference-vulkan.yaml`: the Vulkan image, for a GPU passed in as a render node (AMD or
  Intel through Mesa).
- `inference-models.json`: the model table of the same release - which models exist,
  their size, SHA-256 and the memory they need.

Both images are named by tag **and** digest; OpsTend pulls by digest and runs a system
service only from an image named that way. The table is read from the copy that ships;
nothing is downloaded to choose a model.

## Setting it up: one job

**Settings → Zorec & AI → Model service run by OpsTend**: choose the host and the
model, check the address clients use (the host's address by default; it goes into the
service's certificate) and **Prepare**. The preview lists every step; nothing changes
before you approve it.

1. **Deploy** the application with a key OpsTend makes up (sealed at once, never shown).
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
- **Not tried: an installation by a running OpsTend on real machines.**
- When this was written, the image on ghcr.io could not be pulled without signing in.
  A pull that is refused stops the job at its first step, says so in plain words, and
  starts nothing.

API: [Model service](reference/api.md#model-service). Interfaces: the
[OpenAI Chat Completions](reference/interfaces.md) API of the service.
