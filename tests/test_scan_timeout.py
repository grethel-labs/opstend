"""Podman ends a scanner that runs out of time (`--timeout`) with exit code 255, like a
scanner that failed: the time that passed tells the two apart."""

from __future__ import annotations

import asyncio

from opstend.adapters.runner import Result
from opstend.security import isolated


class Ends:
    def __init__(self, after: float) -> None:
        self.after = after

    async def run(self, argv, check=False, timeout=None, input_data=None):
        await asyncio.sleep(self.after)
        return Result(argv, 255, "", "")


def scan(after):
    return asyncio.run(isolated._scan_run(Ends(after), lambda name: ["podman", "run"]))


def test_a_scanner_ended_when_its_time_was_up_did_not_finish_in_time(monkeypatch):
    monkeypatch.setattr(isolated, "SCAN_SECONDS", 0.05)
    out = isolated.Outcome()
    isolated._classify(out, isolated.SBOM, *scan(0.06))
    assert out.kind == "timeout"


def test_a_scanner_that_fails_early_with_the_same_code_has_failed():
    out = isolated.Outcome()
    isolated._classify(out, isolated.SBOM, *scan(0))
    assert out.kind == "failed" and "255" in str(out.reason)
