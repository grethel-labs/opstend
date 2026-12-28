"""scripts/sort_locales.py keeps the translation files in one order, so that two changes
that add texts insert them in different places instead of both at the end."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

GIT = shutil.which("git") or "git"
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


# --- the fragments of new texts (#733) ------------------------------------------------

LANGS = ("de", "es", "fr", "it")


def said(word):
    return {code: f"{word}-{code}" for code in LANGS}


def git(root, *args):
    subprocess.run([GIT, "-C", str(root), *args], check=True, capture_output=True, timeout=60)


def repo(tmp_path, **texts):
    folder = tmp_path / "src/opstend/locales"
    folder.mkdir(parents=True)
    for code in LANGS:
        data = {text: each[code] for text, each in texts.items()}
        (folder / f"{code}.json").write_text(json.dumps(data, indent=1) + "\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return folder


def add(root, **texts):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--root", str(root), "--add"],
        input=json.dumps(texts), capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip


def commit(root, message):
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)


def test_new_texts_go_into_a_file_named_after_the_branch(tmp_path):
    folder = repo(tmp_path, Old=said("old"))
    git(tmp_path, "switch", "-qc", "fix/Wait_for-it!")
    first, second = add(tmp_path, New=said("new")), add(tmp_path, Another=said("more"))
    assert first.returncode == 0, first.stdout
    assert first.stdout == second.stdout, "one file for a branch"
    (fragment,) = (folder / "new").glob("*.json")
    assert fragment.name.startswith("fix-wait-for-it-")
    assert list(json.loads(fragment.read_text())) == ["Another", "New"]
    assert json.loads((folder / "de.json").read_text()) == {"Old": "old-de"}
    assert add(tmp_path, Half={"de": "halb"}).returncode == 1


def test_a_branch_of_a_name_used_before_gets_its_own_file(tmp_path):
    folder = repo(tmp_path, Old=said("old"))
    git(tmp_path, "switch", "-qc", "fix/x")
    add(tmp_path, New=said("new"))
    commit(tmp_path, "first")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")  # merged
    add(tmp_path, Later=said("later"))
    assert len(list((folder / "new").glob("fix-x-*.json"))) == 2


def test_two_branches_that_add_texts_merge_without_a_conflict(tmp_path):
    repo(tmp_path, Old=said("old"))
    for branch in ("one", "two"):
        git(tmp_path, "switch", "-qc", branch, "main")
        add(tmp_path, **{f"Old {branch}": said(branch), "Both": said("same")})
        commit(tmp_path, branch)
    git(tmp_path, "merge", "-q", "--no-edit", "one")


def test_folding_moves_every_text_into_the_catalogs(tmp_path):
    folder = repo(tmp_path, Old=said("old"))
    add(tmp_path, New=said("new"))
    done = run("--root", tmp_path, "--fold")
    assert done.returncode == 0, done.stdout
    assert not list((folder / "new").glob("*.json"))
    for code in LANGS:
        text = (folder / f"{code}.json").read_text()
        assert json.loads(text) == {"New": f"new-{code}", "Old": f"old-{code}"}


def test_folding_two_translations_of_one_text_changes_nothing(tmp_path):
    folder = repo(tmp_path, Old=said("old"))
    add(tmp_path, Old=said("other"))
    done = run("--root", tmp_path, "--fold")
    assert done.returncode == 1 and "two translations" in done.stdout
    assert list((folder / "new").glob("*.json"))


def test_a_branch_in_conflict_moves_its_additions_into_its_file(tmp_path):
    folder = repo(tmp_path, Old=said("old"), Gone=said("gone"), Kept=said("kept"))

    def edit(**texts):
        for code in LANGS:
            path = folder / f"{code}.json"
            data = json.loads(path.read_text())
            for text, each in texts.items():
                if each is None:
                    del data[text]
                else:
                    data[text] = each[code]
            path.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n")
        commit(tmp_path, "edit")

    git(tmp_path, "switch", "-qc", "mine")
    edit(Added=said("added"), Kept=said("reworded"), Gone=None)
    git(tmp_path, "switch", "-q", "main")
    edit(Aaa=said("theirs"))
    git(tmp_path, "switch", "-q", "mine")
    conflict = subprocess.run([GIT, "-C", str(tmp_path), "merge", "main"], capture_output=True)
    assert conflict.returncode != 0
    done = run("--root", tmp_path, "--move", "main")
    assert done.returncode == 0, done.stdout
    (fragment,) = (folder / "new").glob("*.json")
    assert json.loads(fragment.read_text()) == {"Added": said("added")}
    assert json.loads((folder / "de.json").read_text()) == {
        "Aaa": "theirs-de",
        "Kept": "reworded-de",
        "Old": "old-de",
    }
