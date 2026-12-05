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

