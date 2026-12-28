"""Trying a Proxmox container application on a copy: what a failure of the sealed copy,
which has no way out, is taken to say (#997)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from opstend.builder import trial
from opstend.core.models import NodeState
from opstend.proxmox import lxc_seal
from opstend.workloads import backup_ops, backups
from opstend.workloads.backends import proxmox_lxc
from test_backups import app, cluster, new_record, puller, sides


class Sealing:
    """Stands for the runtime: each step can be made to fail."""

    def __init__(self, fail_at: str = "", with_text: str = "it broke") -> None:
        self.fail_at, self.text = fail_at, with_text
        self.asked: list[tuple[str, int]] = []

    def sealed_plan(self, w, of, data_bytes):
        self.asked.append((of, data_bytes))
        return []

    def units(self, w):
        return [w.container("web")]

    async def execute(self, plan, runner, vault):
        if self.fail_at == "make":
            raise RuntimeError(self.text)

    async def start_all(self, runner, names, network="", check=True):
        if self.fail_at == "start":
            raise RuntimeError(self.text)


async def tried(
    monkeypatch, egress="none", fail_at="", text="it broke", passes=True, production=None
):
    fake = Sealing(fail_at, text)
    monkeypatch.setattr(backups, "backend_for", lambda *_a: fake)

    async def failed(w, runner, hidden, error):
        return trial.Outcome(error=error)

    async def observe(w, runner, hidden, settle):
        return trial.Outcome(ok=passes, error="" if passes else "1 check failed")

    async def discard(w, runner):
        return None

    monkeypatch.setattr(trial, "failed", failed)
    monkeypatch.setattr(trial, "observe", observe)
    monkeypatch.setattr(trial, "discard", discard)
    source, _storage = sides([])
    copy = app(runtime="proxmox-lxc", network={"egress": egress})
    vault = SimpleNamespace(reveal=lambda _i: "x")
    outcome = await backups.try_out(copy, source, vault, puller([]), production=production)
    return outcome, fake


@pytest.mark.parametrize("egress", ["none", "internet"])
async def test_a_copy_that_passes_counts(monkeypatch, egress):
    outcome, fake = await tried(monkeypatch, egress)
    assert outcome.ok and not outcome.impossible and fake.asked == [("", 0)]


@pytest.mark.parametrize("fail_at", ["", "start"])
async def test_a_closed_application_that_fails_has_failed(monkeypatch, fail_at):
    outcome, _ = await tried(monkeypatch, fail_at=fail_at, passes=False)
    assert not outcome.ok and not outcome.impossible


async def test_without_its_way_out_a_failed_check_says_nothing(monkeypatch):
    outcome, _ = await tried(monkeypatch, "internet", passes=False)
    assert "without a way to the internet" in outcome.impossible
    assert outcome.offline


async def test_a_container_that_does_not_start_has_failed_also_with_the_internet(monkeypatch):
    """What does not start at all is not short of the internet."""
    outcome, _ = await tried(monkeypatch, "internet", fail_at="start")
    assert not outcome.ok and not outcome.impossible


@pytest.mark.parametrize(
    ("fail_at", "text"),
    [("make", "invalid request: sealed"), ("start", f"{lxc_seal.NOT_SHOWN}: a card")],
)
async def test_a_copy_that_could_not_be_made_is_no_verdict(monkeypatch, fail_at, text):
    outcome, _ = await tried(monkeypatch, fail_at=fail_at, text=text)
    assert outcome.impossible.startswith("No sealed copy could be made")


def test_the_plan_of_a_trial_asks_for_a_sealed_one():
    w = app(runtime="proxmox-lxc")
    _fetch, make = proxmox_lxc.ProxmoxLxcBackend().sealed_plan(w, "notes", 7)
    sent = json.loads(make.stdin_text or "{}")
    assert sent["sealed"] is True and sent["of"] == "notes" and sent["data_bytes"] == 7
    assert sent["start"] is False and sent["restart_on_boot"] is False and sent["hosts"] == {}


@pytest.mark.parametrize("passes", [True, False])
async def test_downloads_that_cannot_be_copied_start_empty(monkeypatch, passes):
    """The copy has no way out, so nothing is downloaded a second time: it starts with the
    volumes empty. A failure then says nothing about the application."""

    async def left(*_a):
        return backups.Staging(left=[{"volume": "cache", "bytes": None, "reason": "running"}])

    monkeypatch.setattr(backups, "copy_caches", left)
    outcome, fake = await tried(monkeypatch, passes=passes, production=app(runtime="proxmox-lxc"))
    assert outcome.emptied == ["cache"] and not outcome.not_staged and fake.asked[0][0] == "notes"
    assert outcome.ok is passes and bool(outcome.impossible) is not passes


@pytest.mark.parametrize("emptied", [["cache"], []])
async def test_the_restore_test_says_what_it_showed(monkeypatch, emptied):
    outcome = trial.Outcome(ok=True, emptied=emptied)
    store = cluster(("a", "home", NodeState.HEALTHY, False))
    ops = backup_ops.BackupOps.__new__(backup_ops.BackupOps)
    w = app(runtime="proxmox-lxc")
    record = new_record(w)
    record.state = "complete"
    monkeypatch.setattr(ops, "why_not_test", lambda *_a: "", raising=False)
    monkeypatch.setattr(ops, "record", lambda _i: record, raising=False)
    monkeypatch.setattr(ops, "workload", lambda _i: w, raising=False)
    monkeypatch.setattr(ops, "restore_checks", lambda _w: None, raising=False)
    monkeypatch.setattr(ops, "side", lambda _h: (sides([])[0], None), raising=False)

    async def rehearse(*_a, **_kw):
        return outcome

    async def save(_record):
        store.put("backup", record.id, record)

    monkeypatch.setattr(ops, "rehearse", rehearse, raising=False)
    monkeypatch.setattr(ops, "save", save, raising=False)
    result = await ops.restore_test(w.id, record.id)
    assert "passed its checks" in result["note"]
    assert ("cache" in result["note"]) is bool(emptied)
