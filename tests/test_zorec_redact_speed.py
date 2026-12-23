"""`redact()` takes about linear time and takes out what it took out before (#735)."""

import random
import re
import time

import pytest

from opstend.zorec.commands import (
    _BEARER,
    _NOT_A_VALUE,
    _PRIVATE_KEY,
    _TOKENS,
    REDACTED,
    redact,
)

# The two expressions as they were: right, but every position of a long word was tried
# again, so twice the text took four times as long. Kept here to compare against.
_OLD_WEB_TOKEN = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_OLD_NAMED = re.compile(
    r"""(?ix)
    (["']?[\w.-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key
      |preshared[_-]?key|credentials?)[\w.-]*["']?[ \t]*[:=][ \t]*)
    ("[^"\n]*"|'[^'\n]*'|[^\s,;}]+)
    """
)


def as_before(text: str) -> str:
    text = _PRIVATE_KEY.sub(REDACTED, text)
    text = _BEARER.sub(REDACTED, text)
    text = _OLD_WEB_TOKEN.sub(REDACTED, text)
    for pattern in _TOKENS:
        text = pattern.sub(REDACTED, text)

    def value(m: re.Match[str]) -> str:
        if m.group(2).strip("\"'").lower() in _NOT_A_VALUE:
            return m.group(0)
        return m.group(1) + REDACTED

    return _OLD_NAMED.sub(value, text)


# With a long s (matches "s" without regard to case) and a letter outside ASCII.
PIECES = [
    "password", "Token", "api_key", "api-key", "secret", "credential", "private.key",
    "preshared_key", "\u017fecret", "a", "x1", "\u00e9", "eyJ", "eyJabcde", "eyJ12", ".", "..", "-",
    "_", "=", ":", " ", "\t", "\n", '"', "'", ",", ";", "}", "{", "null", "true",
    "[redacted]", "(hidden)", "bearer ", "Ab0Cd1Ef2Gh3Ij4Kl5", "sk-", "ghp_",
    "eyJabcde.eyJfghij.sig", ".eyJfghij.", "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----",
]  # fmt: skip


def test_it_takes_out_the_same_as_before():
    rng = random.Random(735)
    for _ in range(20_000):
        text = "".join(rng.choices(PIECES, k=rng.randint(1, 30)))
        assert redact(text) == as_before(text), repr(text)


@pytest.mark.parametrize(
    "text",
    [
        "a" * 40_000,
        "token" * 8_000,
        "a.b-" * 10_000,
        "eyJaaaaa-" * 4_500,
        "eyJaaaaa-" * 4_500 + ".eyJ",
        "password " * 4_500,
    ],
    ids=["one word", "the name over and over", "dots", "token starts", "half a token", "names"],
)
def test_a_long_word_is_done_quickly(text):
    # Each takes milliseconds. The old expressions took seconds to minutes for the long
    # words; the limit is generous for a busy test machine.
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 2
