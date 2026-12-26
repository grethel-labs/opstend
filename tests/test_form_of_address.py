"""Every catalog addresses the reader in one form (#866).

German, Spanish and Italian say "you" familiarly, French formally. The patterns for the
other form, with the reasons for the few exceptions, are in tests/data/address.json.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "tests/data/address.json").read_text())
LANGUAGES = [code for code, rule in RULES.items() if isinstance(rule, dict)]


def other_form(code: str, english: str, text: str) -> str:
    """What in `text` uses the other form of address, or ""."""
    rule = RULES[code]
    if found := re.search(rule["anywhere"], text):
        return found.group()
    at_start = rule.get("at_start")
    if at_start and re.search(rule["english_you"], english):
        if found := re.search(at_start, text):
            return found.group()
    orders = not rule.get("if_english_orders") or re.search(RULES["english_orders"], english)
    if (imperative := rule.get("imperative")) and orders:
        if found := re.search(imperative, text):
            return found.group()
    return ""


def test_every_catalog_has_a_rule():
    catalogs = (ROOT / "src/opstend/locales").glob("*.json")
    assert sorted(path.stem for path in catalogs) == sorted(LANGUAGES)


@pytest.mark.parametrize("code", LANGUAGES)
def test_a_catalog_uses_one_form_of_address(code):
    catalog = json.loads((ROOT / f"src/opstend/locales/{code}.json").read_text())
    excepted = RULES[code]["exceptions"]
    assert not excepted.keys() - catalog.keys(), "an exception for a text that is gone"
    found = {
        english: what
        for english, text in catalog.items()
        if english not in excepted and (what := other_form(code, english, text))
    }
    assert not found, f"{len(found)} texts do not say {RULES[code]['form']!r}: {found}"
    # An exception that is not needed any more goes.
    assert all(other_form(code, english, catalog[english]) for english in excepted)


# One sentence of the other form and one that only looks like it, per language.
EXAMPLES = json.loads((ROOT / "tests/data/address_examples.json").read_text())


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: f"{e['language']}: {e['text']}")
def test_the_patterns_tell_the_address_from_words_that_look_the_same(example):
    found = other_form(example["language"], example["english"], example["text"])
    assert bool(found) == example["other_form"], found
