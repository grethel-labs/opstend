#!/bin/sh
# A registry on this machine that holds the images of scripts/ci/images.txt, and Podman
# told to fetch docker.io from it and from nowhere else. An image the registry does not
# hold yet (a cache miss) is copied by its digest from Docker Hub, and if that fails from
# Google's mirror: the digest makes both the same content. An image that is not in the
# list cannot be fetched at all, so a test cannot quietly come to depend on Docker Hub.
# Some code goes on when an image cannot be fetched (the scan of a built image), so after
# the tests `--missing` fails the job if the registry was asked for one it did not hold.
# Usage: test-registry.sh REGISTRY_BINARY DATA_DIRECTORY
#        test-registry.sh --missing DATA_DIRECTORY
# (REGISTRIES_CONF, TEST_REGISTRY_ADDRESS: other places, for the tests of this script)
set -eu
binary="$1"
data="$2"
log="$data.log"
if [ "$binary" = --missing ]; then
    # From the line on at which the registry was full: asking for an image to see whether
    # it is held comes before that.
    missing=$(tail -n "+$(cat "$data.filled")" "$log" | grep -E 'manifest unknown|name unknown' || true)
    if [ -n "$missing" ]; then
        printf '%s\n' "$missing" | head -n 20
        echo "::error::a test asked for an image that scripts/ci/images.txt does not list."
        exit 1
    fi
    echo "Every image the tests asked for was served on this machine."
    exit 0
fi
here="$(cd "$(dirname "$0")" && pwd)"
address="${TEST_REGISTRY_ADDRESS:-127.0.0.1:5000}"
conf="${REGISTRIES_CONF:-/etc/containers/registries.conf.d/100-ci-test-images.conf}"
work="$(mktemp -d)"
mkdir -p "$data"
printf 'version: 0.1\nstorage:\n  filesystem:\n    rootdirectory: %s\nhttp:\n  addr: %s\n' \
    "$data" "$address" >"$work/config.yml"
# It serves the tests of the job; the runner ends it with the job.
# The registry reads every variable that begins with REGISTRY_ as configuration.
nohup env -i "$binary" serve "$work/config.yml" >"$log" 2>&1 &
tries=0
until curl -fs -o /dev/null "http://$address/v2/"; do
    tries=$((tries + 1))
    if [ "$tries" -ge 50 ]; then
        cat "$log"
        echo "::error::the registry for the test images did not start."
        exit 1
    fi
    sleep 0.2
done

held() {
    said=$(skopeo inspect --raw --tls-verify=false "docker://$address/$1" 2>/dev/null |
        sha256sum) || return 1
    [ "sha256:${said%% *}" = "$2" ]
}

grep -v '^#' "$here/images.txt" | while read -r image digest; do
    name="${image#docker.io/}"
    if held "$name" "$digest"; then
        echo "$image: from the cache."
        continue
    fi
    repository="${name%:*}"
    for source in "docker.io/$repository" "mirror.gcr.io/$repository"; do
        if "$here/retry.sh" 120 2 skopeo copy --quiet --preserve-digests --dest-tls-verify=false \
            "docker://$source@$digest" "docker://$address/$name"; then
            echo "$image: copied from $source."
            break
        fi
    done
    if ! held "$name" "$digest"; then
        echo "::error::$image ($digest) could be copied from neither Docker Hub nor the mirror."
        exit 1
    fi
done

# No mirror entry, which would fall back to Docker Hub: docker.io is read from here.
printf '[[registry]]\nprefix = "docker.io"\nlocation = "%s"\ninsecure = true\n' "$address" \
    >"$work/registries.conf"
if [ -w "$(dirname "$conf")" ]; then
    cp "$work/registries.conf" "$conf"
else
    sudo install -D -m 0644 "$work/registries.conf" "$conf"
fi
echo "$(($(wc -l <"$log") + 1))" >"$data.filled"
