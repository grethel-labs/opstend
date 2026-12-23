#!/bin/sh
# A registry on this machine that holds the images of scripts/ci/images.txt, and Podman
# told to fetch docker.io from it and from nowhere else. An image the registry does not
# hold yet (a cache miss) is copied by its digest from Docker Hub, and if that fails from
# Google's mirror: the digest makes both the same content. An image that is not in the
# list cannot be fetched at all, so a test cannot quietly come to depend on Docker Hub.
# Some code goes on when an image cannot be fetched (the scan of a built image), so after
# the tests `--missing` fails the job if the registry was asked for one it did not hold.
#
# The code names tags, the list digests. A line that is new or differs from the list on
# main must show, before it is copied, that its tag leads to its digest today. An
# unchanged line is not asked about, so a tag that moved on fails no pull request;
# `--tags` (nightly) says which lines to change.
# Usage: test-registry.sh REGISTRY_BINARY DATA_DIRECTORY
#        test-registry.sh --missing DATA_DIRECTORY
#        test-registry.sh --tags
# (IMAGES, MAIN_IMAGES, REGISTRIES_CONF, TEST_REGISTRY_ADDRESS: other places, for the
# tests of this script)
set -eu
binary="$1"
data="${2:-}"
log="$data.log"
here="$(cd "$(dirname "$0")" && pwd)"
images="${IMAGES:-$here/images.txt}"
work="$(mktemp -d)"

listed() { grep -v '^#' "$images"; }

# Where the tag of $1 (host/name:tag) leads: sets `top` (the manifest the tag names) and
# `amd` (its linux/amd64 image). 2: there is no such tag; 1: the registry did not answer.
lookup() {
    if skopeo inspect --raw "docker://$1" >"$work/raw" 2>"$work/err"; then
        read -r top amd <<EOF
$(python3 -I -c '
import hashlib, json, sys
raw = sys.stdin.buffer.read()
amd = [m["digest"] for m in json.loads(raw).get("manifests", [])
       if m.get("platform", {}).get("os") == "linux" and m["platform"].get("architecture") == "amd64"]
print("sha256:" + hashlib.sha256(raw).hexdigest(), *amd[:1])' <"$work/raw")
EOF
        return 0
    fi
    grep -qiE 'manifest unknown|name unknown' "$work/err" && return 2
    return 1
}

if [ "$binary" = --tags ]; then
    listed >"$work/list"
    moved=0
    unasked=0
    while read -r image digest; do
        found=0
        lookup "$image" || found=$?
        if [ "$found" = 2 ]; then
            echo "::error::$image: Docker Hub has no such tag."
            moved=1
        elif [ "$found" != 0 ]; then
            cat "$work/err"
            echo "::warning::$image: Docker Hub could not be asked; this line is not checked."
            unasked=$((unasked + 1))
        elif [ "$digest" != "$top" ] && [ "$digest" != "$amd" ]; then
            echo "::error::$image has moved on; change its line in scripts/ci/images.txt to: $image ${amd:-$top}"
            moved=1
        else
            echo "$image: the tag leads to the listed digest."
        fi
    done <"$work/list"
    [ "$unasked" = 0 ] || echo "Lines not checked: $unasked."
    exit "$moved"
fi

if [ "$binary" = --missing ]; then
    if [ ! -f "$data.filled" ]; then
        echo "::error::the registry for the test images was not set up; nothing was checked."
        exit 1
    fi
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
address="${TEST_REGISTRY_ADDRESS:-127.0.0.1:5000}"
conf="${REGISTRIES_CONF:-/etc/containers/registries.conf.d/100-ci-test-images.conf}"
mkdir -p "$data"
rm -f "$data.filled"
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

# The list as main has it; without it every line counts as new.
if [ -n "${MAIN_IMAGES:-}" ]; then
    cp "$MAIN_IMAGES" "$work/main"
elif ! { git -C "$here" fetch --quiet --depth=1 origin main &&
    git -C "$here" show FETCH_HEAD:scripts/ci/images.txt; } >"$work/main" 2>/dev/null; then
    : >"$work/main"
fi

# Fails unless the tag of $1 leads to the digest $2 today, at Docker Hub or, when that
# does not answer, at the mirror.
tag_leads_to() {
    for asked in "$1" "mirror.gcr.io/${1#docker.io/}"; do
        found=0
        lookup "$asked" || found=$?
        if [ "$found" = 2 ]; then
            echo "::error::$1 is listed with $2, but ${asked%%/*} has no such tag."
            return 1
        fi
        [ "$found" = 0 ] || continue
        if [ "$2" = "$top" ] || [ "$2" = "$amd" ]; then
            return 0
        fi
        echo "::error::$1 is listed with $2, but the tag leads to ${amd:-$top} at ${asked%%/*} today."
        return 1
    done
    cat "$work/err"
    echo "::error::$1: neither Docker Hub nor the mirror could say where the tag leads."
    return 1
}

listed >"$work/list"
while read -r image digest; do
    name="${image#docker.io/}"
    if held "$name" "$digest"; then
        echo "$image: from the cache."
        continue
    fi
    if ! grep -qxF "$image $digest" "$work/main"; then
        tag_leads_to "$image" "$digest" || exit 1
        echo "$image: the tag leads to the listed digest."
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
done <"$work/list"

# No mirror entry, which would fall back to Docker Hub: docker.io is read from here.
printf '[[registry]]\nprefix = "docker.io"\nlocation = "%s"\ninsecure = true\n' "$address" \
    >"$work/registries.conf"
if [ -w "$(dirname "$conf")" ]; then
    cp "$work/registries.conf" "$conf"
else
    sudo install -D -m 0644 "$work/registries.conf" "$conf"
fi
echo "$(($(wc -l <"$log") + 1))" >"$data.filled"
