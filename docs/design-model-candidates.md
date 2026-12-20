# Design: discovered model candidates

Status: draft, not built. Replaces pull request #337 (issue #252).
[design-model-table.md](design-model-table.md) wins where the two disagree.

## Where we are

The engine (grethel-labs/inference) already reads the Hugging Face repositories named in
the adapter setting `hub_catalog`, lists their revisions, and can verify named files in
quarantine (pins, GGUF structure, a whole-file YARA-X scan). OpsTend shows none of it.

**Verification is off in every installation today.** It needs
`INFERENCE_HUB_RULESET`, the path of a rules manifest with `rules.yar` beside it. No
adapter in `src/opstend/catalog/inference*.yaml` sets it, and the engine image ships the
YARA-X library but no rules. The engine therefore reports `scanner_disabled` and refuses
`POST /control/v1/admission` with 409. With this design, production shows candidates and
refreshes them, but **no discovered candidate can be added** until rules are delivered.
Manual adds are not affected.

## Goals

- `ModelTable` shows, per engine, the candidates it discovered: repository, revision,
  license, last check, files, admission and scan state.
- A person can refresh the listing and have the engine verify the files of a candidate.
- A verified candidate is added through `POST /api/model-table`, the same job as any
  add, and the server refuses it unless the engine reports those files as verified.

## Non-goals

- A list of hosted (gateway, subscription, cloud) models.
- Delivering or updating scanner rules.
- Changes to the engine. No new Zorec tools: a person starts verification.
- Candidates of a gateway with a built-in engine: its control port is internal, so it is
  not an engine to OpsTend (`provides: [ai-engine]` only).

## Anti-goals

- Reviving `model_catalog.install`, `curated()`, a second HTTP client, or deriving
  admission from the verification for engines of an older release.
- A second way to add a model, or a second list of shipped models.
- Treating "no scanner" or "incomplete coverage" as passed.
- Downloading or changing anything because a registry published a new revision.

## Constraints

- The engine keeps **one** verification, in memory. Verifying another set replaces it,
  and a container restart forgets it.
- Verification downloads the whole files. They stay in the engine's admission quarantine;
  the following add does not reuse them and downloads again. A 36 GB model is fetched
  twice and occupies the volume twice, and nothing removes the first copy.
- `hub_catalog` is empty by default (at most ten repositories): without it there are no
  candidates.
- Everything the registry says (names, license) is untrusted text. It also reaches
  viewers and the Zorec tool `model_table_list`; show it as data only.
- The engine's `malware_scan` on a listed file is about ClamAV (2 GiB limit); the
  YARA-X result is in `verification`. The page labels them separately.

## Rejected

- **Merging #337.** It builds a parallel catalog, API and client beside the model table.
- **Admission for every add.** Today manual adds would all stop working.
- **The server guessing that an add is a candidate** (repository and revision match a
  listing). It changes manual adds as soon as a repository is in `hub_catalog`.
- **A separate candidates endpoint.** `GET /api/model-table` already asks each engine,
  and the same answer holds the candidates.
- **Checking again when the job runs.** The pins in the job cannot change, and a later
  verification of another set would fail an approved job.

## Decisions

1. Admission is required for models added from discovered candidates only. Manual adds
   behave as today.
2. The add says where it comes from (`discovered: true`); the server then checks the
   engine's verification itself. This is a rule of the workflow, not a security
   boundary: the same files can still be added by hand, without the YARA-X scan.
3. It fails closed: no rules, no answer from the engine, or a lost verification means
   no add.
4. The templates stay OpsTend's reviewed ones (`model_table.templates()`).
5. Code: the calls go into `engine_control.Control`; the shaping of the answer and the
   gate into a new `model_candidates.py`; the page into `ModelTable`, reusing `AddModel`
   with repository and revision filled in.
6. Refresh and verify need the admin role; adding stays operator plus job approval.

## Interfaces

### `engine_control.Control`

- `models()` unchanged; its `discovery` and `discovery_verification` are now read.
- `refresh_discovery()`: `POST /control/v1/discovery/refresh`.
- `admit(repository, revision, files)`: `POST /control/v1/admission`.

### `GET /api/model-table` (viewer)

Each entry of `engines` that answered gains:

```text
discovery: {
  approved: [str],            # the setting hub_catalog
  scanner_ready: bool,        # false while the engine says scanner_disabled
  candidates: [{ repository, reference, revision, publisher, license, checked_at,
                 state: fresh|stale|unavailable|pending, error,
                 admission: pending|checking|verified|blocked, admission_reason,
                 requirements: {architecture, context_tokens},
                 artifacts: [{file, size_bytes, sha256, pin_state, malware_scan}] }],
  verification: null | { state: checking|done, repository, revision, files: [str],
                 verified: bool, error,
                 artifacts: [{sha256, size_bytes, state, reason, origin, malware_scan}] }
}
```

`malware_scan` passes only `state, scanner, scanner_version, rules_version,
rules_published_at, scanned_at, covered_bytes, findings, reason`. `admission` is the
engine's own word. `verification` is null when the engine says `idle` or
`scanner_disabled`.

### `POST /api/model-table/refresh` (admin)

`{engine}` → `202 {engine, state: "refreshing"}`.

### `POST /api/model-table/admit` (admin)

`{engine, repository, revision (40 hex), files (1 to 16)}` →
`202 {engine, state: "checking", repository, revision, files}`. Writes the audit record
`model_table.admit`. The page reads the table again every few seconds while the state is
`checking`.

### `POST /api/model-table` (operator)

New field `discovered: bool = false`. When true, all of these must hold on `engine`:

- `revision` is the full commit;
- `verification` is `done` and `verified`, for this `repository` and `revision`;
- the SHA-256 of every file the entry pins (model, draft head, artifacts, also those
  taken from `like`) is among `verification.artifacts` with `state: passed`.

The job's step then carries `admission: {engine, repository, revision, rules_version,
scanned_at}`, and `model_service.add` keeps it in the entry's `checks.admission`.

### Errors

As elsewhere in the API: the HTTP status and a translated `detail`; no new error codes.

| Status | When |
| --- | --- |
| 404 | no such engine |
| 422 | bad repository, revision or files; the engine answered 400 (listing not fresh, file without pins) |
| 409 | the engine answered 409 or does not know the route (older release): no rules, a verification running, no `hub_catalog`; an add with `discovered` whose files are not verified |
| 502 | the engine's control API did not answer or failed |

## Delivery

One pull request, then close #337. Files: `engine_control.py`, new
`model_candidates.py`, `api/model_service_api.py`, `model_replace.py`,
`web/src/pages/Inference.tsx`, the four locale files, `tests/contract/1.json`,
`docs/reference/api.md`, `docs/model-service.md`, tests.

Overlap with open pull requests (checked 2026-12-20): `engine_control.py`,
`model_service_api.py`, `model_replace.py` and `Inference.tsx` are touched by none
except #337. The locale files, the API contract and `api.md` are also changed by #414
and #418 to #424 in part, and locales by #405: expect to regenerate them on rebase.
#427 changes `model_service.py`, which this work does not.

## Needs the owner

1. Who provides the YARA-X rules and keeps them current (they expire after 45 days by
   default), and under which rule licenses? Proposal: an issue in grethel-labs/inference
   to ship or fetch a reviewed rule pack and set the variable in its adapters.
2. Ship this before that exists (candidates visible, adding them closed), or wait?
   Proposal: ship; the page says why verification is unavailable.
3. Is the double download acceptable, or should the engine first reuse the verified
   files? Proposal: fix in the engine together with the rules.
4. Is it acceptable that the same files can be added by hand without the scan
   (decision 2)?
