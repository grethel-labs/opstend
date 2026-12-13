# Trivy's vulnerability scanner against the Advisories service

Evaluation for issue 235, measured on 13 December 2026 in the lab. **Result: the
production data flow stays on the Advisories service; Trivy's native scanner adds no
actionable coverage for the application images OpsTend manages today.** Adoption needs a
separate decision (see [Recommendation](#recommendation)).

OpsTend runs Trivy only to *list* an image's contents (a CycloneDX document, no
database); the Advisories service says which of it has known flaws
([Vulnerability data](vulnerability-data.md)). The question: would Trivy's own scanner
(`--scanners vuln`, with its database) find more that matters?

## Method

The same bytes on both sides. Each image was copied by digest to an archive
(`skopeo copy --override-arch amd64`), and Trivy 0.76.2 (the pinned digest) read that
archive twice: once as `--format cyclonedx` (what OpsTend sends to the service) and once
as `--scanners vuln --format json` with its own database. Findings were reconciled by
package name (normalised), installed version and vulnerability identifier or alias.

| Name | Image | Kind |
| --- | --- | --- |
| `py` | `python@sha256:a02e9c54…` (3.9-slim, Debian 12.12) | registry; Debian packages and Python packages |
| `node` | `node@sha256:8d6421d6…` (18-alpine, Alpine 3.21) | registry; Alpine packages and npm packages |
| `trivy` | `aquasec/trivy@sha256:6fa071ef…` (Alpine 3.24, Go binary with 382 modules) | registry; Alpine and Go |
| `built` | built from source in the lab: the `py` image plus `pip install flask==2.0.1 requests==2.25.0 pyyaml==5.3.1` | in no registry |

Data freshness. Trivy database: `UpdatedAt 2026-12-13T01:11Z` (downloaded 04:57Z).
Advisories service (own instance, Alpine, Debian, PyPI, npm and Go only): refreshed
2026-12-13 04:55 to 04:57Z; newest records 12 December. The two sources were thus
about four hours apart.

## Results

| Image | Trivy | Advisories | Both | Trivy only | Advisories only |
| --- | ---: | ---: | ---: | ---: | ---: |
| `py` | 553 | 542 | 537 | 16 | 132 |
| `node` | 159 | 159 | 159 | 0 | 0 |
| `trivy` | 56 | 57 | 56 | 0 | 1 |
| `built` | 569 | 558 | 553 | 16 | 132 |

Counts are findings per package, version and identifier after merging aliases. By kind:

- **Alpine packages** (`node`, `trivy`): identical.
- **npm** (56 findings) and **Go modules** (13 of 382 modules): identical, except one
  Go module (`go.opentelemetry.io/otel` v1.46.0, CVE-2026-128086) that only the
  service knows: a data-age or source difference, not a Trivy-only capability.
- **PyPI** (11 and 27 findings): identical.
- **Debian packages**: the whole difference.
  - *Trivy only (16):* all `TEMP-…` identifiers, Debian's placeholders for issues that
    have no CVE yet (15 unfixed, "affected", severity low or unknown; one with a fix
    that probably is a CVE the service lists under its own id). They are no confirmed
    additional vulnerabilities.
  - *Advisories only (132):* real CVEs against packages such as `openssl`/`libssl3` (30
    each), `perl-base`, `libgnutls30`, `libpcre2-8-0` and `util-linux`. Five were checked
    against the Debian security tracker (CVE-2026-89156, CVE-2026-85091, CVE-2025-68160,
    CVE-2026-12087, CVE-2026-33846): the installed bookworm version is older than the
    fixed one in all five, so they are true. Why Trivy's database lacks them was not
    found (the sources are only hours apart); this is the one open question of the
    evaluation, and a reason to measure again with a newer database before relying on
    either side for Debian.

Duplicates, backports, unmatched packages: there were no duplicates after alias merging;
no backport mismatch showed (Debian fixed versions are compared by the distribution's own
versions on both sides); unmatched packages were only the `TEMP-` ids above.

## Cost

| | Trivy native | Advisories service |
| --- | --- | --- |
| Per image, scan | 0.9 to 1.5 s (database present) | 0.04 to 0.28 s for the report |
| Listing the contents | 1.0 to 2.1 s (needed on both sides) | |
| First load | database download 19 s, 1.9 GB on disk, for every ecosystem | 2.5 minutes, 575 MB for five ecosystems (all sixteen: 1.4 GB download, about 2 GB) |
| Where | every machine that scans needs the database; it comes from an OCI registry (`ghcr.io/aquasecurity/trivy-db`, mirror: `--db-repository`) | one place in the fleet; an HTTP service, data from OSV, KEV, EPSS |
| Offline | works with a cached database (`--skip-db-update`); the database is refreshed once a day upstream | works inside the network; its data host needs internet only for refresh |
| Extra for OpsTend | a database cache and a refresh job on every scanning host, plus a mirror for offline fleets | none (exists) |

Each additional scanning host would need 1.9 GB and a daily refresh for no extra
confirmed finding.

## Recommendation

1. Keep Advisories as the only source for application images.
2. If unfixed Debian issues without a CVE matter, add Debian's tracker as a feed of the
   Advisories service (it already has Arch's), not a second scanner on every host.
3. Where Trivy could add coverage, nothing was measured here: Java archives, .NET, Ruby,
   Rust, PHP, and distributions OSV does not cover (Photon, CBL-Mariner, Wolfi, Chainguard).
   Measure those with the same method (`scripts/lab/trivy-vs-advisories/run.sh`) before
   deciding. Findings combine without duplicates by the key used here: package, version,
   and the union of identifier and aliases; the service's record wins, Trivy's adds only
   what no alias matches.
4. Re-run with a fresh Trivy database to resolve the Debian question.

## Reproduce

`scripts/lab/trivy-vs-advisories/run.sh <directory>` with a service of your own
(`ADVISORIES_URL`, `ADVISORIES_KEY`; never the fleet's service) copies the images,
runs both sides and prints the reconciliation (`compare.py`). The decision is recorded
in the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
