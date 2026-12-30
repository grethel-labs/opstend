"""Regression tests for the CI and signed release job graphs."""

import ast
import json
import os
import re
import shutil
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
    # Every version unless the script says documentation only, also when it failed to say.
    assert matrix["python"] == (
        '${{ fromJSON(needs.changes.outputs.pythons || \'["3.12", "3.13", "3.15"]\') }}'
    )
    config = (ROOT / "web/playwright.config.ts").read_text()
    projects = re.findall(r'^\s*\{ name: "([^"]+)"', config, re.MULTILINE)
    scheduled = [
        row
        for job in ("browsers", "browsers-more")
        for row in ci[job]["strategy"]["matrix"]["include"]
    ]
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


def pulled(tmp_path, answers, *args, **variables):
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
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PULL_PAUSE": "0", **variables}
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


def test_a_saved_copy_stands_in_when_the_registry_keeps_refusing(tmp_path):
    copy = tmp_path / "image.tar"
    copy.write_bytes(b"saved")
    limited = (1, "toomanyrequests: You have reached your unauthenticated pull rate limit")
    done, asked = pulled(tmp_path, [limited] * 3 + [(0, "Loaded image")], IMAGE_COPY=str(copy))
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 4
    assert (tmp_path / "args4").read_text().split() == ["load", "-i", str(copy)]
    assert "::warning::" in done.stdout


def test_a_saved_copy_does_not_hide_a_real_error(tmp_path):
    copy = tmp_path / "image.tar"
    copy.write_bytes(b"saved")
    done, asked = pulled(tmp_path, [(1, "manifest unknown")], IMAGE_COPY=str(copy))
    assert done.returncode != 0 and asked == 1


def test_a_real_error_is_not_tried_again(tmp_path):
    done, asked = pulled(tmp_path, [(1, "Error response from daemon: manifest unknown")])
    assert done.returncode != 0 and asked == 1
    assert "::error::ubuntu:24.04 cannot be fetched" in done.stdout


# The service in front of Docker Hub answered with its challenge page, and docker reports
# that as "denied" (seen in a merge queue run).
CHALLENGE = (
    'Error response from daemon: Head "https://registry-1.docker.io/v2/library/ubuntu/manifests/24.04": '
    'denied: <!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title></head></html>'
)


@pytest.mark.parametrize(
    "page", [CHALLENGE, "error parsing HTTP 403 response body: <html>\r\n<head>"]
)
def test_a_web_page_instead_of_the_registrys_answer_is_tried_again(tmp_path, page):
    done, asked = pulled(tmp_path, [(1, page), (0, "Status: Downloaded newer image")])
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 2


def test_the_saved_copy_stands_in_when_the_web_page_stays(tmp_path):
    copy = tmp_path / "image.tar"
    copy.write_bytes(b"saved")
    done, asked = pulled(
        tmp_path, [(1, CHALLENGE)] * 3 + [(0, "Loaded image")], IMAGE_COPY=str(copy)
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 4


# The registry asked for a sign-in on a pull of a public image (seen in a merge queue run).
NO_SIGN_IN = "Error response from daemon: unauthorized: authentication required"


def test_a_pull_that_asks_for_a_sign_in_is_tried_again(tmp_path):
    done, asked = pulled(tmp_path, [(1, NO_SIGN_IN), (0, "Status: Downloaded newer image")])
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 2


def test_the_saved_copy_stands_in_when_the_sign_in_is_still_asked_for(tmp_path):
    copy = tmp_path / "image.tar"
    copy.write_bytes(b"saved")
    done, asked = pulled(
        tmp_path, [(1, NO_SIGN_IN)] * 3 + [(0, "Loaded image")], IMAGE_COPY=str(copy)
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert asked == 4
    assert (tmp_path / "args4").read_text().split() == ["load", "-i", str(copy)]


def test_a_sign_in_that_is_still_asked_for_fails_loudly_without_a_copy(tmp_path):
    done, asked = pulled(tmp_path, [(1, NO_SIGN_IN)] * 3)
    assert done.returncode != 0 and asked == 3
    assert "::error::ubuntu:24.04 could not be fetched in 3 attempts" in done.stdout


@pytest.mark.parametrize(
    "denial",
    [
        "Error response from daemon: denied: requested access to the resource is denied",
        'Error response from daemon: {"errors":[{"code":"DENIED","message":"access forbidden"}]}',
        "Error response from daemon: pull access denied for nothing, repository does not exist",
    ],
)
def test_a_denial_of_the_registry_itself_still_fails_at_once(tmp_path, denial):
    done, asked = pulled(tmp_path, [(1, denial)])
    assert done.returncode != 0 and asked == 1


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


def listed_images():
    lines = (ROOT / "scripts/ci/images.txt").read_text().splitlines()
    return dict(line.split() for line in lines if line and not line.startswith("#"))


def test_every_docker_hub_image_of_the_host_tests_is_served_on_the_runner():
    """A job on a real host fetches docker.io from a registry that holds exactly these
    images (scripts/ci/test-registry.sh): one that the code names and the list lacks
    would fail there, so it is noticed here first."""
    from opstend.security import images as scans
    from opstend.workloads import ingress, plan
    from opstend.workloads.backends import podman
    from opstend.workloads.catalog import load_builtin

    catalog = load_builtin()
    named = {catalog[name].services[0].image for name in ("caddy", "whoami")}
    named |= {podman.PROBE_IMAGE, plan.EGRESS_PROXY_IMAGE, ingress.IMAGE}
    scanner, pinned = scans.TRIVY.split("@")
    assert listed_images()[scanner] == pinned
    containerfile = (ROOT / "tests/integration/source-build/Containerfile").read_text()
    named |= set(re.findall(r"^FROM (\S+)", containerfile, re.MULTILINE))
    images = listed_images()
    assert named <= set(images), named - set(images)
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", digest) for digest in images.values())


def test_the_host_jobs_get_their_images_before_their_tests():
    ci = jobs("ci.yml")
    for name, test in (("entry", "test_entry_host.py"), ("rehearsal", "test_rehearsal_host.py"),
                       ("build-from-source", "test_build_host.py")):  # fmt: skip
        steps = ci[name]["steps"]
        images = next(
            i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/test-images"
        )
        run = next(i for i, s in enumerate(steps) if test in s.get("run", ""))
        checked = next(
            i for i, s in enumerate(steps) if "test-registry.sh --missing" in s.get("run", "")
        )
        assert images < run < checked, name


def test_the_contract_of_the_runtimes_runs_with_real_programs():
    """Podman on every pull request, after the images are there; a virtual machine and
    Fedora with SELinux every night and when what makes them changes."""
    steps = jobs("ci.yml")["rehearsal"]["steps"]
    podman = next(i for i, s in enumerate(steps) if "tests/runtime_contract" in s.get("run", ""))
    images = next(
        i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/test-images"
    )
    checked = next(
        i for i, s in enumerate(steps) if "test-registry.sh --missing" in s.get("run", "")
    )
    assert images < podman < checked and steps[podman]["env"] == {"OPSTEND_CONTRACT": "podman"}
    assert jobs("nightly.yml")["contract"] == {"uses": "./.github/workflows/runtime-contract.yml"}
    text = (ROOT / ".github/workflows/runtime-contract.yml").read_text()
    changes = yaml.safe_load(text)[True]["pull_request"]["paths"]  # YAML reads `on` as true
    for name in changes:
        assert (ROOT / name.removesuffix("/**")).exists(), name
    ran = [s.get("run", "") for j in jobs("runtime-contract.yml").values() for s in j["steps"]]
    assert "scripts/ci/fedora-vm.sh" in ran and "scripts/ci/fedora-vm.sh" in changes
    # The cache ci.yml fills: a key of its own would never be found.
    key = re.compile(r"key: (test-images-.*)")
    action = (ROOT / ".github/actions/test-images/action.yml").read_text()
    assert set(key.findall(text)) == set(key.findall(action))


REGISTRY = ROOT / "scripts/ci/test-registry.sh"


def tags_asked(tmp_path, listed, hub):
    """Run `test-registry.sh --tags` with a stand-in `skopeo`: `hub` is what Docker Hub
    answers, the manifest of the tag or the words of an error."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "answer").write_text(hub)
    (bin_dir / "skopeo").write_text(
        f"#!/bin/sh\nif grep -q schemaVersion {tmp_path}/answer; then cat {tmp_path}/answer\n"
        f"else cat {tmp_path}/answer >&2; exit 1; fi\n"
    )
    (bin_dir / "skopeo").chmod(0o755)
    (tmp_path / "images.txt").write_text(f"docker.io/library/caddy:2 {listed}\n")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "IMAGES": str(tmp_path / "images.txt")}
    return subprocess.run(["/bin/sh", str(REGISTRY), "--tags"], env=env, capture_output=True,
                          text=True, check=False, timeout=60)  # fmt: skip


AMD = "sha256:" + "a" * 64
INDEX = json.dumps(
    {
        "schemaVersion": 2,
        "manifests": [{"digest": AMD, "platform": {"os": "linux", "architecture": "amd64"}}],
    }
)


def test_the_nightly_tag_check_accepts_the_digest_the_tag_leads_to(tmp_path):
    done = tags_asked(tmp_path, AMD, INDEX)
    assert done.returncode == 0 and "leads to the listed digest" in done.stdout, done.stdout


def test_the_nightly_tag_check_names_the_line_to_change(tmp_path):
    done = tags_asked(tmp_path, "sha256:" + "b" * 64, INDEX)
    assert done.returncode == 1
    assert f"to: docker.io/library/caddy:2 {AMD}" in done.stdout


def test_the_nightly_tag_check_does_not_call_an_unanswered_line_checked(tmp_path):
    done = tags_asked(tmp_path, AMD, "toomanyrequests: You have reached your pull rate limit")
    assert done.returncode == 0, done.stdout
    assert "::warning::" in done.stdout and "Lines not checked: 1." in done.stdout
    assert "leads to the listed digest" not in done.stdout


def test_a_job_whose_registry_was_never_filled_has_not_been_checked(tmp_path):
    import subprocess

    done = subprocess.run(["/bin/sh", str(REGISTRY), "--missing", str(tmp_path / "data")],
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    assert done.returncode == 1 and "nothing was checked" in done.stdout, done.stdout


def filled_with_a_new_line(tmp_path, listed, hub):
    """Run `test-registry.sh` to fill its registry, with a line that main does not have:
    stand-ins for the registry, `curl` and `skopeo`, which knows only Docker Hub's answer
    for the tag. Returns the run and what `skopeo` was asked to copy."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "answer").write_text(hub)
    (bin_dir / "curl").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "registry").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "skopeo").write_text(
        f'#!/bin/sh\nif [ "$1" = copy ]; then echo "$@" >>{tmp_path}/copied; exit 1; fi\n'
        'case "$*" in *127.0.0.1*) exit 1 ;; esac\n'
        f"if grep -q schemaVersion {tmp_path}/answer; then cat {tmp_path}/answer\n"
        f"else cat {tmp_path}/answer >&2; exit 1; fi\n"
    )
    for stand_in in bin_dir.iterdir():
        stand_in.chmod(0o755)
    (tmp_path / "images.txt").write_text(f"docker.io/library/caddy:2 {listed}\n")
    (tmp_path / "main.txt").write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "IMAGES": str(tmp_path / "images.txt"),
        "MAIN_IMAGES": str(tmp_path / "main.txt"),
        "REGISTRIES_CONF": str(tmp_path / "registries.conf"),
        "RETRY_PAUSE": "0",
    }
    done = subprocess.run(
        ["/bin/sh", str(REGISTRY), str(bin_dir / "registry"), str(tmp_path / "data")],
        env=env, capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    copied = tmp_path / "copied"
    return done, copied.read_text() if copied.exists() else ""


def test_a_new_line_with_a_digest_its_tag_does_not_lead_to_is_not_copied(tmp_path):
    done, copied = filled_with_a_new_line(tmp_path, "sha256:" + "b" * 64, INDEX)
    assert done.returncode == 1 and f"the tag leads to {AMD}" in done.stdout, done.stdout
    assert copied == ""


def test_a_new_line_with_a_tag_that_does_not_exist_is_not_copied(tmp_path):
    done, copied = filled_with_a_new_line(tmp_path, AMD, "reading manifest 2: manifest unknown")
    assert done.returncode == 1 and "docker.io has no such tag" in done.stdout, done.stdout
    assert copied == ""


def test_a_new_line_whose_tag_leads_to_its_digest_is_copied(tmp_path):
    done, copied = filled_with_a_new_line(tmp_path, AMD, INDEX)
    assert "the tag leads to the listed digest" not in done.stdout or AMD in copied
    assert f"docker://docker.io/library/caddy@{AMD}" in copied, done.stdout + done.stderr


RETRY = ROOT / "scripts/ci/retry.sh"


def retried(tmp_path, script, limit=2, attempts=3):
    """Run retry.sh around a shell snippet; `$n` is how often it has run.

    Every run leaves a file of its own, so a run that is stopped at its limit cannot take
    the count with it (a single counter file is emptied before it is written)."""
    import subprocess

    body = f": > {tmp_path}/run.$$; set -- {tmp_path}/run.*; n=$#; {script}"
    done = subprocess.run([str(RETRY), str(limit), str(attempts), "sh", "-c", body],
                          env={"PATH": "/usr/bin:/bin", "RETRY_PAUSE": "0"}, capture_output=True,
                          text=True, check=False, timeout=60)  # fmt: skip
    return done, len(list(tmp_path.glob("run.*")))


def test_a_hanging_step_is_stopped_and_tried_again(tmp_path):
    done, runs = retried(tmp_path, '[ "$n" -ge 2 ] && exit 0; sleep 30')
    assert done.returncode == 0, done.stdout + done.stderr
    assert runs == 2, done.stdout + done.stderr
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
        "id": 1,
        "head_sha": sha,
        "head_branch": "gh-readonly-queue/main/pr-1-abc",
        "head_repository": {"full_name": REPOSITORY},
        "head_commit": {"tree_id": tree},
        "html_url": "https://example.invalid/run/1",
    }
    return run | changed


def proof(tmp_path, answer, gh_exit=0, jobs_of_run=None):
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
    listed = jobs_of_run or {"CI passed": "success", "Dependency review": "skipped"}
    (tmp_path / "jobs").write_text(
        json.dumps(
            {
                "total_count": len(listed),
                "jobs": [{"name": n, "conclusion": c} for n, c in listed.items()],
            }
        )
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        f'#!/bin/sh\ncase "$2" in */jobs*) cat {tmp_path}/jobs; exit {gh_exit} ;; esac\n'
        f'echo "$@" >> {tmp_path}/asked\ncat {tmp_path}/answer\nexit {gh_exit}\n'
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
        "needs.scan.result": results.get("scan", "success"),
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


def test_a_queue_run_that_left_jobs_out_is_no_proof(tmp_path):
    """A documentation-only run of the queue tested less than a release needs."""
    listed = {"CI passed": "success", "Cluster failover (3 processes)": "skipped"}
    done, output, _ = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree)], jobs_of_run=listed)
    assert done.returncode == 0 and output == "proven=false\n", done.stdout + done.stderr


@pytest.mark.parametrize(
    "job", ["webkit (safari) / test", "Install on debian:13 (amd64)", "${{ matrix.browser }}"]
)
def test_a_run_that_left_work_for_later_is_no_proof(tmp_path, job):
    listed = {"CI passed": "success", "Dependency review": "skipped", job: "skipped"}
    done, output, _ = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree)], jobs_of_run=listed)
    assert done.returncode == 0 and output == "proven=false\n", done.stdout + done.stderr


CHANGES = ROOT / "scripts/ci/changes.py"
QUEUE = {"grouping_strategy": "ALLGREEN", "max_entries_to_merge": 1, "merge_method": "SQUASH"}


def fake_rules(bin_dir, rule):
    """A `gh` that answers the rules of a branch; `rule` of False: it cannot be read."""
    said = json.dumps([{"type": "deletion"}, {"type": "merge_queue", "parameters": rule}])
    (bin_dir / "gh").write_text(f"#!/bin/sh\necho '{said}'\nexit {1 if rule is False else 0}\n")
    (bin_dir / "gh").chmod(0o755)


def changed(
    tmp_path,
    files,
    event="pull_request",
    renames=(),
    earlier=(),
    labels=(),
    author="someone",
    now=None,
    rule=None,
    base=None,
):
    """Run changes.py on a repository whose pull request (or queue group) changes `files`.
    `earlier` is a commit ahead of it in the queue. `labels` are those of the event, `now`
    those GitHub names today (None: it cannot be asked). Returns the outputs."""
    import subprocess
    import sys

    base_git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@e.invalid"]

    def git(*args):
        subprocess.run([*base_git, *args], check=True, capture_output=True)

    def commit(names):
        for name in names:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{name} changed\n")
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "c")

    git("init", "-q", "-b", "main")
    commit([])
    for source, _ in renames:
        commit([source])
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "change")
    if earlier:
        commit(earlier)
    for source, target in renames:
        (tmp_path / target).parent.mkdir(parents=True, exist_ok=True)
        git("mv", source, target)
    commit(files)
    if event == "pull_request":  # GitHub checks out the merge of the request into its base
        git("checkout", "-q", "main")
        git("merge", "-q", "--no-ff", "-m", "m", "change")
    request = {"number": 7, "user": {"login": author}, "labels": [{"name": n} for n in labels]}
    head_of = subprocess.run([*base_git, "rev-parse", "HEAD~1"], capture_output=True, text=True)
    group = {"base_ref": "refs/heads/main", "base_sha": base or head_of.stdout.strip()}
    payload = {"pull_request": request} | ({"merge_group": group} if rule is not None else {})
    (tmp_path / ".event").write_text(json.dumps(payload))
    bin_dir = tmp_path / ".bin"
    bin_dir.mkdir()
    said = json.dumps([{"name": n} for n in now or ()])
    (bin_dir / "gh").write_text(f"#!/bin/sh\necho '{said}'\nexit {0 if now is not None else 1}\n")
    if rule is not None:
        fake_rules(bin_dir, rule)
    (bin_dir / "gh").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_PATH": str(tmp_path / ".event"),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_STEP_SUMMARY": str(tmp_path / ".summary"),
        "GITHUB_OUTPUT": str(tmp_path / ".output"),
    }
    done = subprocess.run([sys.executable, "-I", str(CHANGES)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    return dict(line.split("=", 1) for line in (tmp_path / ".output").read_text().splitlines())


EVERY_PYTHON = '["3.12", "3.13", "3.15"]'
FULL = {"docs_only": "false", "full": "true", "pythons": EVERY_PYTHON}
REDUCED = {"docs_only": "true", "full": "false", "pythons": '["3.13"]'}
SHORT = {"docs_only": "false", "full": "false", "pythons": '["3.15"]'}
DOCS = ["docs/concept.md", "docs/de/konzept.md", "mkdocs.yml", "ROADMAP.md"]


@pytest.mark.parametrize("event", ["pull_request", "merge_group"])
def test_only_documentation_runs_fewer_jobs(tmp_path, event):
    assert changed(tmp_path, DOCS, event) == REDUCED


@pytest.mark.parametrize("files", [["src/a.py"], [*DOCS, "src/a.py"], []])
def test_the_merge_queue_runs_everything_but_documentation(tmp_path, files):
    assert changed(tmp_path, files, "merge_group") == FULL


@pytest.mark.parametrize(
    "files",
    [
        [*DOCS, "src/opstend/app.py"],
        ["docs/screenshots/overview.png"],
        ["docs/words.yaml"],
        ["src/opstend/prompt.md"],
        ["new-folder/page.md"],
        ["scripts/sort_locales.py"],
    ],
)
def test_code_leaves_some_systems_to_the_queue(tmp_path, files):
    assert changed(tmp_path, files) == SHORT
    assert "merge queue" in (tmp_path / ".summary").read_text()


@pytest.mark.parametrize(
    "file",
    [
        "web/src/App.tsx",
        "packaging/install.sh",
        ".github/workflows/ci.yml",
        ".github/pull_request_template.md",
        "scripts/ci/gate.py",
        "pyproject.toml",
        "uv.lock",
        "integrations/x/package-lock.json",
    ],
)
def test_what_the_queue_would_meet_first_runs_on_the_pull_request(tmp_path, file):
    assert changed(tmp_path, ["src/opstend/app.py", file]) == FULL


@pytest.mark.parametrize(
    "asked",
    [{"labels": ["ci:full"]}, {"now": ["ci:full"]}, {"author": "dependabot[bot]"}],
    ids=["label", "label-added-later", "dependabot"],
)
def test_a_pull_request_can_ask_for_everything(tmp_path, asked):
    assert changed(tmp_path, DOCS, **asked) == FULL


def test_other_labels_ask_for_nothing(tmp_path):
    assert changed(tmp_path, ["src/a.py"], labels=["release:none"], now=["bug"]) == SHORT


def test_a_change_that_cannot_be_listed_runs_everything(tmp_path):
    assert changed(tmp_path, []) == FULL


def test_a_file_moved_out_of_the_code_counts_as_code(tmp_path):
    assert changed(tmp_path, [], renames=[("src/opstend/a.md", "docs/a.md")]) == SHORT


def test_in_the_queue_the_whole_group_counts(tmp_path):
    assert changed(tmp_path, DOCS, "merge_group", earlier=["src/a.py"]) == FULL


BY_ENTRY = {**REDUCED, "by_entry": "true"}


def test_documentation_behind_code_in_the_queue_is_judged_by_itself(tmp_path):
    assert changed(tmp_path, DOCS, "merge_group", earlier=["src/a.py"], rule=QUEUE) == BY_ENTRY


def test_code_behind_documentation_in_the_queue_runs_everything(tmp_path):
    files = ["src/a.py"]
    assert changed(tmp_path, files, "merge_group", earlier=DOCS, rule=QUEUE) == FULL


@pytest.mark.parametrize(
    "rule",
    [
        False,
        {**QUEUE, "grouping_strategy": "HEADGREEN"},
        {**QUEUE, "something_new": True},
        {"merge_method": "SQUASH"},
    ],
    ids=["unreadable", "headgreen", "unknown-field", "no-grouping"],
)
def test_without_a_clear_rule_the_whole_group_counts(tmp_path, rule):
    assert changed(tmp_path, DOCS, "merge_group", earlier=["src/a.py"], rule=rule) == FULL


@pytest.mark.parametrize("base", ["not-a-commit", "0" * 40])
def test_an_entry_whose_start_cannot_be_told_counts_with_the_whole_group(tmp_path, base):
    found = changed(tmp_path, DOCS, "merge_group", earlier=["src/a.py"], rule=QUEUE, base=base)
    assert found == FULL


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_other_events_run_everything(tmp_path, event):
    assert changed(tmp_path, DOCS, event) == FULL


GATE = ROOT / "scripts/ci/gate.py"
LEFT_OUT = {"cluster", "entry", "rehearsal", "build-from-source", "browsers", "browsers-more",
            "install", "python-move"}  # fmt: skip
FOR_QUEUE = {"browsers-more", "install", "python-move"}


def gate(
    docs_only="false",
    full="true",
    pythons=EVERY_PYTHON,
    event="pull_request",
    jobs_given=None,
    **results,
):
    import json
    import subprocess
    import sys

    names = jobs_given or jobs("ci.yml")["ci-ok"]["needs"]
    needs = {name: {"result": "success"} for name in names}
    needs["changes"]["outputs"] = {"docs_only": docs_only, "full": full, "pythons": pythons}
    for name, result in results.items():
        needs.setdefault(name.replace("_", "-"), {})["result"] = result
    env = {"NEEDS": json.dumps(needs), "GITHUB_EVENT_NAME": event}
    done = subprocess.run([sys.executable, "-I", str(GATE)], env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    return done.returncode == 0


def left_out(names):
    return {name.replace("-", "_"): "skipped" for name in names}


def test_the_gate_accepts_a_left_out_job_only_for_documentation():
    skipped = left_out(LEFT_OUT)
    assert gate() and gate("true", "false", **skipped)
    assert not gate("false", **skipped)
    assert not gate("", cluster="skipped")
    assert not gate("true", "false", cluster="failure")
    for needed in ("checks", "docs", "python", "package", "changes"):
        assert not gate("true", "false", **{needed: "skipped"}), needed
    assert not gate("true", "false", changes="failure")
    queue = {"event": "merge_group", "pythons": '["3.13"]'}
    assert gate("true", "false", **queue, **skipped)
    assert not gate("true", "false", event="merge_group", pythons="[]", **skipped)
    assert not gate("true", "false", **queue, cluster="failure")
    assert not gate("true", "false", **queue, cluster="cancelled")
    for needed in ("checks", "docs", "python", "package", "changes"):
        assert not gate("true", "false", **queue, **{needed: "skipped"}), needed
    assert not gate("true", "false", event="push", pythons='["3.13"]', **skipped)


def test_a_pull_request_may_leave_only_the_listed_jobs_to_the_queue():
    assert gate(full="false", pythons='["3.15"]', **left_out(FOR_QUEUE))
    assert not gate(full="true", **left_out(FOR_QUEUE))
    assert not gate(full="", **left_out(FOR_QUEUE))
    for name in set(jobs("ci.yml")["ci-ok"]["needs"]) - FOR_QUEUE:
        assert not gate(full="false", **left_out({name})), name
    for result in ("failure", "cancelled"):
        assert not gate(full="false", install=result)


@pytest.mark.parametrize("event", ["merge_group", "push", "schedule", "workflow_dispatch", ""])
def test_outside_a_pull_request_every_job_must_have_run(event):
    assert gate(event=event)
    # Documentation alone is the merge queue's only reason to leave a job out.
    reasons = [("false", "true"), ("false", "false")]
    if event != "merge_group":
        reasons.append(("true", "false"))
    for name in jobs("ci.yml")["ci-ok"]["needs"]:
        for result in ("skipped", "cancelled", "failure"):
            # whatever the script said, also when it claims a reason to leave jobs out
            for said in reasons:
                assert not gate(*said, event=event, **{name.replace("-", "_"): result}), name
    assert not gate(full="false", event=event)
    assert not gate(pythons='["3.15"]', event=event)
    assert not gate(pythons="", event=event)


@pytest.mark.parametrize(
    ("rule", "passes"),
    [(QUEUE, True), (False, False), ({**QUEUE, "grouping_strategy": "HEADGREEN"}, False)],
    ids=["holds", "unreadable", "changed"],
)
def test_the_gate_reads_the_rule_again_where_an_entry_was_judged_alone(tmp_path, rule, passes):
    import subprocess
    import sys

    fake_rules(tmp_path, rule)
    needs = {name: {"result": "success"} for name in jobs("ci.yml")["ci-ok"]["needs"]}
    needs["changes"]["outputs"] = {
        "docs_only": "true", "full": "false", "pythons": '["3.13"]', "by_entry": "true",
    }  # fmt: skip
    needs.update({name: {"result": "skipped"} for name in LEFT_OUT})
    (tmp_path / ".event").write_text(json.dumps({"merge_group": {"base_ref": "refs/heads/main"}}))
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "NEEDS": json.dumps(needs),
        "GITHUB_EVENT_NAME": "merge_group",
        "GITHUB_EVENT_PATH": str(tmp_path / ".event"),
        "GITHUB_REPOSITORY": "o/r",
    }
    done = subprocess.run([sys.executable, "-I", str(GATE)], env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    assert (done.returncode == 0) is passes, done.stdout + done.stderr


def test_a_job_the_gate_does_not_know_is_required():
    assert not gate(full="false", brand_new="skipped")
    assert not gate("true", "false", brand_new="skipped")
    assert not gate(event="merge_group", brand_new="failure")


@pytest.mark.parametrize("event", ["pull_request", "merge_group"])
def test_a_renamed_or_dropped_job_is_red(event):
    names = [n for n in jobs("ci.yml")["ci-ok"]["needs"] if n != "install"]
    assert not gate(event=event, jobs_given=names)
    assert not gate(event=event, jobs_given=[*names, "installation"])


def test_the_gate_waits_for_every_job():
    """A new job has to be put into `needs` and into the gate's list, and is then required."""
    import runpy

    ci = jobs("ci.yml")
    waited_for = set(ci["ci-ok"]["needs"])
    # "Dependency review" runs on pull requests only and is a check of its own. The scan
    # of published advisories does not hold a merge back (a release it does, through the
    # run's result), nor does the red mark for a Trivy scan that could not run.
    assert waited_for == set(ci) - {"ci-ok", "dependencies", "audit", "trivy-unchecked"}
    said = runpy.run_path(str(GATE))
    assert said["EVERY"] == waited_for
    assert said["NOT_ON_PULL_REQUESTS"] == FOR_QUEUE
    assert said["NOT_FOR_DOCUMENTATION"] == LEFT_OUT


def test_only_the_listed_jobs_depend_on_the_kind_of_change():
    ci = jobs("ci.yml")
    by_docs = {n for n, j in ci.items() if "docs_only != 'true'" in str(j.get("if", ""))}
    assert by_docs == LEFT_OUT
    assert {n for n, j in ci.items() if "full != 'false'" in str(j.get("if", ""))} == FOR_QUEUE
    for name in by_docs | {"python"}:
        assert "!cancelled()" in ci[name]["if"] and "changes" in ci[name]["needs"], name
    assert {*LEFT_OUT, "changes", "python", "checks", "docs", "package"} <= set(
        ci["ci-ok"]["needs"]
    )
    assert any("scripts/ci/gate.py" in s.get("run", "") for s in ci["ci-ok"]["steps"])


NIGHTLY = ROOT / "scripts/ci/nightly_report.py"
NIGHTLY_TITLE = "The nightly full CI run on main fails"


def nightly(tmp_path, issues, run_jobs, jobs_exit=0):
    """Run nightly_report.py with a stand-in `gh`. Returns the run and every write it made:
    the arguments and the text sent."""
    import json
    import subprocess
    import sys

    (tmp_path / "issues").write_text(json.dumps(issues))
    (tmp_path / "jobs").write_text("".join(f"{name}\n" for name in run_jobs))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        "#!/bin/sh\n"
        f'case "$1 $2" in\n'
        f'  "api "*) cat {tmp_path}/jobs; exit {jobs_exit} ;;\n'
        f'  "issue list") cat {tmp_path}/issues ;;\n'
        f'  *) echo "$@" >> {tmp_path}/wrote; cat >> {tmp_path}/wrote ;;\n'
        "esac\n"
    )
    (bin_dir / "gh").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "7",
        "SOME_TOKEN": "not-for-the-issue",
    }
    done = subprocess.run([sys.executable, "-I", str(NIGHTLY)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    wrote = tmp_path / "wrote"
    return done, wrote.read_text() if wrote.exists() else ""


def test_a_red_nightly_run_opens_one_issue_with_the_link_and_the_red_jobs(tmp_path):
    done, wrote = nightly(tmp_path, [], ["ci / Package", "ci / CI passed"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert wrote.startswith("issue create") and NIGHTLY_TITLE in wrote
    assert f"https://github.com/{REPOSITORY}/actions/runs/7" in wrote
    assert "- ci / Package" in wrote and "not-for-the-issue" not in wrote


def test_an_open_issue_gets_a_comment_instead_of_a_second_issue(tmp_path):
    issues = [{"number": 3, "title": "Another"}, {"number": 9, "title": NIGHTLY_TITLE}]
    done, wrote = nightly(tmp_path, issues, ["ci / Package"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert wrote.startswith("issue comment 9 ") and "issue create" not in wrote
    assert "close" not in wrote.splitlines()[0]


def test_the_issue_is_opened_even_when_the_job_names_cannot_be_read(tmp_path):
    done, wrote = nightly(tmp_path, [], [], jobs_exit=1)
    assert done.returncode == 0, done.stdout + done.stderr
    assert wrote.startswith("issue create") and "/actions/runs/7" in wrote


def test_the_whole_suite_runs_every_night_and_only_the_report_may_write():
    path = ROOT / ".github/workflows/nightly.yml"
    workflow = yaml.safe_load(path.read_text())
    cron = workflow[True]["schedule"][0]["cron"].split()  # YAML reads `on` as true
    assert cron[2:] == ["*", "*", "*"] and cron[0] not in ("0", "30") and int(cron[1]) < 5
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["ci"] == {"uses": "./.github/workflows/ci.yml"}
    report = workflow["jobs"]["report"]
    assert workflow["jobs"]["images"]["steps"][-1]["run"] == "scripts/ci/test-registry.sh --tags"
    assert report["needs"] == ["ci", "contract", "images"]
    assert report["if"] == "${{ !cancelled() && contains(needs.*.result, 'failure') }}"
    assert report["permissions"] == {"contents": "read", "issues": "write"}


def test_the_nightly_run_never_queues_in_front_of_a_release():
    """Called workflows share `github.ref`; the caller's name keeps their groups apart."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci["concurrency"]["group"] == "ci-${{ github.workflow }}-${{ github.ref }}"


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


# A documentation file as changes.py counts it, named in code: a path below docs/, the
# folder itself, mkdocs.yml or a Markdown file.
NAMES_DOCUMENTATION = re.compile(
    r"""\bdocs/[\w./${}-]*\.md\b|["'`/]docs["'`/](?!\s*:)|\bmkdocs\.yml\b|["'`/][\w.${}-]+\.md["'`?]"""
)
# Documentation tools under web/. They run in the documentation job and the Docs workflow,
# which documentation changes never leave out; the test checks that no other job loads them.
DOCUMENTATION_TOOLS = {
    "web/scripts/diagrams.mjs",  # run by hand; reads the diagram sources, which count as code
    "web/scripts/docs/ui-guide.mjs",
    "web/scripts/docs/zorec.mjs",
    "web/scripts/screenshots.mjs",
}


def documentation_reads(text):
    """The lines of a source that name a documentation file, comments and links aside."""
    found = []
    for line in text.splitlines():
        # links, and the folder of the documentation tools itself (web/scripts/docs/)
        code = re.sub(r"https?://\S+|scripts/docs/", "", line).strip()
        if not code.startswith(("//", "#", "*", "/*", "{/*")):
            code = re.sub(r"\s(//|#)\s.*$", "", code)
            if NAMES_DOCUMENTATION.search(code):
                found.append(line.strip())
    return found


def test_no_left_out_job_reads_documentation():
    """The jobs a documentation change leaves out must not depend on a documentation file.
    If this fails, that job has to run for such changes too (scripts/ci/gate.py)."""
    import subprocess

    listed = subprocess.run(
        [shutil.which("git"), "ls-files", "-z", "web", "tests/integration", "tests/conftest.py",
         "packaging"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout.split("\0")  # fmt: skip
    code = (".ts", ".tsx", ".mjs", ".js", ".json", ".py", ".sh", ".css", ".html", "Containerfile")
    sources = [
        name
        for name in listed
        if name.endswith(code)
        and name not in DOCUMENTATION_TOOLS
        # the words of the documentation tools, not paths
        and not name.endswith(("package-lock.json", "translations.json"))
    ]
    assert len(sources) > 100
    reads = {name: documentation_reads((ROOT / name).read_text()) for name in sources}
    ci = jobs("ci.yml")
    for job in LEFT_OUT:
        steps = "\n".join(s.get("run", "") for s in ci[job].get("steps", []))
        reads[f"ci.yml {job}"] = documentation_reads(steps)
    assert {name: lines for name, lines in reads.items() if lines} == {}
    for tool in DOCUMENTATION_TOOLS:
        loaded = re.compile(rf"(from|import\()\s*[\"'][^\"']*/{Path(tool).name}[\"']")
        assert not [n for n in sources if loaded.search((ROOT / n).read_text())], tool
    build = json.loads((ROOT / "web/package.json").read_text())["scripts"]
    for name in ("prebuild", "build", "postbuild", "pretest:e2e", "test:e2e"):
        assert not any(Path(t).name in build.get(name, "") for t in DOCUMENTATION_TOOLS), name


@pytest.mark.parametrize(
    "line",
    [
        'const page = readFileSync(new URL("../../docs/concept.md", import.meta.url));',
        'import text from "../../README.md?raw";',
        'for name in (ROOT / "docs").rglob("*"):',
        'open("mkdocs.yml")',
        "cat docs/install.md",
    ],
)
def test_a_read_of_documentation_is_noticed(line):
    assert documentation_reads(line)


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


CLEANUP = ROOT / "scripts/ci/queue_cleanup.py"
GONE = "gh-readonly-queue/main/pr-1-aaaa"


def cleanup(tmp_path, runs, branches, event="merge_group", fail=""):
    """Run queue_cleanup.py with a stand-in `gh`: `runs` are the unfinished runs of ci.yml,
    `branches` the queue branches that exist, `fail` the call that fails ("runs" or "refs").
    Returns the run and the ids it asked to cancel."""
    import json
    import subprocess
    import sys

    (tmp_path / "runs").write_text(json.dumps({"workflow_runs": runs}))
    (tmp_path / "refs").write_text("".join(f"refs/heads/{b}\n" for b in branches))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        "#!/bin/sh\n"
        f'case "$*" in\n'
        f'  *"/cancel"*) echo "$*" >> {tmp_path}/cancelled ;;\n'
        f'  *matching-refs*) [ "{fail}" = refs ] && exit 1; cat {tmp_path}/refs ;;\n'
        f'  *status=queued*) [ "{fail}" = runs ] && exit 1; cat {tmp_path}/runs ;;\n'
        "  *) echo '{\"workflow_runs\": []}' ;;\n"
        "esac\n"
    )
    (bin_dir / "gh").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_REPOSITORY": REPOSITORY,
           "GITHUB_EVENT_NAME": event}  # fmt: skip
    done = subprocess.run([sys.executable, "-I", str(CLEANUP)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    asked = tmp_path / "cancelled"
    lines = asked.read_text().splitlines() if asked.exists() else []
    return done, [int(line.split("/runs/")[1].split("/")[0]) for line in lines]


def unfinished(number, branch=GONE, event="merge_group", path=".github/workflows/ci.yml"):
    return {"id": number, "head_branch": branch, "event": event, "path": path}


def test_a_run_whose_queue_branch_is_gone_is_cancelled(tmp_path):
    still = "gh-readonly-queue/main/pr-2-bbbb"
    done, cancelled = cleanup(tmp_path, [unfinished(1), unfinished(2, still)], [still])
    assert done.returncode == 0, done.stdout + done.stderr
    assert cancelled == [1]


@pytest.mark.parametrize(
    "run",
    [
        unfinished(1, event="pull_request"),
        unfinished(1, event="push"),
        unfinished(1, event="schedule"),
        unfinished(1, path=".github/workflows/release.yml"),
        unfinished(1, path=".github/workflows/nightly.yml"),
        unfinished(1, branch="main"),
        unfinished(1, branch="gh-readonly-queue/other/pr-1-aaaa"),
    ],
)
def test_no_other_run_is_ever_cancelled(tmp_path, run):
    done, cancelled = cleanup(tmp_path, [run], [])
    assert done.returncode == 0 and cancelled == [], done.stdout + done.stderr


@pytest.mark.parametrize("fail", ["runs", "refs"])
def test_when_github_cannot_be_read_nothing_is_cancelled(tmp_path, fail):
    done, cancelled = cleanup(tmp_path, [unfinished(1)], [], fail=fail)
    assert done.returncode == 0 and cancelled == [], done.stdout + done.stderr


def test_a_cleanup_for_another_event_does_nothing(tmp_path):
    done, cancelled = cleanup(tmp_path, [unfinished(1)], [], event="push")
    assert done.returncode == 0 and cancelled == [], done.stdout + done.stderr


def test_only_the_cleanup_job_may_cancel_runs():
    workflow = yaml.safe_load((ROOT / ".github/workflows/queue-cleanup.yml").read_text())
    assert workflow[True] == {"merge_group": None}  # YAML reads `on` as true
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert any("scripts/ci/queue_cleanup.py" in s.get("run", "") for s in job["steps"])


MIRRORS = """http://azure.archive.ubuntu.com/ubuntu/	priority:1
https://archive.ubuntu.com/ubuntu/	priority:2
"""
GROWS = "mkdir -p $ARCHIVES; head -c 2000000 /dev/zero >> $ARCHIVES/part; exit 100"


def package_step(tmp_path, script, command="apt-get", budget=900, mirrors=MIRRORS):
    """retry.sh on the runner around a package step that runs `script`. Returns the exit
    code, the attempts, the output and the mirror list afterwards."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {"sudo": 'exec "$@"', "dpkg": "exit 0", "pkill": "exit 0",
                       "fuser": "exit 1"}.items():  # fmt: skip
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "mirrors.txt").write_text(mirrors)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "RETRY_PAUSE": "0", "GITHUB_ACTIONS": "true",
           "HOME": str(tmp_path), "ARCHIVES": str(tmp_path / "archives"),
           "MIRRORS": str(tmp_path / "mirrors.txt"), "BUDGET": str(budget)}  # fmt: skip
    body = f"n=$(($(cat {tmp_path}/n 2>/dev/null || echo 0) + 1)); echo $n > {tmp_path}/n; {script}"
    done = subprocess.run([str(RETRY), "2", "3", "sh", "-c", body, command], env=env,
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    runs = int((tmp_path / "n").read_text())
    return done.returncode, runs, done.stdout, (tmp_path / "mirrors.txt").read_text()


def test_a_package_download_that_moves_on_is_tried_up_to_twice_as_often(tmp_path):
    code, runs, out, mirrors = package_step(tmp_path, GROWS)
    assert (code, runs) == (100, 6), out
    assert "Attempt 1 of 6: mirrors azure.archive.ubuntu.com archive.ubuntu.com, +2 MB" in out
    assert "Attempt 2 of 6: mirrors archive.ubuntu.com, +2 MB" in out
    assert "azure" not in mirrors


def test_a_package_download_that_stands_still_stops_after_the_given_attempts(tmp_path):
    code, runs, out, _ = package_step(tmp_path, "exit 100")
    assert (code, runs) == (100, 3), out


def test_the_attempts_of_a_package_step_stop_when_their_time_is_used_up(tmp_path):
    code, runs, out, _ = package_step(tmp_path, "sleep 30", budget=1)
    assert runs == 1, out
    assert code != 0


def test_the_only_mirror_is_never_taken_away(tmp_path):
    only = "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
    assert package_step(tmp_path, "exit 100", mirrors=only)[3] == only


def test_other_steps_keep_their_attempts_and_the_mirrors(tmp_path):
    code, runs, out, mirrors = package_step(tmp_path, GROWS, command="curl")
    assert (code, runs, mirrors) == (100, 3, MIRRORS), out


def test_package_steps_still_check_signatures():
    for path in [RETRY, *(ROOT / ".github/workflows").glob("*.yml")]:
        text = path.read_text().lower()
        assert "allow-unauthenticated" not in text and "trusted=yes" not in text, path
