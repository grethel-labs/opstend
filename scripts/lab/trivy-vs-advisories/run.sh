#!/bin/sh
# Reproduce the comparison of docs/design-trivy-vs-advisories.md in the lab.
# Needs: skopeo, podman, curl, python3, a running advisories service (own instance, not
# the fleet's) with ADVISORIES_URL and ADVISORIES_KEY, and the Trivy image by digest.
# Usage: run.sh <work-directory>      (images are listed in IMAGES below: name|reference)
set -eu
work="${1:?work directory}"
TRIVY=docker.io/aquasec/trivy@sha256:6fa071ef8daa2e58b90cbf1710bedca91adbb3bf98693533226f442035b836a6
IMAGES="py|docker.io/library/python@sha256:a02e9c5406c416c504d6c9a1a306ff4080c3173f1008d192f953bd20382a2d5c
node|docker.io/library/node@sha256:8d6421d663b4c28fd3ebc498332f249011d118945588d0a35cb9bc4b8ca09d9e
trivy|$TRIVY"
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$work/out" "$work/cache"
cd "$work"
# built.tar: a source-built image (Containerfile: python above + pip install of
# flask==2.0.1 requests==2.25.0 pyyaml==5.3.1), saved with `podman save`.
echo "$IMAGES" | while IFS='|' read -r name ref; do
  skopeo copy -q --override-arch amd64 --override-os linux "docker://$ref" "docker-archive:$name.tar"
done
t() { podman run --rm -q -v "$work:/w" -v "$work/cache:/root/.cache" -e TRIVY_DISABLE_TELEMETRY=1 "$TRIVY" "$@"; }
t image --download-db-only --quiet
cat "$work/cache/trivy/db/metadata.json"
for n in py node trivy built; do
  [ -f "$n.tar" ] || continue
  t image --input "/w/$n.tar" --format cyclonedx --quiet -o "/w/out/$n.cdx.json"
  t image --input "/w/$n.tar" --scanners vuln --skip-db-update --format json --quiet -o "/w/out/$n.trivy.json"
  curl -fsS -H "Authorization: Bearer $ADVISORIES_KEY" -H 'Content-Type: application/json' \
    --data-binary "@out/$n.cdx.json" "$ADVISORIES_URL/v1/report" -o "out/$n.adv.json"
  (cd "$work" && python3 "$here/compare.py" "$n")
done
