#!/bin/sh
# Run a step that waits on the network (a download, a package source, a lock sync) with its
# own time limit, and run it again if it fails or hangs, so one stuck connection costs
# minutes and not the job's whole limit. Only for preparation steps that can run twice
# without leaving half a state behind (a download overwrites its file, `uv sync` and
# `npm ci` start over); never for a test.
# Usage: retry.sh SECONDS ATTEMPTS COMMAND [ARGUMENT...]
#   SECONDS   time limit of one attempt (the command is stopped after it)
#   ATTEMPTS  how many times to try in all (package steps: see below)
# RETRY_PAUSE: seconds before the next try (default 5).
# LOCK_WAIT: seconds to wait for the package lock between two attempts (default 60).
# BUDGET: seconds all attempts of a package step have together (default 900).
set -u
limit="${1:?seconds}"
attempts="${2:?attempts}"
shift 2
# A package step (apt-get, --with-deps) on a slow mirror gets further with each attempt:
# it is tried up to twice as often, as long as the last attempt still downloaded something,
# and BUDGET seconds in all. From the second attempt the Azure mirror is left out
# (archive.ubuntu.com, already in the runner's list, takes over; apt checks signatures as
# before).
packages=
case " $* " in *" apt-get "* | *" --with-deps "*) packages=yes ;; esac
most=$attempts
[ -z "$packages" ] || most=$((attempts * 2))
downloaded() {
    sudo du -sbc "${ARCHIVES:-/var/cache/apt/archives}" "$HOME/.cache/ms-playwright" 2>/dev/null |
        awk 'END { print $1 + 0 }'
}
mirrors() {
    grep -oE '//[^/[:space:]]+' "${MIRRORS:-/etc/apt/apt-mirrors.txt}" 2>/dev/null |
        tr -d / | paste -sd ' ' -
}
start=$(date +%s)
attempt=1
while :; do
    before=0
    [ -z "$packages" ] || before=$(downloaded)
    began=$(date +%s)
    this=$limit
    if [ -n "$packages" ]; then
        left=$((${BUDGET:-900} - (began - start)))
        [ "$left" -ge "$this" ] || this=$((left > 0 ? left : 1))
    fi
    timeout -k 10 "$this" "$@"
    code=$?
    after=0
    if [ -n "$packages" ]; then
        after=$(downloaded)
        echo "Attempt $attempt of $most: mirrors $(mirrors), +$(((after - before) / 1000000)) MB, $(($(date +%s) - began)) s, exit code $code."
    fi
    [ "$code" -eq 0 ] && exit 0
    if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then
        echo "::warning::Attempt $attempt of $most of '$*' ran into its limit of $this seconds."
    else
        echo "::warning::Attempt $attempt of $most of '$*' failed with exit code $code."
    fi
    if [ "$attempt" -ge "$most" ] ||
        { [ "$attempt" -ge "$attempts" ] && [ "$after" -le "$before" ]; } ||
        { [ -n "$packages" ] && [ $(($(date +%s) - start)) -ge "${BUDGET:-900}" ]; }; then
        echo "::error::'$*' failed in $attempt attempts."
        exit "$code"
    fi
    # A package installation runs as root (sudo): the time limit cannot stop its apt-get,
    # which keeps the package lock and would fail every further attempt. Only on the
    # runner, which is thrown away after the job. What it downloaded stays.
    if [ -n "$packages" ] && [ "${GITHUB_ACTIONS:-}" = true ]; then
        sudo pkill -x apt-get || true
        waited=0
        while [ "$waited" -lt "${LOCK_WAIT:-60}" ] && sudo fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do
            sleep 1
            waited=$((waited + 1))
        done
        sudo dpkg --configure -a || true
        list="${MIRRORS:-/etc/apt/apt-mirrors.txt}"
        if grep -q '//archive\.ubuntu\.com' "$list" 2>/dev/null; then
            sudo sed -i '/azure\.archive\.ubuntu\.com/d' "$list"
        fi
    fi
    sleep "${RETRY_PAUSE:-5}"
    attempt=$((attempt + 1))
done
