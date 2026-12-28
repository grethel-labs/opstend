#!/bin/sh
# Install the pinned Trivy for CI, verified twice: the release archive must match the
# SHA-256 pinned here, and must carry upstream's Sigstore signature from the identity
# of Trivy's release workflow (needs `cosign`, installed by a pinned action before).
# Usage: install-trivy.sh <directory>   (prints nothing but errors; adds <directory>/trivy)
# Updating: change VERSION and SHA256 together (docs/ci-scanning.md), the checks stay.
# Exit 3: a file that does not pass them. Any other failure: it could not be fetched.
set -eu

VERSION=0.77.0
SHA256=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 # Linux-64bit.tar.gz
ASSET="trivy_${VERSION}_Linux-64bit.tar.gz"
BASE="https://github.com/aquasecurity/trivy/releases/download/v${VERSION}"
IDENTITY="https://github.com/aquasecurity/trivy/.github/workflows/reusable-release.yaml@refs/tags/v${VERSION}"
ISSUER="https://token.actions.githubusercontent.com"

dest="${1:?directory}"
command -v cosign >/dev/null || {
  echo "cosign is not installed" >&2
  exit 1
}
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$dest"

curl -fsSL --retry 3 -o "$work/$ASSET" "$BASE/$ASSET"
curl -fsSL --retry 3 -o "$work/$ASSET.sigstore.json" "$BASE/$ASSET.sigstore.json"
echo "$SHA256  $work/$ASSET" | sha256sum -c - >/dev/null || {
  echo "Trivy archive does not match the pinned SHA-256" >&2
  exit 3
}
cosign verify-blob "$work/$ASSET" --bundle "$work/$ASSET.sigstore.json" \
  --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER" >/dev/null 2>&1 || {
  echo "Trivy archive has no valid upstream signature from $IDENTITY" >&2
  exit 3
}
tar -xzf "$work/$ASSET" -C "$dest" trivy
"$dest/trivy" --version | head -1
