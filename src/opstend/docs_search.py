"""Search OpsTend's own documentation, for Zorec and for people.

The Markdown pages of `docs/` ship inside the package (see `pyproject.toml`), so every node
searches the documentation of exactly the version it runs, without the internet. The
search is lexical: sections of pages are ranked by the words of the question, weighted by
how rare they are, with a bonus for words in headings. Prefixes and parts of words count,
so that "backup" finds "backups" and the separable verbs of German find their infinitive. Semantic search belongs to Zorec's
concept and can replace this behind the same tool.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

SITE = "https://grethel-labs.github.io/opstend/"
LANGUAGES = ("de", "fr", "it", "es")  # folders of docs/; everything else is English
FENCE = re.compile(r"^```.*?^```", re.M | re.S)
HEADING = re.compile(r"^(#{1,4}) +(.+?) *#*$", re.M)
WORD = re.compile(r"\w+")
# Words that say nothing about the subject, in each language of the docs.
STOP = {
    word
    for language, found in json.loads(
        (Path(__file__).parent / "search_words.json").read_text()
    ).items()
    if not language.startswith("_")
    for word in found
}


def _fold(text: str) -> str:
    """Lower case without accents, so that a word typed without them still matches."""
    plain = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in plain if not unicodedata.combining(ch))


def words(text: str) -> list[str]:
    return [w for w in WORD.findall(_fold(text)) if len(w) > 1 and w not in STOP]


def slug(title: str) -> str:
    """The anchor the documentation site gives a heading (Python-Markdown's toc)."""
    plain = re.sub(r"[`*_]", "", title)
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()
    return re.sub(r"[-\s]+", "-", re.sub(r"[^\w\s-]", "", plain).strip().lower())


@dataclass(frozen=True)
class Section:
    page: str  # relative to docs/, e.g. "de/erste-flotte.md"
    lang: str
    title: str  # of the page
    heading: str  # of the section ("" for the text before the first heading)
    anchor: str
    text: str
    terms: Counter[str]
    heading_terms: frozenset[str]

    @property
    def url(self) -> str:
        address = SITE + self.page.removesuffix(".md") + ".html"
        return f"{address}#{self.anchor}" if self.anchor else address


def folder() -> Path | None:
    """The docs of the installed package, or of the source tree when running from it."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "docs", here.parent.parent / "docs"):
        if (candidate / "index.md").is_file():
            return candidate
    return None


def _plain(markdown: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", markdown)  # pictures
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # links: their words
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`>|]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def sections_of(page: str, markdown: str) -> list[Section]:
    lang = page.split("/")[0] if page.split("/")[0] in LANGUAGES else "en"
    bare = FENCE.sub(lambda m: m.group(0).replace("#", " "), markdown)
    found = list(HEADING.finditer(bare))
    title = next((m.group(2) for m in found if m.group(1) == "#"), page)
    out, seen = [], Counter[str]()
    starts = [(0, "", "")] + [(m.end(), m.group(2), slug(m.group(2))) for m in found]
    ends = [m.start() for m in found] + [len(markdown)]
    for (start, heading, anchor), end in zip(starts, ends, strict=True):
        text = _plain(markdown[start:end])
        if anchor:
            seen[anchor] += 1  # the site numbers repeated headings
            anchor = anchor if seen[anchor] == 1 else f"{anchor}_{seen[anchor] - 1}"
        if not text and not heading:
            continue
        out.append(
            Section(
                page,
                lang,
                _plain(title),
                _plain(heading),
                anchor,
                text,
                Counter(words(f"{heading} {text}")),
                frozenset(words(f"{title} {heading}")),
            )
        )
    return out


@cache
def index() -> tuple[Section, ...]:
    root = folder()
    if root is None:
        return ()
    found: list[Section] = []
    for path in sorted(root.rglob("*.md")):
        page = path.relative_to(root).as_posix()
        # The generated API reference is long and dry; the endpoints have their own docs.
        # The page-by-page guide is generated for the website only and not installed.
        if page.startswith(("releases/", "guide/")) or page == "reference/api.md":
            continue
        found += sections_of(page, path.read_text(encoding="utf-8"))
    return tuple(found)


@cache
def _frequency() -> tuple[Counter[str], int]:
    df: Counter[str] = Counter()
    for section in index():
        df.update(set(section.terms))
    return df, len(index())


@cache
def _matches(term: str) -> tuple[tuple[str, float], ...]:
    """The words of the docs a word of the question matches, and how well."""
    df, _ = _frequency()
    out = []
    for known in df:
        if known == term:
            out.append((known, 1.0))
        elif len(term) >= 4 and known.startswith(term):
            out.append((known, 0.8))
        elif len(known) >= 5 and term.startswith(known):
            out.append((known, 0.6))
        elif len(term) >= 5 and known.startswith(term[: _stem(term)]):
            # Another form of the same word, such as a verb with another ending.
            out.append((known, 0.7))
        elif len(term) >= 4 and term in known:
            out.append((known, 0.5))
    return tuple(out)


def _stem(term: str) -> int:
    """How much of a word stays the same when it is inflected: all but its last three
    letters, and at least four."""
    return max(4, len(term) - 3)


def _score(section: Section, terms: list[str]) -> float:
    df, total = _frequency()
    score = 0.0
    for term in terms:
        best = 0.0
        for known, weight in _matches(term):
            count = section.terms.get(known, 0)
            if not count:
                continue
            value = weight * math.log(1 + total / df[known]) * (1 + math.log(count))
            if known in section.heading_terms:
                value *= 2.5
            best = max(best, value)
        score += best
    # Longer questions: sections matching more of their words come first.
    covered = sum(1 for term in terms if any(section.terms.get(k) for k, _ in _matches(term)))
    return score * (covered / len(terms)) if terms else 0.0


def excerpt(section: Section, terms: list[str], size: int = 700) -> str:
    text = section.text
    if len(text) <= size:
        return text
    folded = _fold(text)
    at = min((i for t in terms if (i := folded.find(t)) >= 0), default=0)
    start = max(0, at - size // 4)
    return ("…" if start else "") + text[start : start + size].strip() + "…"


def search(question: str, lang: str = "en", limit: int = 5) -> dict[str, Any]:
    """The best sections for a question: those in `lang` first, English ones too."""
    terms = list(dict.fromkeys(words(question)))
    sections = index()
    if not sections:
        return {"results": [], "note": "The documentation is not installed with this node."}
    ranked = []
    for section in sections:
        if section.lang not in (lang, "en"):
            continue
        score = _score(section, terms)
        if score <= 0:
            continue
        if section.lang == lang:
            score *= 1.5
        ranked.append((score, section))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].page, pair[1].anchor))
    results = [
        {
            "page": section.page,
            "title": section.title,
            "section": section.heading,
            "language": section.lang,
            "url": section.url,
            "excerpt": excerpt(section, terms),
            "score": round(score, 2),
        }
        for score, section in ranked[:limit]
    ]
    return {"results": results, "total": len(ranked)}
