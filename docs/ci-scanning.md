# Trivy checks in CI

What Trivy adds to the checks OpsTend already runs on what it builds and ships. The
existing audits stay: `pip-audit` and `npm audit` of the locked dependencies, the two
CycloneDX SBOMs, and the Sigstore signature of the release manifest. Trivy looks at
different things: source, configuration, and the final files.

## The scanner

One pinned Trivy, installed by `scripts/ci/install-trivy.sh`. The script checks the
release archive against a SHA-256 pinned in the script, and against upstream's Sigstore
bundle with the identity of Trivy's release workflow
(`.../reusable-release.yaml@refs/tags/v<version>`, issuer GitHub Actions) with `cosign`,
installed by a pinned action. A mismatch stops the job. To update: change `VERSION` and
`SHA256` together, from the release page. The scanner that hosts run is a container
checked separately (see [Vulnerability data](vulnerability-data.md)).

## What runs, and what it can touch

| Where | What | Credentials |
| --- | --- | --- |
| `CI` job *Trivy (secrets and configuration)*, every pull request and every push to `main` | secret and configuration checks of the repository: Containerfiles, workflows, shell, YAML | read-only token; nothing is signed or published |
| `Release` job *Trivy check of the release files*, before publishing | the exact files the build made (below) | read-only token; the signing and publishing jobs are separate |

The scanning jobs have no `id-token`, `attestations` or `contents: write` permission and
no checkout credentials.

### Release files

First `sha256sum --check` of `SHA256SUMS` (the same manifest that is signed) and the
publish job checks it again, so the scanned bytes are the published bytes.

| Asset | Checks |
| --- | --- |
| `opstend-<v>-py3-none-any.whl`, unpacked (includes the bundled web app) | secrets, configuration |
| sdist, unpacked | secrets, configuration |
| `opstend-hermes-plugin.tar.gz`, unpacked | secrets, configuration |
| `opstend-paperclip-connector.tar.gz`, unpacked | secrets, configuration |
| `install.sh` | secrets, configuration |
| `opstend-<v>-python.cdx.json`, `opstend-<v>-web.cdx.json` | known vulnerabilities of the listed components (Trivy's own database) |
| `SHA256SUMS` and its signature | not scanned: signed, and checked above |

The job publishes `evidence.json` as an artifact (`trivy-release-report`): the scanner
version, the result per check and the digests from `SHA256SUMS`. It holds no finding
text beyond counts.

## What leaves the job

`scripts/ci/trivy_report.py` shows rule, severity, file, line and title. It never copies
Trivy's `Match`, `Code` or `Layer` fields, which can contain the secret itself. A report
that is missing or unreadable is a *failed scan* (exit 2, an error annotation), shown
apart from *findings* and *clean*; it is never counted as clean.

## Baseline first, enforcement later

Until a baseline exists findings are reported, not blocking. Policy before enforcement is
switched on (`--enforce SEVERITY` of the script):

- threshold: `HIGH` and `CRITICAL` secrets and configuration findings block; vulnerabilities
  of SBOM components stay reported (the dependency audits are the blocking check for them);
- exceptions: only in the repository, in a reviewed file with rule, path, reason and an
  expiry date; never by hiding a finding in the CI setup;
- the release job keeps `continue-on-error` until the first enforced run is green, then it
  becomes a blocking gate of `publish`.

On pull requests a scan that could not run fails the job. On `main` (the release's own
run) the job never holds a release back in the baseline phase.

## Testing the paths

`tests/test_trivy_report.py` feeds the script a synthetic secret, a synthetic
configuration finding, a clean report and a broken report, in baseline and enforcing
mode.
