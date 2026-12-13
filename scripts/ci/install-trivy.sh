#!/bin/sh
# Install the pinned Trivy for CI, verified twice: the release archive must match the
# SHA-256 pinned here, and must carry upstream's Sigstore signature from the identity
# of Trivy's release workflow (needs `cosign`, installed by a pinned action before).
# Usage: install-trivy.sh <directory>   (prints nothing but errors; adds <directory>/trivy)
# Updating: change VERSION and SHA256 together (Renovate/hand), the check below stays.
set -eu

VERSION=0.76.2
SHA256=bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf # Linux-64bit.tar.gz
ASSET="trivy_${VERSION}_Linux-64bit.tar.gz"
BASE="https://github.com/aquasecurity/trivy/releases/download/v${VERSION}"
IDENTITY="https://github.com/aquasecurity/trivy/.github/workflows/reusable-release.yaml@refs/tags/v${VERSION}"
ISSUER="https://token.actions.githubusercontent.com"

dest="${1:?directory}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$dest"

curl -fsSL --retry 3 -o "$work/$ASSET" "$BASE/$ASSET"
curl -fsSL --retry 3 -o "$work/$ASSET.sigstore.json" "$BASE/$ASSET.sigstore.json"
echo "$SHA256  $work/$ASSET" | sha256sum -c - >/dev/null || {
  echo "Trivy archive does not match the pinned SHA-256" >&2
  exit 1
}
cosign verify-blob "$work/$ASSET" --bundle "$work/$ASSET.sigstore.json" \
  --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER" >/dev/null 2>&1 || {
  echo "Trivy archive has no valid upstream signature from $IDENTITY" >&2
  exit 1
}
tar -xzf "$work/$ASSET" -C "$dest" trivy
"$dest/trivy" --version | head -1
