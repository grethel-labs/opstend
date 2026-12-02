"""Every language of the app has every text, and code stays English.

`web/src/languages.json` is the single list of languages. The app, the server, the
documentation generators and Zorec's rules all read their texts from data files; this
file checks that each of those has every language, that translations keep what must
not change (placeholders, code, links), and that no translated text hides in code.
"""

import json
import re
import string
import unicodedata
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = json.loads((ROOT / "web/src/languages.json").read_text())
CODES = [language["code"] for language in LANGUAGES]
OTHERS = [code for code in CODES if code != "en"]
CONCEPT = {"de": "konzept.md"}
# Codes of languages the app might get later: a text in one of them must be in the list.
ELSEWHERE = {"nl", "pt", "pl", "sv", "da", "nb", "fi", "cs", "ja", "zh", "ru", "tr", "uk"}
LOCALES = ROOT / "src/opstend/locales"


def placeholders(text: str) -> list[str]:
    return sorted(f for _, f, _, _ in string.Formatter().parse(text) if f is not None)


FENCE = re.compile(r"```.*?```", re.DOTALL)


def code_spans(text: str) -> list[str]:
    """Code blocks and inline code: commands and names that a translation must not touch."""
    blocks = FENCE.findall(text)
    return sorted(blocks + re.findall(r"`[^`\n]+`", FENCE.sub("", text)))


def links(text: str) -> tuple[int, list[str]]:
    """How many links there are, and the addresses outside the docs (anchors and the page
    of each language may differ)."""
    return len(re.findall(r"\]\(", text)), sorted(re.findall(r"https?://[^\s)\"'<>`]+", text))


def same_fixed_parts(english: str, translated: str) -> bool:
    return (
        placeholders(english) == placeholders(translated)
        and code_spans(english) == code_spans(translated)
        and links(english) == links(translated)
    )


# --- the list of languages -----------------------------------------------------------


def test_the_list_of_languages_is_complete_and_starts_with_english():
    assert CODES[0] == "en" and len(set(CODES)) == len(CODES)
    for language in LANGUAGES:
        assert language.keys() == {"code", "name", "locale"}, language
        assert language["locale"].split("-")[0] == language["code"]
    assert sorted(path.stem for path in LOCALES.glob("*.json")) == sorted(OTHERS)


# --- the app's catalogs --------------------------------------------------------------


def catalogs() -> dict[str, dict[str, str]]:
    return {code: json.loads((LOCALES / f"{code}.json").read_text()) for code in OTHERS}


def test_every_catalog_has_the_same_texts():
    found = catalogs()
    every = set().union(*(catalog.keys() for catalog in found.values()))
    for code, catalog in found.items():
        missing = sorted(every - catalog.keys())
        assert not missing, f"{code}.json lacks {len(missing)} texts, e.g. {missing[:3]}"


@pytest.mark.parametrize("code", OTHERS)
def test_translations_keep_placeholders_code_and_links(code):
    for english, translated in catalogs()[code].items():
        assert translated.strip(), (code, english)
        assert same_fixed_parts(english, translated), (code, english, translated)


@pytest.mark.parametrize("code", OTHERS)
def test_sentences_are_really_translated(code):
    """A copied English sentence is a forgotten translation."""
    same = [
        english
        for english, translated in catalogs()[code].items()
        if english == translated and len(re.findall(r"[A-Za-z]{3,}", english)) >= 5
    ]
    assert not same, f"{code}.json repeats {len(same)} English sentences, e.g. {same[:3]}"


# --- texts of the documentation ------------------------------------------------------


def test_every_guide_and_gallery_text_is_translated():
    translations = json.loads((ROOT / "web/scripts/docs/translations.json").read_text())
    assert len(translations) > 50
    for english, translated in translations.items():
        assert sorted(translated) == sorted(OTHERS), english
        for code, text in translated.items():
            assert text.strip() and same_fixed_parts(english, text), (code, english)


def every_language(value: Any, where: str) -> None:
    """A value that has a text per language has every language, and nothing else."""
    if isinstance(value, dict) and "en" in value:
        others = (value.keys() & ELSEWHERE) - set(CODES)
        assert not others, (where, others)
        for code in CODES:
            assert value.get(code), (where, code)
        rest = {key: item for key, item in value.items() if key not in CODES}
        every_language(rest, where)
        return
    items = (
        value.items()
        if isinstance(value, dict)
        else enumerate(value)
        if isinstance(value, list)
        else ()
    )
    for key, item in items:
        every_language(item, f"{where}/{key}")


def test_the_words_of_the_generated_pages_exist_in_every_language():
    every_language(yaml.safe_load((ROOT / "docs/words.yaml").read_text()), "words.yaml")


def test_every_idea_is_described_in_every_language():
    pillars = yaml.safe_load((ROOT / "docs/pillars.yaml").read_text())
    every_language(pillars, "pillars.yaml")
    assert "en" in json.dumps(pillars)


def test_zorec_understands_every_language():
    words = json.loads((ROOT / "src/opstend/zorec/words.json").read_text())
    for intent, value in words.items():
        if intent.startswith("_"):
            continue
        every_language(value, f"words.json/{intent}")
    questions = json.loads((ROOT / "tests/data/questions.json").read_text())
    for name, value in questions.items():
        if not name.startswith("_"):
            every_language(value, f"questions.json/{name}")


@pytest.mark.parametrize("code", OTHERS)
def test_every_language_has_its_readme_and_start_pages(code):
    assert (ROOT / f"README.{code}.md").is_file()
    assert (ROOT / f"docs/{code}/index.md").is_file()
    assert (ROOT / f"docs/{code}/{CONCEPT.get(code, 'concept.md')}").is_file()
    assert (ROOT / f"docs/{code}/zorec.md").is_file()
    switch = (ROOT / "README.md").read_text()[:900]
    assert f"README.{code}.md" in switch, "the language switch at the top of README.md"


# --- code stays English --------------------------------------------------------------

# Files that hold the translations; everything else is code and is written in English.
DATA = (
    "src/opstend/locales/",
    "src/opstend/zorec/words.json",
    "web/src/languages.json",
    "web/scripts/docs/translations.json",
    "tests/data/",
    "src/opstend/api/static/",
    "mkdocs.yml",  # the site's navigation names the pages of each language
    "tests/test_languages.py",  # the words below
)
CODE = (".py", ".ts", ".tsx", ".mjs", ".js", ".sh", ".css", ".html", ".yml", ".yaml", ".toml")
# Words of the other languages that never occur in English code or comments.
FOREIGN = re.compile(
    r"\b(und|nicht|wird|werden|oder|einen|bitte|deine|dein|auch|noch|keine|schon|wenn|dann"
    r"|avec|pour|dans|vous|nous|sont|aussi"
    r"|della|sono|questo|anche|ancora"
    r"|pero|tambi[eé]n|puede|todos)\b",
    re.IGNORECASE,
)


def accented(text: str) -> list[str]:
    """Latin letters with accents, umlauts and the like (not symbols such as bullets or dashes)."""
    return [
        ch
        for ch in text
        if ord(ch) > 127
        and unicodedata.category(ch).startswith("L")
        and "LATIN" in unicodedata.name(ch, "")
    ]


CODE_FOLDERS = (
    "src",
    "scripts",
    "tests",
    "packaging",
    ".github",
    "web/src",
    "web/e2e",
    "web/scripts",
)


def code_files() -> list[Path]:
    found = [path for path in ROOT.iterdir() if path.is_file()]
    for folder in CODE_FOLDERS:
        found += [path for path in (ROOT / folder).rglob("*") if path.is_file()]
    web = ROOT / "web"
    found += [path for path in web.iterdir() if path.is_file()]
    return [
        path
        for path in found
        if path.name.endswith(CODE)
        and not str(path.relative_to(ROOT)).startswith(DATA)
        and "node_modules" not in path.parts
        and "__pycache__" not in path.parts
    ]


def test_code_and_comments_are_english():
    found = []
    for path in code_files():
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            letters = accented(line)
            words = FOREIGN.findall(line)
            if letters or words:
                found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
    assert not found, "translated text belongs in a data file:\n" + "\n".join(found[:30])
