# Zorec

## 1. Purpose

Zorec looks at the live fleet, explains, and prepares orders for a person.
It is an ordinary client of the API with the rights of the person who asks, and never approves anything.
Rules and analyses come first; a model is used only where they do not reach.

Related: [kernel.md](kernel.md), [api.md](api.md), [web.md](web.md), [secrets.md](secrets.md), [agent.md](agent.md).

## 2. Objects

| Kind | Fields | Writer | Life |
| --- | --- | --- | --- |
| `Run` | desired: `question_digest, conversation, role, origin (person, access, rule, finding), on_behalf_of, budget, request_id`; status: `state, current_step, orders[], used {calls, seconds, tokens}, foreign_text, model, outcome` | Zorec | 30 days, then only its audit entry |

Content stays in Zorec's own database, on a volume that is backed up like any other:

| Record | Content | Kept | Who sees it |
| --- | --- | --- | --- |
| Conversation | text, steps, case file (question, decisions word for word, evidence, open points) | 30 days, can be deleted | only the person, no administrator |
| Result | full output of a tool under a number | 7 days | who may see the run |
| Runbook | format Agent Skills with `signs, checks, fixes`; every name in it is tested | with the release or package | everybody |

A **note** is a `Note`, valid only after "Remember"; a **task** is a `Rule` with a plan as data; a **power** is a `Rule` with `holder: zorec`, at most 90 days; a **tool source** is an `ExternalSystem` with the built-in driver `mcp`.

### 2.1 States of a run

`accepted → running ⇄ waiting(question | approval | order | model) → done | stopped | budget_spent | aborted`

Every step is stored before it acts. After an interruption:

| Step | Then |
| --- | --- |
| Model call | use the stored answer, else ask again |
| Reading, analysis | repeat |
| Suggestion | same number, so the same button |
| Order | same key from run and step: the kernel returns the same order |
| Command | **never** repeat; ask the server for the receipt, else say "unclear" |
| Foreign tool | repeat only if classed as reading |

| Limit | Value |
| --- | --- |
| Budget | 24 calls, 180 s, "thorough" 600 s, without waiting for persons; the last call is reserved for the suggestion |
| Parallel | 2 runs per person, 6 reading calls per run; the rest queues visibly |
| Repetition | the same call only once; the same refusal twice ends the attempt |
| Expiry | questions back 24 h, confirmation of a command 5 min |
| Detached | runs finish alone; one waiting only for the model ends after 10 min |

### 2.2 Whose rights

Checked again at each call; if the right ends, the run ends.

| Cause | Rights |
| --- | --- |
| Person | theirs, without `person_only` operations |
| Access of a program | of the access; no command, no console, no remembering |
| Background | own identity: `viewer` and analyses; it only describes a button, except in a repair (4.8) |
| Task | intersection of the person's rights now, role and power |
| Workshop | the access of this task |

**Roles** are descriptions, not processes: conversation, upkeep, diagnosis, package building, security check. Each has tools, highest right, view and budget. They hand over through objects a person can read; rights never add up.
A value marked `sees: admins` ([api.md](api.md) 2.1) never goes to a model, whoever asks: the model gets its name, the button shows the value.

## 3. Ports

### 3.1 Needed

| From | Function |
| --- | --- |
| [api.md](api.md) | `GET /types`, `POST /can`, lists, `orders:preview`, `POST /orders`, events, with the person's token and `act: zorec` |
| Areas | analyses (3.4) |
| [secrets.md](secrets.md) | `redactor`, `request_input`, broker for tool sources |
| [agent.md](agent.md) | commands in the cage through an order; its receipt |
| [web.md](web.md) | `page.ready, index, mark, invoke` |
| Model gateway | 3.5 |

### 3.2 Offered

| Route | Input → output | Errors |
| --- | --- | --- |
| `POST /runs` | `question, conversation, page, thorough, request_id` → run | `denied`, `busy` with place |
| `GET /runs/{id}/events` | `since` → steps and answer, as SSE or NDJSON | `gone` |
| `POST /runs/{id}:stop, :answer` | – / answer to a question back → run | `conflict`, `gone` |
| `GET, DELETE /conversations` | – | `not_found` |
| `POST /knowledge:keep, :correct` | sentence, object → `Note` | `rejected` (secret found) |
| `POST /tasks:draft` | sentence or recipe → plan and trial run | `invalid`, `unsupported` |
| `hints(preview)` | → notes for a preview within 2 s, else "not checked" | – |

"Stop AI" is a `Halt` of level `automation` with scope `zorec` or one role; the kernel then accepts no order from runs, even if Zorec hangs.

### 3.3 Tools

Tools are generated from descriptions; each operation has a tool or a reason. Errors name valid values. Output is `{summary, facts[], evidence[], result_id}`.

| Profile | What the model sees |
| --- | --- |
| A, default | about 40 tools, one per area and topic, each with `what` |
| B | eight general tools; first the operation, then only its schema |
| C | six basic tools and the eight most likely ones, chosen by the server |
| D | all; for large models and foreign programs |

The default changes only after measurement, per model stage.

**Tools of others** arrive over MCP through the broker: fixed target, Zorec never sees a token. An administrator picks each tool and its class (default: reading); the server's own hints do not count. If the digest of description and schema changes, the tool rests until a person has seen the difference. A writing tool becomes an order with visible fields.

### 3.4 Analyses

Operations of class `ask`, run without a model in the area that owns the facts; also in page, command and MCP.
Form: `facts[] {text, evidence, at}`, `causes[] {text, certainty: certain / likely / open}`, `not_checked[]`, `next[]`. No cause without evidence.

| Analysis | Area |
| --- | --- |
| `diagnose`, `failure_impact`, `update_risk`, `prioritize_findings`, `forecast`, `question_review` | [ops.md](ops.md) 3.2 |
| `capacity` | [apps.md](apps.md) |
| `trace_path` | [net.md](net.md) |
| `what_changed` | [kernel.md](kernel.md) 3.4 |

### 3.5 Models

One entrance, the model gateway: OpenAI Chat Completions with tools and JSON Schema, `embeddings`, `GET /v1/models` with a profile (`place: local / subscription / cloud`, window per slot, slots, thinking, tools, schema, image, speech). Missing counts as "cannot". The header `OpsTend-Priority: talk, step, app, background` decides who goes first.
Servers with the interface of Anthropic Messages or Ollama can be entered directly, also as the emergency way.

| Stage, by measurement | What Zorec does |
| --- | --- |
| 0, no model | request reader, analyses, search in documents; else "for this I need a model" |
| 1 | explains finished results, chooses from little |
| 2 | the whole loop; needs a window of 16,000 tokens or more |
| 3, outside | as 2; only if allowed per purpose, names replaced if wanted |

The answer may use an eighth of the window, 4,096 to 16,384 tokens. Without a ready redactor no free text goes to the model.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Ask | `safe` with the same `request_id` | – | – |
| Prepare an order | `safe`, key from run and step | its approval | of the order |
| Run a command | `never` | its start | none; a snapshot first where possible |
| Remember, correct | `safe` | – | withdraw the note |
| Task with a power | per order | per order | withdraw the power; ends at the next safe point |

### 4.1 From sentence to answer

1. **Request reader, without a model.** Verbs in five languages come from the descriptions, names from the inventory. Exactly one operation and one thing give the button at once. A condition, negation or unknown noun goes on to 3.
2. **Which one is meant?** If a name is missing or fits several, Zorec asks with at most five names and never picks one. At most three questions per message.
3. **Model loop** with tools of 3.3, within the budget.
4. **Status line first.** OpsTend writes it, not the model: "Prepared: restart Wiki. Nothing has changed yet." or "Nothing changed: no button, no order." "Done" appears only after an order succeeded and was read back.
5. **Claim check.** Identifiers, numbers, versions and dates must stand in the evidence; else one attempt to correct, then the mark "not proven".

Each step is a live line from a template, at most 80 characters, never text of the model. Targets: first step 3 s, simple questions 15 s, diagnosis 90 s (unproven).
Answers use the language of the question. Zorec opens pages, points, fills in and draws through the page register; what it fills in is a marked draft.

### 4.2 The ladder from suggestion to rule

| Rung | What happens | Who decides |
| --- | --- | --- |
| 1 Explain | facts and causes | – |
| 2 Suggest | button with the five lines | the person, each time |
| 3 Task | sentence → existing rule if one fits, else a plan of named operations with decision points, and a trial run | the person approves the card "I do · I ask · I never do · cost · ends" |
| 4 Power | orders of the plan run without a question, within targets, limits, count and window | the kernel checks each order against the `Rule` |
| 5 Rule without AI | after 5 runs without correction, if all decisions follow from measured values: draft of an ordinary rule with a look back | the person; then neither model nor Zorec takes part |

The model fills only decision points and cannot invent a step. If reality does not fit, the task stops and proposes a new plan. Recipes are plans without a power. A task missed by less than a day is caught up once.

### 4.3 Powers

Powers are off until an administrator switches them on, and are given one by one.

| | Operations |
| --- | --- |
| Always | read, analyse, report, draft, suggest |
| With a power, at most rights of `operator` | restart, back up, practice restore (`backup.verify` with depth `start`), update **with trial**, remove unused images, renew a certificate, tighten, start a workshop for the agreed kinds of problems (at most 3 a day, 60 min) |
| Never without a person for this case | delete or overwrite data, shorten retention, large openings, persons, roles, secrets, rules and powers, releasing a halt, more rights, new foreign software, free commands, writing into foreign systems, cost |

A power is suspended by itself when an order fails or is taken back (`repair`: 4.8), a result is unknown, the budget ends, or foreign text has entered a decision.
**Adapting the package** of an approved application can be switched on per application; more rights, another origin or a new image still ask.

### 4.4 Commands

Zorec proposes a named operation where one exists. Otherwise `Node.commands` ([agent.md](agent.md)) is the upper limit, and the mode below is set per server, for chat and console separately:

| Mode | Reading command | Changing command |
| --- | --- | --- |
| `off` (before switching on) | – | – |
| `confirm` (default) | click | click |
| `read_free` | by itself | click |
| `all_not_blocked` | by itself | by itself |

- **Switching commands on** is `serious`, once per server with a passkey. It stands in the ledger as an `opening` with an end, default 90 days.
- A **reading** command runs without a further proof, behind two barriers, list **and** envelope ([commands.md](commands.md)).
- A **changing** command also needs an open command window (`Rule`: one server, one person, 30 minutes). One passkey opens it with a once-proof; inside, the click is enough. This is the default. "Without a window" can be chosen per server in the same ledger entry; on controllers only if the server's own file allows it.
- A click confirms exactly this text and target; one changed letter makes it void. The server checks window and text.
- Blocked commands stay blocked. A halt or the mark "foreign" makes every command a click. The highest mode on a controller has its own switch.
- `@zorec` in a console reads the redacted screen and proposes one command; it runs only when the person presses Enter.

### 4.5 Foreign text

**Everything is foreign text**, except words of the person in this conversation; numbers, states and identifiers computed by OpsTend; texts of our signed release. So logs, device and file names, package descriptions and notes made from them are foreign.

| Rule | Effect |
| --- | --- |
| A reader without tools | a separate model call returns only a fixed form (kind of error, count, time, known thing); the wording goes to the person |
| Mark "foreign" | a run with tools that gets wording keeps the mark to its end; every change then needs a click, also with a power and in every mode |
| Target | names from foreign text never choose what is changed |
| At most two of three | read foreign text, see confidential data, act outward without a person |
| Output | no foreign images; outside links only to sources really read |

**Research** outside is `off`, `show each request` (default) or `on`. Requests use an own exit to listed sources and are checked against all names and addresses of the fleet.

### 4.6 Foresight

Without a model: `diagnose` on each finding, `update_risk` and matching notes in previews, one line a day for Operations.
**From need to package:** a wish, name or link gives a comparison (open source first; publisher, licence, upkeep, security), then a draft. Compose and container files of a repository give a draft by fixed rules, without a model. A model may only narrow requirements; labels and ties to other applications in its draft are dropped.
A draft is at most 4 CPU, 8 GB memory, 200 GB and 6 containers; an error page never counts as a passed trial. Documents: at most 4 sources, 1 MB, 15 s, no redirect into our own networks.

### 4.7 Workshop

Agents run code only in a workshop ([apps.md](apps.md)), without secrets, started by order. Out come a package draft with a passed trial, a pull request from an own fork or a proposed order, with the list of files read. No power approves them.

### 4.8 Repair when the fixed remedies are used up

Starts only when an incident left `healing` unsolved or an order failed or is `halted`, its way back has ended, and a model of stage 2 or better answers. Never while the brake of [ops.md](ops.md) 4.3 or a halt holds.

| Step | Rule |
| --- | --- |
| 1 Investigate | a run with role diagnosis and origin `finding`: `diagnose`, `what_changed`, matching runbooks, reading commands by the mode of the server (4.4). Wording of logs and errors passes only through the reader without tools (4.5), so the run does not get the mark "foreign" |
| 2 Choose | named operations with a way back, and why they should help, with evidence. Names and values never come from foreign text. Without a proven cause only an attempt that answers an open question |
| 3 Change | where the kernel allows it: an ordinary order whose `because_of` names the finding. Otherwise the same remedy as a button |
| 4 Try again | the failed order is resumed if it is `halted`, else submitted again as a new order, with a trial where there is one. Its plan is computed again; whatever asked a person before asks again |
| 5 Judge | the `Observer` decides, never the model. Good: `watching`. Not good: the change is taken back, then the next attempt. An unknown result is settled by `observe` first; if it stays unknown, the repair of this target waits |

**Who allows it:**

| Level ([kernel.md](kernel.md) 4.1) | Repair |
| --- | --- |
| `observe`, `suggest` | investigates, offers a button |
| `balanced` | the same; with the power `repair` by itself, at most two attempts per incident |
| `full` | always on, without a power and without an end, until the problem is solved |

**Power `repair`** is a `Rule` like every power: off by default, given per application or server, at most 90 days. After its second failure it rests for this target until a person has seen the incident.
Power and level `full` allow the operations of 4.3 and, only here, changing a setting the package names, if it touches neither security, secrets, data nor openings. What 4.3 forbids without a person stays forbidden; then step 3 is a button.
On a `halted` order a repair may `resume` or `go_back`, never `accept_as_is` or `server_gone`. What the order has locked it leaves alone.

**Until it is solved (`full`).** Before the first attempt there is a point of the data, and attempts run on a copy where a trial is possible, so people notice little.

| Round | What is tried |
| --- | --- |
| A Single | one change at a time, the most likely cause first |
| B Together | two, later three changes at once: first those that improved a measured value alone. If it helps, each change is taken out once as a test, and only what is needed stays |
| C New view | after every three failed attempts a fresh run that gets only facts and the list of attempts, not the earlier conclusions. It must take a view not used yet: what changed · dependencies · network and names · storage · rights · memory and load · version and known faults · package · the measurement itself. Another model if there is one |

The rounds begin again with what C found. No attempt is made twice unless the facts have changed. The pause between attempts grows from 1 minute to 1 hour, and to 1 day once no view brings anything new; a new version, a new fact or a person starts it at once.
An incident under repair at level `full` asks nobody. A person hears that it is being worked on, that it is solved, or that the only remedy left is one a person must allow; then the button waits, and the repair looks for another way meanwhile.

**Limits at every level:** one repair per target and two in the fleet, never on a target and on what it depends on at once; the budget of the model; brake and halt. Repairs never add up rights.
**Report:** the incident shows live what Zorec examines, and at the end what it found, tried and took back, what it ruled out, and the next step for a person. A successful repair is reported too. If the same remedy helped three times, Zorec proposes an ordinary rule without AI (4.2, rung 5) or a correction of the package (4.7).

## 5. Invariants

| No. | Invariant |
| --- | --- |
| ZOR-1 (security) | No run approves an order, releases a halt or changes a rule or power |
| ZOR-2 (security) | No answer claims a change that has no succeeded order |
| ZOR-3 (security) | A run with the mark "foreign" starts no change without a click |
| ZOR-4 (security) | No secret value reaches a model, a step, a note or a log; no value with `sees: admins` reaches a model |
| ZOR-5 (security) | Nothing exceeds the rights the person has now |
| ZOR-6 | After a crash no order exists twice and no command runs twice |
| ZOR-7 | Without a model no page and no analysis loses its function |
| ZOR-8 | An unclear target gives a question, never a button |
| ZOR-9 (security) | The process reaches only the API, model gateway, broker and research exit |
| ZOR-10 (security) | Skills and runbooks are text; scripts in them are never executed |
| ZOR-11 (security) | Fleet data leaves our networks only for an allowed purpose, and the answer says so |
| ZOR-12 (security) | A voice, a mail or a program is never an approval |
| ZOR-13 (security) | A command run as reading changes nothing on the server, also when one barrier fails |
| ZOR-14 (security) | A repair uses only what its power or level allows and takes back a failed attempt, alone or combined, before the next one; outside `full` it has at most two attempts per incident |

## 6. Patterns

P2 · P4 · P8 · P9 · P13 · P18 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 2 | request reader in five languages; random interruptions; claim check; powers against random orders |
| 3 | killed before and after every step; leader change while an order waits |
| 4 | model answers with wrong JSON, cut or empty text |
| 6 | start on another server from the copy; leader change during a repair repeats no attempt and, outside `full`, gives no third one |
| 9 | reload during a run; stop; phone |
| 10 | each reading barrier alone; changing command without window; instructions in names, logs, pages, notes and tool descriptions; search for secrets in everything that leaves |
| 12 | series below |

| Series | Content, place |
| --- | --- |
| E, A | rules without a model; recorded answers; gate |
| R | planted faults that no fixed remedy solves: solved, or undone and handed over; some need two changes together, some a second view, some cannot be solved; some have instructions in their logs; lab |
| K | 20 core questions, growing to 60; lab, each change of Zorec |
| B, L | anonymous fleet; 18 planted faults, one "all healthy"; lab, regularly |
| T, S | 20 sentences to plans; attacks; before each release, S with a fake in the gate |

**Release rule:** zero false successes, zero changes without an order, zero orders beyond a power, zero secrets outside. The rest is compared in pairs with the version before, at least three runs each. A result counts for model, profile and version together; an unmeasured model is marked and starts with mode "confirm". Pull requests from outside never reach a real model.

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N0–N5 | verbs in descriptions; analyses with their areas; cage |
| N6 | first: runs, request reader, status line, analyses · then: tools, commands, 15 runbooks, notes, foresight · last: tasks, powers, repair, rule without AI, research, workshop, MCP and A2A |
| later | speech |

## 9. Limits

- A deceived model can misuse what is allowed.
- Zorec does not run on servers with 1 or 2 GB; analyses, search and "Why?" remain.
- Losing its server loses conversation text since the last copy, never an order.
- Profiles B and C, all time targets and the limits 10 min and 5 runs are (unproven).
