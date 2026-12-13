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

> $opstend-review Check the design and service contracts across repositories. Include
> recovery, open issues, PRs and branches. Test the demo and the supplied OpsTend URL.
> Report strengths, gaps and the most useful improvements.

The skill uses `uv run python scripts/system_review.py --github` with GitHub CLI access
and accepts additional local providers via repeated `--checkout PATH`. Omit `--github`
for a local inventory. For the optional browser check, supply `OPSTEND_REVIEW_URL` in
the environment. The skill describes HTTPS login, certificate trust and anonymous checks
for other apps. Keep credentials out of prompts and files. Reports stay local under
`.opstend-review/`.
