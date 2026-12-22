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
# LOCK_WAIT: seconds to wait for the package lock between two attempts (default 60).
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
    # A package installation runs as root (sudo): the time limit cannot stop its apt-get,
    # which keeps the package lock and would fail every further attempt. Only on the
    # runner, which is thrown away after the job. What it downloaded stays.
    if [ "${GITHUB_ACTIONS:-}" = true ]; then
        case " $* " in
        *" apt-get "* | *" --with-deps "*)
            sudo pkill -x apt-get || true
            waited=0
            while [ "$waited" -lt "${LOCK_WAIT:-60}" ] && sudo fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do
                sleep 1
                waited=$((waited + 1))
            done
            sudo dpkg --configure -a || true
            ;;
        esac
    fi
    sleep "${RETRY_PAUSE:-5}"
    attempt=$((attempt + 1))
done
