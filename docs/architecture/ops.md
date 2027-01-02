# Operation

## 1. Purpose

Operation turns measurements into findings, groups them into incidents with one cause, and proposes or carries out the remedy within limits.
It keeps servers, OpsTend and applications up to date, closes what is being exploited, and says what it does not know.
All of this works without an AI. Zorec explains the results and, where a person allowed it, tries a remedy when the fixed ones are used up.

Related: [kernel.md](kernel.md) (levels, halt, windows), [agent.md](agent.md) (healing, self-update), [security.md](security.md), [flow.md](flow.md), [backup.md](backup.md).

## 2. Objects

Module `ops` (pure part `ops-core`) writes both kinds. Only changed conditions reach the store, at most 20 per server and minute.

| Kind | Fields | Lifetime |
| --- | --- | --- |
| `Finding` | `kind, target (uid and measured state), key, state: open / resolved / unknown, severity: now / soon / info, certainty: certain / likely / open, since, observed_at, valid_until, source, facts[], attempts {count, next, last_cause}, confidential, exercise, intended {fingerprint, reason, by, until}` | until resolved, then 90 days |
| `Incident` | `cause or "unclear" with candidates, effects[], affected[], timeline[], proposals[], notes[], evidence[], state` | closed ones 13 months |

`key` makes a finding unique per target and kind, so a repeated observation updates it. A flaw gives one finding per image, not per application.

| Incident state | Left when |
| --- | --- |
| `healing` | healed → `watching`; budget spent, not worth repeating or needs a right → `repairing` if Zorec may ([zorec.md](zorec.md) 4.8), else `needs_person` |
| `repairing` | Zorec's attempt measured as good → `watching`; attempts spent, no model, halt, or only a remedy left that a person must allow → `needs_person` with its report; at level `full` the search goes on meanwhile |
| `waiting` | the thing it waits for is there: window, node, source |
| `needs_person` | proposal decided |
| `watching` | 10 minutes measured as good → `closed`; returned → the earlier state |
| `closed` | returns within a day: the same incident opens again; after the third return it stays open |

**Meant so:** a person marks a finding as intended, with reason and end; only `only_one_place` ([backup.md](backup.md) 4.1) may stay hidden without an end. It hides only as long as the fingerprint of the situation is the same. Zorec cannot do this, and decoys and broken signatures have no such button.
**Evidence** is redacted, at most 5 MB per finding and 500 MB per server, kept 14 days.

Fields and rules, not kinds: an update is an `Order` with `because_of`; a message channel is an `ExternalSystem` with the built-in driver `notify`; quiet hours and the plan for a power cut are `Rule`s.

## 3. Ports

### 3.1 Needed

| Port | Function → output | Errors |
| --- | --- | --- |
| `Observer` | `observe(targets)` → `Observation` with `Known` or `Unknown`; the same one checks after a repair | `timeout`, `unavailable` |
| `Updatable` | `capability` · `offers` → versions with source, date, notes, severity · `prepare(offer)` · `way_back` → point or `none` · `apply(offer)` · `version` · `revert(point)` · `cleanup` | `conflict/changed_since_plan`, `failed/unclear` (half installed), `busy` (restart needed), `rejected/signature`, `unsupported`, `unavailable` |
| `Advisories` | `query(components)` → flaws with `affected, not_affected, not_covered`, exploitation, `as_of` | `unavailable`, `too_old` |
| `LogStore` | `query(filter, from, to)`, `gaps`, `usage` | `unavailable`, `invalid` |
| `Notifier` | `send(message)` → accepted or delivered; `heartbeat` | `rejected/credential`, `unavailable` |
| `PowerSource` | `read` → on battery, minutes left | `unsupported`, `unavailable` |

`Updatable` exists for base system, firmware, agent, control plane, application, device and AI model. Agent: `Services`, `Packages`, `Power`, `Rollback`, `Logs`, `Limits`.

### 3.2 Offered

| Function | Input → output |
| --- | --- |
| `report(finding)` | from every module → finding |
| `diagnose(target)` | → cause or candidates, each with facts, and the next check |
| `failure_impact(target)` | → what stops, what moves, what has no second place; for a whole fleet the table "what does my setup survive": loss of each server and site, and whether votes stand at three sites |
| `update_risk(offer)` | → breaking hints, way back, duration, whom it cuts off |
| `forecast(target, days)` | → date of exhaustion with range, for 14 and 90 days |
| `prioritize_findings()` | → order with reason |
| `question_review()` | → rules whose questions are always answered alike |
| `mark_intended`, `message_test` | → receipt |

Analyses are pure operations of class `ask`, the same for page, command line, MCP and [zorec.md](zorec.md) 3.4. They all answer `facts[] {text, evidence, at}`, `causes[] {text, certainty}`, `not_checked[]`, `next[]`, plus the value named above. No cause without evidence; what is missing stands in `not_checked`. Events: `ops.finding.opened`, `ops.finding.resolved`, `ops.incident.changed`, `ops.update.proven`, `ops.update.reverted`.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Heal on a server | `safe` | – | – |
| Update a server | `read_first` | restart into it | `Rollback`, where offered |
| Update an application | [flow.md](flow.md) 4.1 | opening | old version |
| Update the control plane | [kernel.md](kernel.md) 4.4 | confirm | timer on its carrier |
| Firmware, device | `read_first` | start of writing | mostly none |
| Emergency closing | `safe` | – | a person opens again |
| Shut down on battery | `safe` | power off | start in stages |

### 4.1 Observing

Agents measure every 30 seconds into a ring file of 32 MB: one day exact, daily values for 13 months. `/metrics` and OTLP give them to others.

- **Meaning first:** a value is shown with what is usual and what follows. Usual is the middle half of 28 days; below 7 days nothing is called usual.
- A server or service counts as unreachable after three rounds, and only if a comparison target still answers. Otherwise the observer is the problem.
- **Applications** are also checked every minute from another server (with one server from this one, and the result says so), through their address, as people use them; and from inside, whether each still gets out by its permitted ways (forwarding, default route, names).
- An observation older than `valid_until` turns into `unknown`.

### 4.2 Cause and proposals

The dependency graph joins findings: if several targets fail and one thing they all need fails too, that is the cause and the rest are effects. Without a common cause the incident says "unclear" and names candidates. If nothing can take an application over, it names the reason per server.

Each proposal has the five preview lines and ends in one of four ways: accepted, `not_now`, `never`, `differently`.
`question_review` offers to stop asking after 10 questions with at least 95 % yes, and to become stricter above 10 % no. A person decides on it.

| Group | `suggest` | `balanced` (default) | `full` |
| --- | --- | --- | --- |
| Heal on the server | asks | itself | itself |
| Heal across servers | asks | itself; with data asks | itself after `StopProof` |
| Repair with Zorec | button | button; itself with a power | itself, until it is solved |
| Back up | asks once | itself | itself |
| Security updates | asks | itself in the window; exploited at once | the same, with restart |
| New versions | asks | after a trial, in the weekly bundle | after a trial, itself |
| Hardening, clean-up, network | asks | weekly bundle; narrower itself | itself, if nothing opens wider |
| Protection | itself | itself | itself |

`observe` only reports and protects. What asks at every level stands in [kernel.md](kernel.md) 4.1.

### 4.3 Healing with a brake

Attempts, pauses and budget on a server: [agent.md](agent.md) 4.4. Budgets survive a change of leader.

The kind of error decides: `unavailable`, `timeout`, `busy` are repeated; `rejected`, `invalid`, `unsupported`, `denied` are not.
**After that:** what neither repeating nor the fixed remedies solve goes to Zorec, if a person allowed it, at level `full` always: [zorec.md](zorec.md) 4.8. This is also true for an order that failed or is `halted`. Without Zorec the incident goes to a person at once, as complete as before.
**Brake:** if more than a third of the targets, at least three, get the same finding, healing and updates of this kind rest and a message "now" goes out.

**Emergency stop:** the three levels of [kernel.md](kernel.md) 4.1, in the web, on the phone, at the server.

| Level | For a person it means |
| --- | --- |
| `automation` | nothing starts by itself; my own orders run |
| `changes` | nothing changes any more; applications run on |
| `everything` | also no backup and no protection; only a person with a proof sets it, and the page warns as long as it lasts |

Rollback timers that already run finish at every level. The page names servers that have not confirmed, and the stop is mentioned again after 7 days.
Most backups stop an application, so at `changes` few run; the page shows their age.

### 4.4 Updates

`found → read → prepared → way_back → drained → applied → checked → proven | reverted`

| Step | Rule |
| --- | --- |
| found | looked for every 6 hours (1 to 24, or only on request); when the limit of a source is used up, its release pages or feed are read. Offered is only a tag of the same form and variant, never a preliminary version. At least 1 day old (0 to 14 days), except when exploited |
| read | the notes of all versions since the running one, with source, as plain text; fixed rules mark breaks, migrations and security. A model may only add reasons against. Notes that could not be read in full wait for a person |
| prepared | fetched and verified; space checked |
| way_back | point or snapshot; "none" is said in the preview |
| drained | `may_go_down`; people are told 5 minutes before |
| applied | one at a time per application, site and quorum |
| checked | the version **the target reports**, a new `boot_id` after a restart, and no new finding |
| proven | 15 minutes for servers, 24 hours for applications |

- **Waves:** ring `early`, then `normal`, then `late`; unimportant first, controllers last and one by one, never two core network devices together. A wave starts after the one before is proven; one failure, also the finding `server key unreadable` ([secrets.md](secrets.md) 4.1), stops the rest.
- **Trial** first for applications, with their real data copied and only named targets (assumption A6). "Not judgeable" asks.
- A server that is not back after 15 minutes: its host or power control tries the way back; otherwise a person is called.
- Security updates of servers run automatically in `balanced` and `full` even where the system has no way back; the preview says so. Removing packages always asks.
- Major versions have their own switch. Firmware needs a person. A version of OpsTend that was declined or failed is never offered again.
- If a rule installed an image that gets a new flaw, a message goes out.
- Pinned versions, with digests, are checked nightly for still being fetchable.
- **Windows:** security updates wait for the next window, exploited ones for none. The rest joins the weekly bundle.

### 4.5 Flaws

Components come from a CycloneDX list per image, made by Trivy in a cage without network, from packages of servers, and from our own releases. They are asked for every 6 hours, after each update, and on request.
`Advisories` gets package names, versions, distribution, and repository and tag of an application, **never** names of servers, addresses or settings. Without internet its data comes as a bundle, by hand.
**Setting up that service:** OpsTend does it during setup at `balanced` and `full`, and asks below; never on the outer machine. Without it the page says since when data is missing.
The project's own advisories count too, but only for an exactly known version (label or source revision); data for another release of a distribution gives `not_covered`.

Order: known exploited → likelihood of exploitation → severity, each raised by reachability: internet, home, nobody.

| Case | Action |
| --- | --- |
| Exploited and reachable from the internet | close at the gateway **at once**, then update; a person opens again (automatic reopening can be chosen) |
| Exploited, reachable at home | update at once, narrow if possible |
| Fix exists | update as in 4.4 |
| No fix | show with remedy: narrow, replace, accept with an end |
| `not_covered` | visible as such, never "no flaws" |
| Source silent, or its data older than 7 days | findings stay with their date, one finding names the source; no update is called a security update |
| Base system without support, or a year without any advisory | finding "no longer maintained", with the way to the next release |

**When security updates of servers install:** all at once · exploited ones at once, the rest in the window (default) · all in the window. In the default a threshold can be added: also at once from severity *critical* or *high*, or from a likelihood you set.
**Hardening:** a fixed list per base system, for Proxmox nine points (among them firewall, second factor, rights of tokens, backup jobs, role of our access). Each is a finding with its remedy. OpenSCAP profiles can be run later.

### 4.6 Messages

| Grade | Goes out | Examples |
| --- | --- | --- |
| now | at once, also in quiet hours | exploited flaw, break-in sign, last copy in danger, brake |
| today | once a day | disk full in 9 days, update waits for a person |
| report | weekly | what OpsTend did by itself |

One message per incident, amended instead of repeated. It says what happened, what it means, and what to do; buttons lead to the sign-in, never act by themselves. Channels outside the own servers get no names unless chosen (assumption A8). If a channel fails, the second one is used and the failure is a finding.
**Dead-man sign:** every 15 minutes the fleet postpones a message at an ntfy server outside. If the fleet dies, the message comes by itself.

### 4.7 Logs, reports and ways out

The central log, the monthly report, the audit trail to a receiver outside, and alarms in and out: [logs.md](logs.md).

### 4.8 Power and memory

On battery: first `test` and trials stop, then by rank; storage, directory and controllers last. Starting again follows the same order backwards, and circles in it are found beforehand and reported.
Memory below 10 % free, at most 8 GB, for 5 minutes, or lasting pressure, gives a finding with the applications above their promise.
**What was ended:** the page lists for 30 days whom the memory guard ended, the last 20 per server, with name, size and time. One message per application in 6 hours. Only a `required` one starts again by itself, at most once an hour and never below the warning line; the others start by a person, after a check of the memory.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| OPS-1 | Missing data gives `unknown`, never `resolved` or "healthy" |
| OPS-2 | The observer that found a problem also decides whether it is solved |
| OPS-3 (security) | No repair or update widens an opening or lowers a limit of protection |
| OPS-4 | Budgets and pauses survive restart and change of leader |
| OPS-5 | The same finding at a third of the targets stops healing and updates of its kind |
| OPS-6 | An update succeeds only by the version the target reports |
| OPS-7 | A failed wave starts no further one |
| OPS-8 (security) | A flaw exploited and reachable from the internet is closed before it is updated |
| OPS-9 (security) | A model can only add caution, never approve or hide |
| OPS-10 | One incident gives one message per channel, then amendments |
| OPS-11 (security) | Messages and logs contain no secret |
| OPS-12 | Every level of the emergency stop works without the leader at the server itself |
| OPS-13 | `not_checked`, `not_covered` and `incomplete` are shown as such, also without the service |
| OPS-14 (security) | No request to a source of flaws or versions contains a name, address or setting of the fleet |
| OPS-15 | The audit trail reaches its receiver without a gap, also after a break, or the gap is a finding |

## 6. Patterns

P1, P2, P4, P5, P8, P9, P13, P17, P18.

## 7. Test cases

| Level | Cases |
| --- | --- |
| 2 | cause rule on random graphs; no order of findings changes the result; usual and forecast with gaps |
| 3 | update killed at every step; wave interrupted by a change of leader |
| 4 | findings and events of the older version |
| 5 | observer, `Updatable`, advisories, channel suites; offers: other variant, preliminary version, limit of the source used up |
| 6 | observer cut off; network device fails and many servers look dead |
| 7 | disk full, clock wrong, half-installed package, restart that never returns; application without a way out while its server has one |
| 8 | power cut with cold start; exploited flaw from finding to reopening; settings for levels and windows taken from 1.x |
| 9 | a person answers "what is wrong, what must I do?" from one message |
| 10 | notes of a release contain orders to the model; channel answers with redirects; requests to outside searched for names of the fleet |
| 11 | 15,000 findings; agent within its limits |
| 13 | built-in errors: silence resolves, version taken from the order, brake counts wrong |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | findings, health, healing, emergency stop, updates of one server and application, one channel |
| N2 | waves with controllers, brake, comparison targets, applications checked from another server, dead-man sign |
| N3 | updates of Proxmox, its guests and agent timers; disk findings |
| N4 | devices, firmware display, syslog |
| N5 | flaws, thresholds, bundles, emergency closing, hardening, end of support, memory page, central logs, rings, all channels |
| N6 | analyses for Zorec, question review, forecasts on pages |

Shutting down on battery and OpenSCAP come after N6.

## 9. Limits

- A cause outside the dependency graph stays "unclear".
- Base systems without a way back can stay broken after an update; only backup and a second server help.
- Firmware cannot be taken back in most cases.
- Redaction knows patterns, not every secret.
- The memory limit of the log service has been shown on one server, not over months (unproven).
- Messages need a service outside; without one a dead fleet is silent.
