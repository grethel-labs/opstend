#!/bin/sh
# Fetch a container image before a job runs it: `docker run` would pull by itself and
# fail at the first answer of the registry. A passing error of the registry or the network
# (a 5xx, a timeout, a dropped connection, too many requests, a web page where the answer
# should be: the challenge or error page of a service in front of the registry, which docker
# may report as "denied"; or "unauthorized: authentication required", which a registry has
# answered for a public image pulled without a sign-in) is tried again, three times in all
# with a pause; any other error (an unknown image or tag, a denial of the registry itself)
# fails at once. Each failed attempt is in the log, and the step fails loudly in the end.
# When a passing error stays (Docker Hub limits downloads for hours), a copy saved
# earlier with `docker save` stands in, if there is one (IMAGE_COPY, a path).
# Usage: pull-image.sh IMAGE [PLATFORM]   (PULL_PAUSE: seconds before the second try,
# doubled after)
set -u
image="$1"
set -- ${2:+--platform "$2"}
pause="${PULL_PAUSE:-15}"
attempts=3
attempt=1
while :; do
    if said=$(docker pull "$@" "$image" 2>&1); then
        printf '%s\n' "$said" | tail -n 2
        exit 0
    fi
    printf 'Attempt %s of %s to fetch %s failed:\n%s\n' "$attempt" "$attempts" "$image" "$said"
    if ! printf '%s' "$said" | grep -qiE \
        'status: 5[0-9][0-9]|bad gateway|service unavailable|gateway time-?out|internal server error|timeout|timed out|connection reset|connection refused|unexpected eof|tls handshake|temporary failure|toomanyrequests|too many requests|<!doctype html|<html[ >]|unauthorized: authentication required'; then
        echo "::error::$image cannot be fetched: this is no passing error of the registry."
        exit 1
    fi
    if [ "$attempt" -ge "$attempts" ]; then
        if [ -f "${IMAGE_COPY:-}" ] && docker load -i "$IMAGE_COPY"; then
            echo "::warning::$image could not be fetched in $attempts attempts; the saved copy is used."
            exit 0
        fi
        echo "::error::$image could not be fetched in $attempts attempts."
        exit 1
    fi
    sleep "$pause"
    pause=$((pause * 2))
    attempt=$((attempt + 1))
done
