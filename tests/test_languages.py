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
    asked = json.loads((ROOT / "tests/data/docs_questions.json").read_text())
    for name, value in asked.items():
        if not name.startswith("_"):
            every_language(value, f"docs_questions.json/{name}")


@pytest.mark.parametrize("code", OTHERS)
def test_every_language_has_its_readme_and_start_pages(code):
    assert (ROOT / f"README.{code}.md").is_file()
    assert (ROOT / f"docs/{code}/index.md").is_file()
    assert (ROOT / f"docs/{code}/{CONCEPT.get(code, 'concept.md')}").is_file()
    assert (ROOT / f"docs/{code}/zorec.md").is_file()
    switch = (ROOT / "README.md").read_text()[:900]
    assert f"README.{code}.md" in switch, "the language switch at the top of README.md"


# --- pages of the documentation written by hand -------------------------------------

DOCS = ROOT / "docs"
# Pages that exist in every language. English is the source; a translation keeps every
# heading, code block, inline code and link of it, and links to the other translations.
TRANSLATED_PAGES = {
    "first-fleet.md": {
        "de": "de/erste-flotte.md",
        "fr": "fr/premiere-flotte.md",
        "it": "it/prima-flotta.md",
        "es": "es/primera-flota.md",
    },
    "operations.md": {
        "de": "de/betrieb.md",
        "fr": "fr/exploitation.md",
        "it": "it/gestione.md",
        "es": "es/operacion.md",
    },
    "app-updates.md": {
        "de": "de/anwendungs-updates.md",
        "fr": "fr/mises-a-jour-applications.md",
        "it": "it/aggiornamenti-applicazioni.md",
        "es": "es/actualizaciones-aplicaciones.md",
    },
    "security.md": {
        "de": "de/sicherheit.md",
        "fr": "fr/securite.md",
        "it": "it/sicurezza.md",
        "es": "es/seguridad.md",
    },
    "threat-model.md": {
        "de": "de/bedrohungsmodell.md",
        "fr": "fr/modele-de-menace.md",
        "it": "it/modello-delle-minacce.md",
        "es": "es/modelo-de-amenazas.md",
    },
    "secrets.md": {
        "de": "de/geheimnisse.md",
        "fr": "fr/secrets.md",
        "it": "it/segreti.md",
        "es": "es/secretos.md",
    },
    "vulnerability-data.md": {
        "de": "de/schwachstellendaten.md",
        "fr": "fr/donnees-de-vulnerabilites.md",
        "it": "it/dati-di-vulnerabilita.md",
        "es": "es/datos-de-vulnerabilidades.md",
    },
    "backups.md": {
        "de": "de/backups.md",
        "fr": "fr/sauvegardes.md",
        "it": "it/backup.md",
        "es": "es/copias-de-seguridad.md",
    },
    "disaster-recovery.md": {
        "de": "de/wiederherstellung.md",
        "fr": "fr/reprise-apres-sinistre.md",
        "it": "it/ripristino-dopo-disastro.md",
        "es": "es/recuperacion-ante-desastres.md",
    },
}
# Other pages with translations: a translated page links to them, not to the English one.
OTHER_TRANSLATIONS = {
    "index.md": {code: f"{code}/index.md" for code in OTHERS},
    "concept.md": {code: f"{code}/{CONCEPT.get(code, 'concept.md')}" for code in OTHERS},
    "zorec.md": {code: f"{code}/zorec.md" for code in OTHERS},
    "features.md": {
        "de": "de/funktionen.md",
        "fr": "fr/fonctionnalites.md",
        "it": "it/funzionalita.md",
        "es": "es/funciones.md",
    },
    "compatibility.md": {
        "de": "de/kompatibilitaet.md",
        "fr": "fr/compatibilite.md",
        "it": "it/compatibilita.md",
        "es": "es/compatibilidad.md",
    },
    "glossary.md": {"de": "de/begriffe.md"},
}
EVERY_TRANSLATION = TRANSLATED_PAGES | OTHER_TRANSLATIONS
# A translated page -> its English source and its language.
SOURCE_OF = {
    page: (english, code)
    for english, pages in EVERY_TRANSLATION.items()
    for code, page in pages.items()
}


def page_text(page: str) -> str:
    return (DOCS / page).read_text()


def without_code(text: str) -> str:
    return re.sub(r"`[^`]+`", "", FENCE.sub("", text))


def heading_ids(text: str) -> list[tuple[int, str]]:
    """Level and anchor of every heading, as the site makes them (Python-Markdown's toc)."""
    found, seen = [], set()
    for hashes, title in re.findall(r"^(#{1,6}) +(.+?) *#*$", FENCE.sub("", text), re.M):
        plain = re.sub(r"[`*_]", "", title)
        plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()
        slug = re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", plain).strip().lower())
        unique, number = slug, 0
        while unique in seen:
            number += 1
            unique = f"{slug}_{number}"
        seen.add(unique)
        found.append((len(hashes), unique))
    return found


def fenced_blocks(text: str) -> list[str]:
    return FENCE.findall(text)


def inline_code(text: str) -> list[str]:
    """Inline code, also when a line break falls inside it."""
    return sorted(" ".join(span.split()) for span in re.findall(r"`[^`]+`", FENCE.sub("", text)))


def link_targets(page: str) -> list[str]:
    """Every link of a page, as the English page it leads to: a translated page counts as
    its English source, a heading of it as the same heading in English."""
    targets = []
    for target in re.findall(r"\]\(([^)\s]+)", without_code(page_text(page))):
        if re.match(r"[a-z]+:", target):
            targets.append(target)
            continue
        path, _, anchor = target.partition("#")
        resolved = (DOCS / page).parent / path if path else DOCS / page
        name = resolved.resolve().relative_to(DOCS.resolve()).as_posix()
        english, _ = SOURCE_OF.get(name, (name, "en"))
        if anchor and english != name and name.endswith(".md"):
            ids = [slug for _, slug in heading_ids(page_text(name))]
            source = [slug for _, slug in heading_ids(page_text(english))]
            anchor = source[ids.index(anchor)] if anchor in ids else f"missing:{anchor}"
        targets.append(f"{english}#{anchor}" if anchor else english)
    return sorted(targets)


def nav_pages() -> set[str]:
    def walk(item: Any) -> list[str]:
        if isinstance(item, str):
            return [item]
        if isinstance(item, dict):
            return [page for value in item.values() for page in walk(value)]
        if isinstance(item, list):
            return [page for value in item for page in walk(value)]
        return []

    return set(walk(yaml.safe_load((ROOT / "mkdocs.yml").read_text())["nav"]))


TRANSLATIONS = [
    (english, code, page)
    for english, pages in TRANSLATED_PAGES.items()
    for code, page in pages.items()
]


def test_every_translated_page_exists_in_every_language_and_in_the_menu():
    menu = nav_pages()
    for english, pages in TRANSLATED_PAGES.items():
        assert sorted(pages) == sorted(OTHERS), english
        for page in [english, *pages.values()]:
            assert (DOCS / page).is_file(), f"docs/{page} is missing"
            assert page in menu, f"docs/{page} is not in the menu of mkdocs.yml"


@pytest.mark.parametrize(("english", "code", "page"), TRANSLATIONS)
def test_a_translated_page_keeps_headings_code_and_links(english, code, page):
    source, translated = page_text(english), page_text(page)
    assert [level for level, _ in heading_ids(translated)] == [
        level for level, _ in heading_ids(source)
    ], f"{page}: the headings differ from {english}"
    assert fenced_blocks(translated) == fenced_blocks(source), f"{page}: a code block differs"
    assert inline_code(translated) == inline_code(source), f"{page}: inline code differs"
    assert link_targets(page) == link_targets(english), f"{page}: the links differ"


@pytest.mark.parametrize(("english", "code", "page"), TRANSLATIONS)
def test_a_translated_page_links_to_translations_and_every_language(english, code, page):
    for target in re.findall(r"\]\(([^)#\s]+)", without_code(page_text(page))):
        if re.match(r"[a-z]+:", target):
            continue
        name = ((DOCS / page).parent / target).resolve().relative_to(DOCS.resolve()).as_posix()
        translation = EVERY_TRANSLATION.get(name, {}).get(code)
        assert name == english or not translation, (
            f"{page} links to {name} instead of {translation}"
        )
    switch = page_text(page).split("\n\n")[1]
    for other, other_page in TRANSLATED_PAGES[english].items():
        if other != code:
            assert other_page.split("/")[1] in switch, (page, "language switch", other)
    assert f"](../{english})" in switch, (page, "language switch", "en")
    english_switch = page_text(english).split("\n\n")[1]
    assert all(f"]({other})" in english_switch for other in TRANSLATED_PAGES[english].values())


# --- code stays English --------------------------------------------------------------

# Files that hold the translations; everything else is code and is written in English.
DATA = (
    "src/opstend/locales/",
    "src/opstend/zorec/words.json",
    "src/opstend/search_words.json",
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
