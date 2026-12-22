"""scripts/sort_locales.py keeps the translation files in one order, so that two changes
that add texts insert them in different places instead of both at the end."""

import subprocess
import sys
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sort_locales.py"


def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip


def catalog(tmp_path, text):
    path = tmp_path / "de.json"
    path.write_text(text)
    return path


def test_keys_are_put_in_code_point_order(tmp_path):
    path = catalog(tmp_path, '{\n "b": "2",\n  "a": "\u00dc",\n "B": "3",\n "{n}": "4"\n}\n')
    done = run(path)
    assert done.returncode == 0, done.stderr
    assert path.read_text() == '{\n "B": "3",\n "a": "\u00dc",\n "b": "2",\n "{n}": "4"\n}\n'


def test_the_check_names_an_unsorted_file_and_changes_nothing(tmp_path):
    text = '{\n "b": "2",\n "a": "1"\n}\n'
    path = catalog(tmp_path, text)
    done = run("--check", path)
    assert done.returncode == 1 and "de.json" in done.stdout
    assert path.read_text() == text
    assert run(path).returncode == 0 and run("--check", path).returncode == 0


def test_a_key_that_appears_twice_is_reported_and_nothing_is_lost(tmp_path):
    text = '{\n "a": "1",\n "a": "2"\n}\n'
    path = catalog(tmp_path, text)
    done = run(path)
    assert done.returncode == 1 and '"a"' in done.stdout
    assert path.read_text() == text


def test_every_translation_file_is_in_order():
    done = run("--check")
    assert done.returncode == 0, done.stdout


def test_ci_checks_the_order():
    ci = yaml.safe_load((SCRIPT.parents[1] / ".github/workflows/ci.yml").read_text())
    steps = [s.get("run", "") for s in ci["jobs"]["installer-lint"]["steps"]]
    assert "python3 -I scripts/sort_locales.py --check" in steps
    assert "installer-lint" in ci["jobs"]["ci-ok"]["needs"]
