"""An image that is already there by its digest needs no registry, and the images of a
changed setup are loaded while the old one still runs (#1302)."""

from types import SimpleNamespace

import pytest

from opstend import actions, i18n
from opstend.adapters.runner import Result
from opstend.core import inflight
from opstend.core.jobs import Untouched
from opstend.core.store import Store
from opstend.workloads import comeback, ingress, pulling
from opstend.workloads import plan as plans
from opstend.workloads.backends import backend_for
from opstend.workloads.catalog import load_builtin

DIGEST = "docker.io/library/nginx@sha256:" + "a" * 64
TAG = "docker.io/library/nginx:1"
SILENT = "Error: pinging container registry docker.io: dial tcp: lookup docker.io: no such host"


class Host:
    """A server with the images `there`, whose registry answers or fails with `error`."""

    def __init__(self, *there: str, error: str = "") -> None:
        self.there, self.error = set(there), error
        self.pulled: list[str] = []

    async def run(self, argv: list[str], **kw: object) -> Result:
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0 if argv[3] in self.there else 1, "", "")
        if argv[:2] == ["podman", "pull"]:
            self.pulled.append(argv[-1])
            if self.error:
                return Result(argv, 125, "", self.error)
            self.there.add(argv[-1])
        return Result(argv, 0, "", "")


@pytest.fixture(autouse=True)
def time_passes(monkeypatch):
    async def sleep(seconds: float) -> None:
        pass

    monkeypatch.setattr(pulling, "sleep", sleep)


def app(runtime: str = "", pins: dict[str, str] | None = None, **network: object):
    w = load_builtin()["gitea"].instantiate("notes", "Notes", {}, {})
    w = w.model_copy(update={"runtime": runtime, "host_id": "linux:a", "state": "running",
                             "pins": pins or {}})  # fmt: skip
    if network:
        w = w.model_copy(update={"network": w.network.model_copy(update=network)})
    return w


def images(w) -> list[str]:
    return [plans.image_of(w, s) for s in w.services]


async def test_what_the_new_setup_runs_is_loaded_ahead(monkeypatch):
    said: list[str] = []

    async def tell(sentence: str) -> None:
        said.append(str(sentence))

    monkeypatch.setattr(inflight, "tell", tell)
    w = app(egress="allowlist", egress_hosts=["example.org"])
    w.services[0].ports[0].exposure = "lan"
    host = Host()
    await backend_for(w).fetch_ahead(host, w)
    assert host.pulled == [*images(w), plans.EGRESS_PROXY_IMAGE, ingress.IMAGE]
    assert any("nginx" in s or "gitea" in s for s in said) and said[-1] == ""
    again = Host(*host.pulled, error=SILENT)
    pinned = app(pins={s.name: DIGEST for s in w.services})
    again.there.add(DIGEST)
    await backend_for(pinned).fetch_ahead(again, pinned)
    assert again.pulled == []


async def test_an_image_built_from_source_is_in_no_registry():
    w = app(egress="internet")
    for service in w.services:
        service.image_id = "sha256:" + "b" * 64
    host = Host(error=SILENT)
    await backend_for(w).fetch_ahead(host, w)
    assert host.pulled == []


@pytest.mark.parametrize(
    ("error", "told"),
    [
        (SILENT, "could not be downloaded"),
        ("Error: writing blob: write /var/lib/x: no space left on device", "is full"),
    ],
)
async def test_an_image_that_cannot_be_had_says_why(error, told):
    w = app(egress="internet")
    with pytest.raises(RuntimeError, match=told):
        await backend_for(w).fetch_ahead(Host(error=error), w)


class Began(Exception):
    """The change itself: the old setup would go now."""


async def change(w, host: Host, monkeypatch, *, closing: bool = False) -> None:
    async def begins(*a: object) -> None:
        raise Began

    monkeypatch.setattr(comeback, "keep_left", begins)
    doc = w.model_dump(mode="json")
    store = Store(":memory:")
    store.put("workload", "notes", doc)
    live = actions.LiveBackend(store, {}, {}, {"linux:a": SimpleNamespace(runner=host)})  # type: ignore[dict-item]
    new = {**doc, "name": "Papers"}
    await live._reshape(doc, new, new if closing else doc, "linux:a", {})


@pytest.mark.parametrize("runtime", ["", "proxmox-vm", "libvirt-vm"])
async def test_a_change_without_the_image_changes_nothing(runtime, monkeypatch):
    with pytest.raises(Untouched) as told:
        await change(app(runtime), Host(error=SILENT), monkeypatch)
    said = i18n.said(told.value, 600)
    assert "nothing was changed" in said and "could not be downloaded" in said


@pytest.mark.parametrize("closing", [False, True])
async def test_a_change_with_the_images_there_needs_no_registry(closing, monkeypatch):
    w = app(egress="internet")
    w = w.model_copy(update={"pins": {s.name: DIGEST for s in w.services}})
    host = Host(DIGEST, error=SILENT)
    with pytest.raises(Began):
        await change(w, host, monkeypatch, closing=closing)
    assert host.pulled == []
