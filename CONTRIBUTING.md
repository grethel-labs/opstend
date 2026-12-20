# Contributing

1. Read `AGENTS.md` and the skills in `.claude/skills`.
2. Branch from `main`, keep changes focused, add tests.
3. Open a pull request with a Conventional Commit title (`feat: …`, `fix: …`).
4. CI must be green (`CI passed`). Merging releases automatically.

## Build and test

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Conventions, security rules and maintenance steps are written as skills for people and coding
agents: [`.claude/skills`](.claude/skills). Pull request titles follow Conventional Commits;
merging to `main` releases, signs and publishes automatically.

## Review the system across repositories

Start Codex in this checkout, for example in the VS Code terminal. Invoke the
[OpsTend review skill](.agents/skills/opstend-review/SKILL.md) with a request like this.

> $opstend-review Check shared adapters, core boundaries and service settings across
> repositories. Test installing an external app through Zorec, check the web app
> and trace Zorec through inference to the GPU where applicable. Review recovery,
> GitHub work, documentation, diagrams and project focus.
> Report strengths, gaps and the most useful improvements.

The skill uses `uv run python scripts/system_review.py --github` with GitHub CLI access
and accepts additional local providers via repeated `--checkout PATH`. Omit `--github`
for a local inventory. The [adapter checks](.agents/skills/opstend-review/references/portability.md#check-every-adapter)
cover the original files in OpsTend and in each service checkout. Add a directory
of downloaded adapter files per release with `--release-dir PATH`. The checks compare the
published JSON Schema and runtime model, flag ambiguous YAML and collect documentation
references for review. A Markdown mention alone cannot establish that the instructions work.

Every review explores the current web interface in a browser,
following the navigation it finds. The [usability tests](.agents/skills/opstend-review/references/usability.md)
measure how far a newcomer can get from a service idea to first use on desktop
and phone, which choices need help and how to recover from mistakes.

Supply `OPSTEND_REVIEW_URL` in the environment
to include an additional instance. Keep credentials out of prompts and files.
Reports stay local under `.opstend-review/`.
