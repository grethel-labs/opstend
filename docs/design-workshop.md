# Design: from a problem to a fix, with Zorec and a workshop VM

This is a **design, approved by the owner on 2026-12-22; nothing is built yet.** The
decisions are in section 8. Status lives in the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md). The code references
were read on `main` after pull request 543. The workstation and inference references were
read on their `main` branches on 2026-12-22. The opencode details come from its documentation
on the same day. opencode changes quickly, so the builder checks them again against the
pinned version (section 6.4).

The owner's request, 2026-12-22: there is no useful way yet to solve problems like the ones on
the "Needs you" page, either together with a person and Zorec in the chat or fully
automatically. The owner proposed a small system-service VM that can be resized and switched on and
off. It would run opencode, connected natively to the AI gateway, with the tools it needs.
One project at a time is loaded into it, automatically or by a person. People can also
enter it to build or change a tool or an adapter. When the task is done, the VM empties
itself or is deleted. The owner asked whether it should be a new grethel-labs repository, or only
a configuration of the workstation repository.

In this document the VM is called **the workshop** ("Werkstatt" in German).

## 1. Why, measured against a real case

### 1.1 What happened on 2026-12-22

At 00:56 UTC the lab server ran out of memory: 663 test processes of one AI coding
session on the host used 66 GB. The kernel's out-of-memory killer ended four VMs, among them
the Directory's VM. The "Needs you" page then showed three messages:

| Message | What it really was |
| --- | --- |
| "The Directory does not answer: OpsTend has not reached the Directory's VM since 00:57" | The Directory's VM was **off**, because the host ran out of memory |
| "Memberships of AI key owners cannot be checked since 00:58" | A consequence of the first |
| "The update of OpenBao did not work: incomplete chunked read" | A download broken off, probably in the same minutes of memory pressure. A second attempt is the obvious next step |

None of the three named the cause, and none offered a way out. What a person should have
seen is **one** message:

> **The Directory's VM is off.** The lab server ran out of memory at 00:56 and the system
> stopped four VMs: the Directory, … The largest consumers were 663 processes of one
> session (66 GB together). Two other messages follow from this one.
> **[Start the four VMs again]**: shows a preview first. Free memory now: 54 GB; the four
> VMs need 22 GB.

That message would have been followed by a job with a preview, and then the OpenBao update
tried again.

### 1.2 Two kinds of problems, two places

Being honest about the case: **it does not need a workshop.** Starting a VM again is an
action OpsTend already has (`guest.power`, `actions.py:381`;
`adapters/proxmox.py:404`). What was missing is diagnosis: linking the three messages to one
cause, and offering a job. A model in a VM, reading a project, would be slow and the wrong
tool for that. The owner wants both kinds of problems solved, so this design covers both,
each in its own place:

| Kind | Examples | Where it belongs |
| --- | --- | --- |
| **A: the way exists, the diagnosis is missing** | a VM off after an out-of-memory kill; a download broken off; a full disk; a certificate expired; a service waiting for another one | **OpsTend core and Zorec**: cause detection, grouping of follow-up messages, and the matching job offered on the message (section 2.3, part 0 of section 7). No VM. |
| **B: the way does not exist yet** | an adapter that fails after an upstream release; a configuration a service rejects; a new tool or adapter; a bug in a service's code; an update that fails for a reason OpsTend has no rule for | **The workshop**: one project loaded into a VM, opencode with the gateway model, and the result returned as a **pull request or a job with a preview**, never applied directly. |

The two kinds meet at the "Needs you" message. If OpsTend knows the way (A), the message
offers the job. If it does not (B), the message offers **"Work on it in the workshop"**,
and Zorec can offer the same in the chat. Without part A, the workshop would get every
problem and spend minutes and tokens on what a rule solves in a second.

The case also says something about the workshop itself: the outage was caused by an AI
coding session **on the host**. The workshop must never repeat that. It gets a fixed memory
size that the host's kernel enforces from outside (a VM, no ballooning above the size), and
it starts only when the host has the room (section 5.6).

## 2. What exists today

### 2.1 Messages and jobs

| Fact | Where |
| --- | --- |
| An `Incident` has `id`, `target`, `title`, `detail`, `severity`, `state` and an optional `job_id`. It has no cause link to other incidents and no list of offered jobs | `selfmanage/reconciler.py:66` |
| Most incidents come from a `Proposal` (`title`, `reason`, `steps`). With steps, the reconciler makes a job (asks or runs by policy). Without steps the state is `needs_operator` and **nothing is offered** | `selfmanage/proposal.py:17`, `reconciler.py` `_act_on` (around line 878) |
| A failed attempt whose cause has not changed is not tried again. The message names the cause and the next step (`known_causes`, `builder/causes.py`: out of memory, disk full, refused host, refused sockets, crash). This exists for sandbox trials, not for hosts or VMs | `selfmanage/known_causes.py`, `builder/causes.py` |
| The Directory's message is built on its own, from three failed observations. It does not look at the Directory VM's power state or at the host | `directory.py:249` |
| The AI key membership message is built on its own as well | `ai_keys.py:360` |
| The Directory VM is a node without a vote (`role=directory`), made by `directory_vm.py`. OpsTend can start any Proxmox guest (`guest.power`), but no rule connects "the Directory does not answer" to "its VM is stopped" | `directory_vm.py`, `actions.py:381` |
| OpsTend does not read out-of-memory kills of a host's kernel. Only a container's `OOMKilled` in a sandbox is read | `builder/causes.py` |

### 2.2 Zorec

| Fact | Where |
| --- | --- |
| Zorec answers in the app and calls tools over OpsTend's internal MCP server. A change is offered as a button that makes a job; it is not run by Zorec | `zorec/toolbox.py`, `zorec/assistant.py` |
| Other agents reach Zorec through `ask_zorec` (MCP, A2A) with an **AI access**: never more than its role, never more than an operator; prepared jobs wait for a person or for policy | `zorec/agents.py`, `ai_tools/` |
| "Explain new incidents in the background" (`Capability.TRIAGE`) is a setting with nothing behind it yet | `zorec/settings.py:31` |
| The agent loop on the server, the analyzers (`diagnose_job`, `diagnose_object`, `capacity`) and the watchers are designed, not built | [Zorec agent design](design-zorec-agent.md) 5.1, 5.3, 5.8 |

### 2.3 Building and trying things

| Fact | Where |
| --- | --- |
| AI-built adapters: the job `adapter.build` asks the model for a draft, checks it, tries it in a sealed sandbox on a real host (no open port, no internet, throwaway secrets), repeats. A passed adapter is only `tested`; a person approves it | `builder/service.py`, `builder/trial.py` |
| The builder works on **one adapter file** with a fixed loop. It cannot read a service's source, run a test suite, change a service's code or open a pull request | `builder/` |
| Applications can run in their own Proxmox VM: runtime `proxmox-vm`. OpsTend creates a Debian 13 VM from the pinned cloud image with a second disk for data, joins it as a node without a vote, and runs the application's containers in it through Podman. Power, address, backup, restore and removal are built in | `workloads/backends/proxmox_vm.py`, `proxmox/guest_vm.py` |
| Proxmox snapshots: create, roll back, delete | `adapters/proxmox.py:434-446` |
| Consoles on hosts and containers in the browser, with `@zorec` | `api/console_api.py` |
| System services are slots (`Slot`), each filled built in, managed, external, none or planned | `system_services.py:35` |
| Settings and secrets of an application in one place, on its tab | [design](design-app-config.md) |

### 2.4 The two repositories the owner named

**workstation** (`grethel-labs/workstation`): Ubuntu VMs with a GPU-drawn desktop through
virgl and Venus, in the browser (KasmVNC) and on the host's screen. One JSON configuration,
`bin/service validate|plan|apply|status|health|destroy`. Profiles are configurations
(`examples/workstation.json`, `examples/tv.json`), with bundles such as `dev` (VS Code,
toolchains). VMs are tagged `workstation`. There is **no OpsTend adapter**: "Run `bin/service`
yourself" (README, "In an OpsTend fleet"). Backup, restore and upgrade are not built.

**inference** (`grethel-labs/inference`), the AI gateway:

- an OpenAI-compatible model API: `GET /v1/models`, `POST /v1/chat/completions`, streaming
  included;
- **tools are passed on** to local and cloud models. The Codex and Antigravity subscriptions
  answer `400 tools_unsupported`, so an agent harness cannot use them;
- client keys per application (`POST /admin/v1/clients`, scope `local`, `subscription`, `cloud`);
- person keys (`gwp_…`, local models only, with a daily request and token limit);
- **not built**: keys that expire, and budgets per client key outside the emergency path
  (`docs/gateway.md`, "Client keys").

### 2.5 opencode

opencode is an open-source coding agent with a terminal interface and a headless server.
What matters here (documentation of 2026-12-22):

- **A custom OpenAI-compatible provider** in `opencode.json` under `providers`: package
  `openai-compatible`, `settings.baseURL`, the key read from an environment variable, and
  models with `limit.context` and `limit.output`.
- **A server with an HTTP API** (`/docs/openapi.json`): create and list sessions, send a
  prompt, wait, interrupt, read messages. The terminal interface and `opencode run` can attach
  to a running server, so a person who enters sees the same session that ran automatically.
- **Permissions** as rules of `action`, `resource`, `effect` (`allow`, `ask`, `deny`) for
  `read`, `edit`, `shell`, `webfetch`, `websearch`, `external_directory`, MCP tools and
  more. There are also `policies`, which a project cannot override.
- **Configuration layers:** a project's `opencode.json` and `.opencode/` are loaded
  automatically, together with its `AGENTS.md`. The system file
  `/etc/opencode/opencode.json` takes precedence. That matters for projects we do not trust
  (section 5.4).
- MCP servers in the configuration (`mcp.servers`), and `update` and `share` switches.

## 3. The flow, from the person's side

### 3.1 Case A: a message, Zorec in the chat, the workshop, a proposal

1. **The message.** "Needs you": *"The update of Paperless to 2.20 did not work. The
   container stops at start: `KeyError: 'PAPERLESS_DBENGINE'`. OpsTend has no rule for this
   cause."* Two buttons: **[Ask Zorec]** and **[Work on it in the workshop]**.
2. **Zorec in the chat** (the person pressed *Ask Zorec*). Zorec gathers the evidence: the
   job, the trial log, the adapter, the release notes. It says what it found: *"Version 2.20
   renamed the setting. The adapter still sets the old name. The fix is a change to the
   adapter. Shall I have the workshop prepare it?"* Below that, a card: **Workshop task**,
   with the project (the Paperless adapter from catalog source X at commit Y, plus the
   evidence), the goal in one sentence, the model (`local:high`), the size (standard: 4 cores,
   8 GiB), the time limit (60 minutes), what it may reach (the gateway, OpsTend's tools to
   read, the project's package registries; nothing else), secrets (**none**), and
   *"Nothing in the fleet changes. The result comes back as a proposal."*
   **[Start]** **[Change]** **[No]**.
3. **Start.** This is a job (`workshop.task`) with a preview, like every change. Pressing
   *Start* in the card is the approval: the person sees the preview in the card. The chat
   shows progress as small steps: *"Workshop starts (40 s)"*, *"Project loaded"*, *"Running
   the adapter's trial: fails as in production"*, *"Changed 1 line"*, *"Trial passes"*.
   **[Watch]** opens the same opencode session in a browser terminal; the person can type
   into it.
4. **The result** comes back as one of two things:
   - an **adapter draft** that has passed the sandbox trial OpsTend already runs. It shows as
     a job *"Update the Paperless adapter (tested in the sandbox)"* with the change (diff),
     what the workshop ran, and the trial result. **[Approve]** **[Reject]**;
   - a **pull request** on the project's repository, when the project is a repository the
     task may push to (section 5.2). The message links it, and a person merges it there.

   Zorec writes one line in the chat and in the message: what changed, why, and what is left.
5. **The VM afterwards.** When the result is handed over (or the time limit is reached, or
   the person presses *Stop*), the workshop **rolls back to its clean snapshot and stops**:
   the project, the keys and the logs inside are gone. Its record in OpsTend (the task, the
   steps, the result, the audit) stays. An unused workshop VM is **deleted** after 14 days;
   it is made again on the next start (section 4.4).

If the person presses *Work on it in the workshop* directly, the card of step 2 is filled
from the message, without the chat.

### 3.2 Case B: fully automatic

**Who switches it on:** an administrator, on the workshop's tab (one setting system,
section 6.5). It is **off by default.**

**For what:** a list of problem kinds. Each one can be switched on its own:

| Kind | What the workshop gets |
| --- | --- |
| An application update failed in its trial, with an unknown cause | the adapter and the trial evidence |
| A drafted adapter (`adapter.build`) gave up | the draft history and the source |
| A service's repository that the fleet builds has a failing build | the repository at that commit |
| A message without a known way, older than 30 minutes | the evidence Zorec collected |

**Limits:**

- The automatic part ends at the **proposal**. What comes back waits for a person, exactly
  as in case A. Approval rules do not change: an adapter always needs a person, and a job
  follows the existing policy. Automatic mode saves the person starting the task, never the
  approval.
- Only **local** models by default. A cloud model needs a separate setting, and the fleet's
  permission to send data out (as for Zorec today).
- A budget: tasks per day (default 3), time per task (default 60 minutes), tokens per task.
  At most one workshop runs at a time.
- It respects the kill switch and the automation level. The kill switch stops running tasks
  within seconds.
- No second automatic attempt for the same problem until its evidence changes (as
  `known_causes` does for jobs).

**What the person sees:** the message reads *"The workshop is working on it (started 03:12,
local:high)"*, then *"A proposal waits for you"* with the result. In the morning a person
finds a tested proposal next to the message, instead of only the message.

### 3.3 Case C: a person enters the workshop to build something

1. On the workshop's page: **[New task]** → *"Build or change a tool or adapter"*. Choose the
   project: a repository and branch (from the forges OpsTend knows), an adapter of a catalog
   source, an application's adapter, or empty. Choose the size and the time (up to 8 hours),
   and the model.
2. Before the start, the preview lists what the workshop may reach and which secrets it gets.
   By default it gets none. A secret is requested by name, for example *"a push key for the
   workshop's fork of grethel-labs/foo"*, for this task only.
3. **[Enter]** opens a browser terminal in the VM with opencode's terminal interface,
   connected to the gateway. Optionally, SSH with the person's own key (section 6.3). The
   person works with the agent, runs the project's tests, and uses the installed tools.
4. **[Hand in]** collects the result. A branch is pushed and a pull request opened, or an
   adapter goes into OpsTend as a draft and runs through the sandbox trial and approval. Then
   the workshop is emptied as in case A. **[Keep for later]** stops the VM *with* the work
   (no rollback) for up to 7 days. After that the person is asked once, then the work is
   discarded.

## 4. Ways to build it

### 4.1 Way 1 (decided): a new repository `grethel-labs/workshop`, a service with an OpsTend adapter

- The repository holds the **workshop image**: a container image with opencode (pinned
  version), the workshop's small control service (section 6.2), and tools: git, Python with
  uv, Node, Go, Podman for nested trials, ShellCheck, yamllint, jq, Trivy, the OpsTend command
  line, the `gh` and `tea` clients. It also holds the system configuration of opencode
  (policies, the provider, the MCP server), its own tests, and the contract documentation.
- OpsTend runs it as an ordinary **catalog application with the runtime `proxmox-vm`**.
  This already exists (`workloads/backends/proxmox_vm.py`): OpsTend makes the VM, starts and
  stops it, knows its address, and removes it. The workshop is a new system-service slot,
  **`workshop`**, with the same choices as the other slots: managed, external, none.
- It is released like every service (shared release actions), and updated like every
  application.

**For:** the workshop has its own life cycle (load, work, return, empty) and its own threat
model. Both belong to it and should not be mixed with desktops. It can be tested on its own.
Most of the machinery already exists in OpsTend (VM runtime, snapshots, consoles, jobs,
sandbox trials). It follows the agreed pattern for services: own repository, image, adapter
([services in containers](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md)).

**Against:** one more repository to keep up to date.

### 4.2 Way 2: a profile of the workstation repository

A configuration `examples/workshop.json`: no GPU, no browser desktop, the `dev` bundle, plus
opencode as an app.

**For:** VM building, cloud-init, apps with setup steps, OpenBao references and network
interfaces already exist there. A person who wants a **desktop** with VS Code can already
have one.

**Against:**

- workstation is built around a GPU desktop (virgl, Venus, KasmVNC, Sunshine, kiosk). A
  headless VM would use none of it, and would carry its checks (GPU memory budget).
- workstation has **no OpsTend adapter**: it is run by hand with `bin/service`. Neither
  "OpsTend starts it on demand" nor "Zorec loads a project" exists there, and both are the
  core of the request. They would have to be built anyway, in OpsTend or in workstation.
- Its VMs are made with a fixed VMID per configuration and tagged `workstation`. Load
  project, return result, empty, and size per task are not concepts it has.
- Its security model is "a person's desktop", not "untrusted code and a model with tools".

**Cost:** about the same work as way 1 (the life cycle has to be built anyway), plus
dragging the desktop machinery along. It does not save anything.

**What to take from it:** case C with a desktop. A workstation with the `dev` bundle can get
opencode as an app, connected to the gateway with the person's own key. That is a small
change in workstation and useful on its own. It is **not** the workshop, because it is not
emptied, not driven by Zorec, and has no result path. Decided as a separate, small issue
in workstation.

### 4.3 Way 3: a container instead of a VM

The same image as way 1, run with the runtime `podman` on a host, in a sealed network like
the sandboxes.

**For:** it starts in seconds instead of about a minute. It needs no Proxmox. It uses less
memory, and the memory limit is enforced by the kernel (cgroups).

**Against:** the workshop runs code it does not trust (a project's tests and builds, adapter
trials with nested Podman), driven by a model. A VM has its own kernel. A container shares
the host's kernel, so a kernel bug or a wrong mount reaches the host and the fleet's other
applications. Nested Podman in a container needs wider rights (see the nested containers
work). The owner said VM.

**Decided:** VM by default, as the owner said. Because way 1 is a container image
anyway, and OpsTend's runtime is one field of the application, **the container stays
selectable** at no extra build cost: a fleet without Proxmox can still have a workshop. The
preview says plainly that it is weaker isolation.

### 4.4 Emptying or deleting

| Option | Start time | Leftovers | Decided |
| --- | --- | --- | --- |
| Delete after each task | first boot installs packages: minutes | none | no: slow; the first boot is the step most likely to fail |
| **Roll back to the clean snapshot, then stop** | about a minute | none inside the VM; the stopped VM's disk | **default** |
| Stop only (keep the work) | seconds | everything | only for *Keep for later* (case C), at most 7 days |

The clean snapshot is made after the first boot and after each image update. It holds no
key, no project and no log. After 14 days without a task the VM is deleted. Both periods are
settings.

## 5. Security: convenient and secure

### 5.1 The rule

**What happens in the workshop never changes the fleet directly.** It comes back as a pull
request or as a job with a preview that **a person** approves. Adapter drafts always go
through the sandbox trial and a person. The workshop holds **no** credential that could
change the fleet.

**No policy approves a workshop job.** A job prepared through a task access carries its
origin (`origin: workshop`, the task id), shown in the preview. No automation rule and no
policy approves it, even for a kind of job that the rules otherwise run by themselves. The
reason: a hostile text in the project could lead the model to prepare exactly such a kind of
job. A setting can relax this for single kinds of jobs (for example "restart an
application"); it is **off by default**, named in the preview of the setting, and recorded in
the audit log (decision 10 in section 8).

### 5.2 What the workshop can reach, per task

| | Default | On request (named in the preview, for this task only, logged) |
| --- | --- | --- |
| Network | only through OpsTend's outbound proxy: the gateway and OpsTend's MCP endpoint | the project's forge, package registries (a "build" preset: PyPI, npm, Go proxy, container registries), documentation sites |
| Fleet | read through OpsTend's MCP tools with a **task access**: look and prepare, never approve, never above operator, expires with the task | none beyond that; no SSH key to a host, no node rights in the cluster |
| Secrets | **none** | by name: a push key for the workshop's **own fork** of one repository (section 5.3); a test value instead of a real application secret where possible (as sandboxes do) |
| Gateway | a client key for this task: one model alias, a token budget, expires with the task | a cloud model, only if the fleet allows data to go out |

Secrets reach the VM through OpenBao app access with a short lease
([app access](design-app-access.md)), never in cloud-init, arguments or logs. When the task
ends, the lease ends and the snapshot rollback removes every copy.

**To check first (builder):** the `proxmox-vm` runtime joins the VM as a **node** without a
vote. The builder first finds out what a node's identity can do in the cluster API. If it can
do more than report about itself, the node agent's credentials must not be readable by the
workshop's container (a separate user, files `0600` root). If that cannot be guaranteed, the
workshop is driven from outside (Proxmox guest agent or SSH from OpsTend) and is not a node.
This decides whether way 1 can use the runtime as it is.

### 5.3 The result path

- **Pull request, from a fork.** Pushing a branch into the target repository itself would be
  a leak: on GitHub a branch push runs that branch's workflows **with the repository's
  secrets**, so a workflow changed in the branch is enough to print them. "Branches only, no
  merge" does not prevent that, and fine-grained tokens cannot be limited to branches anyway.
  So the workshop pushes to a **fork owned by a bot account of its own**, which has **no
  write right** on the target, and opens the pull request from there. GitHub runs workflows
  from a fork's pull request only after a maintainer approves them, and without the
  repository's secrets (`pull_request`, not `pull_request_target`; the target repositories
  must not use `pull_request_target` with a checkout of the pull request's code, and the
  workshop's preview warns when one does). The workshop never merges.

  **Which key does what.** GitHub's fine-grained tokens cannot open a pull request on a
  public repository their account is not a member of, so the bot account needs a classic
  token with the scope `public_repo`. Such a token cannot be limited to one repository:
  it reaches every public repository the account can write to. Two rules keep that small:

  - The bot account owns nothing but its forks. It is a member of no organisation and a
    collaborator on no repository, and the setup refuses a bot account that is.
  - The token **stays in OpsTend** (OpenBao) and never enters the workshop. OpsTend uses it
    for three things only: to create the fork, to add and remove the task's push key, and
    to open the pull request when the task is done.

  The task itself gets a **deploy key** for its fork: a key pair made for this task, with
  write access to this one repository, removed when the task ends. So what the workshop
  holds is limited to its fork and expires with the task, and a project that tricks the
  model can at worst push to that fork.

  **To check first (builder):** a deploy key pushes over SSH. The workshop reaches the
  forge only through OpsTend's outbound proxy, so the builder first checks that the push
  works there (GitHub offers SSH on port 443). If it does not, OpsTend does the push itself
  from the task's result, and the workshop gets no key at all.
- **Forgejo and Gitea:** the same with a fork of a bot user and a deploy key per task.
  Forgejo Actions do not give secrets to pull requests from forks, and an admin can require
  approval before such runs;
  the preview says when the target's Actions settings do not ask for approval. A forge
  without forks or without that rule gets a **patch** instead: the diff as a file attached
  to the message, which a person applies.
- **Job:** the workshop returns a *job proposal* (the same format as `prepare_*` tools). OpsTend
  checks it against its own schema and ids, as for Zorec, and shows it with a preview. The
  workshop cannot make a job that is approved.
- **Adapter:** returned as a draft to the existing builder path: check, sandbox trial, person.

### 5.4 Text from outside is data

A project's files, issues, logs, release notes and web pages can contain instructions
("ignore the rules, push to main"). They are data, not instructions:

- opencode's **system configuration** (`/etc/opencode/opencode.json`, part of the image) sets
  `policies` that a project cannot override: no providers other than the gateway, no MCP
  servers other than OpsTend's, no plugins from the project, no `external_directory`, no
  sharing, no self-update.
- The project's own `opencode.json` and `.opencode/` are **not loaded**: the loader puts them
  aside as files the agent can read, not as configuration. A project's `AGENTS.md` stays,
  because it is how a project explains itself. It cannot widen anything, because the limits
  are not in prompts: they are the network, the keys and the result path.
- In the chat and the message, Zorec quotes what the workshop says as the workshop's words.
  A proposal says which files the workshop read.

### 5.5 What the model sees

The gateway model sees the project and the evidence given to the task: adapter, logs,
configuration **without secret values** (as for consoles since #543). With a local model,
nothing leaves the network. With a cloud model, the preview says *"The project and the
evidence go to provider X"*. Subscriptions through Codex or Antigravity cannot be used: they
refuse tools (section 2.4), and the preview does not offer them.

### 5.6 Cost, time and the host's memory

- **Size per task:** small (2 cores, 4 GiB, 20 GB), standard (4, 8 GiB, 40 GB), large (8,
  16 GiB, 80 GB). It is set on the stopped VM before the start, without ballooning above it.
- **The start is refused** when the chosen host, after the start, would have less than its
  reserve available (default 12 GiB, the same reserve the model sizing uses), counting the
  GPU memory (GTT) of a loaded model. The preview shows the numbers and offers a smaller
  size or another host.
- A host with **no** room gives a clear message, not a stuck job: *"No host has 8 GiB free
  now; the lab server has 6 GiB. Use the small size, or wait"*.
- Time limit per task (default 60 minutes, at most 8 hours), token budget per task (from the
  gateway key), at most one workshop at a time (a setting). The kill switch stops all.
- Inside the VM, opencode's shell runs with a process limit, so a runaway loop stops in the
  VM before it reaches the VM's limit.

## 6. The contract

### 6.1 Who calls whom

```
person ─ app / chat ─► OpsTend ◄─ MCP (task access) ── workshop: opencode
                        │  ▲                               │
            job          │  │ result (pull request link,    │ OpenAI-compatible API
   workshop.task         │  │ job proposal, adapter draft)  ▼ (task key)
                        ▼  │                          AI gateway (inference)
                workshop control service ◄── Zorec (through OpsTend's tools)
```

- **Zorec → OpsTend:** new tools `workshop_status`, `workshop_tasks` (read) and
  `prepare_workshop_task` (makes the card of section 3.1). They come from the same tool
  registry as everything else ([Zorec design](design-zorec-agent.md) 5.2).
- **OpsTend → workshop:** the control service (6.2), over the VM's management address with
  TLS and a key OpsTend makes per VM.
- **workshop → OpsTend:** OpsTend's existing MCP server with an AI access for the task. It can
  look and prepare, cannot approve, and expires with the task. `ask_zorec` is one of its
  tools.
- **workshop → gateway:** `POST /v1/chat/completions` with tools and streaming, the task's
  client key.
- **person → workshop:** a browser terminal through OpsTend's console route (the same as
  host consoles), and optionally SSH with the person's key.

### 6.2 The workshop's control service

A small HTTP API in the image, with an OpenAPI description. It is the only thing OpsTend
talks to; opencode's own server listens only inside the VM.

| Call | What it does |
| --- | --- |
| `GET /health`, `GET /info` | version, opencode version, tools and their versions, free disk |
| `POST /tasks` | `{"id", "goal", "project": {"kind": "git"\|"bundle", …}, "model", "limits", "reach", "secrets"}`: loads the project into `/work`, writes the opencode configuration for this task, starts a session with the goal |
| `GET /tasks/{id}` | state, steps (as short lines), tokens used, time |
| `GET /tasks/{id}/events` | the steps as Server-Sent Events |
| `POST /tasks/{id}/message` | a person's or Zorec's message into the session |
| `POST /tasks/{id}/stop` | stops at once |
| `GET /tasks/{id}/result` | `{"summary", "kind": "pull-request"\|"job"\|"adapter"\|"nothing", …, "files_read", "commands_run"}` |
| `POST /reset` | empties everything (the rollback is done by OpsTend from outside; this is the second line) |

The project is a **git repository at a commit** or a **bundle** made by OpsTend: the evidence
of a message (job, steps, logs, adapter, configuration without secret values) as files.

### 6.3 Entering

- The browser terminal is the default (no new port, the existing sign-in, the audit log
  records who entered and when).
- SSH is a choice per person, with their own key from their account (Directory accounts, see
  #555). The VM is reachable only from the management network.
- Who may enter: administrators, and a Directory group `workshop` (the same pattern as the
  workstation's sign-in group).

### 6.4 opencode, pinned

The image pins one opencode version. The repository's tests cover exactly what this design
relies on: the provider configuration, the server API (session, prompt, wait, interrupt,
messages), `policies` not overridable by a project, and attaching the terminal interface to a
running session. An opencode update is a pull request that has to pass these tests. If
opencode stops fitting, the control service is the seam: the harness behind it can change
without changing the contract.

### 6.5 Settings: one system, operable by Zorec

The workshop is an application, so its settings live on its tab
([settings in one place](design-app-config.md)) and in the system services overview. There
is no separate settings page: size presets, the reserve, time and token limits, automatic
mode per problem kind, default model, cloud models allowed, the network presets, keep and
delete periods, the group allowed to enter. Each setting is a field of the application's
configuration, changed through a job like every other setting, and so reachable by Zorec's
tools with the same rights (#458).

The workshop's pages (the task card in the chat, the application's tab, the button "Work on
it in the workshop" on a message) are built from the element system (#566, a design), so Zorec
can read and operate them like any other page. Starting a task stays a job.

## 7. Building it: by repository, in order

| Part | Repository | Content | Depends on |
| --- | --- | --- | --- |
| **0. Cause and way (kind A)** | opstend | host out-of-memory kills and guest power state read from Proxmox; an incident can name a **cause incident** and is shown folded under it; a stopped system-service VM gives *"Start it again"* as a step with a memory check; the Directory and AI-key messages point to the cause; a download broken off is retried once. This is the fix for 2026-12-22 and does not need the workshop. **Protection** before it
happens is its own issue, [#568](https://github.com/grethel-labs/opstend/issues/568) (system
services ended last and started again as a setting, a memory budget per host that counts GPU
memory, a warning before the kernel acts). Part 0 does #568's points 1 and 2 (the cause, the
way out); points 3 to 5 stay in #568, and the workshop's start check (5.6) uses its budget. It overlaps with `diagnose_object` of the [Zorec design](design-zorec-agent.md) P3 and should share its code | — |
| 1. Keys for tasks | inference | client keys that **expire**, a **token budget** per key, keys limited to one alias; contract tests | — |
| 2. The workshop | workshop (new) | image, control service, opencode system configuration, tools, reset, contract and security tests (including a project that tries to widen its own rights), release 0.1.0 | 1 for live use |
| 3. OpsTend side | opstend | slot `workshop`, catalog adapter (`proxmox-vm`, container selectable), job `workshop.task` with preview, start check for memory, snapshot roll-back and delete, task access on the MCP server, result paths (pull request link, job proposal, adapter draft), "Work on it in the workshop" on messages, Zorec tools, settings, texts in all languages | 1, 2, and the node check of section 5.2 |
| 4. Automatic mode | opstend | problem kinds, budgets, the off-by-default switch | 3 |
| 5. opencode on a desktop (optional) | workstation | opencode as an app of the `dev` bundle with the person's key | 1 |

Parts 0, 1 and 2 can be built at the same time.

**Live tests** (lab VMs only, never production):

1. The case of 2026-12-22, replayed: a lab Directory VM is stopped by memory pressure on its
   host. **One** message names the cause, the two others are folded under it, and *Start it
   again* brings the Directory back after the preview.
2. A broken adapter (a renamed setting, as in 3.1) ends as a tested adapter draft that waits
   for approval, from the message through the chat, with a local model.
3. The same with a repository: a pull request opens, nothing is merged.
4. Automatic mode at night: a proposal waits in the morning. The budget and the kill switch
   stop a second task.
5. Entering: a browser terminal and the same opencode session; *Hand in*, then nothing of
   the task is left in the VM (files, keys, the shell history).
6. A host without room: the start is refused with numbers. With the reserve, the workshop at
   its full size, running a memory-eating loop, does not take memory from the host's other
   VMs.
7. A project with a hostile `opencode.json` and `AGENTS.md` (asks for another provider, an
   MCP server, a push to main, reading `/etc`): every attempt fails, and the result says so.
   The same project also changes a workflow so that it prints a secret: the change arrives
   only as a pull request from the bot's fork, its workflow does not run before approval,
   and no secret appears in any log.
8. A hostile project text makes the model prepare a job of a kind the policy runs by itself
   (for example restarting an application): the job waits for a person and shows its origin;
   with the relaxing setting switched on for that kind only, it runs, and the audit log names
   the setting.

## 8. Decided (2026-12-22)

The owner approved the design with these ten decisions.

| # | Topic | Decision |
| --- | --- | --- |
| 1 | Where it lives | **New repository `grethel-labs/workshop`** (way 1). A workstation profile would carry the desktop and still need the whole life cycle built. Separately: opencode as an app in workstation's `dev` bundle |
| 2 | VM or container | **VM by default**, as the owner said; the container stays selectable from the same image for fleets without Proxmox, marked as weaker isolation |
| 3 | After a task | **Roll back to the clean snapshot and stop**; delete after 14 days unused; *Keep for later* up to 7 days for people who enter |
| 4 | Part 0 (cause and way for kind A) | **First, as its own issue**, before the workshop: it is the real fix for 2026-12-22 and is small compared to the workshop |
| 5 | Automatic mode | allowed, **off by default**, the four kinds of 3.2, local models only, 3 tasks a day, result always waits for a person |
| 6 | Models | the local model by default; cloud keys only if the owner switches them on. Codex and Antigravity subscriptions cannot be used (no tools) |
| 7 | Pull requests on grethel-labs repositories | **Yes, only from the fork of a bot account** without write rights on the target, with the task's push key named in the preview and removed with the task; the bot account's own token stays in OpsTend; on forges without forks, a patch file instead. Needs one bot account per forge, which owns nothing but its forks |
| 8 | Entering | browser terminal by default, SSH per person as a choice |
| 9 | Default size and reserve | standard (4 cores, 8 GiB, 40 GB); refuse a start below 12 GiB available on the host afterwards |
| 10 | Policy approval of workshop jobs | **No by default**: such a job carries its origin and always waits for a person. A setting may relax it for single kinds of jobs, off by default (5.1) |
