"""Regression tests for the CI and signed release job graphs."""

import re
from collections import Counter
from pathlib import Path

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
    assert set(release["build"]["needs"]) == {"ci", "plan"}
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
