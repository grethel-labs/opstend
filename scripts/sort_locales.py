"""Put the translation files (src/opstend/locales/<lang>.json) in the order of their keys.

    sort_locales.py [--check] [FILE...]

New texts appended at the end of a file made any two changes with texts collide; in key
order (by code point, as Python sorts) they land in different places. Without files all
translation files are taken. `--check` changes nothing and fails if one would change. A
key that appears twice is an error: sorting would silently drop one of its translations.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

LOCALES = Path(__file__).resolve().parents[1] / "src/opstend/locales"


def in_order(path: Path, text: str) -> str:
    def once(pairs: list[tuple[str, str]]) -> dict[str, str]:
        twice = [key for key, count in Counter(key for key, _ in pairs).items() if count > 1]
        if twice:
            raise ValueError(f"{path.name}: {json.dumps(twice[0], ensure_ascii=False)} twice")
        return dict(sorted(pairs))

    return json.dumps(json.loads(text, object_pairs_hook=once), ensure_ascii=False, indent=1) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="change nothing, fail if unsorted")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files or sorted(LOCALES.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        try:
            wanted = in_order(path, text)
        except ValueError as error:
            print(error)
            failed = True
            continue
        if wanted == text:
            continue
        if args.check:
            print(f"{path.name} is not in order: run python3 scripts/sort_locales.py")
            failed = True
        else:
            path.write_text(wanted, encoding="utf-8")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
