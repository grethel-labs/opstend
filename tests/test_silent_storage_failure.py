"""A copy outside whose process ends without a word (killed, out of memory) still says
what happened."""

from __future__ import annotations

import pytest

from opstend.workloads import outside


class Silent:
    async def run(self, argv, **_):
        return type("R", (), {"code": -9, "stdout": "", "stderr": ""})()


async def test_an_end_without_a_word_is_said():
    with pytest.raises(outside.Failed) as failed:
        await outside.call(Silent(), b"{}")
    assert "without saying why" in str(failed.value)
