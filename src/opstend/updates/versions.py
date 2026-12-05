"""Comparing package versions the way each package manager does.

Needed to tell whether an update reaches the version that fixes a known flaw: rpm
(openSUSE), pacman (Arch Linux, after libalpm's `alpm_pkg_vercmp`) and apk (Alpine,
after apk-tools' `apk_version_compare`). Each function returns -1, 0 or 1 like `cmp`.
"""

from __future__ import annotations

import re
from typing import Any

DIGITS = "0123456789"
ALPHA = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _sign(x: int) -> int:
    return (x > 0) - (x < 0)


def _segment(text: str, chars: str) -> tuple[str, str]:
    """The leading characters of `text` that are in `chars`, and the rest."""
    end = 0
    while end < len(text) and text[end] in chars:
        end += 1
    return text[:end], text[end:]


def _skip(text: str, keep: str) -> tuple[str, str]:
    """The leading characters of `text` that are not in `keep` (separators), and the rest."""
    end = 0
    while end < len(text) and text[end] not in keep:
        end += 1
    return text[:end], text[end:]


def _alpha(text: str) -> bool:
    return text != "" and text[0] in ALPHA


def _numbers(a: str, b: str) -> int:
    a, b = a.lstrip("0"), b.lstrip("0")
    if len(a) != len(b):
        return _sign(len(a) - len(b))
    return _sign((a > b) - (a < b))


def rpmvercmp(a: str, b: str) -> int:
    """rpm's comparison of one part (version or release), with `~` (sorts before
    everything, even the end) and `^` (sorts after the end, before anything else)."""
    if a == b:
        return 0
    one, two = a, b
    keep = ALPHA + DIGITS + "~^"
    while one or two:
        one, two = _skip(one, keep)[1], _skip(two, keep)[1]
        if one.startswith("~") or two.startswith("~"):
            if not one.startswith("~"):
                return 1
            if not two.startswith("~"):
                return -1
            one, two = one[1:], two[1:]
            continue
        if one.startswith("^") or two.startswith("^"):
            if not one:
                return -1
            if not two:
                return 1
            if not one.startswith("^"):
                return 1
            if not two.startswith("^"):
                return -1
            one, two = one[1:], two[1:]
            continue
        if not (one and two):
            break
        numeric = one[0] in DIGITS
        chars = DIGITS if numeric else ALPHA
        first, one = _segment(one, chars)
        second, two = _segment(two, chars)
        if not first:
            return -1  # cannot happen: one starts with a character of its kind
        if not second:
            return 1 if numeric else -1
        found = _numbers(first, second) if numeric else _sign((first > second) - (first < second))
        if found:
            return found
    if not one and not two:
        return 0
    return 1 if one else -1


def _alpm_part(a: str, b: str) -> int:
    """libalpm's own rpmvercmp: no `~`, and the separators count."""
    if a == b:
        return 0
    one, two = a, b
    while one and two:
        sep1, one = _skip(one, ALPHA + DIGITS)
        sep2, two = _skip(two, ALPHA + DIGITS)
        if not (one and two):
            break
        if len(sep1) != len(sep2):
            return -1 if len(sep1) < len(sep2) else 1
        numeric = one[0] in DIGITS
        chars = DIGITS if numeric else ALPHA
        first, one = _segment(one, chars)
        second, two = _segment(two, chars)
        if not first:
            return -1
        if not second:
            return 1 if numeric else -1
        found = _numbers(first, second) if numeric else _sign((first > second) - (first < second))
        if found:
            return found
    if not one and not two:
        return 0
    # A remaining alphabetic part never beats an empty one.
    if (not one and not _alpha(two)) or _alpha(one):
        return -1
    return 1


def split_evr(version: str) -> tuple[str, str, str | None]:
    """epoch:version-release, the epoch "0" when it is not given."""
    epoch, sep, rest = version.partition(":")
    if not sep or not epoch.isdigit():
        epoch, rest = "0", version
    ver, dash, rel = rest.rpartition("-")
    if not dash:
        return epoch, rest, None
    return epoch, ver, rel


def rpm(a: str, b: str) -> int:
    """Two rpm versions, epoch:version-release."""
    e1, v1, r1 = split_evr(a)
    e2, v2, r2 = split_evr(b)
    found = _numbers(e1, e2) or rpmvercmp(v1, v2)
    if found or r1 is None or r2 is None:
        return found
    return rpmvercmp(r1, r2)


def alpm(a: str, b: str) -> int:
    """Two pacman versions, epoch:version-release (`alpm_pkg_vercmp`)."""
    if a == b:
        return 0
    e1, v1, r1 = split_evr(a)
    e2, v2, r2 = split_evr(b)
    found = _numbers(e1, e2) or _alpm_part(v1, v2)
    if found or r1 is None or r2 is None:
        return found
    return _alpm_part(r1, r2)


APK = re.compile(
    r"(?P<numbers>\d+(?:\.\d+)*)(?P<letter>[a-z]?)(?P<suffixes>(?:_[a-z]+\d*)*)"
    r"(?:~[0-9a-f]+)?(?:-r(?P<revision>\d+))?"
)
SUFFIXES = {"alpha": 0, "beta": 1, "pre": 2, "rc": 3, "": 4, "cvs": 5, "svn": 6, "git": 7,
            "hg": 8, "p": 9}  # fmt: skip


def _apk_key(version: str) -> tuple[Any, ...] | None:
    m = APK.fullmatch(version)
    if m is None:
        return None
    parts = m["numbers"].split(".")
    numbers: list[tuple[int, Any]] = [(0, int(parts[0]))]
    for part in parts[1:]:
        # After the first, a part with a leading zero counts as a decimal fraction.
        numbers.append((1, part.rstrip("0") or "0") if part.startswith("0") else (2, int(part)))
    suffixes = []
    for s in re.findall(r"_([a-z]+)(\d*)", m["suffixes"]):
        suffixes.append((SUFFIXES.get(s[0], 4), int(s[1] or 0)))
    suffixes.append((SUFFIXES[""], 0))
    return (numbers, m["letter"], suffixes, int(m["revision"] or 0))


def apk(a: str, b: str) -> int:
    """Two Alpine versions, such as 3.3.2-r1 or 1.2.3_rc1-r0."""
    if a == b:
        return 0
    ka, kb = _apk_key(a), _apk_key(b)
    if ka is None or kb is None:
        return rpm(a, b)  # not an Alpine version: the generic comparison is close enough
    return _sign((ka > kb) - (ka < kb))


def compare(manager: str, a: str, b: str) -> int:
    """`a` against `b` as the package manager `manager` sees them."""
    if manager == "apk":
        return apk(a, b)
    if manager == "pacman":
        return alpm(a, b)
    return rpm(a, b)
