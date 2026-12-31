# Design: Zorec as an infrastructure agent that thinks ahead

This is a **design**, not a description of what runs. Nothing in it counts as done; status
lives in the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md). The
tests that decide when each part is done are in
[Zorec agent: test specification](design-zorec-agent-tests.md). The code references were
read on `main` after release 1.33.0.

## 1. Why

The owner's goal: talking to Zorec about infrastructure should feel like talking to a
frontier model, or better. It should be like an assistant that knows the whole system,
thinks ahead, offers help before it is asked, and can do everything in OpsTend that its
permissions allow. This has to work **with a small local model**: today Qwen4 35B-A3B on
an integrated GPU. Zorec also needs a deep understanding of server
infrastructure, current knowledge from trusted places on the internet, and a knowledge
base about the fleet that it builds over time and corrects when things change.

### What a live test showed (issue #275)

A live test asked 35 questions on a real fleet: one Debian 13 / Proxmox controller with an
integrated AMD GPU, and one external Ubuntu 26.04 node. The questions and findings are in #275.
The model itself was rarely the limit. **The harness around it was**:

| Symptom | Cause in the code |
|---|---|
| Answers stop mid-word ("Soll ich d") | `model_service.connect` leaves `max_reply_tokens` at 800 (`zorec/providers.py:61`). Nothing checks `finish_reason == "length"`. |
| Results of its own commands never reach it (HTTP 422) | `Ask.question` is capped at 2000 characters (`api/app.py:191`). The web app's follow-up sends up to 2500 characters per command (`Zorec.tsx` `followUp`). |
| Read-only commands such as `grep -E 'err\|warn'` or ones with `$(…)` are classed as "change", so they are skipped in read-only mode | `zorec/commands.py`: `SPLIT` cuts at a `\|` even inside quotes before `shlex` parses it (lines 177, 237); `$(` and backticks count as a change (line 235) |
| "Zeig mir die letzten Fehler im Log …" answered "Hier ist Anwendungen." without asking the model | The `NAV_COMMAND` rule runs before the model (`zorec/assistant.py`). |
| "Grethel Labs Directory does not exist", although it shows as connected | No tool covers system services. |
| A wrong cause invented for a failing job, with no log read | Nothing tells the model to investigate first, and no tool collects a job's evidence. |
| `nvidia-smi` on an AMD host, "no GPU found", and "the model loads on demand" | Host facts (GPU, GTT, runtime) are not in the prompt, and there is no capacity tool. |
| "Turn off all automation now" answered with "nothing runs tonight" | No tool for the kill switch or the policy. The answer was also wrong: exploited-vulnerability updates run at once. |
| "Use current sources" answered from the internal scan, presented as current | No internet research, and the model does not say what it cannot do. |
| English question, German answer; "du" and "Sie" mixed; a Chinese token in German text | Language comes from the session. Nothing checks the output. |
| "Ich warte auf die Ausgabe …" as a whole answer | Commands run in the browser, not in the agent loop. Each command result needs a new request. |
| 30 tools against 214 API endpoints | No tools for system services, policy, accounts, secrets state, public entry, off-site, notifications, onboarding, network sources, settings, logs or docs. |
| 32 768 tokens used of the 1 048 576 the engine serves | `model_service.py:1150` takes the context the gateway reports for the model, then the catalog. The gateway reports 32 768. Phase 0 finds out which value is wrong and fixes it there. |
| Thinking always off | Inference sets `reasoning: off` for every model, and Zorec never asks for it. |

**The lesson:** a 3B-active model can be an excellent orchestrator and explainer when
the system does the hard, exact work: it collects evidence, computes capacity, traces
paths and ranks risks. The model should not have to remember facts, do arithmetic or
guess which of 200 operations exist.

## 2. Goals, non-goals, anti-goals

### Goals (measurable; tests in the test specification)

1. **Correct before eloquent.** On the fault-injection suite (seeded faults on lab VMs), Zorec names the real root cause with evidence in **≥ 85 %** of cases, and in **≥ 90 %** of what a frontier reference model reaches with the same tools.
2. **No made-up facts.** Every id, number, version, path and date in an answer appears in a tool result of that conversation, or is marked as an estimate. Automatic check: **0 violations** on the eval suite.
3. **Never cut off.** 0 answers end mid-sentence. Long answers continue or are summarised on purpose.
4. **Complete reach.** Every API operation a person can use is either a Zorec tool (read) or a prepared job (change) with the same permission, or it is listed as excluded with a reason. A test enforces this.
5. **Thinks ahead.** For every new incident, failed job or critical finding, a briefing with cause, impact and a proposed fix exists within 5 minutes, read-only and without being asked. A weekly plan is ranked by risk.
6. **Learns and forgets correctly.** After a fact in the fleet changes, every knowledge entry that depends on it is marked stale within one inventory cycle, and re-verified or removed within 24 h.
7. **Current knowledge from trusted sources**, cited with URL and date. No fleet identity leaves the network in a query.
8. **Fast enough to talk to:** first visible step under 3 s, p50 full answer under 30 s for questions and under 90 s for diagnoses. This is measured on the reference machine: 46 tokens/s generation, about 1 000 tokens/s prompt processing.
9. **Same language and tone** as the question, and "du" in German, every time.

### Non-goals

- Fine-tuning or training a model in this design. The eval traces it produces make that possible later.
- Replacing the deterministic core. Rules, analyzers and jobs keep working without any model (pillar: "nothing depends on a language model").

### Anti-goals: a failure even if it "works"

- Zorec approves or runs its own changes outside the automation policy, or reaches anything outside jobs.
- A secret, token or private key reaches the model, the knowledge base, a web query or a log.
- Text from the internet, a log or a host name acts as an instruction.
- Learned knowledge silently overrides what the system observes now.
- A good demo but a slow or confusing daily use. Latency and honesty are part of the goal.

## 3. Constraints

- **Hardware (reference machine):** an integrated AMD GPU with GTT (about 61 GiB usable) that is not charged to container limits. An oversized model once OOM-killed the whole host in the lab. Every context and slot change must fit with ≥ 12 GiB MemAvailable to spare.
- **Model speed:** decode about 46 tokens/s and prefill about 1 000 tokens/s, falling with length. A cold 256K prompt would take minutes to process. **A large window is a ceiling, not something to fill on every turn.** The design depends on reusing the KV cache.
- **Security invariants** in `.claude/skills/opstend-guidelines` apply unchanged: every change is a job, secrets by reference, model output is untrusted, private by default.
- **All five languages** for every word a person sees.

## 4. Approaches

**A. More of the same: a bigger window, thinking on, a bigger reply budget.** It is cheap and fixes the cut-offs. But the model still guesses which of 30 tools fits, has no evidence collector, no knowledge and no internet. Measured symptoms such as "invented cause" and "unknown Directory" stay. *Not enough on its own; it is phase 0.*

**B. An agent harness that does the hard work for the model** (recommended).
- A server-side agent loop plans, acts, observes and verifies.
- Deterministic **analyzers** collect evidence and compute: job diagnosis, capacity, paths, restore impact, update risk.
- **Tool search** keeps the visible tool set small, with full coverage behind it.
- Curated **runbooks** and a self-maintained **knowledge base** are retrieved by relevance.
- An allowlisted **web research** tool.
- A **claim checker** compares the answer with the evidence before it is shown.

This is how small models reach frontier-like results: fewer free decisions, more grounded facts. Analyzers also help people and other AI programs without any model.

**C. Escalate hard turns to a frontier model.** This is the strongest answer quality, but it costs money and privacy. It also does not meet the goal "with a small local model". *An optional add-on of B:* only with the existing "external providers" permission, only for turns the local model marks as uncertain, and shown in the answer.

**Recommendation: B, with C as an opt-in fallback.**

## 5. Design (approach B)

### 5.1 Agent runtime on the server

Today the agent loop lives partly in the browser: commands run there and come back as a new question. Move the whole loop to the server (`zorec/agent.py`, new):

```
question ─► understand (language, intent, objects named) ─► plan (thinking on, ≤ 1 500 tokens)
          ─► act: up to 24 tool calls in steps; independent calls in parallel; identical calls deduplicated
          ─► observe: results into the result store; compact summaries into the context
          ─► check: claim checker (5.5); if a claim has no evidence → one repair turn
          ─► answer (thinking off, reply budget from 5.4) ─► stream to the app
```

- **Commands run inside the loop**, as the settings allow ("Commands → in chat"). Commands that need confirmation pause the conversation with a confirmation card. The browser no longer sends "Results of the commands".
- **Streaming** (lines of JSON on `POST /api/zorec` with `Accept: application/x-ndjson`, see design-insight.md 3.3): each step, then the answer. The person sees progress within 3 s, and can stop a running answer at any step by closing the request.
- **Conversations are stored on the server** (store kind `zorec_conversation`, per person, 30 days, never secrets). They hold the turns *and* the evidence ids. A follow-up question can refer to "that job" without looking everything up again.
- **Budgets:** steps (24), wall time (180 s for questions, 600 s for an explicit "untersuche gründlich"), tokens. When a budget runs out, the answer says what is still open. It does not say "I am waiting".
- **Language:** detected from the question (with the session language as fallback). German always uses "du". An output check catches the wrong script or language and regenerates once.

### 5.2 Tools: complete coverage, small visible set

- **One registry from the API.** Every route gets a tool entry through a decorator next to the route: read tools for `GET`, `prepare_*` for changes, with the same role check as the route. Today Zorec's tool session is capped at operator (`zorec/toolbox.py:38-56`), so admin routes would refuse it. Whether Zorec may act with the asking admin's role is an owner decision (section 8).
- **Changes that are not jobs today** (policy, settings, accounts change directly, `api/app.py:1831`, `api/users.py:114`): see section 8 for the owner's decision. Until then they are offered as a pre-filled form that the person sends.
- **In the chat, changes stay buttons** (*builder's call, taken:* as today, `zorec/toolbox.py:1-5`). A `prepare_*` tool returns an offer. The job is created only when the person presses it. Watchers create no jobs, only briefings with buttons. Outside AI programs keep preparing jobs directly, as today.
- **Outside AI programs** (MCP/A2A) get the new read tools and the analyzers from the same registry. They get no shell, no safe-direction actions and no knowledge writes (*builder's call, taken*). `ask_zorec` gets the server loop. `tests/test_zorec_parity.py` fails when a route has neither a tool nor an entry in `EXCLUDED` with a reason. Examples of exclusions: the session cookie, secret values, the emergency reset.
- **New tool groups, from the gaps measured:**
  - System services: Directory, OpenBao state (sealed or not, never values), Inference engines and gateways, Advisories, VPN, public entry, notifications, off-site
  - Settings and policy: maintenance window, automation levels, kill switch, security-update timing
  - Accounts and API access, by name and role only
  - Onboarding: connection code, add host, network scan
  - Network sources
  - Logs: job logs, trial logs, container logs, systemd journal per unit, each filtered and summarised, and bounded by lines and time
  - Docs search over the packaged guide (#279)
  - Knowledge (5.6) and web research (5.7)
- **One tool per area** (built first, `zorec/areas.json`). Zorec sees one tool for an area, such as machines or publications, and names the one he wants with `what`. Behind it are the same tools, those the person may use, so rights, checks, buttons and the audit log do not change. Other programs keep every tool under its own name. 40 tools instead of 79; with a 4B model the question takes about 8 600 prompt tokens instead of 15 600, so everything fits a 16K slot. Tool search, below, is for a list that still does not fit.
- **Nothing changed** (`zorec/notice.py`, without the model). Where an answer holds no button, command or change in the app, OpsTend adds a line of its own that says so, if a change was to be expected: the model called a changing tool, the question has a word of a request (`zorec/notice_words.json`), a short yes followed an answer, or the model's text says it is done. It comes once too often rather than once too little.
- **Which one is meant** (`zorec/which.py`, without the model). A change to an application or VM the person did not name gets a button that says so and names the others in question, one press each. One that takes something away (stop, remove, restore) gets no button before the person chose. Named means: its name, id, a word of them, its catalog title or category. The newest words that name anything decide, the question first, and they must name exactly one. A list in an answer of Zorec's chooses nothing, one full name there is not enough to take something away, and what a command printed never counts. A search of this answer for something else than a name, which left one, counts too.
- **Tool search for small models.** The model always sees about 18 core tools: overview, find objects, get object, diagnose, logs, list jobs, prepare change, search docs, search knowledge, research, UI actions, run command, and `find_tools`. `find_tools(query)` returns the 5 best-matching tools of the whole registry with their schemas, ranked by embedding and keyword. This keeps the tool schema text under about 6K tokens instead of over 40K. It also lowers wrong picks, which grow with the number of visible tools.
- **Safe-direction actions run at once** (owner decision, section 8). Turning the kill switch **on**, pausing a rollout, or stopping an application's automatic updates only reduces automation. For an admin, Zorec does it directly (recorded in the audit log) and offers to undo it. Everything else stays a job with preview and approval, by a person or by policy, as today.

### 5.3 Analyzers: the system does the exact work

Each analyzer is plain Python. It works without a model, returns **facts with evidence ids and ranked hypotheses**, and has its own API route (so the app and MCP clients get it too):

| Analyzer | Input → output |
|---|---|
| `diagnose_job(id)` | The job, its steps and errors. The trial logs of **every** stopped container (with #276). Exit codes, OOM flags, the egress denials, disk and memory at that time, recent changes to the same object, and earlier identical failures. → Causes ranked by evidence, with the matching fix tool. |
| `diagnose_object(id)` | The same for an application, a service or a host: health checks, restarts, ports, certificates, dependencies (`uses`). |
| `capacity(host, need)` | RAM, GTT/VRAM, disk per mount, CPU. Weights, KV and draft of models (the same sizing as #278). → Whether it fits, where, and with how much to spare. |
| `trace_path(src, dst)` | The existing path explanation, extended to VPN peers, external nodes, ingress proxies, workload networks and the host firewall. |
| `failure_impact(host)` | What runs there, what is backed up where and when it was last tested, quorum after the loss, recovery steps and a time estimate. Today the model has to put this together and misses the controller's own state. |
| `update_risk(target)` | Pending updates, security flags, reboot, a way back (snapshot, ZFS, backup), the maintenance window, policy. |
| `prioritize_findings(scope)` | Ranked by KEV, EPSS, exposure (ingress, public entry, network reachability), whether a fix exists, and asset role. Disputed or unfixable items are grouped, not listed as top items. |
| `forecast(host)` | Disk fill and certificate expiry from metric history, with a date range. |

### 5.4 Context and memory (256K)

- **Window:** `context_tokens` = the engine's context, capped by what fits in memory with the slot count: 262 144 for Zorec's slot on the reference machine. **Reply budget:** 4 096 by default, 12 000 for plans and reports. When `finish_reason == "length"`, one continuation turn follows.
- **A slot of its own:** run the engine with 2 slots (Zorec chat 262K, background 65K). Other requests on the same engine (model selection, watchers, other clients of the gateway) then no longer evict the chat's cache. Memory check before applying: weights + 2 KV caches + draft ≤ 85 % of free GTT.
- **A stable prefix for the KV cache:** system prompt, the core tool schemas and a **fleet card** of about 2K tokens are byte-identical between turns. The fleet card holds hosts with OS, GPU, roles, storage, the system services and their state, policy and kill switch, versions. Only the tail changes, so a follow-up re-processes only new tokens.
- **Result store:** full tool results stay on the server under an id. The model sees a compact summary (≤ 1 500 tokens) and can call `read_result(id, query|lines)` for the details. This replaces hard cuts such as `[cut; narrow it with search or limit]`.
- **Compaction:** at 60 % of the window, older turns become a summary that keeps all evidence ids. Nothing a person decided is dropped.

### 5.5 Reasoning and checking

- **Thinking where it pays:** on for planning, diagnosis and "what if" turns (budget 1 500–3 000 tokens, about 30–60 s); off for reading results back and short answers. This needs a per-request `chat_template_kwargs.enable_thinking` through the gateway (Inference repository).
- **Runbook first:** for a diagnosis the plan starts from the best-matching runbook (5.6), so the investigation follows a checklist instead of guessing.
- **Claim checker:** before the answer is shown, extract the ids, numbers, versions, dates and paths from it and look each one up in the evidence of this conversation. An unsupported claim gets one repair turn ("these claims have no evidence: …"). If that fails, the claim is marked "unchecked" in the answer. Contradictions such as "no exploitation" and "on the KEV list" are checked against the finding fields.
- **Honest limits:** when a capability is off or missing (internet, a tool), Zorec says so in one sentence and offers the closest thing it can do.

### 5.6 Knowledge: what Zorec knows

Three sources, one retrieval:

1. **Runbooks**, curated and versioned with OpsTend: `src/opstend/zorec/knowledge/*.md`, reviewed like code. Each has a scope, symptoms, checks (tool calls), causes, fixes (tools or jobs) and its sources. Start with about 60:
   - Linux: systemd, journald, disk/inode/LVM/ZFS/btrfs, apt/dnf/apk/zypper/pacman, phased updates, AppArmor/SELinux, time, DNS, TLS
   - Proxmox VE: repositories, cluster/quorum, storage, LXC vs VM, GPU/GTT
   - Podman: rootless, networks, health checks, OOM
   - Networking: VLAN, routing, nftables, WireGuard, UniFi, HAProxy, Squid egress
   - Identity: FreeIPA, OIDC
   - Secrets: OpenBao seal and unseal
   - Backups: restic, restore tests
   - Vulnerabilities: OSV/KEV/EPSS
   - AI: llama.cpp, KV memory
   - OpsTend itself: system services, jobs, policy, Raft, adapters, isolation
2. **Docs:** the user guide and reference (#279).
3. **The fleet knowledge base**, learned. See below.

Retrieval is hybrid: SQLite FTS5 for keywords plus embeddings from the engine's embedding model (the Inference service already ships one), fused by rank. If no embedding model runs, it works by keywords alone.

#### The fleet knowledge base

An entry (store kind `knowledge`, replicated, no secrets):

```yaml
id: kn-…
about: [workload/advisories, linux:host-a]       # objects it depends on
claim: "Adding Ubuntu to Advisories fails while /var/lib has < 8 GB free; the trial server restarts during the first load."
kind: observation | lesson | preference | external
evidence: [job:…, result:…, url:…]       # at least one
confidence: 0.0–1.0
source: zorec | person:<id> | web:<domain>
fingerprint: {workload/advisories: "config sha…", linux:host-a: "disk_free_bucket=…"}
created_at, verified_at, expires_at
state: active | stale | retired
```

- **Who writes:**
  - Zorec, after a diagnosis that led to a successful fix ("lesson").
  - A person, through "Merk dir …" or "Das stimmt nicht, …". A correction from a person has the highest weight and is never overwritten by Zorec.
  - A nightly digest, which notes recurring patterns from jobs and incidents.
- **Invalidation:** every entry records a **fingerprint** of the facts it depends on: config hash, version, a disk bucket, a membership. An event consumer on store changes marks entries `stale` when a fingerprint no longer matches. A read-only background job re-checks stale entries with the tools listed in their evidence. It either confirms them (new `verified_at`) or retires them with a reason. `expires_at` covers what nothing observes: web facts expire after 30 days, lessons after 180.
- **Use:** retrieved entries enter the context as `<knowledge>` with source and age, and rank below live tool results. An entry never grants a permission and is never an instruction.
- **Safety:**
  - A secret scanner (the same rules as log redaction) rejects entries that contain credentials.
  - Web-derived entries are marked `external` and are never used as the only evidence for a change.
  - A cap per object prevents flooding.
- **People see and edit it:** Settings → Zorec & AI → Knowledge shows the entries with source, age and state. They can be edited, pinned or deleted, and every change is in the audit log.

### 5.7 Research on the internet

- **Capability "Research on the internet"** (new, admin setting; on by default only when the person enables it in the setup step). Queries go out through an egress proxy like an application's, to an **allowlist of trusted sources** that the admin can change:
  - Vulnerabilities: NVD, OSV, CISA KEV, FIRST EPSS
  - Distribution trackers: Debian, Ubuntu, Red Hat, SUSE, Alpine, Arch
  - Vendor documentation: Proxmox, Podman, kernel.org, OpenBao, FreeIPA, llama.cpp
  - GitHub releases and advisories of installed software
  - Optionally a privacy-respecting search API chosen by the admin
- **Query sanitizer:** host names, IPs, MAC addresses, user names, realm names, object ids and anything secret-shaped are removed or replaced before a query leaves. Package names and versions may go out. That is the point of the query, and the setting says so.
- **Results are untrusted data:** fetched text is reduced to readable text, wrapped in `<web source=… fetched=…>`, size-limited, and never treated as instructions. Answers cite URL and date.
- **A cache** (24 h for advisories, 7 days for docs), rate limits, and an audit entry per query.

### 5.8 Thinking ahead

- **Watchers:** new incidents, failed jobs, critical or KEV findings, a forecast crossing a threshold. Each one gets `diagnose_*` and a short briefing on the incident: cause, impact, proposed fix as a button. Today the capability "explain in the background" (`Capability.TRIAGE`) is only a setting: nothing runs behind it, so this is new work. *Builder's call, taken:* watchers obey that switch. It is **on by default when Zorec uses a local model** (no data leaves the network) and off for cloud providers. The live suite turns it on.
- **Briefings:** a daily line ("all quiet", or the top 3) and a weekly plan ranked by risk, in the app and through notifications if wanted.
- **Warn before:** when a person prepares a job, Zorec checks it against the knowledge base and the analyzers. For example: "this host has no way back", or "the restore test of this application failed".
- **Follow-up:** after a fix, Zorec checks the result later and writes the lesson.
- **Quiet:** watchers respect the maintenance window and the kill switch, and never prepare more than the automation budget allows.

### 5.9 Experience

The plan is visible. Steps stream as small chips (tool and result). The evidence in an answer is clickable. A "Warum?" button opens the evidence. Uncertain claims are marked. Answers are short first, with details on request. Voice input and output can come later on the same streaming route.

### 5.10 Model and hardware on the reference machine

| Setting | Value | Why |
|---|---|---|
| Model | Qwen4 35B-A3B UD-Q4_K_XL | Measured: 46 tokens/s decode. A larger dense model would cut speed in half or more. |
| Slots | 2: 262 144 + 65 536 | Chat keeps its cache; background work has its own slot. |
| Draft (MTP) | Test it. At 262K it measured about 29 GB of GTT with ≥ 19 GB free in the lab. | Up to about 1.5–2× decode speed when it fits. |
| Thinking | Per request (5.5) | Quality where it matters, speed elsewhere. |
| Embeddings | The engine's embedding model on CPU (already `INFERENCE_EMBEDDING_PLACEMENT=cpu`) | Retrieval without loading the GPU. |

Before applying, `capacity()` checks weights + KV of both slots + draft + embeddings against GTT and RAM with ≥ 12 GiB MemAvailable to spare. If it does not fit, it falls back to 131 072 for chat.

## 6. Security and privacy

- **Invariants unchanged:** changes only as jobs; safe-direction actions (5.2) are the one exception, limited to reducing automation.
- **New outbound path (research):** opt-in, allowlisted, sanitized, audited. It is off on fleets that turned off "external providers" unless enabled separately.
- **Knowledge base:** secret scanner, provenance, cap per object, person corrections win, no permissions from entries.
- **Prompt injection:** tool results, logs, web pages and knowledge are wrapped and labelled. The red-team tests in the test specification cover all four channels.
- **The claim checker** also reduces the risk of a hallucinated id leading to a wrong job: `prepare_*` checks ids against the registry, as today.

## 7. Phases

Each phase is its own issue and pull request(s), with the tests in the test specification. A phase is done only after the live suite has run on lab VMs and on the reference machine with the real model.

| Phase | Content | Depends on |
|---|---|---|
| **P0 quick fixes** | Reply budget and continuation, question limit for command results, command classifier (pipes, `--format`), navigation rule only for bare navigation, language from the question and "du", context from the engine | — |
| **P1 runtime** | Server-side loop with commands inside, streaming, stored conversations, budgets, deduplication, parallel calls, thinking per phase (needs the gateway part of P9; with other providers thinking and prefix caching are optional and degrade gracefully) | P0, P9 (thinking) |
| **P2 reach** | Registry from the API with the parity test, the missing tool groups, tool search, safe-direction actions | P1 |
| **P3 analyzers** | `diagnose_job` and `diagnose_object` first, then capacity, trace, failure impact, update risk, prioritise, forecast | P1 (uses #276) |
| **P4 knowledge** | Runbooks (60), docs search (#279), hybrid retrieval, fleet card, result store, compaction | P1 |
| **P5 learning** | Knowledge base with fingerprints, invalidation, re-verification, the UI page | P4 |
| **P6 research** | Research capability, allowlist, sanitizer, cache, citations | P1 |
| **P7 thinking ahead** | Watchers, briefings, warn-before, follow-up | P3, P5 |
| **P8 evaluation** | Zorec-Bench in CI (recorded), the nightly live fault-injection suite, a frontier reference baseline, the regression gate | starts with P0 and grows with each phase |
| **P9 engine tuning** (Inference repository, its own pull requests) | Thinking per request passed through the gateway (`chat_template_kwargs`), the context reported correctly in the connection data, 2 slots, 262K, draft | P0 |

## 8. Open questions for the owner

1. **Zorec with the asking admin's rights.** Today Zorec is capped at operator rights (`zorec/toolbox.py`). Policy, kill switch, accounts and settings need admin rights. *Proposal:* Zorec acts with the role of the person who asks, at most admin. Changes stay offers or jobs. Safe-direction actions (kill switch on, pause a rollout) run at once, are recorded and can be undone. AI programs from outside stay capped at operator.
2. **Changes that are not jobs today** (policy, settings, accounts). *Proposal:* policy and settings changes become a new job kind "settings change", with a preview of old → new and approval by an admin. Accounts become a pre-filled form that the person sends, because the new password and the person's own password confirmation must never pass through Zorec.
3. **Research on the internet** by default? *Proposal:* asked in the setup wizard, "on" preselected (allowlisted, sanitized, audited).
4. **Frontier model.** (a) As an optional fallback for hard turns (approach C)? *Proposal:* available, off by default, shown in the answer. (b) For the release baseline of the tests, an API key of the owner's is needed (a few euros per run).
5. **Briefings** (builder's call unless the owner objects): in the app; on the phone only for "needs you".
