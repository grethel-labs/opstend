"""Central language management for the server and the web app.

* English is the source language and the default for the API and internal texts.
* Every human-facing text is written once in English, with named placeholders:
  ``tr("Restart {service}", service=name)``. Translations live in one catalog per
  language, ``opstend/locales/<lang>.json``, keyed by the English template. The web
  app loads the same catalogs from ``/api/i18n/<lang>``, so adding a language means
  adding one file.
* ``tr()`` returns an ``I18nStr``: the text in the current request's language that
  still knows its template and parameters. Texts that are stored (job titles, step
  effects, findings) keep that template, and the API renders them again in each
  reader's language.
"""

from __future__ import annotations

import json
import re
import string
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from datetime import datetime
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import httpx

DEFAULT = "en"
_PLACEHOLDER = re.compile(r"\{(?P<name>\w+)(![rsa])?(:[^{}]*)?\}")
_ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")
LOCALES = Path(__file__).parent / "locales"
# A stored text map can come from a request, so rendering one is bounded: at most this
# many characters, and no width or precision above _WIDEST.
LONGEST = 65_536
_WIDEST = 100
_NUMBER = re.compile(r"\d+")
_FIELDS = string.Formatter()
current: ContextVar[str] = ContextVar("opstend_lang", default=DEFAULT)


@cache
def _files() -> dict[str, Path]:
    """Catalog files by language code; only these names are ever opened."""
    return {p.stem: p for p in LOCALES.glob("*.json") if p.stem != DEFAULT}


@cache
def catalog(lang: str) -> dict[str, str]:
    path = _files().get(lang)
    if path is None:
        return {}
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    # New texts of changes not folded into the catalogs yet, in a fixed order (#733).
    for fragment in sorted((LOCALES / "new").glob("*.json")):
        texts = json.loads(fragment.read_text(encoding="utf-8"))
        data.update({text: said[lang] for text, said in texts.items() if lang in said})
    return data


@cache
def plurals() -> dict[str, list[str]]:
    """The texts with a number (`trn`) by their form for any other number: the form for
    one thing and, unless it is `count`, the name of the number. With it a text stored
    before texts kept both forms still says "1 update"."""
    data: dict[str, list[str]] = json.loads(
        (Path(__file__).parent / "plurals.json").read_text(encoding="utf-8")
    )
    return data


def languages() -> list[str]:
    return [DEFAULT, *sorted(_files())]


class I18nStr(str):
    """A rendered text that remembers how to render itself in another language. A text
    with a number (see `trn`) also keeps its form for one thing (`one`) and the name of
    its number (`by`)."""

    template: str
    params: dict[str, Any]
    one: str | None
    by: str

    def __new__(
        cls,
        rendered: str,
        template: str,
        params: dict[str, Any],
        one: str | None = None,
        by: str | None = None,
    ) -> I18nStr:
        obj = super().__new__(cls, rendered)
        obj.template = template
        obj.params = params
        obj.one = one
        obj.by = by or "count"
        return obj

    def __reduce__(self) -> tuple[Any, ...]:
        # How copy and deepcopy build it again. Without it a copy failed, and no data
        # holding a translated text could be copied at all.
        return I18nStr, (str(self), self.template, self.params, self.one, self.by)

    def meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "t": self.template,
            "p": {k: _plain(v) for k, v in self.params.items()},
        }
        if self.one is not None:
            meta["one"] = self.one
            if self.by != "count":
                meta["by"] = self.by
        return meta


# Which numbers take the form for one thing (CLDR plural rules, category "one"): in
# French 0 and 1 (and 1.5), in the other languages only the whole number 1.
SINGULAR: dict[str, Any] = {"fr": lambda n: 0 <= n < 2}


def is_one(lang: str, count: Any) -> bool:
    """Whether `count` takes the form for one thing in `lang`."""
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        return False
    rule = SINGULAR.get(lang)
    if rule:
        return bool(rule(count))
    return isinstance(count, int) and count == 1


def _plain(value: Any) -> Any:
    if isinstance(value, I18nStr):
        return {"__i18n__": value.meta()}
    if isinstance(value, datetime):
        # Kept as a time, so a format such as {start:%H:%M} works in every language.
        return {"__time__": value.isoformat()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict) and value.keys() in ({"__time__"}, {"__i18n__"}, {"__tenths__"}):
        return value  # already stored this way: a text built again from a stored one
    return str(value)


def _param(value: Any, lang: str) -> Any:
    if isinstance(value, dict) and "__i18n__" in value:
        return render(value["__i18n__"], lang)
    if isinstance(value, I18nStr):
        return render(value.meta(), lang)
    if isinstance(value, dict) and "__tenths__" in value:
        said = f"{value['__tenths__']:.1f}".removesuffix(".0")
        return said if lang == DEFAULT else said.replace(".", ",")  # de, es, fr, it
    if isinstance(value, dict) and "__time__" in value:
        return datetime.fromisoformat(value["__time__"])
    return value


def tenths(value: float) -> dict[str, float]:
    """A number with one decimal, written the way the reader's language writes it."""
    return {"__tenths__": value}


def translate(template: str, lang: str | None = None) -> str:
    return catalog(lang or current.get()).get(template, template)


def render(meta: dict[str, Any], lang: str | None = None) -> str:
    """A stored text in `lang`. It never raises: one odd entry must not break a page."""
    lang = lang or current.get()
    params = {k: _param(v, lang) for k, v in meta.get("p", {}).items()}
    template = str(meta.get("t", ""))
    one, by = meta.get("one"), meta.get("by")
    if not one and template in plurals():
        # Stored before texts kept their form for one thing: known by its other form.
        one, by = (plurals()[template] + ["count"])[:2]
    if one and is_one(lang, params.get(str(by or "count"))):
        template = str(one)  # this language says it of one thing
    for candidate in (translate(template, lang), template):
        candidate = _one_full_stop(candidate, params)
        for values in (params, {k: _revive(v) for k, v in params.items()}):
            try:
                return _format(candidate, values)
            except (KeyError, IndexError, ValueError, TypeError, AttributeError):
                continue
    # Still not possible: show the sentence with the plain values.
    return _fill(translate(template, lang), params)


@lru_cache(maxsize=8192)
def _pieces(template: str) -> tuple[tuple[str, str | None, str, str | None], ...]:
    """The parts of a template, once it is known to ask only for named fields with
    widths and precisions up to _WIDEST and no nested field in a format."""
    found = []
    for literal, field, spec, conversion in _FIELDS.parse(template):
        if field is not None:
            if not field.isidentifier():
                raise KeyError(field)
            spec = spec or ""
            if "{" in spec or any(int(n) > _WIDEST for n in _NUMBER.findall(spec)):
                raise ValueError(spec)
        found.append((literal, field, spec or "", conversion))
    return tuple(found)


def _format(template: str, values: dict[str, Any]) -> str:
    """`template.format(**values)` for named fields only (see `_pieces`), at most LONGEST
    characters. Anything else raises ValueError or KeyError."""
    out: list[str] = []
    size = 0
    for literal, field, spec, conversion in _pieces(template):
        piece = literal
        if field is not None:
            value = values[field]
            if conversion:
                value = _FIELDS.convert_field(value, conversion)
            piece += format(value, spec)
        size += len(piece)
        if size > LONGEST:
            raise ValueError("the text is too long")
        out.append(piece)
    return "".join(out)


def _fill(template: str, params: dict[str, Any]) -> str:
    """The sentence with the plain values put in, at most LONGEST characters."""
    out: list[str] = []
    size, last = 0, 0
    for m in _PLACEHOLDER.finditer(template):
        value = str(params[m["name"]]) if m["name"] in params else m[0]
        out += [template[last : m.start()], value]
        size += m.start() - last + len(value)
        last = m.end()
        if size > LONGEST:
            return "".join(out)[:LONGEST]
    out.append(template[last:])
    return "".join(out)[:LONGEST]


_ENDS_SENTENCE = (".", "!", "?", "…", "。", ":")
_FULL_STOP_AFTER = re.compile(r"\{(\w+)\}\.(?!\.)")


def _one_full_stop(template: str, params: dict[str, Any]) -> str:
    """`{reason}. Then …` with a reason that ends its own sentence: without the second
    full stop (no "..")."""
    if "}." not in template:  # most texts: nothing to look at (renders are many)
        return template

    def keep(m: re.Match[str]) -> str:
        value = params.get(m[1])
        if isinstance(value, str) and value.rstrip().endswith(_ENDS_SENTENCE):
            return "{" + m[1] + "}"
        return m[0]

    return _FULL_STOP_AFTER.sub(keep, template)


def said(exc: BaseException, limit: int = 1500) -> str:
    """The message of an exception to show or store. Our own text (`tr`) keeps its
    template, so it is told in each reader's language; any other is cut to `limit`."""
    if len(exc.args) == 1 and isinstance(exc.args[0], I18nStr):
        return exc.args[0]
    text = str(exc)[:limit]
    # httpx often gives a time-out no message, or one that does not say who was asked.
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        if server := _asked(exc):
            return tr("{server} does not answer (time-out).", server=server)
        return text if text.strip() else tr("Nothing answered in time (time-out).")
    if text.strip():
        return text
    kind = type(exc).__name__
    if server := _asked(exc):
        return tr("{server} does not answer ({kind}).", server=server, kind=kind)
    return tr("It failed without saying why ({kind}).", kind=kind)


def _asked(exc: BaseException) -> str:
    """The server a request of httpx went to, or nothing."""
    if not isinstance(exc, httpx.RequestError):
        return ""
    try:
        return exc.request.url.host
    except RuntimeError:  # no request was kept with it
        return ""


def in_one_line(exc: BaseException, limit: int) -> str:
    """`said` for a part of a sentence: a program's message on one line."""
    text = said(exc)
    if isinstance(text, I18nStr):
        return text
    return " ".join(text.split())[:limit]


def _revive(value: Any) -> Any:
    """Times stored by earlier versions as plain text, for formats such as {start:%H:%M}."""
    if isinstance(value, str) and _ISO_TIME.match(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def tr(template: str, **params: Any) -> str:
    """Translate `template` into the current language and fill in the parameters."""
    return I18nStr(render({"t": template, "p": params}), template, params)


def trn(one: str, other: str, *, by: str = "count", **params: Any) -> str:
    """A text with a number: `one` says it of one thing, `other` of any other number,
    both in English. The number is the parameter `by` (`count` unless named). Each form
    is translated on its own, and each language picks the one its own rule asks for:
    "1 security update", "2 security updates"; in French 0 takes the form for one
    thing as well."""
    meta = {"t": other, "p": params, "one": one, **({"by": by} if by != "count" else {})}
    return I18nStr(render(meta), other, params, one, by)


def joined(texts: Iterable[Any], sep: str = ", ") -> str:
    """Texts one after another with `sep` (", ", "; ", " " or a new line), each keeping its
    own template: stored and read in another language, every part is translated, not only
    the frame. Empty ones are left out."""
    out: Any = ""
    for i, text in enumerate(t for t in texts if t != ""):
        if i == 0:
            out = text
        elif sep == "; ":
            out = tr("{first}; {rest}", first=out, rest=text)
        elif sep == " ":
            out = tr("{first} {rest}", first=out, rest=text)
        elif sep == "\n":
            out = tr("{first}\n{rest}", first=out, rest=text)
        else:
            out = tr("{first}, {rest}", first=out, rest=text)
    return out if isinstance(out, str) else str(out)


def pick(accept_language: str | None, preferred: str | None = None) -> str:
    available = languages()
    if preferred in available:
        return preferred
    for part in (accept_language or "").split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in available:
            return code
    return DEFAULT


async def as_said[T](
    text: str, read: Callable[[], Awaitable[T]], say: Callable[[T], str]
) -> T | None:
    """What `read` finds now, when saying it gives `text` in some language; None when no
    language gives it. For a stored text that is compared with what holds now: it was
    written in its author's language, which need not be the one of who compares (#720)."""
    for lang in dict.fromkeys([current.get(), *languages()]):
        token = current.set(lang)
        try:
            found = await read()
            if say(found) == text:
                return found
        finally:
            current.reset(token)
    return None


# --- stored texts -------------------------------------------------------------------


def capture(fields: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Templates of every I18nStr among `fields`, for storing next to the text."""
    return {k: v.meta() for k, v in fields.items() if isinstance(v, I18nStr)}


def stored(text: str, meta: dict[str, Any] | None) -> str:
    """A text read back from storage with its template, so that it can be told in another
    language again (a stored text without one stays plain)."""
    if meta is None or not renders(meta, text):
        return text
    return I18nStr(
        str(text), str(meta["t"]), dict(meta.get("p", {})), meta.get("one"), meta.get("by")
    )


def renders(meta: dict[str, Any], text: Any) -> bool:
    """Whether `text` is what the stored template `meta` says, in one of the languages
    (a text is stored as rendered in the language of whoever caused it)."""
    return isinstance(text, str) and any(render(meta, lang) == text for lang in languages())


def with_text(doc: dict[str, Any], field: str, text: str) -> dict[str, Any]:
    """`doc` with `field` set to `text` as plain data, the way the cluster stores it: a
    translated text keeps its template in the doc's `i18n` map, any other text drops the
    template an earlier one left there."""
    texts = {k: v for k, v in (doc.get("i18n") or {}).items() if k != field}
    texts.update(capture({field: text}))
    return {**doc, field: str(text), "i18n": texts}


@cache
def _templates() -> frozenset[str]:
    """Every template OpsTend writes: the keys of the catalogs and both forms of each
    text with a number."""
    found = set(plurals())
    found.update(str(forms[0]) for forms in plurals().values() if forms)
    for lang in _files():
        found.update(catalog(lang))
    return frozenset(found)


def ours(meta: Any) -> bool:
    """Whether a stored text map names a template of OpsTend's own (and so may be
    rendered): anyone can store a map next to data they send."""
    if not isinstance(meta, dict):
        return False
    return all(meta.get(k) is None or meta.get(k) in _templates() for k in ("t", "one"))


def localize(data: Any, lang: str | None = None) -> Any:
    """Render stored texts (objects with an `i18n` map) in the reader's language. A map
    whose template is not one of OpsTend's leaves the stored text as it is."""
    lang = lang or current.get()
    if isinstance(data, list):
        return [localize(x, lang) for x in data]
    if isinstance(data, I18nStr):
        return render(data.meta(), lang)
    if isinstance(data, dict):
        out = {k: localize(v, lang) for k, v in data.items() if k != "i18n"}
        texts = data.get("i18n")
        for field, meta in texts.items() if isinstance(texts, dict) else ():
            if field in out and ours(meta):
                out[field] = render(meta, lang)
        return out
    return data
