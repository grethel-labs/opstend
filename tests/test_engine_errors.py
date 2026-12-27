"""What Podman answers when something fails is kept for the record, not thrown at a person (#1002)."""

from __future__ import annotations

import pytest

from opstend import i18n
from opstend.adapters.runner import Result
from opstend.core import journal
from opstend.workloads import manager
from opstend.workloads.plan import Command

RAW = (
    'time="2026-12-27T10:00:00+01:00" level=error msg="running container create option: '
    'no subuid ranges found for user \\"containers\\" in /etc/subuid"\n'
    "Error: creating container storage: not enough IDs"
)


class Host:
    async def run(self, argv: list[str], **_: object) -> Result:
        return Result(argv, 125, "", RAW)


async def test_one_plain_sentence_and_the_raw_text_in_the_record():
    plan = [Command(["podman", "run", "x"], "Start openbao-server")]
    with journal.collect() as told, pytest.raises(RuntimeError) as failed:
        await manager.execute(plan, Host(), None, host_name="pve")  # type: ignore[arg-type]
    said = str(failed.value)
    assert "level=error" not in said and "\\" not in said and "pve" in said
    assert said.startswith("Start openbao-server") and "try again" in said
    assert "not enough IDs" in said and "time=" not in said
    german = i18n.said(failed.value).meta()
    assert "erneut" in i18n.render(german, "de")
    assert any("level=error" in line and "not enough IDs" in line for line in told)


async def test_what_another_program_says_is_told_as_before():
    plan = [Command(["nft", "-f", "x"], "Set the rules")]
    with pytest.raises(RuntimeError, match="not enough IDs"):
        await manager.execute(plan, Host(), None)  # type: ignore[arg-type]


async def test_a_sentence_podman_says_stays_in_the_message():
    class Full:
        async def run(self, argv: list[str], **_: object) -> Result:
            return Result(argv, 125, "", "Error: disk full")

    with pytest.raises(RuntimeError, match="disk full"):
        await manager.execute([Command(["podman", "run", "x"], "Start")], Full(), None)  # type: ignore[arg-type]


def test_the_reason_is_read_out_of_a_line_of_podmans_log():
    line = 'time="2026-12-27T10:00:00Z" level=error msg="cannot find \\"containers\\" in file"'
    assert manager._reason(line) == 'cannot find "containers" in file'


@pytest.mark.parametrize(
    ("said", "advice", "not_said"),
    [
        ("Error: creating container storage: could not find enough available IDs",
         "raise only the last number", "Remove"),
        ("Error: writing blob: no space left on device", "disk of pve is full", "/etc/subuid"),
        ("Error: initializing source docker://x: dial tcp: i/o timeout", "image registry", "full"),
        ("Error: something nobody has seen", "something nobody has seen", "Check"),
    ],
)  # fmt: skip
async def test_the_advice_fits_the_cause_and_none_is_made_up(said: str, advice: str, not_said: str):
    class Failing:
        async def run(self, argv: list[str], **_: object) -> Result:
            return Result(argv, 125, "", said)

    with pytest.raises(RuntimeError) as failed:
        plan = [Command(["podman", "run", "x"], "Start")]
        await manager.execute(plan, Failing(), None, host_name="pve")  # type: ignore[arg-type]
    text = str(failed.value)
    assert advice in text and not_said not in text, text
