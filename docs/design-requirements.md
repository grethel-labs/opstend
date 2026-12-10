# Design: requirements per service and part, an engine of its own, an emergency path for AI

This is a **design**, not a description of what runs. Nothing in it is built or counts as
done; status lives in the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
It follows [target architecture](target-architecture.md) (services in slots) and uses the
adapter field `uses` of pull request 193. The code references were read on `main` and on
that pull request; names of new fields are proposals.

Two steps. **Step 1** is specified here: (a) requirements as data, (b) the AI engine as a
service of its own, (c) an emergency path of the AI gateway. **Step 2** (parts of one
adapter on different hosts, placed by OpsTend) is only sketched at the end.

## 1. Problem and goals

The AI gateway adapter (`inference-gateway-vulkan`) runs two containers on **one** host:
the gateway, which needs 1 GB and nothing special, and the engine, which needs a GPU and
32 GB. The engine decides the host, so the gateway is tied to it. If that host fails and
no other host has a GPU, both are gone, and so is the gateway's own state (sign-ins,
connections to cloud providers) and every application that talks to it. Nobody can tell
beforehand, or afterwards in plain words, why no other host qualifies.

Goals:

1. What a service, and each **part** of it, needs from a host is **data** in the adapter,
   checked in the same place at preview, install, move, adapter update and host failure,
   with an answer a person understands: which hosts could take over, and why the others
   cannot.
2. The engine is a service of its own with its own slot, so it sits on the GPU host and
   the gateway anywhere. OpsTend wires address, key and certificate authority itself.
3. When the host with the local models is gone, there is a **clearly regulated** way to
   keep AI answering through an approved subscription or Ollama Cloud: off by default,
   opt-in, narrow, visible, and it ends by itself.
4. Old nodes, old adapters and old records keep working; the 1.x contract is not broken.

Not goals: a general scheduler (no priorities, preemption or autoscaling), moving by
itself without the existing approval rules, and cutting a capability for safety.

## 2. What exists today

| Fact | Where |
| --- | --- |
| One function ranks hosts for every caller. It checks: Linux, the adapter's `architectures` (host tag `arch=…`, `amd64` when missing), measured size, free CPU (90 %) and memory (85 %) with the reservations of other applications, `critical` health, devices, port clashes. | `workloads/plan.py` `candidates()`; callers: `manager.preview`, `api/workloads.py` (`targets` for a move), `selfmanage/recovery.py` `places`, `model_service.candidate`, `builder/service.py` |
| **Not** checked: `resources.storage_gb` (never read by placement), Podman or kernel version, CPU instruction sets, host labels. | same; `Host.capacity.disk_gb` exists |
| Devices are one list per application, matched by kind and a substring of name, `vendor:product` or path; the same devices are handed to **every** container of the application, so the gateway container gets the GPU too. | `plan.match_devices`, `plan.service_args` |
| A GPU is a render node; its vendor is guessed from the udev name. No vendor id, no memory. | `plan.parse_udev`, `model_service.gpu_of` |
| What a host reports: OS, kernel, architecture, CPUs, memory, init, `podman` as yes/no, disk of `/var/lib`. `cat` may read only a fixed list of files, and `/proc/cpuinfo` is not on it. | `adapters/linux.py` `detect`, `inventory`; `agent_rules.py` |
| Labels belong to **nodes** (`Node.labels`, set in the node's configuration). Only OpsTend's own roles use them (`needs_label`, `prefer_label`), not applications. | `cluster/placement.py`, `core/models.py` |
| `Adapter` and `Workload.definition` are read **strictly** (`extra="forbid"`): an older node refuses a stored adapter with an unknown key. `Stored` records (hosts, workloads) ignore unknown fields. | `core/models.py` `Model`, `Stored` |
| When a host is gone for 10 minutes, `propose` offers `workload.recover` on the best host. If none fits the incident says only "No other host has room for it", with no per-host reason. A move shows per-host reasons. | `selfmanage/recovery.py`, `api/workloads.py` |
| The gateway has one engine (`GATEWAY_ENGINE_URL`, `GATEWAY_ENGINE_KEY`), the classes `local`, `subscription`, `cloud`, a per-key `key_scope`, aliases and the header `X-Model-Resolved`. It has no fallback between classes and no marking of data. `inference-gateway-remote` is the gateway without an engine. | grethel-labs/inference `docs/gateway.md`; `src/opstend/catalog/inference-gateway*.yaml` |
| The bundled adapter's allowlist is shared by both containers (model hosts and every cloud provider). The engine's volume `models` is not backed up, the gateway's `gateway-state` is. | `inference-gateway-vulkan.yaml` |
| `uses` (pull request 193): `Use`, `USABLE_SLOTS = ("ai-model", "vulnerability-data")`, **one** provider per slot (`RESOLVERS`), one `Wired.port`, per-application keys through the provider's actions `client-key-add` and `client-key-revoke`, feature `service-uses`, and `hold_back` that refuses to store an adapter with `uses` while an older node is in the fleet. | `workloads/uses.py`, `workloads/models.py` on that branch |
| Pull requests 182 and 188 each add their own host chooser on top of `candidates()` (`choose_host`, `place`; the second also checks free disk). | those branches |

## 3. Step 1a: requirements as data

### 3.1 The format

Two optional blocks, at the adapter and at each part (`services[]`): `requires` is
**hard** (a host that does not meet it is never offered), `prefers` is **soft** (changes
the order, never excludes). Today's top-level `architectures`, `resources` and `devices`
keep their meaning and are read as requirements; nothing is renamed or removed.
CPUs and memory already exist per part (`ServiceSpec.cpus`, `memory_mb`). What is missing
per part is devices, architecture, instruction sets and storage.

| Field (under `requires`) | Meaning |
| --- | --- |
| `arch` | architectures, as hosts report them (`normalize_arch`) |
| `cpu_features` | instruction sets that must all be present, from a **fixed vocabulary** (for example `avx2`, `fma`, `avx512f`, `neon`); an unknown name is refused when the adapter is checked, so a typo or a model cannot make an adapter unplaceable |
| `devices[]` | today's `kind`, `selector`, `optional`, `reason`, plus `vendor` (`amd`, `intel`, `nvidia`), `api` (`vulkan`, `cuda`, `opengl`) and `memory_mb` (device memory; a GPU that shares host memory is counted as host memory). A person still approves devices at installation. |
| `storage_gb` | free space where Podman keeps its data |
| `os` | `podman_min`, `kernel_min` |
| `reach` | what the host itself must reach: `internet` lists names (default: `network.egress_hosts`); probed from the host, not assumed |
| `labels` | node labels that must be set, for example `gpu: "yes"`. **Only a person's adapter may use it** (a model's value is dropped, like `provides`). |

`prefers` takes `labels`, `cpu_features` (nice to have, for example `avx512f`) and
`apart_from` / `with` (a slot or an adapter id). `apart_from` is soft anti-affinity: the
planner picks the other host when it can. The adapter-level `requires` applies to all
parts; a part adds to it. While parts run together (today and in Step 1) the application
needs the **sum** of CPU, memory and storage and the **union** of everything else on one
host, and the answer names the part: "engine: no GPU".

**The gateway** (the gateway alone, which exists as `inference-gateway-remote`; `many`
is new, see 4):

```yaml
id: inference-gateway-remote
provides: [ai-model]
uses:
  - {slot: ai-engine, required: false, many: true}   # local models, from any engine of the fleet
requires:
  arch: [amd64, arm64]
  os: {podman_min: "4.9"}
prefers:
  apart_from: [{slot: ai-engine}]    # a different host than an engine, if there is one
services:
  - {name: gateway, cpus: 2, memory_mb: 1024}        # needs nothing special
```

**The engine** (its own adapter; values marked "example" are not measured):

```yaml
id: inference-engine-vulkan
provides: [ai-engine]
requires:
  arch: [amd64, arm64]
  os: {podman_min: "4.9", kernel_min: "6.1"}         # example
  reach: {internet: [huggingface.co, "*.hf.co"]}     # model downloads
prefers:
  apart_from: [{adapter: inference-engine-vulkan}]   # a second engine goes to another host
services:
  - name: engine
    ports: [{container: 9444, exposure: lan}]        # was `internal` inside the bundle
    cpus: 8
    memory_mb: 32768                                  # OpsTend resizes it from the model table
    requires:
      cpu_features: [avx2]                            # example
      storage_gb: 40
      devices:
        - {kind: gpu, vendor: [amd, intel], api: vulkan, reason: Runs local models on the GPU.}
```

**An ordinary single-container app** says nothing and nothing changes; it may add one line:

```yaml
id: my-notes
architectures: [amd64, arm64]                        # as today
resources: {cpus: 0.25, memory_mb: 64, storage_gb: 1}
services:
  - {name: web, image: "docker.io/library/nginx:1.27-alpine", memory_mb: 64}
requires: {os: {podman_min: "4.4"}}                  # optional
```

Untrusted adapters (drafts, model output): `requires` and `prefers` may narrow placement
but never widen anything; `labels`, `with` and `apart_from` are dropped from a draft
because they could pin it to or keep it from a host. Sizes keep the existing limits for
drafts.

### 3.2 What OpsTend must learn about a host

A new optional `Host.facts` (a `Stored` field: older nodes ignore it), filled by the
Linux collector with commands it already runs:

- CPU instruction sets from `/proc/cpuinfo` (x86 `flags`, Arm `Features`): the file must
  be added to the exact list `cat` may read in `agent_rules.py`, with a test in
  `tests/test_agent.py` that other paths stay refused (guideline 4).
- Podman version from `podman --version` (today only the yes/no tag `podman`).
- GPU vendor and device id from the PCI id in the udev data instead of the name, and
  free space on the Podman data path (`df`, already read).
- Reachability of the names in `reach.internet`, probed by the host's node, with the age
  of the result.

GPU memory is the weakest fact (several sources, none verified); until one is verified on
real hardware a `devices.memory_mb` requirement is advice, not a filter. Facts come from
the host's own report, and only full members take applications (`api/workloads.py`), so a
managed host cannot attract a workload by claiming a GPU.

### 3.3 Placement

All checks go into `candidates()` and nowhere else, so every caller, including the
choosers of pull requests 182 and 188, gets them without new code:

1. `Workload` gets an optional record of its effective requirements (copied from the
   adapter at install like `resources` and `devices`, overridable by the install
   request). The existing `architectures` argument stays and is intersected with it.
2. For each host and each hard requirement a check returns **met**, **not met (reason)**
   or **unknown (reason)**. Unknown counts as not met ("not read yet, try again in a
   moment", like unmeasured capacity today); fail closed.
3. `Candidate` keeps `reasons` (so no caller or test changes) and gains `checks`:
   part, kind, outcome, translated text. Soft requirements add to or subtract from
   `score`; they never change `fits`.
4. The same function runs: in **preview** (a failure becomes a problem), at **install**
   (the chosen host's facts join `FACTS`, so a changed fact refuses an approval), for a
   **move** (`targets`), for a **host failure** (`places` returns the checks, not only ids),
   and for an **adapter update**: a new version that raises a requirement the current host
   cannot meet says so in its preview and offers a move instead of updating silently
   (`redefine.py` already merges "mine, base, new" for resources; requirements follow the
   same rule).
5. Execution checks again on the host (real `/proc/cpuinfo`, `podman --version`, device
   present) before the first command, so a stale inventory cannot start a part that
   cannot run; a failure ends the job at that step, nothing started.

### 3.4 When the only capable host fails

After the existing 10 minutes `propose` runs the same check for every other host and
keeps the per-host answers. What a person sees, translated like every text
(`tr()` in all five languages):

- **Nothing qualifies** (incident, state `needs_operator`; offers: wait):
  "{name} is down with its host. {host} has not answered for 10 minutes. {name} needs a GPU
  (AMD or Intel, with Vulkan) and 28 GB of memory. No other host qualifies: {host2}: no
  GPU; {host3}: only 12 GB of memory free. It starts again by itself when {host} is back.
  Applications that use the AI gateway meanwhile get no local models."
- **Another host qualifies** (decision, as today's proposal, with approval per the
  recovery policy): "Start {name} on {host2} from its backup. It must download its model
  first (22.9 GB); the volume `models` is not in the backup." The download size comes from
  `first_start.download_gb`, so nobody expects an answer in minutes.
- **Emergency path on**: the incident adds "Since {time} the AI gateway has answered
  {count} requests through {provider}, only those marked shareable. Everything else gets
  an error. Change this under Applications, {gateway}, Emergency path."
- **Emergency path off**: "The emergency path is off: applications that need AI get
  errors until {name} runs again. You can allow it for chosen applications."
- **Back**: the incident closes: "{name} runs again on {host}. The gateway answers locally
  again; it used the emergency path for {minutes} minutes."

The three choices are exactly: wait (default, nothing to do), another host that meets the
requirements, the emergency path if enabled beforehand. A smaller engine on the CPU of
another host is **not** automatic: it is a different application with a different model,
so the incident links to the model service card and a person installs it.

## 4. Step 1b: the engine as a service of its own

Starting with Inference 1.2.1, the gateway can reach separate engines through the OpsTend proxy. OpsTend
wires them for TLS, supplies gateway keys and limits access to the engine ports.
A live two-node deployment used the [separate installation steps](model-service.md#engine-and-gateway-on-different-hosts).
The combined setup wizard and automatic certificate renewal on moves are still planned.

- **A slot `ai-engine`** (`system_services.Slot`, title "AI engine"), provided by engine
  adapters (`provides: [ai-engine]`), and usable by `uses`. The gateway keeps
  `provides: [ai-model]`, which is what Zorec and applications use.
- **Several engines.** `uses` today resolves one provider per slot and names variables
  `OPSTEND_<SLOT>_URL`, `_TOKEN`, `_CA_FILE`. Proposed: `many: true`, resolving to a list,
  with numbered variables (`OPSTEND_AI_ENGINE_1_URL`, `…_TOKEN`, `…_CA_FILE`, `…_NAME`)
  whose numbers stay fixed in `Workload.wiring` until a rewire. The `workload.rewire` job
  already handles "the service moved", "installed after the application" and "new
  authority"; adding or losing an engine is the same job. The gateway starts without
  engines (`required: false`) and shows only its subscription and cloud models.
- **What is missing in `uses` for this:** `Wired` holds one port, and the gateway needs
  two (API 9444, control 9446), so either the engine serves control on its API port or
  `Wired` carries a list; the engine adapters need the per-client key actions the 1.1.0
  gateways have (pull request 196 vendors those); the engine's certificate must name the
  host's address (the `names` setting; a move gives it a new authority, which `rewire`
  already covers).
- **Inference repository (not written here):** engine adapters with `ai-engine`, `connection`
  with `ca_pem`, `client-key-add/revoke` for the engine; the gateway takes a **list** of
  engines (today one `GATEWAY_ENGINE_URL`) and serves a `local:<model>` from any healthy
  engine that has it loaded, naming the engine in the answer's metadata; control on the API
  port or documented as a second port.
- **OpsTend:** `model_service.py` lists engine adapters, sizes the engine from the model
  table (`resources()`), and drops the gateway's "beside" memory for the split case;
  the card offers "gateway and engine on this host" (today's bundles, unchanged, the
  default on a single host) and "engine on host A, gateway on host B".
- **Gains for security:** the engine's allowlist shrinks to model downloads, the gateway's
  to providers; the GPU is handed to the engine only; the gateway's state is small and
  backed up, so it recovers anywhere in minutes.
- **Costs and risks:** the engine's port becomes `lan` and is open to the whole LAN. It
  should be limited at the engine's host to the addresses of the hosts that use it (needs
  a rule per consumer, to be checked against `workloads/isolation.py`); until then the key
  and TLS are the only protection. The link crosses hosts in TLS with the engine's own
  authority and a Bearer key, not in plain text.

## 5. Step 1c: the emergency path

### 5.1 Rules

| Rule | Meaning |
| --- | --- |
| Default off | no grant, no fallback; a gateway without the feature refuses a grant instead of ignoring it |
| Opt-in per application **and** alias | a person grants, per application key (the key `uses` makes) and per alias such as `local:high`; never an adapter, never a model's output (the field is not part of the adapter format) |
| Fixed chain | an ordered list of provider entries the person approved, each a concrete model id (`codex:default`, `ollama:…`), each also **approved for emergency** on the provider; the client cannot name a provider or a model |
| Only through the proxy | the gateway has no other way out; the entry must be in the application's allowlist, which OpsTend adds in the same job and removes with the grant |
| Data marking | request header `X-Data-Class: shareable` is needed to leave; missing, unknown or `confidential` never leaves. The grant has a ceiling of its own. Two classes are enough to start. |
| No files, no tools, size limit | requests with attachments, tools, tool calls or tool results, or above a size limit, are refused for fallback (and answered 4xx, not sent) |
| Secrets | a scan for secret shapes (private keys, bearer tokens, cloud keys, `password=`) **refuses** by default, **redacts** if chosen; a scan is best effort and never the only control |
| Trigger | only the gateway's own check says every engine that holds the alias's model is down (consecutive failures); an error of one request (404, 429, a timeout) never falls back |
| Visible | each fallback answer has `X-Fallback: emergency`, `X-Fallback-Reason`, `X-Model-Requested`, and the existing `X-Model-Resolved`; the gateway logs it (key name, alias, destination, class, bytes; **never** content) |
| Incident | the gateway's status shows `emergency: {active, since, count, by_client}`; OpsTend polls it and raises an incident while active, writes the start and end to the audit log |
| Budget and kill switch | requests and tokens per hour and per incident, small by default; one switch in OpsTend turns every grant off at once |
| Automatic return | after several good checks and a real short answer from the engine, new requests go local; requests in flight finish; a minimum time prevents flapping; the incident resolves when the gateway reports `active: false` |

### 5.2 Who builds what

- **Inference repository** (enforcement, because only the gateway sees the request): grants
  per client key and alias, the chain, class check, secret scan, limits, headers, log,
  status fields, hysteresis, budgets, a capability flag so OpsTend can tell a gateway that
  has it, and its own contract and security tests.
- **OpsTend:** where a person sets it (the application's page), a job with a preview that
  names the provider, the application and what may leave, in plain words (and says that
  subscriptions are used under their provider's terms); the allowlist change; the
  readback of the grant from the gateway (a grant not shown by the gateway means the job
  failed); the incident, the audit entries and the kill switch; texts in all languages;
  removing an application revokes its grants as it revokes its keys; the incident text of
  3.4. `Workload` carries the grant (a `Stored` field, ignored by old nodes).
- **Zorec gets no grant.** It already works without a model and keeps its own fallback
  rules; fleet data never leaves through this path.

### 5.3 Threats and the tests that must exist

| Threat | Control | Test |
| --- | --- | --- |
| Confidential text leaves because it is unmarked or mis-marked | default deny, ceiling per grant, secret scan | matrix of class × grant × content; nothing reaches the fake provider unless all allow it |
| A client picks the destination (header, URL or model id in the request) | chain is fixed server-side; client headers named `X-Fallback*` are ignored | requests that try; the fake provider records only the chain |
| An attacker makes local look down to force fallback (unknown model, overload, slow answer) | trigger is the gateway's own health check only | 404, 429, timeouts, a stalled stream: no fallback |
| Bypassing the proxy | no other route, allowlist per grant | the proxy without the host: the answer is an error and the fake provider sees nothing, also not directly |
| A compromised application spends credit | per-key budget, kill switch, incident | budget reached gives 429 with a code; kill switch ends fallback within seconds |
| Content in logs or errors | logs hold counts and names only | a canary string never appears in log, status, audit or incident text |
| Tools or files smuggled in | refused before sending | every OpenAI field that carries them, including nested parts |
| A grant outlives the application | removal revokes; readback | removal with the gateway down: retried, as keys are (pull request 193) |
| An older gateway ignores the grant | capability flag; the job reads the grant back | fake old gateway: job fails with a clear text, nothing is allowed |
| Flapping between local and fallback | hysteresis, minimum time | an engine that alternates every few seconds |
| Provider terms and data location | the preview says it; the owner decides | wording tested, not enforceable by code |

## 6. Migration and mixed versions

- **Contract.** All new keys are optional, none is renamed or removed, no request field is
  new. `scripts/contract.py` should report nothing broken, only "not recorded yet"
  for the new adapter keys, which `--add` records; `tests/test_contract.py` keeps
  them from then on. Response fields (`checks`, per-host reasons) are additive.
- **Adapters.** Because `Adapter` is read strictly, an adapter with `requires` or
  `prefers` must not be stored while an older node is in the fleet. Reuse the pattern of
  `uses`: a node feature (`placement-requirements`, a name to settle), `Adapter` leaves
  empty blocks out when dumped, and one `hold_back` for all such fields (pull request 193
  has the function). Recommended small change first: read **stored** definitions
  leniently (`extra="ignore"`) in new nodes, so the next new field does not need this;
  imports from people stay strict.
- **Workloads and hosts** are `Stored`: old nodes ignore the requirement record and
  `Host.facts`. While an old node can lead, it places by the old rules. That is safe for
  what it already knew (devices, architecture); for the rest the check on the host (3.3,
  point 5) and the application's own tests stop a part that cannot run, and the preview
  of a new node says "Update OpsTend on {nodes}: until then these requirements are not
  checked there".
- **Hosts whose facts never arrive** (the collector's node is old): "Update OpsTend on
  {node} so it can tell what {host} offers." Applications without `requires` are
  unaffected.
- **Existing bundles** keep working and stay the default on one host. A job that turns a
  bundled gateway into gateway plus engine is possible later (state of the gateway
  kept by backup and restore); it is not part of Step 1.
- **Gateways without the emergency feature** refuse a grant (5.1).
- **`ai-engine` in `provides`** is a new enum value of `Slot`; the same hold-back applies.

## 7. Test plan

**Unit and integration (CI):** the models and vocabulary; each check with fake facts, for
every outcome and for "unknown"; the property that adding a requirement never makes more
hosts fit; `candidates()` unchanged for adapters without `requires` (the existing tests
as the witness); parsers for `/proc/cpuinfo` (x86, Arm), `podman --version` and the udev
PCI id, on recorded samples; the agent list for `cat` (allowed and refused paths);
translated reasons and incident texts in all five languages (`tests/test_i18n.py`);
recovery with several hosts and several unmet reasons; a record loaded the way an old node
loads it; the generated reference and schema; `scripts/contract.py`. A three-node
integration run (`-m cluster`) in which the only capable host stops: incident, wait, the
host returns, the incident resolves. `uses` with several engines against fakes; the
emergency path against a fake gateway for the OpsTend half (grant, readback, incident,
audit, kill switch) and, in the inference repository, against a fake provider behind a
real allowlist proxy for the whole table in 5.3.

**Live, in the lab, before anything is called done (none of this has been run):**

1. Facts on amd64 and arm64, Debian, Ubuntu, Alpine and openSUSE hosts, in a VM and in an
   LXC container, with and without a GPU; `/proc/cpuinfo` reads and agent refusals.
2. A preview and a move across a mixed fleet show correct reasons per host.
3. Engine on the GPU host, gateway on another host, wired by OpsTend (TLS name, key,
   authority, firewall limited to the consumer); an application gets answers through it.
4. Power off the GPU host: the incident texts, the wait, the return, no manual step on the
   gateway; then the same with a second capable host and the model download time.
5. The emergency path with a real subscription account kept for tests: the full table of
   5.3, a packet capture on the proxy host showing that confidential requests never leave,
   headers, log, incident, automatic return.
6. A fleet with one older node during a rolling update: hold-back, previews, no breakage.

## 8. Effort and order

Sizes are rough (S days, M a week or two, L several weeks), without dates or versions.

| # | Piece | Size | Needs |
| --- | --- | --- | --- |
| A | Format, models, schema, reference, contract `--add`, feature flag, one hold-back | S–M | 193 merged (reuses its hold-back) |
| B | Host facts and agent list | M | A for the model; live checks |
| C | Checks inside `candidates()`, `checks`, previews, execution check, update merge | M | A, B; rebase after 182 and 188 so `candidates()` is touched once and both choosers inherit it |
| D | Explanation on host failure, texts, API fields | S–M | C |
| E | Slot `ai-engine`, `uses many`, list of ports, provider-side limit, `model_service` | L | 193, 196, A–C; the inference release in F |
| F | Inference repository: engine adapters and keys, multi-engine gateway | L | its own release; E waits for it |
| G | Emergency path: inference repository (L), OpsTend half (M) | L | 193, 196; independent of A–F (works with bundles too) |
| H | Live lab tests | M | per piece |

A to D give the explanation and the check also for today's adapters. G can run beside
them. E and F are the split. Step 2 builds on E.

## 9. Step 2, sketch only: parts on different hosts, placed by OpsTend

A part says it may run apart (`placement: apart-ok`); OpsTend would split an application
into per-host pieces without a person choosing two installs. Needed:

- a record that has **several hosts** (`Workload.host_id` is one today), group identity,
  and a job engine that handles one job across hosts (`Runtime.dispatch` assumes one
  application, one host);
- **names across hosts** (Podman's network alias works inside one host) and ports opened
  to the partner host only, at both ends (a generalised `uses-apply`);
- **encrypted, authenticated links** between hosts: mutual TLS forwarders with the
  cluster's authority and the hybrid key exchange, or WireGuard between the two hosts;
  identity per link, rotation, pinning, and the same for plain internal protocols such as
  a database port;
- ordered start, update and rollback across hosts; **backups of a group at the same
  moment** (today one host, one stop); restore and move of a group;
- states for **partly down** applications and health tests across the link; sealed trial
  copies stay on one host;
- the interface: both hosts shown, one explanation.

Risks: a break-in on one host now reaches the other part (the link widens the blast
radius, against the idea of sealed environments); split brain after partial failure;
secrets copied to more hosts; latency and bandwidth between sites; far more to explain
when something fails. Recommendation: allow only parts whose link is a single
authenticated, encrypted API (like gateway and engine), and keep databases with their
application. Step 1b already gives the valuable case without any of this.

## 10. Open questions for the owner

1. **Does an enabled grant switch on by itself during an outage, or ask first?**
   Recommendation: by itself, because the opt-in per application and alias is the
   decision, with a budget and a time cap per incident, and a selectable "ask first"
   mode that waits for approval in OpsTend. Default of a new grant: by itself, capped.
2. **Which providers may stand in the chain, and may a personal subscription serve an
   application in an emergency?** Recommendation: only a provider that is connected in the
   gateway and individually marked "approved for emergency"; subscription before cloud, in
   the order the person sets; the preview states that the account's terms apply and the
   decision is yours.
3. **Who marks data as shareable, and is two classes enough?** Recommendation: the
   application sends the mark, only for applications with a grant, unmarked means
   confidential; two classes to start; **no grant for Zorec**, which keeps working with
   its rules.
4. **Bundles and split side by side?** Recommendation: keep today's bundles as the
   default on one host and offer the split when the fleet has a GPU host and another
   host; an automatic bundle-to-split job only later, if wanted.
5. **When a host's facts are unknown, offer it or not?** Recommendation: not for a hard
   requirement (fail closed), with the text "not read yet" and a button to read again
   now, so it costs a moment, not a mistake.
6. **While an older node is in the fleet, may adapters with requirements be stored?**
   Recommendation: no (hold back, as for `uses`), so the whole fleet enforces the same
   rules; rolling updates are short and the app says which node to update.
