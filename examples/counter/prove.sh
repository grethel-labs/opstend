#!/bin/sh
# The proof of the test application, as a program for `opstend-lab run`:
#   opstend-lab run <local file> prove.sh app.py Containerfile
# `before` builds the image, tries every misbehaviour and saves values. The lab cuts the power.
# `after` compares what is still there.
set -eu

image=localhost/counter
url=http://127.0.0.1:8080

fail() {
    echo "FAILED: $*" >&2
    exit 1
}

run() {
    name=$1
    shift
    podman run -d --name "$name" -p 127.0.0.1:8080:8080 -v "$name:/data" "$@" "$image" >/dev/null
}

healthy() {
    for _ in $(seq 30); do
        curl -fs "$url/health" >/dev/null && return 0
        sleep 1
    done
    fail "no answer from /health"
}

before() {
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -qq -y podman curl >/dev/null
    podman build -q --build-arg VERSION=7 -t "$image" . >/dev/null

    run slow -e START_DELAY_S=5
    curl -fs "$url/health" >/dev/null && fail "a slow start answered at once"
    healthy
    podman rm -f slow >/dev/null
    echo "slow start: ok"

    run broken -e FAIL_START=1
    [ "$(podman wait broken)" = 1 ] || fail "the failing start did not fail"
    podman rm -f broken >/dev/null
    echo "failing start: ok"

    run stubborn -e IGNORE_STOP=1
    healthy
    begin=$(date +%s)
    podman stop -t 4 stubborn >/dev/null 2>&1
    took=$(($(date +%s) - begin))
    [ "$took" -ge 4 ] || fail "stop was obeyed after ${took}s"
    [ "$(podman inspect -f '{{.State.ExitCode}}' stubborn)" = 137 ] || fail "not killed"
    podman rm -f stubborn >/dev/null
    echo "ignored stop: ok, killed after ${took}s"

    run big -e MEMORY_MIB=200
    healthy
    held=$(awk '/^VmRSS/ {print int($2 / 1024)}' "/proc/$(podman inspect -f '{{.State.Pid}}' big)/status")
    [ "$held" -ge 200 ] || fail "holds only $held MiB"
    podman rm -f big >/dev/null
    echo "memory: ok, $held MiB"

    run counter
    healthy
    # Image and container are made certain here, so the power cut below tests the data of the application.
    sync
    curl -fs -d value=first "$url/count" >/dev/null
    curl -fs -d value=saved-before-the-power-cut "$url/count" >/dev/null
    curl -fs "$url/state" >expected
    sync expected
    echo "before: $(cat expected)"
}

after() {
    podman start counter >/dev/null
    healthy
    curl -fs "$url/state" >found
    echo "after: $(cat found)"
    curl -fs "$url/" | grep -q "Version 7" || fail "the page does not show the version"
    cmp -s expected found || fail "the data differs"
    echo "data is the same after the power cut"
}

case "${1:-}" in
before) before ;;
after) after ;;
*) fail "before or after" ;;
esac
