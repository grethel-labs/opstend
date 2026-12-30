"""What makes an answer whole and in the right language: going on where the length limit
cut a reply off, telling the language of a question, and keeping long command results
within what one request can carry, always saying what was left out."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from opstend.zorec.providers import ProviderError, Reply, Turn

WORDS: dict[str, Any] = json.loads((Path(__file__).parent / "words.json").read_text())

log = logging.getLogger(__name__)
CANCEL_WAIT = 10  # seconds a cancelled model request is waited for
MORE = 3  # how often a reply cut off at the length limit is continued
GO_ON = (
    "Your answer was cut off at the length limit. Continue exactly where it stopped, "
    "from the next character, without repeating anything and without a preamble."
)
CUT_CALL = (
    "Your tool call was cut off at the length limit and was not run. Make the call again "
    "with shorter arguments, or answer without it."
)

QUESTION = 2000  # characters of a question
RESULT = 6000  # characters of one command's result
RESULTS = 12  # results of full length that one request carries


_ENDS = re.compile(r"\n[ \t]*|[.!?][ \t]+")
_SPACE = re.compile(r"\s+")


def whole_words(text: str) -> str:
    """A cut reply up to its last finished sentence or line, else its last whole word. A
    reply ends anywhere, also inside a word, and a new reply does not say whether it
    goes on in that word or starts the next one: what is unfinished is written again."""
    for boundary in (_ENDS, _SPACE):
        ends = [m.end() for m in boundary.finditer(text, max(0, len(text) - 300))]
        if ends:
            return text[: ends[-1]]
    return text


def join(first: str, more: str) -> str:
    """Two parts of one reply, without what the second repeats of the first."""
    if len(more) > 40 and more.startswith(first[:40]) and len(first) >= 40:
        return more  # it began again from the start
    # A whole paragraph written again is as much an overlap as half a word.
    for size in range(min(len(first), len(more)), 7, -1):
        if first.endswith(more[:size]):
            return first + more[size:]
    if first[-1:].isspace():
        if more.startswith("\n"):
            return first.rstrip() + more
        # On a new line the indentation of a list or of code is kept.
        return first + more.lstrip("" if first.endswith("\n") else None)
    return first + more


class Left(Exception):
    """The person closed the connection while their answer was being written."""


class Watched:
    """Whether the person still waits: `message` is the next thing their connection says."""

    def __init__(self, message: asyncio.Future[Any]) -> None:
        self.message = message

    def left(self) -> bool:
        # A connection that fails to be read says nothing: go on with the answer.
        closed = self.message
        if not closed.done() or closed.cancelled() or closed.exception() is not None:
            return False
        return bool(closed.result()["type"] == "http.disconnect")

    async def __call__(self) -> bool:
        return self.left()


async def during[T](
    gone: Callable[[], Awaitable[bool]] | None,
    request: Callable[..., Awaitable[T]],
    *args: Any,
    **kwargs: Any,
) -> T:
    """A request to a model, ended when the person leaves while it runs (`Left`). Only
    for model requests: they change nothing, so half of one does no harm. A tool call
    is never ended this way."""
    if not isinstance(gone, Watched):
        return await request(*args, **kwargs)
    if gone.left():
        raise Left
    running = asyncio.ensure_future(request(*args, **kwargs))
    try:
        await asyncio.wait({running, gone.message}, return_when=asyncio.FIRST_COMPLETED)
        if gone.left():
            raise Left
        return await running
    finally:
        if not running.done():
            running.cancel()
            _, held = await asyncio.wait({running}, timeout=CANCEL_WAIT)
            if held:  # its server does not let go; the request ends with its own time limit
                running.add_done_callback(lambda t: t.cancelled() or t.exception())
                log.warning("a model request did not end %s s after it was cancelled", CANCEL_WAIT)
        elif not running.cancelled():
            running.exception()  # read, though nobody is told: they have left


async def whole(
    send: Callable[[list[Turn]], Awaitable[Reply]],
    messages: Sequence[Turn],
    reply: Reply,
    gone: Callable[[], Awaitable[bool]] | None = None,
) -> Reply:
    """`reply`, continued while the length limit cuts it off, at most `MORE` times. A
    reply that asks for tools is left as it is. `gone`: the person no longer waits.
    A continuation that fails keeps what is there; `cut` then stays set."""
    for _ in range(MORE):
        if not reply.cut or reply.tool_calls or not reply.text or (gone and await gone()):
            break
        shown = whole_words(reply.text)
        try:
            more = await send(
                [
                    *messages,
                    {"role": "assistant", "content": shown},
                    {"role": "user", "content": GO_ON},
                ]
            )
        except ProviderError:
            break
        if more.tool_calls or not more.text:
            break
        text = join(shown, more.text)
        if text == reply.text:
            break  # it writes the same again: asking once more adds nothing
        reply = replace(
            reply,
            text=text,
            cut=more.cut,
            seconds=reply.seconds + more.seconds,
        )
    return reply


def closed(text: str) -> str:
    """A cut reply without a code block it never closed: half a block is neither shown
    as one nor read for what to run."""
    if text.count("```") % 2:
        text = text[: text.rfind("```")]
    return text.rstrip()


def _cut(text: str, limit: int, what: str, keep_end: bool = False) -> str:
    if len(text) <= limit:
        return text
    note = f"[{what} was cut: {len(text) - limit} characters are left out here]"
    return f"{note}\n{text[-limit:]}" if keep_end else f"{text[:limit]}\n{note}"


def room(context_tokens: int, reply_tokens: int) -> int:
    """Characters all command results of one question may take in a model's window: about
    a third of what the reply leaves, at three characters a token. The rest is for the
    instructions, the tools or the fleet's data, and the conversation."""
    return max(1000, int((context_tokens - reply_tokens) * 3 * 0.35))


def shares(lengths: list[int], space: int) -> list[int]:
    """`space` divided over texts: a short one stays whole, the long ones share the rest."""
    shares = [0] * len(lengths)
    order = sorted(range(len(lengths)), key=lengths.__getitem__)
    for done, i in enumerate(order):
        shares[i] = min(lengths[i], max(0, space) // (len(order) - done))
        space -= shares[i]
    return shares


def _headed(result: str, limit: int) -> tuple[str, str]:
    """A result's heading (its first line, `$ command (where, exit code)`) and the rest.
    A very long command is shortened in the middle: where it ran and how it ended stay."""
    if not result.startswith("$ "):
        return "", result
    head, _, body = result.partition("\n")
    if len(head) > limit:
        head = f"{head[: limit // 2]} … {head[-(limit // 2) :]}"
    return head, body


def asked(question: str, results: Sequence[str] = (), space: int = RESULT * RESULTS) -> str:
    """The question as the model gets it. Too long a part is cut and says so; a
    command's result keeps its end, where its errors usually are, and always its
    heading. `space`: characters all results together may take (`room`)."""
    parts = [_cut(question.strip(), QUESTION, "The question")]
    limit = max(60, min(300, space // (2 * max(1, len(results)))))
    headed = [_headed(r, limit) for r in results]
    bodies = [body for _, body in headed]
    # Each heading and note takes room too.
    left = space - sum(len(head) + 80 for head, _ in headed)
    parts_of = shares([min(len(body), RESULT) for body in bodies], left)
    for (head, body), share in zip(headed, parts_of, strict=True):
        if len(body) > share:
            note = f"[This result was cut: {len(body) - share} characters are left out here]"
            body = f"{note}\n{body[-share:]}" if share else note
        parts.append(f"{head}\n{body}" if head else body)
    return "\n\n".join(parts)


_WAITING = re.compile("|".join(p for words in WORDS["waiting"].values() for p in words), re.I)
_SENTENCE = re.compile(r"[^.!?\n]*(?:[.!?]+|\n|$)")
_QUOTED = re.compile(
    r"(?s:```.*?```)|`[^`\n]*`|\"[^\"\n]*\"|„[^“\n]*“|“[^”\n]*”|«[^»\n]*»|(?m:^>.*$)"
)


def without_waiting(text: str) -> str:
    """`text` without the sentences that say he is waiting: once the answer is written,
    nothing runs that could still arrive. What he quotes (a log line, code) stays."""
    quoted: list[str] = []

    def aside(found: re.Match[str]) -> str:
        quoted.append(found.group())
        return f"\0{len(quoted) - 1}\0"

    prose = _QUOTED.sub(aside, text)
    if not _WAITING.search(prose):
        return text
    kept = "".join(s for s in _SENTENCE.findall(prose) if not _WAITING.search(s)).strip()
    return re.sub("\0([0-9]+)\0", lambda m: quoted[int(m[1])], kept)


_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)
_CODE = re.compile(r"```.*?```|`[^`]*`|\"[^\"]*\"|„[^“]*“|«[^»]*»|\S*[/_\\.:]\S+", re.S)
_COMMON = {lang: frozenset(words) for lang, words in WORDS["common"].items()}
# Letters that only one of the app's languages writes.
_LETTERS: dict[str, str] = WORDS["letters"]


_ASKED = {
    lang: re.compile("|".join(patterns), re.I) for lang, patterns in WORDS["asked_language"].items()
}


def asked_language(question: str) -> str | None:
    """The language a person explicitly asks to be answered in, if they do."""
    text = _CODE.sub(" ", question)
    found = [(m.start(), lang) for lang, p in _ASKED.items() for m in p.finditer(text)]
    return max(found)[1] if found else None


def spoken(question: str, earlier: Sequence[str], fallback: str) -> str:
    """The language to answer in. What the person asked for comes first (now, else the
    last time in this conversation); then the language of the question; when it does not
    tell, that of the conversation; else `fallback`, the app's."""
    said = [t[:QUESTION] for t in (question, *reversed(earlier)) if t]
    for tell in (asked_language, language):
        for text in said:
            if found := tell(text):
                return found
    return fallback


def language(question: str) -> str | None:
    """The language a question is written in, or None when it does not tell: fewer than
    four words, or two languages too close to each other. Names, paths and quoted text
    do not count."""
    words = [w.lower() for w in _TOKEN.findall(_CODE.sub(" ", question))]
    if len(words) < 4:
        return None
    # A word several languages share counts for each of them only in part.
    shared = {w: sum(w in common for common in _COMMON.values()) for w in words}
    scores = {
        lang: sum(2 / shared[w] for w in words if w in common)
        + sum(any(c in w for c in _LETTERS.get(lang, "")) for w in words)
        for lang, common in _COMMON.items()
    }
    (best, score), (_, second) = sorted(scores.items(), key=lambda s: -s[1])[:2]
    # A mix of two languages tells nothing: one has to be well ahead of the other.
    return best if score and score >= 1.5 * second else None


# "Sie" and "Ihr" at the start of a sentence may mean "they"; inside one they address.
_FORMAL = re.compile(r"(?<=[\w,;] )(?:Sie|Ihnen|Ihre?[mnrs]?)\b")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def amiss(answer: str, question: str, lang: str) -> list[str]:
    """What an answer in `lang` got wrong that is worth asking for it once more."""
    prose = _CODE.sub(" ", answer)
    found = []
    if lang == "de" and _FORMAL.search(prose):
        found.append('address the person with "du", never with "Sie"')
    if _CJK.search(answer) and not _CJK.search(question):
        found.append("write no Chinese, Japanese or Korean characters")
    return found
