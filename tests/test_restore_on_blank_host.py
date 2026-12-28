"""Restoring onto a machine that replaced a lost one: nothing of the applications is there,
not even Podman, and OpsTend's own OpenBao does not answer."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from opstend import openbao, secrets_carry
from opstend.workloads import comeback
from opstend.workloads.plan import OPSTEND
from test_comeback import Images, step
from test_openbao import rt
from test_secrets_carry import app_bao, fleet, restoring

__all__ = ["app_bao", "rt"]


async def test_the_host_is_prepared_before_its_images_are_fetched() -> None:
    plan = [
        step(OPSTEND, "prepare-containers"),
        step("podman", "pull", "--quiet", "a"),
        step("podman", "run"),
    ]
    ran: list[str] = []

    async def run(commands: list[Any]) -> None:
        ran.extend(c.argv[-1] for c in commands)

    rest = await comeback.fetch(plan, Images(), run, missing=True)
    assert ran == ["prepare-containers", "a"]
    assert [c.argv[1] for c in rest] == ["run"]


def no_answer(monkeypatch) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(refused))


async def test_openbao_whose_data_is_gone_is_restored_without_asking_it(rt, app_bao, monkeypatch):
    record, safety = await fleet(rt)
    seen: list = []
    do = restoring(rt, app_bao, safety, seen)
    no_answer(monkeypatch)

    async def gone() -> bool:
        return True

    await secrets_carry.restore(rt, "j1", record, "all", do, gone=gone)
    assert len(seen) == 1 and secrets_carry.pending(rt.store) is None


async def test_openbao_that_has_its_data_and_does_not_answer_is_left_alone(
    rt, app_bao, monkeypatch
):
    record, safety = await fleet(rt)
    seen: list = []
    do = restoring(rt, app_bao, safety, seen)
    no_answer(monkeypatch)

    async def there() -> bool:
        return False

    with pytest.raises(openbao.Unavailable):
        await secrets_carry.restore(rt, "j1", record, "all", do, gone=there)
    assert seen == [] and secrets_carry.pending(rt.store) is None
