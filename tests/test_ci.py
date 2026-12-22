"""Regression tests for the CI and signed release job graphs."""

import ast
import os
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def jobs(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())["jobs"]


def test_parallel_checks_are_required_and_each_browser_project_runs_once():
    ci = jobs("ci.yml")
    required = set(ci["ci-ok"]["needs"])
    assert {"checks", "docs", "python", "cluster", "entry", "rehearsal", "browsers"} <= required
    matrix = ci["python"]["strategy"]["matrix"]
    assert matrix["half"] == [1, 2]
    assert set(matrix["python"]) == {row["python"] for row in matrix["include"]}
    config = (ROOT / "web/playwright.config.ts").read_text()
    projects = re.findall(r'^\s*\{ name: "([^"]+)"', config, re.MULTILINE)
    scheduled = ci["browsers"]["strategy"]["matrix"]["include"]
    # The prompt budget test reads the recordings made by the online demo server.
    assert any({"unit", "online-demo"} <= set(row["projects"].split()) for row in scheduled)
    assert Counter(projects) == Counter(
        name for row in scheduled for name in row["projects"].split()
    )


def test_shared_workflows_are_pinned_and_signing_waits_for_ci_and_plan():
    ci = jobs("ci.yml")
    release = jobs("release.yml")
    for job in (ci["checks"], ci["browsers"], release["plan"]):
        assert re.fullmatch(
            r"grethel-labs/repo-guard/\.github/workflows/[a-z-]+\.yml@[a-f0-9]{40}", job["uses"]
        )
    assert release["ci"]["uses"] == "./.github/workflows/ci.yml"
    assert "needs" not in release["plan"]
    assert set(release["build"]["needs"]) == {"ci", "plan", "proof"}
    assert "github.event_name == 'push'" in release["build"]["if"]
    assert "needs.build.result == 'success'" in release["publish"]["if"]


def test_browser_installs_read_only_ubuntus_package_sources():
    """`playwright install --with-deps` runs apt-get update; a package source the runner
    image adds for other tools (packages.microsoft.com answered 403) must not fail it. The
    shared browser workflow turns them off (grethel-labs/repo-guard#4);
    the docs job installs a browser itself and does the same, with the same script."""
    pinned = jobs("ci.yml")["browsers"]["uses"].rsplit("@", 1)[1]
    assert pinned != "2cdd51dd0d772c0a03393a4d98cb93e16574f6bb", "before the fix"
    steps = next(iter(jobs("docs.yml").values()))["steps"]
    names = [s.get("name", "") for s in steps]
    turned_off = names.index("Read only Ubuntu's package sources")
    install = next(i for i, s in enumerate(steps) if "playwright install" in s.get("run", ""))
    assert turned_off < install
    assert steps[turned_off]["env"]["SOURCES"] == "/etc/apt"
    assert "Turned off for this job" in steps[turned_off]["run"]


PULL = ROOT / "scripts/ci/pull-image.sh"


def pulled(tmp_path, answers, *args):
    """Run pull-image.sh with a stand-in `docker` that gives these answers in turn:
    (exit code, output). Returns the run and how often docker was asked."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for n, (code, said) in enumerate(answers, 1):
        (tmp_path / f"answer{n}").write_text(f"{code}\n{said}\n")
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f"n=$(($(cat {tmp_path}/count 2>/dev/null || echo 0) + 1)); echo $n > {tmp_path}/count\n"
        f'echo "$@" > {tmp_path}/args$n\n'
        f"code=$(head -n1 {tmp_path}/answer$n); tail -n +2 {tmp_path}/answer$n >&2; exit $code\n"
    )
    (bin_dir / "docker").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PULL_PAUSE": "0"}
    done = subprocess.run(["/bin/sh", str(PULL), "ubuntu:24.04", *args], env=env, capture_output=True,
                          text=True, check=False)  # fmt: skip
    asked = int((tmp_path / "count").read_text()) if (tmp_path / "count").exists() else 0
    return done, asked


BAD_GATEWAY = "docker: received unexpected HTTP status: 502 Bad Gateway"


def test_a_passing_registry_error_is_tried_again(tmp_path):
    done, asked = pulled(tmp_path, [(1, BAD_GATEWAY), (0, "Status: Downloaded newer image")])
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 2
    assert "Attempt 1 of 3 to fetch ubuntu:24.04 failed" in done.stdout


def test_an_image_for_another_platform_is_fetched_for_it(tmp_path):
    done, _ = pulled(tmp_path, [(0, "ok")], "linux/riscv64")
    assert done.returncode == 0
    assert (tmp_path / "args1").read_text().split() == [
        "pull",
        "--platform",
        "linux/riscv64",
        "ubuntu:24.04",
    ]


def test_three_passing_errors_fail_loudly(tmp_path):
    done, asked = pulled(tmp_path, [(1, BAD_GATEWAY)] * 3)
    assert done.returncode != 0 and asked == 3
    assert "::error::ubuntu:24.04 could not be fetched in 3 attempts" in done.stdout


def test_a_real_error_is_not_tried_again(tmp_path):
    done, asked = pulled(tmp_path, [(1, "Error response from daemon: manifest unknown")])
    assert done.returncode != 0 and asked == 1
    assert "::error::ubuntu:24.04 cannot be fetched" in done.stdout


def test_jobs_that_start_a_distribution_image_fetch_it_first():
    """`docker run` would pull by itself, without trying again; the jobs fetch the image
    first (scripts/ci/pull-image.sh) and then run it without pulling."""
    for workflow, name in (("ci.yml", "install"), ("ci.yml", "python-move"),
                           ("architectures.yml", "install")):  # fmt: skip
        steps = jobs(workflow)[name]["steps"]
        runs = [s.get("run", "") for s in steps]
        fetch = next(i for i, r in enumerate(runs) if "scripts/ci/pull-image.sh" in r)
        start = next(i for i, r in enumerate(runs) if "docker run" in r)
        assert fetch < start, (workflow, name)
        assert "docker run --rm --pull=never" in runs[start], (workflow, name)


RETRY = ROOT / "scripts/ci/retry.sh"


def retried(tmp_path, script, limit=2, attempts=3):
    """Run retry.sh around a shell snippet; `$n` is how often it has run (counted in a file)."""
    import subprocess

    body = f"n=$(($(cat {tmp_path}/n 2>/dev/null || echo 0) + 1)); echo $n > {tmp_path}/n; {script}"
    done = subprocess.run([str(RETRY), str(limit), str(attempts), "sh", "-c", body],
                          env={"PATH": "/usr/bin:/bin", "RETRY_PAUSE": "0"}, capture_output=True,
                          text=True, check=False, timeout=60)  # fmt: skip
    return done, int((tmp_path / "n").read_text())


def test_a_hanging_step_is_stopped_and_tried_again(tmp_path):
    done, runs = retried(tmp_path, '[ "$n" -ge 2 ] && exit 0; sleep 30')
    assert done.returncode == 0, done.stdout + done.stderr
    assert runs == 2
    assert "Attempt 1 of 3" in done.stdout and "ran into its limit of 2 seconds" in done.stdout


def test_a_failing_step_is_tried_again_and_fails_loudly_in_the_end(tmp_path):
    done, runs = retried(tmp_path, "exit 7")
    assert done.returncode == 7 and runs == 3
    assert "::error::" in done.stdout and "failed in 3 attempts" in done.stdout


def test_a_step_that_works_runs_once(tmp_path):
    done, runs = retried(tmp_path, "exit 0")
    assert done.returncode == 0 and runs == 1


def test_network_steps_of_the_workflows_go_through_the_retry_script():
    """A download, package source or lock sync has its own limit and is tried again."""
    for name in ("ci.yml", "release.yml", "docs.yml"):
        text = (ROOT / ".github/workflows" / name).read_text()
        for line in text.splitlines():
            if (
                re.search(
                    r"\b(curl -fsSL|apt-get (update|install)|uv sync|npm ci|playwright install)\b",
                    line,
                )
                and "#" not in line
                and "echo" not in line
            ):
                assert "retry.sh" in line, (name, line)


PROOF = ROOT / "scripts/ci/queue_proof.py"
REPOSITORY = "grethel-labs/opstend"


def queue_run(sha, tree, **changed):
    run = {
        "event": "merge_group",
        "status": "completed",
        "conclusion": "success",
        "head_sha": sha,
        "head_branch": "gh-readonly-queue/main/pr-1-abc",
        "head_repository": {"full_name": REPOSITORY},
        "head_commit": {"tree_id": tree},
        "html_url": "https://example.invalid/run/1",
    }
    return run | changed


def proof(tmp_path, answer, gh_exit=0):
    """Run queue_proof.py on a commit of its own, with a stand-in `gh` that answers with
    the runs `answer(sha, tree)` returns. Returns the run, its output and what gh was asked."""
    import json
    import subprocess
    import sys

    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
    sha, tree = (
        subprocess.run(
            [*git, "rev-parse", rev], check=True, capture_output=True, text=True
        ).stdout.strip()
        for rev in ("HEAD", "HEAD^{tree}")
    )
    (tmp_path / "answer").write_text(json.dumps({"workflow_runs": answer(sha, tree)}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        f'#!/bin/sh\necho "$@" >> {tmp_path}/asked\ncat {tmp_path}/answer\nexit {gh_exit}\n'
    )
    (bin_dir / "gh").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": sha,
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "PROOF_PAUSE": "0",
    }
    done = subprocess.run([sys.executable, "-I", str(PROOF)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    return done, (tmp_path / "output").read_text(), (tmp_path / "asked").read_text()


def test_a_successful_queue_run_of_this_commit_is_proof(tmp_path):
    done, output, asked = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree)])
    assert done.returncode == 0, done.stdout + done.stderr
    assert output == "proven=true\n"
    assert "actions/workflows/ci.yml/runs" in asked and "event=merge_group" in asked


@pytest.mark.parametrize(
    "changed",
    [
        {"event": "pull_request"},
        {"event": "workflow_dispatch"},
        {"conclusion": "failure"},
        {"conclusion": "cancelled"},
        {"head_sha": "0" * 40},
        {"head_commit": {"tree_id": "0" * 40}},
        {"head_repository": {"full_name": "someone/opstend"}},
        {"head_repository": None},
        {"head_branch": "feature"},
    ],
)
def test_any_other_run_is_no_proof(tmp_path, changed):
    done, output, _ = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree, **changed)])
    assert done.returncode == 0 and output == "proven=false\n", done.stdout + done.stderr


def test_queue_runs_that_contradict_each_other_are_no_proof(tmp_path):
    def two(sha, tree):
        return [queue_run(sha, tree), queue_run(sha, tree, conclusion="failure")]

    done, output, _ = proof(tmp_path, two)
    assert done.returncode == 0 and output == "proven=false\n", done.stdout + done.stderr


@pytest.mark.parametrize("gh_exit", [0, 1])
def test_no_run_and_no_answer_are_no_proof(tmp_path, gh_exit):
    done, output, _ = proof(tmp_path, lambda sha, tree: [], gh_exit)
    assert done.returncode == 0 and output == "proven=false\n", done.stdout + done.stderr


def test_a_queue_run_that_is_still_ending_is_waited_for_but_not_for_ever(tmp_path):
    running = {"status": "in_progress", "conclusion": None}
    done, output, asked = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree, **running)])
    assert done.returncode == 0 and output == "proven=false\n"
    assert len(asked.splitlines()) == 12


def release_runs(job, *, release="true", proven="false", event="push", **results):
    """Whether this release job starts, by its own `if:`. A job without a status function
    would be skipped whenever any job before it was skipped, so it must have one."""
    condition = jobs("release.yml")[job]["if"].removeprefix("${{").removesuffix("}}").strip()
    assert "!cancelled()" in condition, job
    values = {
        "needs.plan.outputs.release": release,
        "needs.proof.outputs.proven": proven,
        "github.event_name": event,
        "needs.plan.result": "success",
        "needs.ci.result": results.get("ci", "success"),
        "needs.build.result": results.get("build", "success"),
        "needs.publish.result": results.get("publish", "success"),
    }
    for name, value in values.items():
        condition = condition.replace(name, repr(value))
    condition = condition.replace("!cancelled()", "True").replace("&&", " and ")
    return truth(ast.parse(condition.replace("||", " or "), mode="eval").body)


def truth(node):
    """The value of an `if:` condition translated to Python: and, or, ==, != and constants."""
    if isinstance(node, ast.BoolOp):
        combine = all if isinstance(node.op, ast.And) else any
        return combine(truth(value) for value in node.values)
    if isinstance(node, ast.Compare):
        equal = truth(node.left) == truth(node.comparators[0])
        assert isinstance(node.ops[0], ast.Eq | ast.NotEq) and len(node.ops) == 1
        return equal if isinstance(node.ops[0], ast.Eq) else not equal
    assert isinstance(node, ast.Constant), ast.dump(node)
    return node.value


def test_a_release_without_a_proving_queue_run_runs_the_suite():
    assert release_runs("ci", proven="false")
    assert release_runs("ci", proven="")  # the proof job failed
    assert not release_runs("build", proven="false", ci="failure")
    assert not release_runs("build", proven="false", ci="skipped")
    assert release_runs("build", proven="false", ci="success")


def test_a_proven_commit_is_released_without_running_the_suite_again():
    assert not release_runs("ci", proven="true")
    assert release_runs("build", proven="true", ci="skipped")
    assert not release_runs("build", proven="true", ci="skipped", event="workflow_dispatch")
    assert release_runs("scan", proven="true", ci="skipped")
    assert release_runs("publish", proven="true", ci="skipped")
    assert release_runs("architectures", proven="true", ci="skipped")
    for job, before in (("scan", "build"), ("publish", "build"), ("architectures", "publish")):
        assert not release_runs(job, **{before: "skipped"}), job


def test_a_merge_with_nothing_to_publish_runs_no_suite():
    assert not release_runs("ci", release="false", proven="")
    assert not release_runs("build", release="false", ci="skipped")


def test_the_proof_may_only_read_and_asks_after_the_plan():
    release = jobs("release.yml")
    assert release["proof"]["permissions"] == {"contents": "read", "actions": "read"}
    assert release["proof"]["needs"] == "plan"
    assert set(release["ci"]["needs"]) == {"plan", "proof"}
    assert any("scripts/ci/queue_proof.py" in s.get("run", "") for s in release["proof"]["steps"])


def test_no_release_without_a_green_proof_or_a_green_suite():
    """No proof and a suite that failed: the build stays out, and so does every job after
    it, each by its own explicit condition (a proven release skips `ci`, so GitHub's
    implicit "everything before succeeded" cannot be relied on)."""
    assert release_runs("ci", proven="false")
    for suite in ("failure", "cancelled", "skipped"):
        assert not release_runs("build", proven="false", ci=suite), suite
    assert not release_runs("scan", ci="failure", build="skipped")
    assert not release_runs("publish", ci="failure", build="skipped")
    assert not release_runs("architectures", ci="failure", build="skipped", publish="skipped")


def left_over_installation(tmp_path, command, ci):
    """A first attempt that hangs and leaves behind a process `timeout` cannot reach (a new
    session, as root's apt-get is out of reach on the runner), holding a lock the next
    attempt needs. Returns the exit code, the attempts and what was asked to stop."""
    import contextlib
    import signal
    import subprocess

    lock, pid, stopped = (tmp_path / name for name in ("lock", "holder.pid", "stopped"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "sudo": 'exec "$@"',
        "dpkg": "exit 0",
        "pkill": f'echo "$@" > {stopped}; kill $(cat {pid})',
        "fuser": f"! flock -n {lock} true",
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    holder = f"exec 9>{lock}; flock 9; echo \\$\\$ > {pid}; exec sleep 30"
    body = (
        f"n=$(($(cat {tmp_path}/n 2>/dev/null || echo 0) + 1)); echo $n > {tmp_path}/n; "
        f'if [ "$n" -eq 1 ]; then setsid sh -c "{holder}" >/dev/null 2>&1 & sleep 30; fi; '
        f"flock -n {lock} true || exit 100"
    )
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "RETRY_PAUSE": "0", "LOCK_WAIT": "5",
           "GITHUB_ACTIONS": ci}  # fmt: skip
    try:
        done = subprocess.run([str(RETRY), "2", "3", "sh", "-c", body, *command], env=env,
                              capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    finally:
        if pid.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid.read_text()), signal.SIGKILL)
    runs = int((tmp_path / "n").read_text())
    return done.returncode, runs, stopped.read_text().strip() if stopped.exists() else ""


@pytest.mark.parametrize("command", [["apt-get", "install"], ["playwright", "--with-deps"]])
def test_a_left_over_package_installation_is_stopped_before_the_next_attempt(tmp_path, command):
    assert left_over_installation(tmp_path, command, "true") == (0, 2, "-x apt-get")


@pytest.mark.parametrize(("command", "ci"), [(["apt-get"], ""), (["curl"], "true")])
def test_nothing_is_stopped_outside_ci_or_for_another_step(tmp_path, command, ci):
    assert left_over_installation(tmp_path, command, ci) == (100, 3, "")


def test_the_architecture_tests_store_their_wheel_cache_once_per_lock_file():
    """A save on every run filled the repository's cache limit and pushed the others out."""
    steps = jobs("architectures.yml")["install"]["steps"]
    restore = next(s for s in steps if "actions/cache/restore@" in s.get("uses", ""))
    save = next(s for s in steps if "actions/cache/save@" in s.get("uses", ""))
    prefix = save["with"]["key"].removesuffix("-${{ github.run_id }}")
    assert prefix == restore["with"]["key"] and prefix.endswith("${{ hashFiles('uv.lock') }}")
    # Nothing restored for this lock file (none yet, an older lock, the weekly run
    # without a cache): save. Otherwise the cache already holds what this run built.
    assert save["if"] == (
        "${{ !startsWith(steps.cache.outputs.cache-matched-key, "
        "format('wheels-{0}-{1}-', strategy.job-index, hashFiles('uv.lock'))) }}"
    )
