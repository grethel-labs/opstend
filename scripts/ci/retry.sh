#!/bin/sh
# Run a step that waits on the network (a download, a package source, a lock sync) with its
# own time limit, and run it again if it fails or hangs, so one stuck connection costs
# minutes and not the job's whole limit. Only for preparation steps that can run twice
# without leaving half a state behind (a download overwrites its file, `uv sync` and
# `npm ci` start over); never for a test.
# Usage: retry.sh SECONDS ATTEMPTS COMMAND [ARGUMENT...]
#   SECONDS   time limit of one attempt (the command is stopped after it)
#   ATTEMPTS  how many times to try in all
# RETRY_PAUSE: seconds before the next try (default 5).
set -u
limit="${1:?seconds}"
attempts="${2:?attempts}"
shift 2
attempt=1
while :; do
    timeout -k 10 "$limit" "$@"
    code=$?
    [ "$code" -eq 0 ] && exit 0
    if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then
        echo "::warning::Attempt $attempt of $attempts of '$*' ran into its limit of $limit seconds."
    else
        echo "::warning::Attempt $attempt of $attempts of '$*' failed with exit code $code."
    fi
    if [ "$attempt" -ge "$attempts" ]; then
        echo "::error::'$*' failed in $attempts attempts."
        exit "$code"
    fi
    sleep "${RETRY_PAUSE:-5}"
    attempt=$((attempt + 1))
done
