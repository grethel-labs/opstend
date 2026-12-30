"""An image built from source on a real host: the source of one commit from GitHub,
`podman build` sealed in behind the outbound proxy, the SBOM and the scan, and the
image carried as an OCI archive the way it travels to another host.

The source is this repository at the commit under test; the Containerfile is
`tests/integration/source-build/Containerfile`. Its build tries the allowed host, another host
through the proxy and the allowed host without the proxy, and writes down what it
reached. Every command goes through the rules of the root agent.

Changes the machine it runs on (containers, images, /var/lib/opstend-builds), so it runs
only where the job asks for it: `ENTRY_HOST=1` and `BUILD_COMMIT`, with Podman and sudo
without a password, and a way to github.com.
"""

import os
import shutil
import subprocess
import tempfile

import pytest
from test_entry_host import EDGE, OPSTEND, SUDO, sudo
from test_rehearsal_host import Here

import host_guard
from opstend import agent_places
from opstend.builder import image
from opstend.builder.built import containerfile_path

pytestmark = pytest.mark.entry

REPOSITORY = os.environ.get("BUILD_REPOSITORY", "https://github.com/grethel-labs/opstend")
CONTEXT = "tests/integration/source-build"
ALLOWED = "github.com"


@pytest.fixture(scope="module")
def commit():
    if os.environ.get("ENTRY_HOST") != "1" or not os.environ.get("BUILD_COMMIT"):
        pytest.skip("changes the machine it runs on; the CI job asks for it with ENTRY_HOST=1")
    for tool in ("podman", "sudo"):
        assert shutil.which(tool), f"{tool} is needed"
    return os.environ["BUILD_COMMIT"]


@pytest.fixture
def its_build_folder(monkeypatch):
    """This test runs on a real host and looks whether its own build folder is gone."""
    monkeypatch.setattr(host_guard, "allowed", (f"{agent_places.BUILDS}/ci1",))


def leftovers(build_id: str) -> list[str]:
    out = []
    for kind in ("ps -a", "network ls"):
        seen = sudo("podman", *kind.split(), "--format", "{{.Names}}" if kind == "ps -a" else
                    "{{.Name}}", check_=False).stdout.split()  # fmt: skip
        out += [name for name in seen if f"build-{build_id}" in name]
    kept = f"{agent_places.BUILDS}/{build_id}"
    if os.path.exists(kept):
        out.append(kept)
    return out


async def test_an_image_is_built_sealed_in_scanned_and_carried(commit, its_build_folder):
    containerfile = open(
        os.path.join(os.path.dirname(__file__), "source-build", "Containerfile")
    ).read()
    req = image.Request(
        build_id="ci1",
        repository=REPOSITORY,
        commit=commit,
        image=image.image_name("ci", "hello", commit, None),
        context=CONTEXT,
        containerfile=containerfile_path(CONTEXT, "Containerfile"),
        hosts=[ALLOWED],
    )
    outcome = await image.build(Here().on(EDGE), req, containerfile, EDGE)
    print(image.report(outcome))
    assert outcome.ok, image.report(outcome)
    record = outcome.image
    assert record is not None and record.commit == commit and len(record.source_sha256) == 64
    assert set(record.reached) == {ALLOWED} and outcome.refused == ["www.wikipedia.org"]
    assert record.base_images and all(d.startswith("sha256:") for d in record.base_images.values())
    assert record.components or record.scan_error, "the image was listed and scanned"
    assert not leftovers("ci1"), "everything of the build is removed"

    ident = record.image_id.removeprefix("sha256:")
    labels = sudo("podman", "image", "inspect", "--format",
                  '{{index .Labels "org.opencontainers.image.revision"}}', ident).stdout.strip()  # fmt: skip
    assert labels == commit
    ran = sudo("podman", "run", "--rm", "--pull=never", "--userns=auto", ident, check_=False)
    assert "built from source by OpsTend" in ran.stdout, ran.stderr
    assert "allowed reached" in ran.stdout, ran.stdout
    assert "other refused" in ran.stdout and "direct refused" in ran.stdout, ran.stdout

    # Carried as it travels between hosts: exported, gone, received with its ID.
    with tempfile.TemporaryFile() as archive:
        sent = subprocess.run([SUDO, "-n", OPSTEND, "volume-export", f"image:{ident}"],
                              input=b"{}\n", stdout=archive, check=False)  # fmt: skip
        assert sent.returncode == 0
        sudo("podman", "image", "rm", "--force", ident)
        archive.seek(0)
        body = archive.read()
    got = subprocess.run(
        [SUDO, "-n", OPSTEND, "volume-import", f"image:{ident}"],
        input=f'{{"image": "{record.image}"}}\n'.encode() + body, capture_output=True,
        check=False,
    )  # fmt: skip
    assert got.returncode == 0, got.stderr.decode()[-800:]
    assert f"sha256:{ident}" in got.stdout.decode()
    assert sudo("podman", "image", "exists", ident, check_=False).returncode == 0
    # Something else under that name is refused and not kept.
    other = subprocess.run(
        [SUDO, "-n", OPSTEND, "volume-import", f"image:{'0' * 64}"],
        input=b"{}\n" + body, capture_output=True, check=False,
    )  # fmt: skip
    assert other.returncode != 0
    sudo("podman", "image", "rm", "--force", ident, check_=False)
