"""The scanner on a managed host: constrained, offline during the scan, and refused in any
other form by the root agent (#230)."""

import json

import pytest

from opstend import agent
from opstend.adapters.runner import CommandError, Result
from opstend.security import images, isolated

ID = "c" * 64
TRIVY = images.TRIVY
DOCUMENT = {"bomFormat": "CycloneDX", "components": [{"name": "a"}]}
IMAGE_CONFIG = isolated.Mode("image-config", scanners="secret", config="secret,misconfig")


def scan(mode=isolated.SBOM, volume="opstend-trivy-" + "a" * 16):
    return isolated.scan_command(TRIVY, mode, image_id=ID, volume=volume)


def test_the_scan_has_no_network_sockets_folders_or_credentials_and_has_limits():
    argv = scan()
    agent.check(argv)
    for fixed in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never",
                  "--security-opt=no-new-privileges", "--rm", "--log-driver=none"):  # fmt: skip
        assert fixed in argv
    assert any(a.startswith("--memory=") for a in argv)
    assert any(a.startswith("--cpus=") for a in argv)
    assert any(a.startswith("--pids-limit=") for a in argv)
    assert any(a.startswith("--timeout=") for a in argv)
    assert any(a.startswith("--tmpfs=/root/.cache") and "noexec" in a for a in argv)
    # Only the image, read-only by its ID: no socket, no folder of the host, no volume.
    mounts = [a for a in argv if a.startswith(("--mount", "--volume", "-v", "--secret", "--env"))]
    assert mounts == [f"--mount=type=image,source={ID},target=/opstend-image"]
    assert "podman.sock" not in " ".join(argv) and "docker.sock" not in " ".join(argv)


def test_an_archive_is_read_from_a_volume_of_this_scan_only_and_read_only():
    argv = scan(IMAGE_CONFIG)
    agent.check(argv)
    assert "--volume=opstend-trivy-" + "a" * 16 + ":/scan:ro" in argv
    assert f"/scan/{ID}.tar" in argv and "--mount" not in " ".join(argv)
    volume = "opstend-trivy-" + "a" * 16
    agent.check(isolated.save_command(ID, volume))
    agent.check(["podman", "volume", "create", "--label", "opstend.scan=trivy", volume])


@pytest.mark.parametrize(
    "change",
    [
        lambda a: [x for x in a if x != "--network=none"],
        lambda a: ["--network=host" if x == "--network=none" else x for x in a],
        lambda a: ["--network=slirp4netns" if x == "--network=none" else x for x in a],
        lambda a: [x for x in a if x != "--read-only"],
        lambda a: [x for x in a if not x.startswith("--memory")],
        lambda a: [x for x in a if not x.startswith("--pids-limit")],
        lambda a: [x for x in a if not x.startswith("--timeout")],
        lambda a: [x for x in a if not x.startswith("--log-driver")],
        lambda a: ["--log-driver=journald" if x.startswith("--log-driver") else x for x in a],
        lambda a: ["--cap-drop=ALL" if x == "--cap-drop=ALL" else x for x in a] + ["--privileged"],
        lambda a: [*a[:2], "--cap-add=SYS_ADMIN", *a[2:]],
        lambda a: [*a[:2], "--volume=/run/podman/podman.sock:/s", *a[2:]],
        lambda a: [*a[:2], "--volume=/:/host", *a[2:]],
        lambda a: [*a[:2], "--volume=opstend-data:/data", *a[2:]],
        lambda a: [*a[:2], "--env=TRIVY_PASSWORD=x", *a[2:]],
        lambda a: [*a[:2], "--security-opt=seccomp=unconfined", *a[2:]],
        lambda a: [*a[:2], "--pid=host", *a[2:]],
        lambda a: [*a[:2], "--device=/dev/sda", *a[2:]],
        lambda a: [*a[:2], "--user=0", *a[2:]],
        lambda a: [*a, "--config", "/etc/shadow"],
        lambda a: [*a, "--output", "/etc/cron.d/x"],
        lambda a: [*a, "--password", "x"],
        lambda a: [*a, "--exit-code", "1"],
        lambda a: [*a[:-1], "/"],
        lambda a: [*a[:-1], "/etc"],
        lambda a: [*a[:-1], "--format=json", a[-1]],
        lambda a: ["server" if x == "rootfs" else x for x in a],
        lambda a: ["fs" if x == "rootfs" else x for x in a],
        lambda a: ["plugin", "install", "https://evil.example/p"],
        lambda a: [x.replace("sha256:", "sha256:0") if "trivy" in x else x for x in a],
        lambda a: [x.split("@")[0] if "trivy" in x else x for x in a],
    ],
)
def test_the_agent_refuses_every_other_form_of_the_scanner(change):
    agent.check(scan())  # the form itself is fine
    with pytest.raises(PermissionError):
        agent.check(change(scan()))


def test_other_programs_may_not_use_the_scanner_image_or_the_image_mounts():
    with pytest.raises(PermissionError):
        agent.check(["podman", "run", "--rm", TRIVY, "image", "x/y:1"])
    with pytest.raises(PermissionError):
        agent.check(["podman", "run", "--rm", "docker.io/aquasec/trivy:0.76.2", "version"])
    for bad in (
        ["podman", "image", "save", "--output=/etc/cron.d/x", ID],
        ["podman", "image", "save", "--format=docker-archive", "--output=/tmp/x.tar", ID],
        ["podman", "image", "save", "--format=docker-archive",
         f"--output=/var/lib/containers/storage/volumes/opstend-trivy-{'a' * 16}/_data/../../x.tar",
         ID],
        ["podman", "image", "save", "--format=docker-archive",
         f"--output=/var/lib/containers/storage/volumes/opstend-trivy-{'a' * 16}/_data/{'d' * 64}.tar",
         ID],
        ["podman", "image", "save", "alpine"],
        ["podman", "save", ID],
    ):  # fmt: skip
        with pytest.raises(PermissionError):
            agent.check(bad)


# --- what a scan comes to, told apart ----------------------------------------------------


class Host:
    """A machine that answers like Podman does; `fail` names the step that goes wrong."""

    def __init__(self, fail="", os="linux/amd64", present=True, code=0, stdout=None, stderr=""):
        self.fail, self.os, self.present, self.have = fail, os, present, {TRIVY}
        self.code, self.stdout, self.stderr = code, stdout, stderr
        self.calls: list[list[str]] = []

    async def run(self, argv, *, check=True, timeout=None, **_):
        agent.check(argv)  # every command of a scan passes the agent's rules
        self.calls.append(list(argv))
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0 if self.present or argv[-1] in self.have else 1, "", "")
        if argv[:2] == ["podman", "pull"]:
            if self.fail == "pull":
                return Result(argv, 125, "", "Error: unauthorized: authentication required")
            self.have.add(argv[-1])
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            return Result(argv, 0, f"sha256:{ID} {self.os}\n", "")
        if argv[:2] == ["podman", "run"]:
            if self.fail == "timeout":
                raise CommandError(argv, -1, "timed out")
            out = json.dumps(DOCUMENT) if self.stdout is None else self.stdout
            return Result(argv, self.code, out, self.stderr)
        return Result(argv, 0, "", "")


async def test_acquiring_comes_before_the_scan_and_the_scan_is_the_last_step():
    host = Host(present=False)
    host.have = set()  # not even the scanner is there
    done = await isolated.scan(host, TRIVY, "docker.io/library/nginx@sha256:" + "d" * 64)
    assert done.ok and done.report == DOCUMENT and done.image_id == ID
    kinds = [" ".join(c[:3]) for c in host.calls]
    assert kinds.index("podman pull --quiet") < kinds.index("podman run --rm")
    assert kinds[-1].startswith("podman run") and kinds.count("podman run --rm") == 1
    pulled = [c[-1] for c in host.calls if c[:2] == ["podman", "pull"]]
    assert pulled[0] == TRIVY and "@sha256:" in pulled[1]


async def test_a_built_image_is_never_pulled():
    host = Host()
    done = await isolated.scan(host, TRIVY, images.built_ref(ID))
    assert done.ok and not [c for c in host.calls if c[:2] == ["podman", "pull"]]
    gone = Host(present=False)
    done = await isolated.scan(gone, TRIVY, images.built_ref(ID))
    assert done.kind == "missing" and not [c for c in gone.calls if c[:2] == ["podman", "run"]]


async def test_an_archive_scan_makes_and_removes_its_own_volume():
    host = Host()
    done = await isolated.scan(host, TRIVY, images.built_ref(ID), IMAGE_CONFIG)
    assert done.ok
    names = [" ".join(c[:3]) for c in host.calls]
    assert "podman volume create" in " ".join(names)
    assert host.calls[-1][:4] == ["podman", "volume", "rm", "--force"]
    assert any(c[:3] == ["podman", "image", "save"] for c in host.calls)


@pytest.mark.parametrize(
    ("host", "kind"),
    [
        (Host(fail="pull", present=False), "missing"),
        (Host(os="windows/amd64"), "unsupported"),
        (Host(fail="timeout"), "timeout"),
        (Host(code=1, stdout="", stderr="FATAL leaked-secret-value"), "failed"),
        (Host(code=124, stdout=""), "timeout"),
        (Host(stdout="not json"), "failed"),
    ],
)
async def test_every_way_a_scan_fails_is_told_apart_and_never_clean(host, kind):
    done = await isolated.scan(host, TRIVY, "docker.io/library/nginx@sha256:" + "d" * 64)
    assert done.report is None and done.kind == kind and done.reason
    assert "leaked-secret-value" not in done.reason, "the scanner's messages may quote files"


async def test_a_refusal_of_the_agent_is_a_gap_too():
    class Refusing(Host):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "run"]:
                raise PermissionError("the scanner is not run with --x")
            return await super().run(argv, **kw)

    done = await isolated.scan(Refusing(), TRIVY, images.built_ref(ID))
    assert done.kind == "refused" and "scanner" in done.reason


async def test_another_machine_is_tried_when_the_first_cannot_read_the_image():
    broken, good = Host(code=1, stdout=""), Host()
    done = await images.scan_image([broken, good], images.built_ref(ID))
    assert done.ok
    nothing = await images.scan_image([Host(code=1, stdout="")], images.built_ref(ID))
    assert nothing.kind == "failed"
