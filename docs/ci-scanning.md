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
installed by a pinned action. A file that does not match is never run; the job says that it
did not pass its check and does not fetch it again. The scanner that hosts run is a container
checked separately (see [Vulnerability data](vulnerability-data.md)).

## A new release

*Trivy releases* looks once a week and opens an issue when upstream has a newer version than
the one in `install-trivy.sh`. Nothing is taken over by itself. The pull request that moves
the pin:

1. `opstend verify-scanner --version <version> --index <digest>` checks upstream's signature
   of the image and prints the entry for `trivy_policy.json`; its signed index and bundles
   go into `trivy_evidence/`. Earlier releases stay approved while nodes may still run them.
2. `VERSION` and `SHA256` in `install-trivy.sh` (the archive's signature is checked by the
   script), the image in `images.py` and `scripts/ci/images.txt`. A test holds them together.
3. Upstream's security advisories are read, and the version is run once on a lab node.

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

## What blocks, and what does not

| Result | Pull request and merge queue | Release |
| --- | --- | --- |
| `HIGH` or `CRITICAL` secret or configuration finding | the job fails and with it *CI passed* | nothing is published |
| known vulnerability of an SBOM component | reported (the dependency audits are the blocking check) | reported |
| lower severity | reported | reported |
| the scan could not run (download, database or network, after three tries) | *Trivy could not check* is red; the merge is not held | published; the release notes say **Trivy: not checked** and *Trivy could not check* is red |

An outage of somebody else's server must not hold back an urgent security fix. What a
check that did run has found blocks all the same, also when another check could not run.
A release file that does not match `SHA256SUMS` blocks too.

**Findings are fixed in the code.** An exception is only for a proven false alarm: it
stands in the repository, in a reviewed `.trivyignore.yaml` with rule, path, reason and an
expiry date, approved one by one before it is added (the scan then names it with
`--ignorefile`). A finding is never hidden in the CI setup. There is no exception today.

## Testing the paths

`tests/test_trivy_report.py` feeds the script a synthetic secret, a synthetic
configuration finding, a clean report and a broken report, with and without enforcing;
`tests/test_trivy_gate.py` checks what the two workflows block.
