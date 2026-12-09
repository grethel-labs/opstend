"""Texts with a number take the form each language asks for it ("1 security update",
"2 security updates"; in French also "0" with the form for one thing).

Every such text is written with both English forms, `trn(one, other, ...)` on the
server and `tn(one, other, count)` in the web app, and each form is translated on its
own (see `opstend.i18n.trn`).
"""

import ast
import importlib.machinery
import importlib.util
import json
import re
import string
import types
from datetime import UTC, datetime

import pytest

from opstend import i18n
from test_i18n import ROOT, server_calls, web_plurals, web_sources

# Which of 0, 1 and 2 take the form for one thing (CLDR, category "one"). A new
# language needs its line here.
ONE = {"en": {1}, "de": {1}, "es": {1}, "fr": {0, 1}, "it": {1}}

# Nouns (named in English) that read the same for one thing and for several in a
# language; every other pair of translations must differ, or the form for one thing
# was not translated.
SAME = {
    "de": {"character", "node", "signing key", "transmission error"},
    "es": {"CPU"},
    "fr": {"CPU"},
    "it": {"CPU", "client", "core", "host", "token"},
}


def placeholders(text: str) -> dict[str, str]:
    return {f: spec or "" for _, f, spec, _ in string.Formatter().parse(text) if f}


def server_plurals() -> list[tuple[str, str, str]]:
    """(one, other, by) of every trn() call of the server."""
    found = []
    for path in (ROOT / "src/opstend").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "trn"
            ):
                one, other = (a.value for a in node.args[:2])  # type: ignore[attr-defined]
                by = next(
                    (k.value.value for k in node.keywords if k.arg == "by"),  # type: ignore[attr-defined]
                    "count",
                )
                found.append((one, other, by))
    return found


def every_plural() -> list[tuple[str, str, str]]:
    """(one, other, by): in the web app the number is given apart (`tn(one, other,
    count)`); any of its placeholders stands for it here, as all of them get it."""
    web = {(o, t, min(placeholders(o) | placeholders(t))) for o, t in web_plurals()}
    return sorted(set(server_plurals()) | web)


def test_the_rules_of_every_language():
    assert set(ONE) == set(i18n.languages())
    for lang, ones in ONE.items():
        assert {n for n in (0, 1, 2, 3, 11, 21) if i18n.is_one(lang, n)} == ones, lang
    assert not i18n.is_one("en", 1.0) and i18n.is_one("fr", 1.5)


def test_texts_with_a_number_are_found():
    assert len(server_plurals()) > 50 and len(web_plurals()) > 30
    assert all(len(call) >= 2 for call in server_calls("trn"))


@pytest.mark.parametrize("lang", sorted(ONE))
@pytest.mark.parametrize("n", [0, 1, 2])
def test_every_text_with_a_number_takes_the_form_of_its_language(lang, n):
    for one, other, by in every_plural():
        names = placeholders(one) | placeholders(other)
        assert by in names or one == "An adapter has 1 service.", (one, by)
        params = {
            name: datetime(2026, 12, 6, tzinfo=UTC) if "%" in spec else n
            for name, spec in names.items()
        }
        chosen = one if n in ONE[lang] else other
        if lang != "en":
            assert chosen in i18n.catalog(lang), (lang, chosen)
        said = i18n.render({"t": other, "p": params, "one": one, "by": by}, lang)
        assert said == i18n.translate(chosen, lang).format(**params), (lang, n, one)
        # The stored text keeps both forms, so every reader gets the right one.
        meta = i18n.trn(one, other, by=by, **params).meta()  # type: ignore[attr-defined]
        assert i18n.render(meta, lang) == said


@pytest.mark.parametrize("lang", sorted(ONE))
def test_both_forms_are_translated_apart(lang):
    for one, other, _ in every_plural():
        a, b = i18n.translate(one, lang), i18n.translate(other, lang)
        if a == b:
            assert any(word in one for word in SAME.get(lang, ())), (lang, one, a)


# A placeholder that holds a number, followed by a word it counts: "{count} updates".
# Units (MB, GB, ms, CPU) read the same for any number.
NUMBER = (
    r"count|n|\w+_count|len_\w+|minutes|hours|days|seconds|total|needed|limit|max|"
    r"failures|cpus?|tokens|shares|errors|threshold|daily|weekly|monthly|capacity_\w+"
)
COUNTED = re.compile(
    rf"\{{(?:{NUMBER})(?::[^}}]*)?\}}\)? (?!(?:of|and|or|are|is|on|in|for|to|instead|"
    r"needed|GB|MB|KB|ms|s|W|%|CPU)\b)[A-Za-z]"
)
# A number written next to a translated noun in the web app: {x.length} {t("steps")}.
GLUED = re.compile(r"""\}\s\$?\{t\("([A-Za-z][^"]*s)"\)""")


def test_no_text_with_a_number_has_only_one_form():
    """Fails for every text that shows "1 updates" or "1 Sicherheitsupdates"."""
    from test_i18n import server_calls as calls

    found = [c[0] for c in calls("tr") if COUNTED.search(c[0])]
    pattern = re.compile(r"""\bt\(\s*("(?:[^"\\]|\\.)*")""")
    found += [
        m.group(1)
        for text in web_sources()
        for m in pattern.finditer(text)
        if COUNTED.search(m.group(1))
    ]
    found += [m.group(1) for text in web_sources() for m in GLUED.finditer(text)]
    assert not found, f"use trn()/tn() for: {found[:8]}"


def test_a_stored_text_with_a_number_follows_the_reader():
    from copy import deepcopy

    text = i18n.trn("{count} security update", "{count} security updates", count=1)
    assert text == "1 security update"
    data = i18n.with_text({}, "title", deepcopy(text))
    for lang, n in [("de", 1), ("fr", 0), ("fr", 1), ("it", 2)]:
        meta = {**data["i18n"]["title"], "p": {"count": n}}
        chosen = "{count} security update" if n in ONE[lang] else "{count} security updates"
        assert i18n.localize({**data, "i18n": {"title": meta}}, lang)["title"] == i18n.translate(
            chosen, lang
        ).format(count=n)
    # Texts stored by an older version, without the form for one thing, still render.
    for n in (1, 2):
        assert i18n.render({"t": "{count} checks failed", "p": {"count": n}}, "de") == (
            i18n.translate(f"{{count}} check{'s' if n != 1 else ''} failed", "de").format(count=n)
        )


# --- mixed versions: nodes of 1.5 read what this version stores -----------------------


def node_of_1_5() -> types.ModuleType:
    """`opstend.i18n` as released in 1.5.0 (kept as text), with today's catalogs: it knows
    a stored text by its template `t` and parameters `p` only."""
    path = str(ROOT / "tests/data/i18n-1.5.0.py.txt")
    loader = importlib.machinery.SourceFileLoader("opstend_i18n_1_5_0", path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    module.LOCALES = ROOT / "src/opstend/locales"  # read on first use: today's catalogs
    return module


@pytest.mark.parametrize("lang", sorted(ONE))
def test_a_node_of_1_5_shows_the_plural_form_of_a_stored_text(lang):
    """During a rolling update a node of 1.5 reads texts stored by this version: it
    ignores the form for one thing and shows the other form, never an error."""
    old = node_of_1_5()
    for n in (0, 1, 2):
        texts = {
            "message": i18n.trn("{count} check failed", "{count} checks failed", count=n),
            "detail": i18n.tr(
                "{text}: {time}",
                text="x",
                time=i18n.trn("{minutes} minute", "{minutes} minutes", minutes=n, by="minutes"),
            ),
        }
        doc: dict = {"id": "x"}
        for field, text in texts.items():
            doc = i18n.with_text(doc, field, text)
        doc = json.loads(json.dumps(doc))  # as the cluster stores it
        plural = i18n.translate("{count} checks failed", lang).format(count=n)
        minutes = i18n.translate("{minutes} minutes", lang).format(minutes=n)
        meta = doc["i18n"]["message"]
        assert old.render(meta, lang) == plural
        shown = old.localize(doc, lang)
        assert shown["message"] == plural
        assert shown["detail"] == i18n.translate("{text}: {time}", lang).format(
            text="x", time=minutes
        )
        # Its own I18nStr keeps the template and the parameters only.
        again = old.I18nStr(doc["message"], meta["t"], meta["p"])
        assert old.render(again.meta(), lang) == plural
        assert old.renders(meta, plural)
    # What 1.5 cannot know: the form for one thing is none of its renderings, so a node
    # of 1.5 that saves such a field again (`remember_texts`) keeps its plain text and
    # drops the template; readers then see it in the language it was written in.
    one = i18n.with_text({}, "message", i18n.trn("{count} x", "{count} xs", count=1))
    assert not old.renders(json.loads(json.dumps(one))["i18n"]["message"], "1 x")


def test_the_list_of_texts_with_a_number_is_complete():
    """`opstend/plurals.json` names the form for one thing of every server text, so that
    texts stored before both forms were kept render right as well."""
    wanted = {other: [one] if by == "count" else [one, by] for one, other, by in server_plurals()}
    assert len(wanted) == len(set(server_plurals())), "one other form, two forms for one"
    assert i18n.plurals() == dict(sorted(wanted.items())), "write src/opstend/plurals.json anew"


@pytest.mark.parametrize("lang", sorted(ONE))
def test_a_text_stored_before_keeps_its_number_right(lang):
    """Job titles of earlier versions said "1 Sicherheitsupdates auf … installieren"."""
    for n in (0, 1, 2):
        old = {
            "t": "Install {len_ups} security updates on {obs_name_target}",
            "p": {"len_ups": n, "obs_name_target": "h"},
        }
        chosen = (
            "Install {len_ups} security update on {obs_name_target}" if n in ONE[lang] else old["t"]
        )
        assert i18n.render(old, lang) == i18n.translate(chosen, lang).format(**old["p"])
