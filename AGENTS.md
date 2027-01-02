# Working on OpsTend

OpsTend is being rewritten on the branch `next`. The 1.x code is on `main`.

## Rules

- [Architecture](docs/architecture/README.md): what the finished system is, one file per area.
- [Conventions](docs/architecture/conventions.md): every rule has an id.
- [Enforcement](docs/architecture/enforcement.md): which check reports it.
- [Patterns](docs/architecture/patterns.md): what OpsTend is built from.

A check that is red is repaired in the code. Settings, exceptions and checks change in a pull request that
changes nothing else.

## Commands

| Command | What it does |
| --- | --- |
| `npm ci --prefix web` | installs the web dependencies, once |
| `cargo xtask fast` | every check of the gate |
| `cargo xtask fast --changed origin/next` | only what your changes affect |
| `cargo xtask violations` | proves the checks with intentional violations |
| `cargo xtask all` | both |
| `cargo xtask release` | what a release asks for in addition: all five languages |

The tools and their versions are in `enforcement/tools.toml`, `rust-toolchain.toml` and `.nvmrc`.

## Layout

The folder of a crate is its layer; the table is `enforcement/layers.toml`. Schemas and their examples are in
`contracts/`. Code, comments and commits are English. This repository is public.
