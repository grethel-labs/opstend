"""The Containerfile and the configuration of an image are checked, and what the actual
deployment does about each default is said (#232)."""

import json

import pytest

from opstend import agent
from opstend.adapters.runner import Result
from opstend.builder import image
from opstend.security import imagechecks, images, isolated

ID = "9" * 64
TRIVY = images.TRIVY


def misconfig(rule, title, severity, resolution, line=None, instruction="USER root"):
    code = {"Lines": [{"IsCause": True, "Content": instruction}]}
    return {
        "ID": rule, "Title": title, "Severity": severity, "Resolution": resolution,
        "Message": "do not show: ENV TOKEN=ghp_" + "a" * 36, "Status": "FAIL",
        "CauseMetadata": {"StartLine": line, "Code": code if line else {}},
    }  # fmt: skip


def image_report(history=True):
    return {
        "Metadata": {"ImageID": f"sha256:{ID}", "ImageConfig": {"history": [{}] if history else []}},
        "Results": [
            {
                "Target": f"/scan/{ID}.tar",
                "Class": "config",
                "Misconfigurations": [
                    misconfig("DS-0002", "Image user should not be 'root'", "HIGH",
                              "Add 'USER <non root user name>' line", 7),
                    misconfig("DS-0026", "No HEALTHCHECK defined", "LOW",
                              "Add HEALTHCHECK instruction in Dockerfile"),
                    misconfig("DS-0031", "Secrets passed via build-args or envs", "CRITICAL",
                              "Do not pass secrets", 5, "ENV TOKEN=x"),
                ],
            }
        ],
    }  # fmt: skip


class Host:
    def __init__(self, report=None, code=0):
        self.report, self.code, self.calls, self.stdin = report, code, [], []

    async def run(self, argv, *, check=True, timeout=None, input_data=None, **_):
        agent.check(argv)
        self.calls.append(list(argv))
        self.stdin.append(input_data)
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            return Result(argv, 0, f"sha256:{ID} linux/amd64", "")
        if argv[:2] == ["podman", "run"]:
            return Result(argv, self.code, json.dumps(self.report) if self.report else "", "")
        return Result(argv, 0, "", "")


@pytest.fixture(autouse=True)
def fresh():
    imagechecks._reused.clear()
    yield
    imagechecks._reused.clear()


def test_the_scan_of_files_is_the_one_form_the_agent_accepts():
    volume = "opstend-trivy-" + "a" * 16
    argv = isolated.scan_command(TRIVY, imagechecks.CONTAINERFILE, image_id="", volume=volume)
    agent.check(argv)
    assert f"--volume={volume}:/scan:ro" in argv and "--network=none" in argv
    assert argv[-1] == "/scan" and "config" in argv
    agent.check(["podman", "volume", "import", volume, "-"])
    for bad in (
        ["podman", "volume", "import", "opstend-data", "-"],
        ["podman", "volume", "import", volume, "/etc/shadow"],
        ["podman", "volume", "import", volume],
        [*argv[:-1], "/"],
        [*argv, "--config", "/etc/shadow"],
        [a for a in argv if a != "--misconfig-scanners" and a != "dockerfile"],
        ["--misconfig-scanners=terraform" if a == "dockerfile" else a for a in argv],
    ):
        with pytest.raises(PermissionError):
            agent.check(bad)


async def test_the_exact_containerfile_is_checked_before_the_build_from_its_own_volume():
    report = {"Results": [{"Target": "Containerfile", "Misconfigurations": [
        misconfig("DS-0002", "Image user should not be 'root'", "HIGH", "Add USER", 3, "FROM x")]}]}  # fmt: skip
    host = Host(report)
    found, error = await image.check_containerfile(host, "FROM alpine\nRUN true\n")
    assert error == "" and found is not None
    assert found == [{"id": "DS-0002", "title": "Image user should not be 'root'",
                      "severity": "HIGH", "resolution": "Add USER", "instruction": "FROM",
                      "line": "3"}]  # fmt: skip
    imported = host.stdin[[c[:3] for c in host.calls].index(["podman", "volume", "import"])]
    assert b"Containerfile" in imported and b"FROM alpine" in imported
    assert host.calls[-1][:4] == ["podman", "volume", "rm", "--force"]
    assert "ghp_" not in json.dumps(found)


async def test_a_containerfile_that_could_not_be_checked_says_why():
    found, error = await image.check_containerfile(Host(None, code=1), "FROM alpine\n")
    assert found is None and "exit code 1" in error
    found, error = await image.check_containerfile(Host(), "FROM x\n" + "#" * 300_000)
    assert found is None and "too large" in error


def test_findings_say_where_a_rule_applies_and_what_the_deployment_does():
    checks = imagechecks.from_report(imagechecks.reduce(image_report()))
    found = {f.id: f for f in imagechecks.config_findings(checks, "workload/blog", "x/y:1")}
    assert len(found) == 3
    by_rule = {next(r for r in ("DS-0002", "DS-0026", "DS-0031") if r in f.detail): f
               for f in found.values()}  # fmt: skip
    health = by_rule["DS-0026"]
    assert "Overridden by the deployment" in health.detail and health.severity == "low"
    assert "checks health from outside" in health.detail
    root = by_rule["DS-0002"]
    assert "Limited by the deployment" in root.detail and root.severity == "high"
    assert "USER instruction" in root.detail and "Add 'USER <non root user name>'" in (
        root.recommendation or ""
    )
    secret = by_rule["DS-0031"]
    assert "deployment" not in secret.detail.lower() and secret.severity == "critical"
    assert "ghp_" not in json.dumps(
        [f.model_dump(mode="json") for f in found.values()], default=str
    )


async def test_an_image_without_history_is_a_gap_not_a_clean_configuration():
    out = await images.check_images(Host(image_report(history=False)), [workload()])
    gaps = [f for f in out.findings if f.id.startswith("gap-")]
    assert len(gaps) == 1 and "no build history" in gaps[0].detail


async def test_the_fleet_reports_the_settings_of_every_image():
    out = await images.check_images(Host(image_report()), [workload()])
    titles = sorted(f.title for f in out.findings)
    assert [t for t in titles if t.startswith("Image setting")] != []
    assert not [f for f in out.findings if f.id.startswith("gap-")]


def workload():
    return {"id": "blog", "state": "running", "services": [{"name": "a", "image": "x/y:1"}]}


MULTI = """ARG BASE=alpine
FROM ${BASE} AS tools
ADD tools.tar /opt
FROM alpine AS unused
USER root
RUN apt-get install x
FROM alpine AS app
COPY --from=tools /opt /opt
FROM app AS debug
USER root
FROM alpine
ADD last /last
"""


def kept(text):
    return [line for line in text.splitlines() if line]


def test_only_the_stages_of_the_chosen_target_are_checked_and_lines_keep_their_number():
    got = image.built_stages(MULTI, "app")
    assert len(got.splitlines()) == len(MULTI.splitlines())
    assert kept(got) == [
        "ARG BASE=alpine",
        "FROM ${BASE} AS tools",
        "ADD tools.tar /opt",
        "FROM alpine AS app",
        "COPY --from=tools /opt /opt",
    ]
    assert got.splitlines()[7] == MULTI.splitlines()[7]


def test_without_a_target_the_last_stage_is_what_is_built():
    assert kept(image.built_stages(MULTI, None)) == [
        "ARG BASE=alpine", "FROM alpine", "ADD last /last",
    ]  # fmt: skip


def test_stages_used_through_from_a_mount_or_their_number_are_kept():
    text = (
        "FROM alpine AS a\nRUN one\nFROM alpine\nRUN two\nFROM alpine AS c\n"
        "RUN --mount=type=bind,from=A,target=/a true\nCOPY --from=1 /x /x\n"
    )
    assert image.built_stages(text, "C") == text


def test_what_cannot_be_told_apart_is_checked_as_a_whole():
    for text in (
        "FROM alpine AS a\nRUN <<EOF\nFROM x\nEOF\nFROM alpine AS b\n",
        "# escape=`\nFROM alpine AS a\nFROM alpine AS b\n",
        "FROM alpine AS a\nFROM $NOPE AS b\n",
        "FROM alpine AS a\nFROM alpine AS b\n",
    ):
        assert image.built_stages(text, "missing") == text
    heredoc = "FROM alpine AS a\nRUN <<EOF\ntrue\nEOF\nFROM alpine AS b\n"
    assert image.built_stages(heredoc, "b") == heredoc


async def test_the_check_reads_the_stages_of_the_target():
    host = Host({"Results": []})
    await image.check_containerfile(host, MULTI, "app")
    sent = next(data for data in host.stdin if data)
    assert b"apt-get" not in sent and b"COPY --from=tools" in sent
