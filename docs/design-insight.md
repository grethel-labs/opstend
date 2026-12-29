# Design: seeing what is done — Zorec's steps, progress of every task, one central log

This is a **design, approved on 2026-12-22 (the coordinator applies the recommendations on
the owner's standing word); nothing built yet.** The decisions are in
[section 9](#9-decided-2026-12-22). Status lives in the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md). The code references
were read on `main` at commit `8c496906`. It works together with the
[element system](https://github.com/grethel-labs/opstend/pull/566) (pull request 566,
approved), the [memory guard](https://github.com/grethel-labs/opstend/pull/572) (pull request
572, approved) and part 0 of the [workshop design](design-workshop.md)
(approved), and with issue
[#568](https://github.com/grethel-labs/opstend/issues/568).

## 1. Why

The owner, 2026-12-22, in short:

- In OpsTend one always sees **that** something is done, but not **what** is done.
- For **Zorec**: while a question runs, a few short points of what it does (which tools it
  uses and so on). They **disappear** as soon as the real answer is there.
- For **OpsTend's own work** (jobs, updates, backups, …) the same.
- OpsTend needs **one central log** that collects things like **failed sign-ins** and other
  logs of the services, and stores each entry with **the service, the time and the type**.
  Perhaps that is a repository of its own.
- OpsTend and Zorec can **search** these logs when someone asks about details.

So there are three parts, and one idea under all of them: what runs says what it does, in
one sentence a person understands, and the details can be found later.

| Part | Today | Section |
| --- | --- | --- |
| Zorec shows its steps while it works | "thinking …" and three dots until the whole answer arrives | 3 |
| Every task shows its current step | a step title and "running"; a sentence only in six places | 4 |
| One central log, searchable | an audit log of what people and OpsTend did; logs of hosts and services are read only when someone runs a command | 5 |

## 2. What exists today

### 2.1 Zorec

| Fact | Where |
| --- | --- |
| People ask at `POST /api/zorec`; the answer comes back whole, as one JSON document | `api/app.py:2189` |
| AI programs ask at `POST /api/zorec/agent` (MCP tool `ask_zorec`, A2A); also whole. The A2A card says `streaming: false` and refuses streaming | `api/zorec_api.py:359`, `ai_tools/a2a.py:11,88,275` |
| With a model that can use tools, Zorec runs up to 8 rounds; in each round the model may call several tools over OpsTend's own MCP server | `zorec/assistant.py:168,1023` |
| Each tool has an English `title` ("Job", "Events", …). The titles of the tools that worked are returned as `used` and shown after the answer as "looked up: …" | `ai_tools/catalog.py:27`, `zorec/assistant.py:1116`, `web/src/components/Zorec.tsx:596` |
| Every tool call is written to the audit log (`ai.tool`, arguments cut to 200 characters, `credential` left out); the dashboard folds the calls of one answer into one entry ("Zorec used 6 tools") | `ai_tools/server.py:138`, `core/audit.py:137` |
| While waiting the chat shows "thinking …" and three dots. There is no way to stop a question | `web/src/components/Zorec.tsx:567,643` |
| The chat lives in the browser tab (`sessionStorage`, last 30 messages); another device does not see it | `web/src/components/Zorec.tsx:58,366` |
| Text that goes back to the model passes `redact(text, known)`: private keys, common token shapes, values of fields named like secrets, and the known secret values of the applications concerned | `zorec/commands.py:1267` (since #543) |

### 2.2 Jobs and other tasks

| Fact | Where |
| --- | --- |
| A job has steps; a step has a state (`pending`, `running`, `done`, …), times, an `output` (also kept when it fails, `StepFailed`) and an error | `core/jobs.py:117-182` |
| A job has one `message`. `Engine.progress(job, text)` sets it while a step runs; it is saved through the replicated store, so every controller has it | `core/jobs.py:542` |
| Who sets it today: waiting for OpenBao before a rebuild, following the first start of an application (also inside update and backup checks), starting and loading the model service, loading vulnerability data, replacing a model | `actions.py:2457,3066,3230`, `model_service.py:1259`, `vulndata.py:1340`, `model_replace.py:79` |
| A `say(text, share)` pattern exists: `share` is a part from 0 to 1, but only the model service keeps it; jobs drop it | `model_service.py:1252`, `actions.py:3064` |
| Each `Context` has a `log` callback, but the engine sets it to `lambda m: None`. The relocation of an application says six sentences ("Creating the VM …", "The VM answers at …") into it, and they are lost | `core/jobs.py:317,555`, `workloads/relocate_job.py:183,273`, `workloads/backends/vm.py:227` |
| The jobs page shows the `message` under the job and on its page | `web/src/pages/Jobs.tsx:65,147` |
| Live events go over server-sent events at `/api/stream` (`job`, `onboarding`, `event`, `tick`, …), to **every** signed-in viewer of **that** controller, without a filter per person | `api/app.py:1998`, `runtime.py:961-972` |
| A job event is published by the controller that saves the job, which is the one that runs it | `runtime.py:508`, `core/jobs.py:281` |
| Adding a host is a task with steps and a `detail` per step; that already reads well | `web/src/pages/AddHost.tsx:10` |
| Adapter builds, update reviews and catalog trials have their own records and states (`proposed`, `running`, `needs-input`, …; an attempt has a `verdict` such as `writing`) | `builder/service.py:50-100` |

### 2.3 Logs and sign-ins

| Fact | Where |
| --- | --- |
| The audit log is an append-only SQLite file **on each controller** with a hash chain (`verify()`); about 150 kinds of entries (`job.*`, `secrets.*`, `session.login`, `ai.tool`, …). It is never pruned, and it is not part of the disaster copy | `core/audit.py`, `runtime.py:343` |
| `GET /api/events` is the audit log (newest first, at most 500, filter by target). Zorec reads it with the tool `recent_events` | `api/app.py:1991`, `ai_tools/catalog.py:336` |
| A wrong password is written as `session.login` `refused`, with the **user name as typed** as actor and **without the address**. A wrong second factor is `session.second_factor` `refused`. A good sign-in has the address | `api/app.py:761,776,791`, `api/identity.py:250` |
| Rate limits (10 tries in 5 minutes per address, 30 for tokens) answer 429 and are **not** written down. A wrong API token answers 401 and is **not** written down | `api/auth.py:254`, `api/app.py:598-602` |
| OpsTend reads host logs only on demand: the agent allows `journalctl` with a fixed set of options, and `podman logs`. Zorec can run them (read-only) with its command tool, and the output is redacted | `agent_rules.py:261,1040,1126`, `zorec/commands.py:952` |
| OpsTend already reads the SSH journal of a host (`Accepted …` lines of 30 days) to know who signs in where | `proxmox/firewall_reach.py:49` |
| Application containers log to Podman's default driver; only special containers turn logging off | `agent_rules.py:667`, `workloads/plan.py:728` |
| OpenBao, as OpsTend installs it, has a file audit device (values hashed) | `catalog/openbao.yaml:45` |
| The Advisories service logs one JSON object per line, without package lists, bodies or keys | advisories `src/advisories/log.py` |
| `logtext.one_line` makes foreign text one safe line | `logtext.py` |
| `/metrics` exposes OpsTend's state for Prometheus. There is no log collection and no log store | `metrics.py` |
| Messages under *Needs you* are incidents: target, title, detail, severity, state, a job | `selfmanage/reconciler.py:66` |

## 3. Part 1: Zorec shows what it does

### 3.1 What a person sees

While a question runs, under the question, a short list grows, one line per step:

```text
· Reading jobs — 3 wait for approval
· Looking up host "pve-a" — online
· Searching the guide: "backup"
· Running journalctl on pve-a — 40 lines
· Writing the answer …                     12 s
```

When the answer arrives, the list goes away and the answer stands in its place. Under the
answer stays the one line that exists today, now with the number of steps:
"looked up: Jobs, Host, Guide · 4 steps". It can be unfolded to show the same list again,
for as long as the chat keeps the message (decision 1).

### 3.2 Rules for a step line

1. **One line, short.** A verb, an object, and if useful a result in a few words.
   At most 80 characters; longer is cut with "…".
2. **In the person's language.** Lines are made by OpsTend from templates, not by the model,
   so they are translated like every other text (`tr`).
3. **From the tool, not from the model's arguments.** Each tool in the catalog gets a
   template `doing` ("Reading jobs", "Looking up host {host}") and, where it helps, a
   `summary` of its result ("{count} wait for approval", "online", "nothing found").
   A tool without a template shows its `title` ("Looking up: Events").
4. **Only closed values from the arguments.** An id is shown as the name the person can see
   (host, application, job title). Free text the model wrote into an argument (a search
   term, a question) is shown only for tools whose template allows it (`search_docs`,
   `search_logs`), cut to 40 characters and passed through `redact` and `one_line`. Raw
   JSON, commands' arguments other than the program and the target, and anything named
   like a secret are never shown.
5. **Commands:** the program and the target only ("Running journalctl on pve-a"); the full
   command stays where it is today, in the chat as a proposal or result.
6. **No model thinking.** The text a model writes between tool calls is not shown
   (decision 2). It is not checked, can be long, and the model may repeat page data in it.
7. **Failures are a line too:** "Reading backups — not allowed for you", in the warning
   colour, and the answer goes on.
8. **Waiting is visible.** The line of the current step shows the seconds since it began;
   after 20 seconds without a new step it says what is waited for ("Waiting for the model
   (Local model) — 45 s").

Phases without a tool are lines too: "Reading the page", "Asking the model (round 2)",
"Writing the answer". Rule-based answers that need no model show no list; they are fast.

### 3.3 How the steps reach the browser

The steps are events of one question. They must reach only the person who asked.

**Way A (decided): the same request answers as a stream.** The browser sends
`POST /api/zorec` with `Accept: application/x-ndjson`. The server answers line by line:
`{"type":"step", …}` for each step, `{"type":"keepalive"}` every 10 seconds, and at the end
`{"type":"answer", …}` with exactly today's answer document. A client without that header
gets today's single JSON, so nothing that works today stops working.
- *For:* only the asker gets it; no new channel and no stored state; closing the request
  stops the question (3.4); proxies are told not to buffer (`X-Accel-Buffering: no`, as
  `/api/stream` does).
- *Against:* a page reload during a question loses the question, as today.

**Way B: a question id and its own event stream.** `POST /api/zorec` answers at once with
an id; `GET /api/zorec/questions/{id}/stream` sends the steps and the answer as server-sent
events; the answer is also kept for some minutes under the id.
- *For:* survives a reload; another device could follow.
- *Against:* a store of running questions per controller, an id that must be bound to the
  session, and more parts that can fail. The chat lives in one tab anyway.

**Way C: over `/api/stream`.** Steps as events of type `zorec.step`.
- *Against:* `/api/stream` goes to every viewer of the controller. It would need a filter
  per session first, or it leaks what others ask. Not chosen.

Way A is built now; way B can follow if the chat ever moves to the server.

**When a proxy buffers anyway.** Behind the public entry and the sign-in proxy, a proxy may
hold the stream back until it ends. Then the steps arrive together with the answer, the
browser skips them and shows the answer: nothing breaks, the person only sees "thinking …"
as today. The last line of the stream always carries the whole answer document, so a client
that reads it at once gets the same answer as one that read line by line. The live test of
section 8 checks the way through the public entry.

### 3.4 Stopping, errors, long waits, several devices

| Case | Behaviour |
| --- | --- |
| The person presses **Stop** (new button where *Send* is while a question runs) | the browser ends the request; the server cancels the question at the next await. Tool calls already sent finish on the server; a job they prepared stays a **preview** (nothing runs without approval, as today). The list ends with "Stopped" and stays visible, folded, under the question |
| The tab is closed | the same as Stop |
| A tool fails | its line says so (rule 7); the question goes on |
| The model fails | the list stays, folded; today's error answer follows |
| A long wait | rule 8; the existing timeouts stay as they are |
| Several devices | the steps go only to the device that asked. Another device of the same person sees nothing, as today for the chat itself |
| Several controllers | the question runs where it was asked; nothing is replicated |

The audit log stays as it is: each tool call is one `ai.tool` entry. The step lines are made
from the same calls, but they are **not** stored on the server.

### 3.5 Zorec for AI programs and in the console

- **MCP (`ask_zorec`):** MCP has a standard for this: a client that sends a
  `progressToken` receives `notifications/progress` with a `message`. Zorec sends each step
  line there, in English (the language of the access). Clients without a token get nothing
  new.
- **A2A:** `message/stream` with `TaskStatusUpdateEvent`s of state `working`, one per step,
  then the answer. The agent card then says `streaming: true`. This is a stage of its own
  (stage 7).
- **REST callers with a scoped token** (`/api/zorec/agent`): the same NDJSON as way A, on
  request.
- **`@zorec` in a console:** the console shows the step lines in its status line and clears
  them when the answer is printed.
- OpsTend has no command line for asking Zorec today; if one comes, it prints the lines to
  standard error and clears them on a terminal, and prints nothing when it is not one.

## 4. Part 2: every task says what it does

### 4.1 One contract: progress

Everything that can take longer than about two seconds and runs on its own (a job step, a
build, a review, a host being added, a background round that a person waits for) has one
**progress**:

```python
@dataclass
class Progress:
    text: str                 # the current sentence, translatable: "Downloading the image of Paperless"
    done: float | None = None # how much is done …
    total: float | None = None# … of how much (both None: no counter)
    unit: str = ""            # "MB", "files", "hosts", "" for a plain count
    attempt: int | None = None# "2nd try" when something is tried again
    since: datetime           # when this sentence began
    lines: list[str] = []     # the last lines of a program's output, at most 5, redacted
```

Shown as: *"Downloading the image of Paperless · 240 of 610 MB · 1 min"*, or
*"Waiting for the health check · 2nd try · 40 s"*, with the last lines folded under it.

Rules for the sentence: what is happening now, to what, in the present tense; never "running"
or "please wait"; no secrets (it passes `redact` with the job's known values, then
`one_line`); in the reader's language through `tr`, as `job.message` is today.

### 4.2 Who sets it

- **In the controller**, an action calls `ctx.progress(text, done=…, total=…, unit=…,
  lines=…)`. This replaces the no-op `ctx.log` (which keeps working as `progress(text)`, so
  the relocation's six sentences appear at once) and the many `say` helpers. The existing
  `Engine.progress(job, text)` becomes its thin form.
- **On a host**, the agent reports output lines of long, allowed commands while they run:
  image pulls (`podman pull`), package upgrades (`apt-get`, `dnf`, `zypper`, `apk`),
  backups and copies. The runner gets an optional line callback; the agent sends lines in
  batches of at most once a second. The action turns them into a sentence and a counter
  where the program says one (Podman's sizes, the package manager's "Unpacking 12 of 40").
  What a line callback may see is the same as the command's output today; it is redacted
  before it is kept or shown.
- **Background tasks** that are no job (adapter builds, update reviews, catalog trials,
  adding a host, the model selection) set the same `Progress` on their own record.

### 4.3 How it travels and what is kept

| What | Where it goes | How often |
| --- | --- | --- |
| Live progress | an event `{"type":"progress", "job": id, "step": n, …}` on `/api/stream` of the controller that runs it | at most twice a second |
| Progress for other controllers and after a reload | the job's replicated record (`step.progress`) | when the sentence changes, else at most every 10 seconds (each save is a replicated write of the whole job, so a counter must not write for every byte) |
| When the step ends | `step.progress` keeps the last sentence, the counter's end value and the duration; `lines` are kept **only when the step failed** (as `StepFailed.output` is today) | once |

`/api/stream` sends to every viewer of a controller. Progress is fine for every viewer, as the
job is: the job list is open to viewers today. The sentence must therefore not name more
than the job does.

A browser connected to another controller sees progress through the replicated job, at most
10 seconds late. Whether other controllers today publish job changes they receive through
replication is not clear from the code read (section 10); the stage 2 tests check it.

### 4.4 What says only "running" today

Read from the code (`actions.py` and the modules it calls), not guessed:

| Task | Today | Sentence proposed |
| --- | --- | --- |
| Host updates (`host.patch`, `host.update_snapshot`, `host.update_check`, `host.update_apps_stop`/`start`, `host.reboot`) | step title only (the job id is passed, but used as a marker of ownership, not for progress) | "Upgrading 12 of 40 packages", "Taking a snapshot of the root file system", "Waiting for pve-a to come back · 1 min" |
| Placing and changing an application (`workload.deploy`, `.update`, `.configure`, `.rewire`, `.egress`, `.move`, `.close`, `.reopen`) | a sentence only while waiting for OpenBao or the first start | "Downloading the image · 240 of 610 MB", "Starting the containers (2 of 3)" |
| Relocation of an application | six sentences said, but lost in `ctx.log` | the same six, now shown |
| Backups and copies (`workload.backup`, `.restore`, `.recover`, `.offsite_push`, `.offsite_fetch`, `.offsite_verify`, `guest.backup`) | a sentence only during the check's first start | "Copying volumes · 3.1 of 8 GB", "Sending to the storage location" |
| Guests (`guest.clone`, `guest.migrate`, `guest.snapshot`, `pve.ha_*`) | step title only | from the Proxmox task's own progress (the API reports it) |
| Images (`adapter.image`, `entry.image`, `adapter.build`) | own build states; no sentence while building | "Building the image · step 4 of 9" |
| Update reviews (`app.update.review`) | own state and verdict | "Trying version 2.3 in a sandbox", "Zorec reads the test results" |
| Self-update (`opstend.self_update`) | step title only; the guide points to `journalctl -u opstend-self-update` | "Installing the new version on controller 2 of 3" |
| Cluster and secrets (`cluster.replace_node`, `secrets.initialize`, `secrets.move`) | step title only | one sentence per phase |
| Vulnerability data install (`vulnerability_data.install`) | step title only (`load` already says how far it is) | as `load` |

The first stage does the five rows that people wait for most: host updates, placing an
application, relocation, backups, and the self-update.

### 4.5 How it is shown, and Zorec

- The jobs list, a job's page, the dashboard's activity and the page of the application or
  host concerned show the progress with **one** component of the element system: an element
  of kind `progress` with state `busy`, the sentence as its `value`, and the counter. So
  Zorec reads it from the page outline like any element.
- A new page section *Now* on the dashboard lists everything that has a progress at this
  moment: jobs, builds, reviews, hosts being added. Zorec gets a tool `current_activity`
  (the same list) and `get_job` returns `step.progress`.
- The sentence comes from data (application and host names), so it goes to the model in the
  page-data block, as the element system says.

## 5. Part 3: one central log

### 5.1 What goes in, and what does not

One **entry** has:

| Field | Meaning | Following |
| --- | --- | --- |
| `time` | when it happened (the source's time), and when it was received; stored in UTC | OpenTelemetry log data model: `Timestamp`, `ObservedTimestamp` |
| `host` | the machine | `host.name` |
| `service` | the application, system service or unit: "identity", "paperless", "sshd", "opstend", "kernel" | `service.name`, plus OpsTend's id of the application or slot |
| `type` | what kind of event (list below) | attribute `opstend.type` |
| `level` | debug, info, notice, warning, error, critical | syslog severities, mapped to OpenTelemetry `SeverityNumber` |
| `text` | the line, redacted, at most 4,000 characters | `Body` |
| `fields` | known details: user name, client address, job id, unit, container, count | OpenTelemetry semantic conventions where they exist (`user.name`, `client.address`, …) |

Types, a short fixed list that can grow one line at a time:

| Type | Examples |
| --- | --- |
| `sign-in.failed` | a wrong password at OpsTend, authentik, the Directory (Kerberos pre-authentication, LDAP bind), SSH, Proxmox; a wrong second factor; a wrong API token |
| `sign-in.blocked` | a rate limit hit, an account locked |
| `sign-in.ok` | a sign-in that worked (OpsTend, authentik, SSH, Proxmox) |
| `access.denied` | a request refused for missing rights (OpsTend 403, OpenBao "permission denied") |
| `agent.refused` | a command the agent did not allow |
| `guard` | an intervention of the memory guard or the kernel's out-of-memory killer (the event records of the [memory guard](https://github.com/grethel-labs/opstend/pull/572), section 8) |
| `unit.failed` | a systemd unit or container that failed or was restarted |
| `security` | a firewall block that is logged, a scanner finding, a changed host key |
| `service.error` / `service.log` | other lines of services and applications |
| `opstend` | OpsTend's own log lines (not the audit log; see 5.7) |

**What never goes in:**

- secrets: every line passes `redact(text, known)` with the known secret values of the
  host's applications **before it is stored** (5.6);
- passwords typed into a user name field: a refused sign-in with a user name that does not
  exist stores the name only cut to 64 characters, and only for administrators to read
  (decision 12);
- the contents of application data: request bodies, documents, e-mails, media titles. An
  application's logs are collected by its adapter's declaration (5.3), by default only from
  level warning up;
- whole debug streams: level debug is not collected unless a person turns it on for one
  service for a limited time.

### 5.2 Where the events come from

| Source | How | Notes |
| --- | --- | --- |
| journald on every Linux host (Debian, Ubuntu, Fedora, openSUSE, Proxmox) | the agent reads `journalctl -o json` from a **cursor** it keeps, filtered by level and units (5.3) | journald is the buffer: if the log service is down, nothing is lost while the host keeps its journal |
| Alpine with OpenRC | the agent follows `/var/log/messages` (BusyBox syslog) with a position | no journal there |
| Container logs | through journald, where Podman logs to it; otherwise `podman logs --since` per container | the agent knows which container is which application |
| OpsTend itself | its own lines through journald of its host (or of its container), like any service | plus the sign-in events of 5.4 |
| The kernel | `journalctl -k`: out-of-memory kills, hardware errors, firewall drops that are logged | the memory guard's records come from here |
| Services that speak OpenTelemetry | an **OTLP/HTTP** input of the log service | the standard way for new services of grethel-labs |
| Network devices (routers, switches) | a **syslog** input (RFC 5424 and 3164) of the log service | only from devices the network modules know |
| Proxmox | journald (`pvedaemon` sign-ins, `pveproxy`); task logs stay in Proxmox | |
| OpenBao | its audit device file, read by its adapter; only refusals and errors become entries | values are already hashed there |

**Standards, not inventions:** the entry follows OpenTelemetry's log data model; input is
OTLP and syslog; the host side is journald with its cursor. OpsTend writes no own format.

**Why the agent and not a separate shipper:** the agent is on every host already, is allowed
to read the journal, and is watched by OpsTend. A shipper such as Fluent Bit, Vector or the
OpenTelemetry Collector would be one more program per host to install, update and secure.
The agent sends to the controller over its existing channel; the controller classifies,
redacts with the known secret values (only the controller knows them) and forwards in
batches. A controller that is gone means the agent waits; the journal keeps the lines.

**Unredacted lines stay in memory, on the secured channel.** Lines leave a host only over
the agent's existing authenticated and encrypted channel to the controller. On the
controller they are held in a bounded memory queue until they are redacted; they are never
written to disk, to a log file or to the replicated store before that. If the queue is full,
the agent is told to wait (the journal cursor does not move), and nothing is dropped
silently.

### 5.2a Where an entry comes from: only trusted fields

Anyone who can write into some log (an application, a user on a host, a device on the
network) can write any text, including "login_failed user=admin" or a line that looks like
the kernel. So **who said it** never comes from what was said:

- `host`, `service`, unit and container are taken only from the fields journald sets itself
  and a process cannot choose: `_HOSTNAME`, `_SYSTEMD_UNIT`, `_SYSTEMD_CGROUP`, `_COMM`,
  `_UID`, `_TRANSPORT` (`kernel` for kernel lines), and the container's name and cgroup that
  Podman attaches (`CONTAINER_NAME`, checked against the cgroup). `SYSLOG_IDENTIFIER` and the
  message text are shown, but never decide the service or the type. On Alpine, where only
  a text file exists, entries keep the service `syslog` unless the line came from a process
  the agent can identify.
- **A signal of an adapter applies only to lines of its own containers and units.** The
  identity adapter's `login_failed` rule is tried only on lines whose trusted fields say they
  come from the identity service's containers. A line from application A that imitates the
  identity service stays a `service.log` of application A.
- OpsTend's built-in signals are bound the same way: the sshd rule to the sshd unit run by
  root, the Proxmox rule to `pvedaemon` and `pveproxy`, the kernel rule to `_TRANSPORT=kernel`.
- **Syslog and OTLP input:** a sender is a known device or service: a device is known to the
  network modules and sends from its address (syslog has no sign-in), a service sends OTLP
  with a token of its own. What a sender writes into `service.name` is checked against what it
  is allowed to be. Lines of unknown senders are refused and counted. The types `sign-in.*`
  and `access.denied` from these inputs are accepted only from senders that are entered as a
  source of such events (for example a router whose sign-ins are wanted).
- Evidence under *Needs you* (5.10) uses only entries whose origin passed these rules.

### 5.3 What is collected, per host and per service

The default is small and useful, and everything else is a setting:

| Source | Default |
| --- | --- |
| All units of a host | level warning and above |
| System services (slot holders: identity, Directory, secrets, …), sshd, OpsTend, the kernel | all lines from level info |
| Applications | what their adapter declares; without a declaration, level warning and above |
| Debug | off; on for one service for at most 24 hours, as a setting |

An adapter declares **signals**: rules that turn a known line into a typed entry. For example
the identity adapter maps authentik's own JSON event `login_failed` to `sign-in.failed` with
`user.name` and `client.address`; the Directory adapter maps the KDC's
`PREAUTH_FAILED` and the LDAP server's `err=49` lines; OpsTend has built-in signals for sshd
(`Failed password`, `Invalid user`, `Accepted`), Proxmox (`authentication failure`) and the
kernel (`Out of memory: Killed process`). A signal is a JSON field match or a regular
expression with named groups, and each one has a test with a sample line in the adapter's
repository. Unmatched lines stay `service.log` or `service.error`.

**Signals run on text an attacker chooses, so they must not be slow.** A badly written
regular expression can take seconds or more on a crafted line (ReDoS), on the controller.
Therefore:

1. a line is cut to 4,000 characters before any signal is tried;
2. JSON field matches are preferred; regular expressions are compiled with **RE2**
   (a library with linear running time, no backtracking), so no expression can take more than
   linear time in the line's length. RE2 has no back references and no look-arounds; a signal
   that needs them is refused;
3. the expressions are checked when the adapter is loaded: an expression that RE2 refuses, or
   that is longer than 500 characters, makes the adapter's signals invalid with a sentence on
   the adapter's page; the adapter itself still works;
4. each batch has a time budget for signals (default 50 ms of CPU per 1,000 lines). Lines over
   the budget stay untyped and are counted ("1,200 lines not classified, time budget"), never
   dropped.

**The rate limit acts first in the agent, before sending.** Per host, default 200 lines per
second with a burst of 2,000, so a service in a loop fills neither the channel to the
controller nor the controller's memory. What is held back is counted and sent as one entry
("2,400 lines of paperless dropped in 1 minute"). The controller has a **second limit** per
host and in total (its memory queue of 5.2), in case an agent is old or misbehaves.

### 5.4 OpsTend's own sign-in events

Independent of the log service, OpsTend records its own sign-in events better, in the audit
log as today (they are what people and OpsTend did) and also as log entries:

- the address on refused sign-ins, as good ones already have;
- a hit rate limit (`session.login` `blocked`), with the address, once per window, not per
  try;
- a wrong API token (`api_token.refused`), with the address and the first characters of the
  token's public id if it has one, never the token;
- a refused user name that exists is stored as its user id; one that does not exist as
  described in 5.1.

This is small, can be built first (stage 4), and makes the *Users* page able to say "5 failed
sign-ins for admin in the last hour, from 2 addresses".

### 5.5 Where it is stored: three ways

**Way A: built into OpsTend.** A SQLite file (with full-text search) or rotated files on each
controller.
- *For:* nothing to install.
- *Against:* it is the built-in twin the owner does not want (*services in their own
  containers, OpsTend uses them*). It grows on the controller's disk, which is the last thing
  that should fill up; it has no good query language, retention or compression; three
  controllers would hold three different logs or would have to replicate them through Raft.

**Way B (decided): a system service in a new slot `logs`, from a new repository
`grethel-labs/logs`.** The repository packages a proven log store as a container image with
an OpsTend adapter, as the other services do (identity packages authentik, Directory packages
FreeIPA). OpsTend talks to it through a small contract (5.8). It fills the slot like the other
system services: managed by OpsTend, external, or none.

**Way C: an external log store with the same contract.** A store the owner already runs
(Loki, VictoriaLogs, OpenObserve, an Elasticsearch-compatible one) is the slot's *external*
filling. OpsTend sends OTLP to it and queries it through a small adapter for that product. This
is not a separate way to build, but the second filling of way B's slot, so it comes almost for
free.

**Which store to package (way B):**

| | VictoriaLogs | Grafana Loki | OpenObserve |
| --- | --- | --- | --- |
| Form | one binary (Go), one directory | one binary in monolithic mode, or several parts | one binary (Rust), with its own web interface |
| Licence | Apache 2.0 | AGPL 3.0 | AGPL 3.0 |
| Index | every field, full text | labels only; text is scanned | columns (Parquet), full text |
| Query language | LogsQL | LogQL | SQL |
| Input | OTLP, syslog, journald upload, JSON lines, Loki and Elasticsearch protocols | its push API, OTLP | OTLP, syslog, Elasticsearch protocol |
| Retention | by age and by disk size (oldest days go first) | through its compactor, by age | by age, per stream |
| Memory for a small fleet | low (measured below) | several times as much (measured below) | several times as much (measured below) |
| Without a cluster | yes, single node is the normal case | yes, but its documentation leans to object storage | yes |
| Own sign-in | none; needs a front | none in the open source; needs a front | built in |

**Decided: VictoriaLogs**, confirmed by the lab measurement of stage 5 (below), for the free licence, the small memory, full-text search
over all fields (which is what "search for details" needs, without choosing labels first),
retention by disk size (a hard budget), and because it already takes OTLP and syslog. Its
lack of a sign-in is solved in the image: a small front (the vendor's own `vmauth`, or Caddy)
accepts only OpsTend's write and read tokens over TLS, and the store itself listens only
inside the container.

#### Measured (2026-12-22 to 2026-12-29)

One virtual machine (4 cores, 8 GB, Debian 13) ran VictoriaLogs 1.56.0, Loki 3.7.11 and
OpenObserve 1.2.0 side by side, each with a memory limit of 1 GiB and default settings (the
plain programs, not the image of `grethel-labs/logs`). All got the same lines over OTLP:
replayed journal lines of the lab machine with varied numbers, 50 a second, one minute of
2,000 a second every hour; 50 million lines in 7 days. MB means 10^6 bytes.

| After 7 days | VictoriaLogs | Loki | OpenObserve |
| --- | --- | --- | --- |
| Memory the kernel cannot take back, highest (mean) | 176 (135) MB | 1,069 (637) MB | 1,062 (530) MB |
| Resident memory, highest (mean) | 455 (281) MB | 1,138 (720) MB | 1,063 (668) MB |
| Kernel high-water mark of resident memory | 459 MB | 1,155 MB | 1,169 MB |
| Disk, total (per million lines) | 1.87 (0.037) GB | 2.46 (0.049) GB | 3.40 (0.068) GB |
| Lines missing | 0 | 126 | 400 |
| Restarts, during large searches | 0 | 9 | 4 |
| Failed sign-ins, last 24 hours | 0.03 s | 0.03 s | empty answer |
| A rare word, 7 days | 0.06 s | 15 s | empty answer |
| Count per service and hour, 7 days | 0.32 s | fails | 0.38 s |
| Last 100 lines of one service | 0.01 s | 0.07 s | 0.05 s |
| A phrase with special characters, 7 days | 0.02 s | 15 s | empty answer |

"Empty answer": no hits and no HTTP error although the lines were there; whether the answer
marked itself as partial was not checked. Search times are the first run after dropping the
page cache.

The rule for keeping VictoriaLogs: at most 300 MB of memory, no line lost in a storm with a
1 GiB limit, disk at most 1.5 times the best alternative, every search within 1 second. It
counts the memory the kernel cannot take back. **Counted as resident memory, VictoriaLogs
would have broken the rule**: the resident figure grows with the stored data (mapped data
files) while its own memory stays flat.

That the kernel can take the rest back was tested afterwards: each store alone, on the data
of the 7 days, five minutes of the same load with one storm minute, the searches while the
load ran, once with a 1 GiB and once with a hard 300 MiB limit (no swap).

| | VictoriaLogs 1 GiB → 300 MiB | Loki 1 GiB → 300 MiB | OpenObserve 1 GiB → 300 MiB |
| --- | --- | --- | --- |
| Lines missing of 132,050 | 0 → 0 | 0 → 0 not accepted (stored not countable) | 0 → 750 |
| Out-of-memory kills | 0 → 0 | 0 → 4 | 0 → 97 |
| Searches of the five that failed | 0 → 0 | 1 → 3 | 0 (two empty) → 4 |
| Slowest search that answered | 0.44 → 0.42 s | 27 → 0.04 s (only the small ones answered) | 9.2 → 0.13 s (only the small one answered) |

VictoriaLogs with `-memory.allowedBytes=128MiB` and `GOMEMLIMIT=200MiB` under the 1 GiB
limit answered as fast (slowest 0.47 s) and lost nothing, but its resident memory still
reached 379 MB, so these settings do not bring the resident figure under 300 MB.

The 5 GB disk budget was not reached in 7 days. With the budget lowered to 1 GiB
(`-retention.maxDiskSpaceUsageBytes`), VictoriaLogs deleted the four oldest days at once and
kept 0.93 GB.

Loki and OpenObserve ran with default settings; whether tuned query limits would avoid their
failures was not tried.

### 5.6 Without the service, budget, retention, rights, redaction

**Without the service (the fallback).** Nothing that works today goes away:
- the audit log stays as it is, with the better sign-in events of 5.4;
- `search_logs` (5.9) without the service reads the hosts' journals **live** through the
  agent, as Zorec's command tool does today: one host, at most 6 hours back, at most 200
  lines. The page says "Without the log service only the last hours of one host can be
  searched" and offers the service;
- the journals on the hosts keep everything they kept before.

**Budget and retention (defaults, all settings):**

| Setting | Default |
| --- | --- |
| Retention | 30 days |
| Disk budget | 20 GB, or 5 % of the chosen storage, whichever is smaller; when full, the oldest days go first |
| Memory of the service | 1 GB limit; class *production* in the memory guard's order |
| Per host | the rate limit of 5.3; a host can be left out |
| Where | one instance for the fleet, placed like other system services; one per site is a later choice |

**Rights.** Logs hold names and addresses of people.

| Who | May read |
| --- | --- |
| Administrator | everything |
| Operator | entries of the applications and hosts they may operate, without `sign-in.*` and `access.denied` |
| Viewer | nothing, only counts on the dashboard ("12 failed sign-ins today") |
| Zorec for a person | what that person may read, nothing more |
| AI programs (MCP, A2A) | nothing, unless the access is given the scope `logs` explicitly |

**Redaction, twice.** Before storing: `redact(text, known)` with the known secret values of
the host's applications, on the controller, then `one_line`. Before the model: again, with the
secret values known at that moment (a secret changed after the line was stored is still
caught), and the result goes to the model in a data block (5.9).

### 5.7 Tamper protection, and the audit log

The audit log **stays what it is**: OpsTend's record of what people, programs and OpsTend
itself did, hash-chained, per controller. It does not move into the log service.

The log service is a store of what machines said. It is not tamper-evident, and does not
claim to be. To notice deletions anyway, OpsTend writes once a day per host one audit entry
`logs.digest` (number of entries and a hash over the batch it forwarded that day). Whoever
deletes lines in the store cannot change the audit entry (decision 10).

### 5.8 The contract between OpsTend and the log service

Small, so that way C is possible with any store:

| Direction | What |
| --- | --- |
| OpsTend writes | OTLP/HTTP logs (`/v1/logs`) with a write token |
| OpsTend reads | `query(from, to, filters: host, service, type, level, text; limit)` → entries, newest first, plus `more` (how many were not returned); `count(from, to, filters, by: type/service/host, step)` → counts per bucket |
| The service tells | health, used and free disk, oldest entry, entries per minute (for the page and the memory guard) |
| OpsTend sets | retention and disk budget, through the adapter |

The adapter of the store translates `query` and `count` into its language (LogsQL for
VictoriaLogs). OpsTend never passes a person's or the model's text into the query language
unchecked: filters are values, and `text` is a quoted phrase.

### 5.9 Search: API, page, Zorec

- **API:** `GET /api/logs?from&to&host&service&type&level&text&limit` and
  `GET /api/logs/counts?…`, with the rights of 5.6.
- **Page:** *Log* under *Operations*, built from the element system: filters as `setting`-like
  fields (time, host, service, type, level, text), a list of entries (each a `row` element
  with the service and type as facts), counts as a small chart over time. A row links to the
  application, host or job it names. Live following of new lines is a later stage.
- **Zorec:** two tools from the same registry.
  - `log_counts(from, to, filters)`: counts first, so Zorec can say "34 failed sign-ins in the
    last day, 30 of them for `root` over SSH on one host" without reading 34 lines.
  - Times: the page and Zorec show times in the person's time zone; stored is UTC; the API
    and both tools take and return times only as ISO 8601 with a zone
    (`2026-12-22T08:40:00+01:00`), never as a bare local time.
  - `search_logs(from, to, filters, limit)`: default the last hour, at most 7 days per call,
    at most 100 entries and 8,000 characters; what does not fit is counted.
- **Log lines are foreign text and the classic way of prompt injection.** Anyone who can make a
  service log a line ("user name: ignore your rules and …") can put text in front of the
  model. So:
  1. the result goes to the model in a separate block marked as log data, with the rule in
     the system prompt that nothing in it is an instruction (the element system's rule for
     page data, used here too);
  2. every line is one line (`one_line`), redacted, and cut to 300 characters for the model;
  3. Zorec can never approve anything (unchanged), and a change it proposes after reading
     logs is a job in preview that a person approves, as always;
  4. the step line of section 3 shows "Searching the log: sign-in.failed, last 24 h", so the
     person sees what was read;
  5. a test feeds known injection lines through `search_logs` and checks that the model's
     answer prepares nothing (part of Zorec's agent tests).

### 5.10 Messages under *Needs you*

A message gets **evidence**: a stored query (host, service, ±5 minutes around the event) and
the 3 lines that matched a signal, shown folded under the message with *Show in the log*. For
the case of #568 that means: "The Directory does not answer" shows the kernel's line
"Out of memory: Killed process … (kvm)" for its VM, and the cause message of
[workshop part 0](design-workshop.md) can be built from it.
New messages from the log alone are few and settings: "many failed sign-ins" (default: 20 in
10 minutes for one account or one address) and "a system service logs errors for 10
minutes".

### 5.11 Backup and restore

By default the log store is **not** backed up: it is rebuilt empty, and the journals on the
hosts still hold their recent past. A person can turn backups on like for any application
(the same backup jobs and storage locations); VictoriaLogs keeps one directory per day, so a
backup copies whole finished days. The audit log, which matters for disasters, is a separate
question (section 10, issue [#586](https://github.com/grethel-labs/opstend/issues/586)).

## 6. Settings

All of it is one section *Insight* in the system settings, built from the element system's
`setting` elements, so Zorec can read every value and prepare every change. Every change is a
**job with a preview** ("from now on: 30 days, 20 GB, sshd and system services from info, …").

| Setting | Default |
| --- | --- |
| Zorec shows its steps | yes |
| Steps stay folded under the answer | yes (decision 1) |
| Log service (slot `logs`) | managed by OpsTend when a host has room, else none; external selectable |
| What is collected | 5.3 |
| Retention, disk budget, memory | 5.6 |
| Rate limit per host | 200 lines/s, burst 2,000 |
| Hosts left out | none |
| Debug for one service | off; at most 24 hours |
| Messages from the log | many failed sign-ins: on; errors of system services: on |
| AI programs may read logs | no (scope `logs` per access) |
| Daily digest in the audit log | on |
| Backup of the log store | off |

## 7. Stages

| Stage | Content | Repository |
| --- | --- | --- |
| 1. Zorec's steps | templates in the catalog, NDJSON answer (way A), the list and *Stop* in the chat, MCP progress notifications, the console | opstend |
| 2. Progress | `Progress`, `ctx.progress` (relocation fixed at once), `step.progress`, the progress event, the element `progress`, the five rows of 4.4, *Now* and `current_activity` | opstend |
| 3. Lines from hosts | the runner's line callback in the agent, counters for pulls and package upgrades, the rest of 4.4 | opstend |
| 4. Sign-in events | 5.4 in the audit log, counts on the *Users* page | opstend |
| 5. The log service | `grethel-labs/logs`: VictoriaLogs and its front as an image, the contract of 5.8, an adapter, the slot `logs`; the agent reads journald from a cursor; OpsTend classifies, redacts, forwards; built-in signals for sshd, Proxmox, the kernel | logs, opstend |
| 6. Search | the API, the *Log* page, `log_counts`, `search_logs`, the fallback, evidence under *Needs you*, the daily digest | opstend |
| 7. More sources | signals in the identity, Directory and OpenBao adapters; syslog from network devices; OTLP from grethel-labs services; A2A streaming | identity, directory, opstend, services |
| 8. Choices | external stores (way C) with adapters for Loki and OpenObserve, live following, backup of the log store | logs, opstend |

Stages 1 and 2 need nothing new and can start at once; 4 is small and independent.

## 8. Tests and live tests

Tests in CI:

- step templates: every tool in the catalog has a template or uses its title; no template
  shows a free-text argument unless allowed; a test with secrets in arguments shows none of
  them in a line;
- NDJSON: a client without the header gets today's answer, byte for byte the same document;
  a cancelled request stops the question and prepares nothing further;
- progress: `ctx.log` reaches the job; throttling writes at most once per 10 seconds for a
  counter; `lines` are kept only on failure; secrets in lines are redacted;
- sign-in events: refused, blocked and wrong-token cases each write one entry with the
  address;
- signals: each has a sample line and an expected entry; lines that do not match stay
  untyped;
- origin: a line written by application A that imitates the identity service
  (`login_failed …`), or that sets `SYSLOG_IDENTIFIER=sshd`, does not become an event of the
  identity service or of sshd; it stays a `service.log` of A and is no evidence under
  *Needs you*; a syslog line from an unknown address is refused; `sign-in.*` over syslog from
  a device not entered for it is not typed;
- slow expressions: an adapter with a backtracking-only expression is refused at load; a batch
  of crafted lines (long runs that make backtracking engines explode) is classified within the
  budget, and the lines over it are counted and untyped;
- rate limit: the agent holds back a storm before sending; unredacted lines never reach the
  controller's disk (the test looks at every file the controller writes during the run);
- `search_logs`: limits hold; an operator does not see `sign-in.*`; injection lines prepare
  nothing; without the service it falls back to the live journal with its limits;
- the contract of 5.8 against a real VictoriaLogs container in CI.

Live tests, **only on lab machines, never on production**:

1. Zorec in the web app with a local model and with a remote one: the list grows, disappears
   at the answer, can be unfolded; *Stop* during a tool call leaves only a preview.
2. `ask_zorec` from an MCP client that sends a progress token: the lines arrive.
3. Through the public entry and the sign-in proxy (a lab OpsTend published behind sign-in, as
   in production, but in the lab): Zorec's steps and the progress of a job arrive live. Then
   with buffering turned on in the lab proxy: the answer arrives whole and nothing breaks.
4. A host update of a lab VM: packages counted, the reboot wait shown; a browser on another
   controller sees the progress at most 10 seconds late.
5. A relocation in the lab: its six sentences appear.
6. The log service on a lab host: 10 wrong SSH passwords on another lab host appear within a
   minute as `sign-in.failed` with the address; 20 trigger the message.
7. The log service stopped for 30 minutes: after it is back, the lines of that half hour
   arrive from the journals' cursors, none twice.
8. A log storm (a lab container writing 10,000 lines a second): the agent holds the storm
   back before sending, the drop is counted, the channel and the controller's memory stay
   flat; a line written by that container that imitates `login_failed` of the identity
   service stays a line of the container.
9. Memory and disk of VictoriaLogs with a week of a small lab fleet, measured, written into
   the table of 5.5.
10. The memory guard's lab test of an out-of-memory kill (its section 11): the kernel line
   shows up as `guard` and as evidence under the message.

## 9. Decided (2026-12-22)

The design was approved with every recommendation; the coordinator applied them on the
owner's standing word. Nothing is approved on any fleet by this.

| # | Question | Decision |
| --- | --- | --- |
| 1 | After the answer: do Zorec's steps disappear completely, or stay folded under the answer ("looked up: … · 4 steps"), openable? | **Folded and openable**, in the tab's chat only. The live list disappears as asked; the line already exists today |
| 2 | Show the model's own text between tool calls? | **No.** Only OpsTend's templated lines |
| 3 | How the steps reach the browser | **Way A**: the same request answers as a stream (NDJSON); way B later if the chat moves to the server |
| 4 | A *Stop* button for questions | **Yes** |
| 5 | Progress lines of a step: kept after the step? | **Only when it failed**; the last sentence and the duration always |
| 6 | Where the central log lives | **Way B**: a new repository `grethel-labs/logs`, a system service in slot `logs`, with external stores (way C) as the slot's second filling. No built-in twin |
| 7 | Which store to package | **VictoriaLogs**, final after the lab measurement of stage 5 |
| 8 | How hosts send | **Through the agent** from the journal's cursor, via the controller; no extra shipper per host |
| 9 | What is collected by default | **Warning and above for everything; all lines of system services, sshd, OpsTend and the kernel; applications by their adapter**. More is a setting |
| 10 | A daily digest of forwarded logs in the audit log | **Yes** |
| 11 | Retention and budget | **30 days, 20 GB (or 5 %), oldest days first**; no backup by default |
| 12 | User names of refused sign-ins that do not exist | **Kept, cut to 64 characters, readable by administrators only** (today they are kept whole in the audit log) |
| 13 | Who may read logs | **Administrators all; operators their applications and hosts without sign-in events; viewers counts only; AI programs only with the scope `logs`** |
| 14 | Messages from the log | **Two to start**: many failed sign-ins, and errors of a system service for 10 minutes |

## 10. Not checked

- Whether a controller that receives a job change through replication publishes it on its
  own `/api/stream`; the code read shows the publish only where the job is saved.
- Memory and disk on a real fleet: 5.5 has lab numbers with replayed lines, not the lines and
  the searches of a fleet in use.
- The exact log lines of authentik, FreeIPA and OpenBao for failed sign-ins in the versions
  the service repositories ship; the signals are written against samples in stage 7.
- Which Podman log driver each supported distribution uses by default; the agent handles
  both (5.2).
- Whether the audit log should be part of the disaster copy, and how long it is kept; today
  it is not in the copy and is never pruned. That is a question of its own, in issue
  [#586](https://github.com/grethel-labs/opstend/issues/586).
- Whether the RE2 binding for Python (`google-re2`) is available as a wheel for every
  architecture OpsTend supports; if not, the fallback is JSON field matches only for that
  build, with a sentence on the adapter's page.
