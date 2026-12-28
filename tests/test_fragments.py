"""New texts live in files of their own beside the catalogs (#733): what they hold is
complete, unambiguous, read in a fixed order and part of the installed package."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from opstend import i18n

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "src/opstend/locales"
LANGS = sorted(path.stem for path in LOCALES.glob("*.json"))


def test_every_text_of_a_fragment_has_every_language_and_one_translation():
    seen: dict[tuple[str, str], str] = {}
    for code in LANGS:
        catalog = json.loads((LOCALES / f"{code}.json").read_text())
        seen.update({(code, text): said for text, said in catalog.items()})
    for path in sorted((LOCALES / "new").glob("*.json")):
        for text, translations in json.loads(path.read_text()).items():
            assert sorted(translations) == LANGS, (path.name, text)
            for code, said in translations.items():
                assert seen.setdefault((code, text), said) == said, (
                    f"{path.name} translates {text!r} differently in {code} than another file"
                )


@pytest.fixture
def fragments(tmp_path, monkeypatch):
    shutil.copy(LOCALES / "de.json", tmp_path / "de.json")
    (tmp_path / "new").mkdir()
    monkeypatch.setattr(i18n, "LOCALES", tmp_path)
    i18n.catalog.cache_clear()
    i18n._files.cache_clear()
    yield tmp_path / "new"
    i18n.catalog.cache_clear()
    i18n._files.cache_clear()


def test_the_app_lays_the_fragments_over_the_catalog_in_the_order_of_their_names(fragments):
    for name, word in (("b.json", "second"), ("a.json", "first")):
        (fragments / name).write_text(json.dumps({"New": {"de": word}}))
    assert i18n.catalog("de")["New"] == "second"
    assert i18n.translate("New", "de") == "second"


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_the_built_package_says_the_same_as_the_source(tmp_path):
    source = tmp_path / "source"
    for name in ("pyproject.toml", "uv.lock", "README.md", "LICENSE", "packaging/install.sh"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, source / name)
    skip = shutil.ignore_patterns("__pycache__", "static", "bin")
    shutil.copytree(ROOT / "src/opstend", source / "src/opstend", ignore=skip)
    new = source / "src/opstend/locales/new"
    new.mkdir(exist_ok=True)
    text = {code: f"only in a fragment, {code}" for code in LANGS}
    (new / "a-branch-000000.json").write_text(json.dumps({"A text of a fragment": text}))
    subprocess.run(
        [shutil.which("uv") or "uv", "build", "--wheel", "-o", str(tmp_path / "dist")],
        cwd=source, check=True, capture_output=True, timeout=600,
    )  # fmt: skip
    with zipfile.ZipFile(next((tmp_path / "dist").glob("*.whl"))) as wheel:
        wheel.extractall(tmp_path / "installed")
    built = tmp_path / "installed/opstend/locales"
    assert json.loads((built / "new/a-branch-000000.json").read_text())
    for path in sorted((source / "src/opstend/locales").rglob("*.json")):
        installed = built / path.relative_to(source / "src/opstend/locales")
        assert installed.read_bytes() == path.read_bytes(), installed
