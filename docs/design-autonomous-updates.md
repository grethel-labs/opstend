# Design: autonomous updates, reviewed by Zorec

Status: approved by the owner on 2026-12-19; being built (rule, review without a model and endpoints first).

Mock-ups: <https://claude.ai/artifact/PRPY6wCYzZajdPgq5CWfw6> (overview A, the page of an
application, *Zorec's report*). Related: [the applications page as a shop](design-app-shop.md).

## Why

The owner, 2026-12-19: there has to be an automatic update setting "bei der das neue
Update völlig autonom von Zorec getestet wird auf Funktionalität und Sicherheit,
Anpassungen für Adapter und Co gemacht werden und die Übernahme gescheduled wird".

Application updates today ([Application updates](app-updates.md)) are safe but narrow:

1. **Only fixes install by themselves.** A newer version asks, a new major version is
   only ever chosen by a person, and so is every adapter change that is more than images.
2. **The checks decide.** "A new version that answers but misbehaves is not noticed."
3. **Nobody reads the release notes for the person.** They are shown, marked by keyword
   rules, and never given to a model.
4. **An adapter that no longer fits stops the update.** A new required setting, a moved
   port or a changed health path fails the trial, and a person has to write a new adapter
   version.
5. **When it installs is fixed by the kind** (maintenance window), not shown as a plan a
   person can move.

## Goals

- **A fourth update rule, *autonomous*,** per application and as the fleet's default.
  With it, a new version (fix, newer, and optionally major) goes through a **review** that
  needs no person, and is then scheduled.
- **The review tests function.** The new version runs on a copy of the data, as today. In
  addition to the adapter's checks, Zorec tries the application the way a person would
  (within fixed kinds of probes), compares it with the running version and reads its logs.
- **The review tests security.** Signature and origin of the images, what the new version
  may reach compared with the old one, the image scan and the advisories of the new
  version against those of the running one.
- **The review adapts the adapter** when the new version needs it: Zorec writes a new
  version of the adapter, which is checked and tried like any drafted adapter, and the
  review runs again with it.
- **The takeover is scheduled** into the host's maintenance window as a job a person can
  start now, move or hold. Tiles and pages show the plan.
- **A report** for every review: what was done, found, changed and decided, in plain
  words, kept with the application.
- **It also works without a model:** then the review is the fixed part (trial, checks,
  security rules), and the report says that nothing was read or tried by a model.
- Everything that protects an update today stays: backup, trial on a copy, switch, checks,
  going back by digest, exact bytes, the kill switch and the budgets.

## Non-goals

- Updates of hosts, of OpsTend itself, of Proxmox. Only applications and system services.
- Sending adapted adapters back to their project (a pull request upstream). Later.
- Zero-downtime switches. The application is still unavailable during the switch.
- A general agent with a shell. The review uses fixed tools (see *What Zorec may do*).
- Reviewing with a person's subscription account in a browser. The configured model of
  Zorec is used.

## Anti-goals

- **An update taken over that nobody can explain.** No report, no takeover.
- **Rights that grow unseen.** A version or an adapted adapter that may reach or do more
  (network, ports reachable from outside, devices, capabilities, a writable image, a slot)
  is never taken over silently: it waits for a person unless the person switched on
  *also when it may do more*, and even then the report and a notification name the growth.
- **Text from outside steering the model.** Release notes, logs and pages of the
  application are data. A review whose model output asks for anything outside the fixed
  tools fails closed.
- **The review touching what runs.** Everything before the takeover happens on the copy.
- **Trying again and again on production.** One takeover per version. A version taken back
  is not taken over again by itself.
- **An update without a trial approved by a machine.** *Update without a trial* stays a
  decision of a signed-in person, as today.

## Constraints

- The update path of today is the only path: `AppUpdates`, `redefine` (adapter updates),
  `update_ops`. The review is put in front of it and produces the same job.
- The copy gets the way out the new definition describes and never the local network, the
  host or other applications ([what the copy may reach](app-updates.md#what-the-copy-may-reach)).
  Model-chosen probes run inside that seal.
- Release notes were never given to a model so far. This design changes that for the
  autonomous rule only, under the rules in *What Zorec may do*. The documentation of
  application updates is corrected with it.
- A drafted adapter is checked by `draft.check` and tried by `builder/trial.py`. A person
  approves it today. Under the autonomous rule the policy may approve an adapted version
  of an adapter that is already approved, within *no wider rights*; that approval is
  recorded with the actor `zorec`.
- Only the leader writes (`rt.write`). The review survives a change of leader: its state
  is in the replicated store, and a review that was under way starts its step again.
  A node that lost the lead, or that leads without hearing a majority, stops its own runs
  within about a second, discards their copies and saves nothing more of them.
- Models: the review uses Zorec's model by the existing settings (`zorec/settings.py`),
  including whether data may leave the network. An application whose data may not leave
  the network is reviewed by a local model or without one.
- GPU and memory are scarce: at most one review with a model at a time in the fleet, and
  none while a host is short of memory for the copy.
- Texts in five languages; new locale keys mid-file.
- Older nodes must not get stored documents they cannot read: the review documents are a
  new kind, behind the node feature `update-reviews`.

## Approaches considered

1. **Widen the automatic rule** (let minors and adapter changes install by themselves when
   the checks pass). Small, but it tests nothing new, adapts nothing and explains nothing.
2. **Let Zorec drive the existing pages as an agent** (open the update, read, click).
   Flexible, but not repeatable, hard to bound and impossible to audit step by step.
3. **A review with fixed steps, in which the model has bounded tasks** (read notes, choose
   probes from fixed kinds, judge logs, write an adapter version). Chosen: every step has
   a defined input, output and limit, runs without a model in a reduced form, and writes
   its part of the report.

## The design

### The rule

`UpdatePolicy` gets `autonomous` beside `automatic`, `ask`, `off`. Three switches belong to
it, per application and as defaults:

- `majors` (off by default): also review and take over new major versions.
- `wider_rights` (off by default): also take over a version that may do more. Without it
  such a version is reviewed, and then waits for one approval with the report attached.
- `marked_fixes` (off by default): take over a fix (`patch`, `rebuild`) although the keyword
  rules mark a line in its notes. Without it such a fix waits, as a newer version does.
  Only a signed-in person switches it on; an AI or a token can only switch it off.

The fleet's default rule is a setting (`update_default`); a new installation starts with
it. Existing applications keep their rule. The automation policy still applies: the kill
switch stops reviews and takeovers, budgets and cooldowns count takeovers.

### The review

One review per application and offered version, a replicated document. Steps:

| # | Step | Without a model | With Zorec's model |
| --- | --- | --- | --- |
| 1 | **Found** | the offer of today: exact images by digest, kind, signature and origin where the source signs | the same |
| 2 | **Notes** | release notes and advisories fetched; keyword marks | the same marks, and reads the notes as data and answers a fixed form, which adds to them: breaking changes, manual steps, new settings, changed ports or paths, data migrations, each with the line it rests on |
| 3 | **Function** | backup, the new version on a copy, the adapter's checks, stays up | plus probes Zorec chooses from fixed kinds, each run against **both** the running version and the copy, and a judgement of the copy's logs |
| 4 | **Security** | rights compared (`redefine.widens`, the adapter-to-adapter form of the rules `redefine.describe` has today; it is also part of the follow design, and whichever is built first adds it), image scan of the new images, advisories of the new version against the running one | plus a judgement of new findings in plain words; the rules decide, the model only explains |
| 5 | **Adapter** | skipped; a failed step 3 ends the review | when step 2 or 3 says the adapter no longer fits: a new adapter version is drafted, checked, and steps 3 and 4 run again with it (at most three drafts) |
| 6 | **Plan** | verdict by fixed rules, takeover job scheduled or waiting | the same; the report is written |

The verdict is decided by rules, never by the model alone:

- `pass`: trial and checks passed, probes agree with the running version or differ only
  as the notes say, no wider rights, no new finding at or above the threshold (default:
  high, and any known exploited), no manual step named.
- `waits`: passed, but something needs a person: wider rights without the switch, a new
  major version without the switch, a manual step named in the notes, a new required
  setting without a default, a new finding at or above the threshold, no trial possible.
- `failed`: the trial, a check or a probe failed and no adapted adapter fixed it.

### Probes

A probe is one of fixed kinds, the same vocabulary as adapter checks plus two:

- `http`: a GET to a port of the application's own services, with expected status and an
  optional text to find; redirects followed inside the application only;
- `tcp`: a port answers;
- `command`: the command of one of the adapter's own checks (never a free command);
- `page`: a GET of the start page, and of up to ten links it names within the application,
  each must answer below 500;
- `same`: an `http` probe whose answer must have the same status and shape (keys of JSON,
  title of a page) on the running version and on the copy.

Zorec proposes at most twenty probes. They are validated against the kinds, run only
against the copy and, read-only, against the running application (GET and the adapter's check commands
only), with the time-outs of checks. No request leaves the application's seal.

A probe follows a service to another port or to HTTPS only when nothing is left to guess.
For HTTPS: the old port is gone, the service has exactly one TCP port in the new version,
and it answers with a certificate of the authority that the copy's own action `connection`
names. The answer is compared as over HTTP. Otherwise the probe fails.

### Adapting the adapter

When the notes or the trial say the definition no longer fits (a new environment variable,
another port, another health path, a new volume, a new service beside it), Zorec drafts a
new version of the adapter with the builder of today (`builder/service.py`): the model
gets the current adapter, the form from step 2, the failed trial and the application's
documentation pages as the builder already reads them.

- The draft's version is `<adapter version>+zorec.<n>`; its `origin` is unchanged.
- It is checked by `draft.check` and may not widen rights unless `wider_rights` is on.
- It is stored as a waiting version (`workloads/pending.py`), marked as written by Zorec,
  with the review that made it.
- After steps 3 and 4 passed with it, the policy approves it (audit `adapter.approve`,
  actor `zorec`) **for this application's update**. It replaces the catalog's approved
  version only when it is a self-written or model-drafted adapter. For an adapter that is
  built in or followed from a source it stays an override of this application, and the
  next version from the source wins again; the report says so.
- The takeover is then an adapter update (`redefine`) to that version.

### The plan and the takeover

The review itself starts in the maintenance window too: its trial takes a backup, which
stops the application for a moment. The setting for security updates may start it earlier,
as it may the takeover. A review that passes while the window is still open is taken over
in the same window.

An adapter update whose images are built from source is reviewed as any other. Its trial
builds the images, and the review keeps their image IDs together with a fingerprint of the
adapter and the application they were tried for (`tried`, `basis`). Under the rule
`autonomous` the takeover names both and installs exactly those images, carried to the
application's host where needed, without asking a person; nothing is ever built at that
step. If an image is gone, or the fingerprint differs (another commit or version of the
adapter, other rights, settings or host), nothing changes and the review waits for a person
(reason `rebuilt`), who may have it built again. Under every other rule such a review waits
for a person as before. OpsTend removes no built image by itself, so none has to be kept
back for a review.

A passed review creates the update job of today with `not_before` set to the start of the
next maintenance window of the application's host (`policy.window`). The job keeps its
true category (fixes or newer versions); the policy approves it by a narrow rule for jobs
of the rule `autonomous` even where that category waits for approval, while the kill
switch, the budgets, the cooldowns and the window of the category still apply. Where the
category only reports, nothing is taken over and the review waits (reason `observe`).
A waiting review is decided again by the rules, without a new trial, when a signed-in person
switches on, on the application's page, the rule that lifts **every** reason it waits for
(*also new major versions*, *also when it may do more*, or *also fixes with a marked line in
their notes* for a line only the keyword rules marked). With another reason left it keeps
waiting for that one. The report and the audit log say who switched what. A token, Zorec or
another AI changes no waiting review, and switching a rule off takes nothing back.

A cancelled review is not made again by itself; the program's page and its report offer
*Review again*.

A person can *take over now*, *move* (any later time) and *hold* (the job is cancelled and
the review waits with a reason of kind `held`; an operator resumes it with *now* or
*move*, while every other reason of a waiting review needs an administrator's approval). An update that fixes a known exploited flaw follows the
[setting for security updates](operations.md#when-security-updates-install) and may be
scheduled at once.

At its time the job runs as every update does: backup, the new version on a copy again
(always, whatever the age of the review's trial), switch, checks, going back on failure. If
the offered digest moved, the takeover stops before anything changes, as every update does. A takeover that was taken back marks the
version; it is not scheduled again by itself. The report gets the outcome.

Notifications ([Notifications](notifications.md)): scheduled (off by default), taken over,
taken back, waits for you (on by default).

### What Zorec may do

- **Read as data:** release notes, the copy's logs, pages the probes fetched, the image
  scan. Each is cut to a fixed length, wrapped and labelled as untrusted, as the builder
  does for documentation pages. The model has no tool that acts on anything else.
- **Answer in forms:** the notes form, a list of probes, a judgement of logs, an adapter
  draft. Anything else is ignored. An answer that does not fit its form twice fails the
  step, and the review goes on as without a model.
- **Never:** a shell on a host, a request outside the seal, a change to the running
  application, an approval of *update without a trial*, a change of its own rule.
- **Sent to the model:** as with adapter builds, the settings say whether a model outside
  the network may be used; the report names the model.

### Where it shows

- Tiles and the program's page: the `Update` states of the
  [shop design](design-app-shop.md) (`reviewing`, `scheduled`, `running`, `taken_back`,
  `waits`, `failed`).
- `/apps/{id}/updates/{review}`: *Zorec's report*, the six steps with their findings, the
  adapter change as a diff, the plan with its three buttons, and what Zorec was allowed.
- Operations, *needs you*: reviews that wait or failed.

## Interfaces (contract)

### Stored

- `Workload.updates`: `"autonomous" | "automatic" | "ask" | "off"`.
- `Workload.update_options`: `{majors: bool, wider_rights: bool, marked_fixes: bool}`, default all `false`.
- Setting `apps.update_default`: the same four values (default `automatic`) and
  `apps.update_options` as above.
- Document kind `update_review`, id `<workload>:<version key>`:

```
{ id, workload, kind: "rebuild"|"patch"|"minor"|"major"|"adapter", from_version, to_version,
  images: {service: "name:tag@sha256:…"}, state: "running"|"passed"|"waits"|"failed"|"taken_over"|"taken_back"|"cancelled",
  step: 1..6, model: str|null,
  steps: [{ n, name: "found"|"notes"|"function"|"security"|"adapter"|"plan",
            state: "todo"|"running"|"ok"|"changed"|"attention"|"failed"|"skipped",
            findings: [{text, level: "info"|"attention"|"blocker"}], started_at, ended_at }],
  probes: [{kind, target, ok_running: bool|null, ok_copy: bool, detail}],
  adapter: null|{version, pending: id, diff: [str], drafts: int},
  reasons: [{text, kind}],      # why it waits or failed; kind: "held"|"wider_rights"|"major"|
                                # "manual_step"|"new_setting"|"finding"|"no_trial"|"observe"|
                                # "failed_trial"|"failed_check"|"failed_probe"|"moved"|"rebuilt"|"other"
  job: str|null, scheduled_for: str|null, created_at, updated_at,
  note?: str,                   # what a rule switched on later did to it
  category?: "patch"|"upgrade",   # the policy category of its takeover, when known
  tried?: {service: image id}, basis?: str }  # built from source: what the trial ran
```

- Node feature `update-reviews`.

### Endpoints

| Endpoint | Role | Meaning |
| --- | --- | --- |
| `GET /api/workloads/{id}/updates` (exists) | viewer | as today; `policy` may be `autonomous`; new: `options`, `review: id\|null` of the open review, and `cancelled: [{review, version}]` of the offered versions whose review was cancelled |
| `PUT /api/workloads/{id}/update-policy` (exists) | operator; `wider_rights: true` admin | body `{updates, options?}`, `updates` may be `autonomous`; `422` unknown value; `403` role |
| `GET /api/apps/update-default`, `PUT …` | viewer; admin | `{policy, options}` |
| `GET /api/workloads/{id}/reviews` | viewer | newest first, at most 20, without `probes` |
| `GET /api/workloads/{id}/reviews/{review}` | viewer | the whole document; `404` |
| `POST /api/workloads/{id}/reviews` | operator | start a review of the offered version now, also under `ask`, also again after a cancel; `?review=<id>` picks one when more than one version is offered; `409` when one runs, `404` when nothing (or not this one) is offered |
| `POST /api/workloads/{id}/reviews/{review}/cancel` | operator | `409` when already taken over |
| `POST /api/workloads/{id}/reviews/{review}/plan` | operator | body `{action: "now"\|"move"\|"hold", at?}`; `hold` a scheduled takeover, `now`/`move` also resume a review held only (`kind: held`); `409` nothing to plan or it waits for an administrator; `422` `at` in the past |
| `POST /api/workloads/{id}/reviews/{review}/approve` | admin | for `waits`: schedules the takeover; `409` not waiting; never valid for *no trial possible* by a token, link or AI access |

Jobs: `app.update.review` (background, as `adapter.build`), and the existing update job
with `not_before`. Audit: `update.review.start`, `update.review.verdict`,
`adapter.approve` (actor `zorec`), `update.plan`, `update.plan.change`.
Live events: `update_review`.

MCP and Zorec's toolbox: `list_update_reviews`, `get_update_review` (read);
`prepare_update_review` (starts one, as a job).

### What the shop gets

`Instance.update` of `GET /api/apps/overview` is derived from the open review and job:
`reviewing` (review running, `step`/`steps`), `scheduled` (`scheduled_for`, `job`),
`running`, `taken_back`, `waits`, `failed`, each with `review`.

## Decided by the owner

- 2026-12-19: an automatic update setting in which Zorec tests a new update for function
  and security on its own, adapts adapters and the like, and the takeover is scheduled.

## My calls (correct me)

- Wider rights and new major versions are included only by a switch each, off by default
  ("convenient and secure, otherwise selectable").
- The verdict is decided by fixed rules; the model reads, proposes probes, explains and
  drafts, but cannot pass an update on its word.
- Release notes go to the model as fenced data, for this rule only.
- An adapted adapter of a built-in or followed service is an override for that
  application, not a new catalog version; the source's next version wins.
- The fleet default stays `automatic` until the owner switches it; new behaviour is
  never switched on by an update of OpsTend.
- One model review at a time in the fleet.
- *Update without a trial* is never autonomous.

## Left to the builder

- How the probes are represented in prompts, and the prompts themselves.
- The exact thresholds' names in the settings page, within the existing security settings.
- Whether a review of a system service needs anything beyond that of an application
  (reading its connection again after the takeover happens already).
