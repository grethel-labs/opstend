"""The translation files: src/opstend/locales/<lang>.json and the fragments in locales/new/.

    sort_locales.py [--check] [FILE...]   put the files in the order of their keys
    sort_locales.py --add < texts.json    add new texts to this branch's fragment
    sort_locales.py --move REF            move what this branch added to the catalogs into
                                          its fragment; the catalogs become those of REF
    sort_locales.py --fold                move every fragment into the catalogs

Texts added to the catalogs by changes open at the same time collided again and again
(#733). A new text goes into a file of its branch instead, one for all languages:

    {"The English text": {"de": "…", "es": "…", "fr": "…", "it": "…"}}

The app lays these fragments over the catalogs. Changing or removing a text that is in a
catalog is done there, as before. In key order (by code point, as Python sorts) a key that
appears twice would be dropped silently, so it is an error.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOCALES = "src/opstend/locales"
FRAGMENTS = f"{LOCALES}/new"


def parse(name: str, text: str) -> dict[str, Any]:
    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        twice = [key for key, count in Counter(key for key, _ in pairs).items() if count > 1]
        if twice:
            raise ValueError(f"{name}: {json.dumps(twice[0], ensure_ascii=False)} twice")
        return dict(sorted(pairs))

    return dict(json.loads(text, object_pairs_hook=once))


def written(data: dict[str, Any]) -> str:
    return json.dumps(dict(sorted(data.items())), ensure_ascii=False, indent=1) + "\n"


def read(path: Path) -> dict[str, Any]:
    return parse(path.name, path.read_text(encoding="utf-8")) if path.exists() else {}


def catalogs(root: Path) -> list[Path]:
    return sorted((root / LOCALES).glob("*.json"))


def fragments(root: Path) -> list[Path]:
    return sorted((root / FRAGMENTS).glob("*.json"))


def check_or_sort(files: list[Path], check: bool) -> int:
    failed = False
    for path in files:
        text = path.read_text(encoding="utf-8")
        try:
            data = parse(path.name, text)
        except ValueError as error:
            print(error)
            failed = True
            continue
        # plurals.json is kept by hand in its own layout: only its order is looked at.
        if path.name == "plurals.json":
            if list(json.loads(text)) != list(data):
                print(f"{path.name} is not in order: put its keys in order")
                failed = True
        elif written(data) != text:
            if check:
                print(f"{path.name} is not in order: run python3 scripts/sort_locales.py")
                failed = True
            else:
                path.write_text(written(data), encoding="utf-8")
    return int(failed)


def git(root: Path, *args: str) -> str | None:
    done = subprocess.run([shutil.which("git") or "git", "-C", str(root), *args], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def fragment_of_branch(root: Path) -> Path:
    """This branch's own file: the one it already has, else a new name. The random end
    keeps two branches of the same name apart."""
    branch = (git(root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    name = re.sub(r"[^a-z0-9]+", "-", branch.lower()).strip("-")[:60] or "texts"
    for path in sorted((root / FRAGMENTS).glob(f"{name}-??????.json")):
        # One that main has belongs to a change that is merged.
        if git(root, "cat-file", "-e", f"origin/main:{FRAGMENTS}/{path.name}") is None:
            return path
    return root / FRAGMENTS / f"{name}-{secrets.token_hex(3)}.json"


def add(root: Path, texts: dict[str, Any]) -> Path:
    wanted = {path.stem for path in catalogs(root)}
    for text, translations in texts.items():
        if not isinstance(translations, dict) or set(translations) != wanted:
            raise ValueError(f"{text!r} needs exactly these languages: {', '.join(sorted(wanted))}")
    path = fragment_of_branch(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(written({**read(path), **texts}), encoding="utf-8")
    return path


def move(root: Path, ref: str) -> None:
    """For a branch that added to the catalogs, also in the middle of a merge of `ref`:
    works from what is committed, never from files with conflict markers."""
    base = (git(root, "merge-base", "HEAD", ref) or "").strip()
    if not base:
        raise ValueError(f"no common history with {ref}")
    added: dict[str, dict[str, str]] = {}
    out: dict[Path, str] = {}
    for path in catalogs(root):
        where = f"{LOCALES}/{path.name}"
        mine, was, theirs = (
            parse(path.name, git(root, "show", f"{rev}:{where}") or "{}")
            for rev in ("HEAD", base, ref)
        )
        result = dict(theirs)
        for key in was.keys() - mine.keys():  # removed by this branch
            result.pop(key, None)
        for key, value in mine.items():
            if key in was:
                if was[key] != value:  # reworded by this branch: stays in the catalog
                    result[key] = value
            elif key not in theirs:
                added.setdefault(key, {})[path.stem] = value
        out[path] = written(result)
    if added:
        add(root, added)
    for path, text in out.items():
        path.write_text(text, encoding="utf-8")


def fold(root: Path) -> None:
    merged = {path: read(path) for path in catalogs(root)}
    new: dict[str, dict[str, str]] = {}
    for fragment in fragments(root):
        for text, translations in read(fragment).items():
            for path, catalog in merged.items():
                translated = translations[path.stem]
                if catalog.get(text, translated) != translated:
                    raise ValueError(
                        f"{fragment.name}: {text!r} has two translations in {path.stem}"
                    )
                catalog[text] = translated
            new[text] = translations
    for path, catalog in merged.items():
        path.write_text(written(catalog), encoding="utf-8")
    for fragment in fragments(root):
        fragment.unlink()
    print(f"{len(new)} texts moved into the catalogs")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--check", action="store_true", help="change nothing, fail if unsorted")
    how.add_argument("--add", action="store_true", help="add the texts read from stdin")
    how.add_argument("--move", metavar="REF", help="move this branch's additions")
    how.add_argument("--fold", action="store_true", help="move the fragments into the catalogs")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    root = args.root
    try:
        if args.add:
            print(add(root, parse("stdin", sys.stdin.read())).relative_to(root))
        elif args.move:
            move(root, args.move)
        elif args.fold:
            fold(root)
        else:
            files = args.files or [
                *catalogs(root), *fragments(root), *(root / "src/opstend").glob("plurals.json")
            ]  # fmt: skip
            return check_or_sort(files, args.check)
    except ValueError as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
