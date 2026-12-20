"""The guide quotes the app's own labels: each one must still exist in the app.

In the guide "From install to a working fleet", bold text is a label of the web app as
it appears on screen (a path of them is joined by " → "). A label that the app no longer
shows fails here, in every language, so the guide cannot point to buttons that are gone.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "src/opstend/locales"
GUIDE = {
    "en": "docs/first-fleet.md",
    "de": "docs/de/erste-flotte.md",
    "fr": "docs/fr/premiere-flotte.md",
    "it": "docs/it/prima-flotta.md",
    "es": "docs/es/primera-flota.md",
}
# Names the app shows in every language as they are.
AS_THEY_ARE = {"Inference"}
BOLD = re.compile(r"\*\*([^*]+)\*\*")
WEB = ROOT / "web/src"


def labels(lang: str) -> set[str]:
    catalog = json.loads((LOCALES / "de.json").read_text())
    if lang == "en":
        return set(catalog) | AS_THEY_ARE
    return set(json.loads((LOCALES / f"{lang}.json").read_text()).values()) | AS_THEY_ARE


def quoted(page: str) -> list[str]:
    text = (ROOT / page).read_text()
    # The second paragraph is the language switch, where the page's own language is bold.
    paragraphs = text.split("\n\n")
    body = "\n\n".join(paragraphs[:1] + paragraphs[2:])
    found = (" ".join(bold.split()) for bold in BOLD.findall(body))
    return [part.strip() for each in found for part in each.split(" → ")]


@pytest.mark.parametrize("lang", list(GUIDE))
def test_every_label_the_guide_quotes_exists_in_the_app(lang):
    known = labels(lang)
    found = quoted(GUIDE[lang])
    assert len(found) > 30, "the guide quotes the app's labels in bold"
    missing = sorted({label for label in found if label not in known})
    assert not missing, f"{GUIDE[lang]} quotes labels the app does not have: {missing}"


def test_the_english_labels_are_used_by_the_web_app():
    """A label kept in the catalog but no longer shown by any page is stale too."""
    source = " ".join(path.read_text() for path in WEB.rglob("*.tsx"))
    source += " ".join(path.read_text() for path in (ROOT / "src/opstend").rglob("*.py"))
    stale = sorted(
        {
            label
            for label in quoted(GUIDE["en"])
            if label not in AS_THEY_ARE and json.dumps(label, ensure_ascii=False) not in source
        }
    )
    assert not stale, f"labels no page shows any more: {stale}"
