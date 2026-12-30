---
name: opstend-maintenance
description: How to work on OpsTend day to day – run the demo, test, debug CI, release, update dependencies and excaliplant, take screenshots. Use when asked to fix, extend, test, release or maintain OpsTend.
---

# Maintaining OpsTend

## Layout

```
src/opstend/            Python package (one name everywhere)
  core/                 models, store, audit log, jobs, policy, windows
  cluster/              raft consensus, placement, enrollment, node, discovery, rollout
  adapters/             proxmox, linux (all distros/archs), unifi, safe runner
  network/              network sources (sources/: contract, SNMP, OPNsense, OpenWrt,
                        MikroTik, merge), unified graph, insights, excaliplant PlantUML
  security/ updates/ selfmanage/ deploy/ zorec/
  onboarding/ vpn/ proxmox/   add hosts, site WireGuard, Proxmox clusters and HA
  workloads/            catalog, isolated Podman plans, moving, backups, image registry
  builder/              adapters a model writes: sources, draft rules, sealed trial, loop
  api/                  FastAPI app, auth; api/static is the built web app (not in git)
  actions.py            every job action + demo and live backends
  runtime.py            wires a node together and runs its loops
  agent.py              privileged host agent (root, Unix socket)
web/                    React PWA (Vite), e2e tests in web/e2e
  src/elements/         what every part of a page is (register, marks, page.index(), page.invoke())
  src/look/             the hand-drawn look: tokens, pen, outlines, movement
packaging/              install.sh, systemd and OpenRC units, example config
tests/                  unit tests; tests/integration = multi-process cluster test
```

## Everyday commands

```sh
uv sync                                   # Python env
(cd web && npm ci && npm run build)       # web app into src/opstend/api/static
uv run opstend demo                       # http://127.0.0.1:8080 with example data
(cd web && npm run dev)                   # live-reload UI against the demo on :8080
uv run pytest                             # unit tests, in parallel (-n 0 to debug one)
uv run pytest -m cluster -n 6 tests/integration   # three real nodes: failover, island mode (~5 min)
# the public entry against real Caddy and Pebble (binaries: see the job "entry" in ci.yml)
CADDY=… PEBBLE=… PEBBLE_CHALLTESTSRV=… uv run pytest -m entry -n 0 tests/integration/test_entry_caddy.py
(cd web && npm run lint)                   # oxlint: real mistakes fail
(cd web && npm run test:e2e -- --trace off)  # browser tests, desktop + phone (Chromium)
# CI also runs them with E2E_BROWSER=firefox and E2E_BROWSER=webkit (Safari's engine)
uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy
```

Before you push: all of the above green. CI runs the same plus installs the wheel on
Debian, Ubuntu, Fedora, Alpine, openSUSE and Arch on amd64 and arm64.

The merge queue runs every CI job on the very state it merges, except for documentation
(below); releases and the nightly run run everything. A pull request may run less (`scripts/ci/changes.py`; `scripts/ci/gate.py` decides
"CI passed"):

- Documentation only (`docs/**/*.md`, `mkdocs.yml`, top-level `*.md`): checks,
  documentation, Python 3.13 and the package. The merge queue does the same when its whole
  group, with every entry ahead, is only documentation, and when what an entry adds is only
  that while the queue's rule says ALLGREEN (`scripts/ci/queue_rule.py`; "CI passed" reads
  the rule again).
- Otherwise Python 3.12 and 3.13, WebKit, Firefox and the installation tests wait for the
  queue. They run on the pull request when it changes `web/`, `packaging/`, `.github/`,
  `scripts/ci/`, dependencies or `pyproject.toml`, comes from Dependabot, or has the label
  `ci:full` (add it, then "Re-run all jobs").

The dependency audit ("Known vulnerabilities in dependencies") is not part of "CI passed" on
purpose: a newly published CVE must not stop every merge. It still holds back a release,
because a red run of the queue proves nothing and the audit then fails in the release's own
run. Trivy is outside the gate too and only reports (`docs/ci-scanning.md`).

## Releasing (automatic)

Merging to `main` runs `.github/workflows/release.yml`: CI, only if something is to be
published and the merge queue has not already passed this commit
(`scripts/ci/queue_proof.py`) → the shared
[release-plan](https://github.com/grethel-labs/.github/blob/main/actions/README.md)
decides the version (feat → minor, fix/perf/security/refactor → patch, breaking →
major, before 1.0 the minor; the label `release:none` holds a merge back,
`release:patch|minor|major` raise it, a `Release-As: X.Y.Z` footer names it) → build → Sigstore signature and provenance →
GitHub release with `install.sh`, wheel and `SHA256SUMS`, and the Git tag `v1` moves to it → it starts the separate
**Architectures** workflow (install tests on armv7, ppc64le, s390x, riscv64 and 386
under QEMU; hours). Check that workflow after releases: it does not block them, so a
red run is only visible there and on the README badge. Nodes find the release, verify it and
update in waves (`opstend self-update`, rollout planner). Nobody tags or signs by hand.
To influence the version, choose the right PR title. From 1.0 on a breaking change makes
the next major version - avoid it (`docs/compatibility.md`, `tests/test_contract.py`).
A version can be named on purpose with the commit footer `Release-As: 1.0.0` (as
release-please does); notes in `docs/releases/<version>.md` lead its release notes.

## Dependencies

Dependabot opens grouped PRs weekly; patch and minor updates merge automatically when
CI is green. Major updates need a person: read the changelog, run the full checks.
excaliplant is pinned exactly in `web/package.json`; after updating, open the
topology in the demo, check both themes and run the e2e topology test.

## Debugging CI

- `ci-ok` is the required check; open the failing job, not the summary.
- e2e failures upload `web/test-results`; reproduce with
  `npx playwright test -g "<name>" --trace on`.
- Install failures: run the same `docker run … install.sh --wheel … --no-service`
  command locally with the image from the matrix.
- Cluster test failures: logs of each node are in the pytest tmp dir
  (`a/log`, `b/log`, `c/log`).

## Adding things

- **New action:** add description, category and FACTS in `actions.py`, implement it
  in `DemoBackend` and `LiveBackend`, add an API trigger or Zorec rule, test the job
  flow in `tests/test_api.py` and, if visible, in `web/e2e`.
- **New integration:** see the `opstend-integration` skill.
- **An import or a runtime name `tests/test_architecture.py` refuses:** solve it without; the
  lists in `tests/architecture/` only get shorter (`python3 scripts/architecture.py --prune`
  strikes what is gone). See `docs/design-code-architecture.md`.
- **A runtime changes (`workloads/backends/`, `lxc-guest`, `guest-vm`, `libvirt-vm`):** what it
  promises is a case in `tests/runtime_contract/`, for all four. Try the real thing with
  `scripts/lab/runtime-contract.sh` on a throwaway machine; stand-ins answer as we think it does.
- **New control on a page:** never a bare `<button>`, `<input>`, `<select>`, `<textarea>` or
  `<a>`: the lint allows them only in `web/src/elements/`. A new `api.post/put/del` is
  sorted into `web/e2e/changing-calls.json`; what only a person may do is recognised by
  `web/src/elements/person-only.ts`.
- **New insight:** a function in `network/analysis.py` returning `Insight`s with
  bilingual text and, if possible, a `fix` that maps to an action; add it to
  `analyze()` and a test in `tests/test_network.py`.

## Generated documentation

Parts of the docs are generated from code; CI fails when they are stale
(`npm run docs:check`). Run `(cd web && npm run docs)` after changing their sources:

| Output | Source |
| --- | --- |
| `docs/zorec.md`, `docs/de/zorec.md`, `docs/zorec/*.svg` | `web/src/components/mascot/art.ts`, `mascot.css`, `de.json` |
| README idea table, `docs/concept.md`, `docs/de/konzept.md`, status in `ROADMAP.md` | `docs/pillars.yaml`, `actions.NOT_YET_LIVE` (run `uv run python scripts/docs_reference.py`) |
| `docs/reference/*` (API, `apply` file, node config, CLI) | endpoint docstrings and route roles, `declare/schema.py`, `config.py`, `cli.py` (run `uv run python scripts/docs_reference.py`) |

A new gesture or mood needs a title and a "when" text in `art.ts` and its German text.

## Documentation site

`mkdocs.yml` + `docs/`; published by `.github/workflows/docs.yml` on every push to
`main`. The annotated user guide is generated from `web/scripts/docs/guide-pages.mjs`
(German and English). When you add a page or change what people see, add or update its
view there; `e2e/guide.spec.ts` fails when a marked element disappears. See
`docs/documentation.md`.

## Screenshots for README and reviews

`node web/scripts/screenshots.mjs` (with the demo running on :8080) writes
`docs/screenshots/*.png` at 1440×900 and phone size.
