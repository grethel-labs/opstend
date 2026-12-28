"""One Trivy, named once for CI and agreeing everywhere it is pinned; a download that does
not pass its checks says so; a new release upstream is reported, never taken over."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess

import pytest

from opstend.security import images, scanner_trust
from test_ci import ROOT, jobs
from test_trivy_report import report, write

INSTALL = (ROOT / "scripts/ci/install-trivy.sh").read_text()
VERSION = re.search(r"^VERSION=(\S+)$", INSTALL, re.MULTILINE).group(1)

spec = importlib.util.spec_from_file_location("trivy_watch", ROOT / "scripts/ci/trivy_watch.py")
assert spec and spec.loader
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def test_every_pin_names_the_same_release():
    newest = scanner_trust.load_policy(operator=ROOT / "none").approved[-1]
    assert newest.version == VERSION
    assert f"docker.io/aquasec/trivy:{VERSION}@{newest.platforms['amd64']}" == images.TRIVY
    listed = (ROOT / "scripts/ci/images.txt").read_text()
    assert f"docker.io/aquasec/trivy:{VERSION} {newest.platforms['amd64']}" in listed


def test_ci_names_the_version_only_in_the_install_script(tmp_path):
    for name in ("ci.yml", "release.yml"):
        text = (ROOT / ".github/workflows" / name).read_text()
        assert "--trivy-version" not in text and VERSION not in text, name
    out = tmp_path / "evidence.json"
    clean = write(tmp_path / "c.json", [{"Target": "x"}])
    report.main(["--check", "source", clean, "--evidence", str(out)])
    assert json.loads(out.read_text())["scanner"]["version"] == VERSION


def test_a_download_that_fails_its_checks_is_not_tried_again():
    for name, job in (("ci.yml", "trivy"), ("release.yml", "scan")):
        steps = jobs(name)[job]["steps"]
        install = next(s["run"] for s in steps if s.get("name", "").startswith("Install the pin"))
        assert '"$rc" = 3' in install and "did not pass its check" in install


@pytest.mark.parametrize(("content", "code"), [(b"not the release", 3), (None, 1)])
def test_the_install_script_tells_a_bad_file_from_an_outage(tmp_path, content, code):
    tools = tmp_path / "bin"
    tools.mkdir()
    fetched = tmp_path / "file"
    if content is not None:
        fetched.write_bytes(content)
    curl = f'#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\ncp {fetched} "$2"\n'
    for name, body in (("curl", curl), ("cosign", "#!/bin/sh\nexit 0\n")):
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    done = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts/ci/install-trivy.sh"), str(tmp_path / "out")],
        env={"PATH": f"{tools}:/usr/bin:/bin"},
        capture_output=True,
        check=False,
    )
    assert done.returncode == code


def test_a_newer_release_is_reported_once():
    assert watch.newer("v99.0.0", VERSION) == "99.0.0"
    assert watch.newer(f"v{VERSION}", VERSION) is None
    assert watch.newer("v0.9.0", VERSION) is None
    title = watch.title("99.0.0")
    assert not watch.wanted(title, [{"title": title}]) and watch.wanted(title, [])


def test_the_watch_may_only_open_issues():
    job = jobs("trivy-release.yml")["watch"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    assert "trivy_watch.py" in job["steps"][-1]["run"]
