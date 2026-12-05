# Working on OpsTend

## Keep the focus

OpsTend is a **self-managing system for a fleet of computers** across sites: it operates,
maintains and secures servers and applications; software arrives through **adapters built
with AI**; everything runs **sealed in** so that a break-in stays inside; people stay in
control with a simple app. The ideas and their honest status are in `docs/pillars.yaml`
(rendered into `README.md`, `docs/concept.md` and `ROADMAP.md`).

- Every change serves one of these ideas. If it serves none, question it first.
- Do not remove or hide a feature without the owner agreeing.
- Something is **done only when it runs on real systems**, tested through the live code
  path. Demo-only actions are listed in `actions.NOT_YET_LIVE` and refused on real systems.
- When a status changes, change `docs/pillars.yaml` in the same pull request and run
  `uv run python scripts/docs_reference.py`.

Read the skills before changing anything:

- `.claude/skills/opstend-guidelines` – security invariants, UX language, automation rules, code conventions
- `.claude/skills/opstend-maintenance` – layout, commands, CI, releases, dependencies
- `.claude/skills/opstend-integration` – adding or extending Proxmox, Linux, network sources (UniFi, SNMP, OPNsense, OpenWrt, MikroTik) or new integrations

Checks before every push: `uv run ruff check src tests`, `uv run ruff format --check src tests`,
`uv run mypy`, `uv run pytest`, `(cd web && npm run lint && npm run build && npm run test:e2e)`.
CI runs these side by side; a new check belongs in its own job or runs in parallel.
PR titles follow Conventional Commits; merging to `main` releases automatically.
Status and plans belong in `ROADMAP.md`.
