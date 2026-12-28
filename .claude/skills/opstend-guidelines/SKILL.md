---
name: opstend-guidelines
description: OpsTend's rules for security, user experience, automation and code. Read before changing anything in this repository – code, UI text, workflows or docs – and when reviewing a change.
---

# OpsTend guidelines

OpsTend runs infrastructure for people who are not full-time administrators. Every
change has to keep three promises: **safe**, **understandable**, **self-managing**.

## Focus (read first)

The ideas OpsTend exists for are in `docs/pillars.yaml`: one fleet across sites; servers
and applications maintain themselves; any software through adapters built with AI; sealed
environments; people stay in control. Work serves one of them; features are not removed
without the owner's agreement; **done means it runs on real systems** (a demo-only action
belongs in `actions.NOT_YET_LIVE`). Never write a status into README or docs that the live
code path does not back.

## Security invariants (never relax these)

- **A model's output is untrusted input.** Adapters from a model pass `builder/draft.py`;
  trials stay sealed (`builder/trial.py`: nothing published, no internet, no devices,
  throwaway secrets); only curated and **approved** adapters run in production. Loosening
  any of these needs the owner.
- **Test hardening with real multi-container applications.** Isolation and container
  options once broke every application with a database while all single-container tests
  passed.

1. **Every change is a job.** Nothing outside `core/jobs.py` changes a system. A job
   has a preview, approval (by a person or by policy), execution, readback and
   rollback. Do not add API routes or loops that call adapters directly.
2. **Stale previews are refused.** Actions declare the facts their preview depends on
   (`FACTS` in `actions.py`). If those facts change, approval fails.
3. **Only the leader executes, fenced by term.** Do not run jobs on followers. Jobs are
   started only by `Runtime.dispatch()`, which never runs two on one application; do not
   call `engine.run` elsewhere. Anything a person must see is stored in the replicated
   store, never only in the leader's memory.
4. **Least privilege.** The web app/API runs as the `opstend` user. Root work goes
   through the agent (`agent.py`) with its allowlist and deny list. Never add `sh`,
   `bash`, `env`, interpreters or editors to `ALLOWED`. New privileged commands need a
   test in `tests/test_agent.py` that proves dangerous variants are refused.
5. **Argument lists, never shell strings.** Use `Runner.run([...])`. Over SSH the
   runner quotes each argument; keep it that way.
6. **Secrets by reference.** Config points to files (mode 0600) or systemd
   credentials. Secrets never go into the replicated store, jobs, logs, Zorec context
   or the browser. Workload secrets are entered once and stored encrypted.
7. **Pinned trust.** Proxmox and network-source certificates are pinned at adoption; cluster
   traffic is mutual TLS with the cluster CA; releases are verified with Sigstore and
   fail closed.
8. **Zorec suggests, people decide.** Model output is data. Suggested actions are
   validated against the registry and become job previews. Fleet data goes to the
   model inside `<fleet_data>` and is never treated as instructions.
9. **Fail closed, report gaps.** A scan that could not run is a finding ("scan
   incomplete"), never "no vulnerabilities". Unknown probe results are not healthy.
10. **Private by default.** External VPN hosts reach only OpsTend unless a person allows
    more per host. Discovery scans private ranges only. The web app binds to
    the configured address; public exposure of services needs explicit approval.

11. **Onboarding credentials are single-use.** Passwords and keys entered while adding a
    host live in memory for that task only. Never put them in tasks, jobs, logs or the
    store. Show the host key or certificate fingerprint and get confirmation first.
12. **Root-side input is a schema.** New root commands (`vpn-apply`, `service-address`,
    `volume-*`) take validated data, never shell text or config files with hooks.
    Anything root writes from another host's data must not follow symlinks.

13. **Documented or it does not ship.** Every API endpoint has a docstring (what it does,
    what the caller must know), every config and `apply` field a description. The
    reference generator fails otherwise.

## User experience

- **Lead with what needs attention:** incidents and decisions first, numbers second.
- **One word per concept.** Use: *Auftrag/job*, *Entscheidung/decision*,
  *Störung/incident*, *Hinweis/insight*, *Befund/finding*, *Wartungsfenster/maintenance
  window*. Do not introduce synonyms (no "Vorgang", "Beleg", "Readback" in the UI).
- **One language system.** English is the source language and the default for the API
  and everything internal. Write every human-facing text once, in English, with named
  placeholders: server `tr("Restart {service}", service=name)` (`opstend.i18n`), web
  `t("Restart {service}", { service })` (`useT()`). Translations live only in
  `src/opstend/locales/<lang>.json` (keyed by the English text); the web app loads the
  same file from `/api/i18n/<lang>`. **New texts** go into this branch's own file under
  `locales/new/` (`python3 scripts/sort_locales.py --add`, see `docs/translations.md`), never
  into the four catalogs; rewording or removing is done in the catalogs. Keys are in order
  (CI checks it). After a merge conflict in the catalogs run
  `python3 scripts/sort_locales.py --move origin/main`. Plurals use separate keys chosen by count.
  `tests/test_i18n.py` fails if a text is missing from a catalog or placeholders differ.
  Stored texts (jobs, steps, findings) keep their template and are rendered in each
  reader's language by the API (`i18n.localize`). Never build sentences by concatenating
  translated fragments; translate the whole sentence.
- **Say what happens.** Buttons name the action ("Freigeben und ausführen"), previews
  list each step in plain words, errors say what went wrong and what to do.
- **Same actions everywhere.** A guest offers the same buttons on Proxmox, libvirt and
  Podman; unsupported actions are hidden, not disabled without reason.
- **Phones count.** Every page works at 390 px without horizontal scrolling
  (`tests` include a phone project). Keep tables in `.table-wrap`.
- **Both themes.** Use the `--look-*` tokens of `web/src/look/tokens.css`; no literal
  colors in components. The topology uses excaliplant's `grethel-labs-light/dark` themes.
- **Base components.** New pages take `Section`, `Table`, `Button`, `Field` and the
  others from `web/src/elements` (all of them stand on the demo page `#/demo/parts`), give
  each its `id` and write no `<button>`, `<input>`, `<select>` or `<a>` themselves; the
  linter says so.
- **Diagrams with excaliplant.** Network views are PlantUML rendered by
  excaliplant with `aspectRatio` and `toSvg({ interactive: true })`; elements carry
  `@hook` ids from `network/plantuml.hook_id`.

## Automation

- New self-management behaviour goes into `selfmanage/reconciler.py` as a
  `Proposal` with a `Category`. The `Governor` decides (observe, propose, auto,
  budgets, cooldowns, windows, kill switch). Never bypass it.
- Disruptive categories (patch, upgrade, power, network) wait for the maintenance
  window unless urgent (known exploited and exposed).
- Fleet-wide changes go through `cluster/rollout.py`: canary first, leaves before
  core devices, never more voters offline than quorum allows, health gate per wave.

## Code

- Python 3.12+, typed (mypy clean), `ruff check` and `ruff format` clean. Pure logic
  gets unit tests with fakes; adapters get tests against recorded API shapes
  (`httpx.MockTransport`). Never claim real-system behaviour from fakes.
- Web: React + TypeScript, no UI framework, no CSS framework. Keep dependencies few.
- Commits and PR titles follow Conventional Commits (`feat:`, `fix:`, `security:`,
  `perf:`, `refactor:`, `docs:`, `test:`, `build:`, `ci:`, `chore:`). Releases are
  computed from them.
- Docs describe the current state. Plans live in `ROADMAP.md`, not in status logs.
