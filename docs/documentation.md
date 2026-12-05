# How these docs stay current

Documentation that is written once goes stale. OpsTend's docs are tied to the code in
four ways; a pull request that would make them wrong fails CI.

## 1. Generated from the code

Committed, so they read well on GitHub too. CI regenerates them and compares.

| Page | Source | Regenerate |
| --- | --- | --- |
| [HTTP API](reference/api.md) | endpoint docstrings, request models, required roles (from the running app's OpenAPI) | `uv run python scripts/docs_reference.py` |
| [`opstend apply`](reference/apply.md) and its [JSON schema](reference/apply.schema.json) | `declare/schema.py`; the example must validate | same |
| [Node configuration](reference/config.md) | `config.py`; `packaging/opstend.example.yaml` must validate | same |
| [Command line](reference/cli.md) | the argument parser | same |
| [OpsTend in detail](features.md) in every language: application catalog | `src/opstend/catalog/*.yaml` | same |
| The status table of every README, [What OpsTend is](concept.md) in every language, status in `ROADMAP.md` | `docs/pillars.yaml` and the list of demo-only actions | same |
| [Zorec's gestures](zorec.md) and the animated pictures | `web/src/components/mascot/art.ts`, the translation catalog | `(cd web && npm run docs)` |

**Undocumented does not ship:** the generator fails when an API endpoint has no
description or a configuration field is not explained.

## 2. Rendered from the running app at every release

The user guide (this site's *Anleitung* and *User guide*) and the README screenshots are
made by the `Docs` workflow from the exact code on `main`, with demo data: nothing to
re-take by hand, never out of date. `web/scripts/docs/guide-pages.mjs` says which views
are shown and what each number explains, in German and English.

## 3. Checked in every pull request

- The browser test `web/e2e/guide.spec.ts` opens every view of the guide in both
  languages. A renamed or removed element fails the build, so the explanation is
  updated together with the app.
- `tests/test_i18n.py`: every text exists in German, and the German app receives no
  untranslated text from the API.
- `tests/test_languages.py`: every translated page of these docs exists in every
  language and is in the menu, and keeps the headings, code blocks, inline code and links
  of its English page; links between pages lead to the page in the same language.
- `mkdocs build --strict`: no broken links in the site.

## 4. Written by hand

Operations, security and architecture describe decisions and are written by people (and
agents); the guidelines skill requires updating them with behaviour changes.

## Local preview

```sh
(cd web && npm ci && npm run build && node scripts/docs/ui-guide.mjs)
uv run --with mkdocs-material==9.8.2 mkdocs serve
```

## Languages

English comes first: the README, the start page of this site and the order of its menu.
German, French, Italian and Spanish each have a README (`README.<lang>.md`), a start page
(`docs/<lang>/index.md`), the page "What OpsTend is", the compatibility page, the
illustrated user guide and the pages on operations, application updates, backups,
disaster recovery, security, the threat model, secrets and vulnerability data (listed in
`tests/test_languages.py`); the other pages and the reference are English. A change to
one of those English pages needs the same change in its four translations, or the tests
fail.
All READMEs link to each other at the top, and the generator refuses one without those
links. The guide's texts in French, Italian and Spanish are in
`web/scripts/docs/translations.json`; a missing one stops the build. On the site,
the language menu in the header and the links at the top of the start pages remember the
choice (`docs/javascripts/language.js`); without one, a browser set to one of these
languages opens its start page. GitHub shows a README without scripts, so there the
choice is the link at the top - only light and dark follow the browser by themselves.
How the app's texts are translated, and the terms used: [translations](translations.md).
