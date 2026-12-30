"""The inner architecture (docs/design-code-architecture.md): imports go one way, and
nothing outside the backends asks for a runtime by its name.

What breaks this today stands in tests/architecture/*.txt. Those lists only get shorter:
something new fails here, and so does an entry that is no longer in the code. Both
messages say what to do.
"""

import importlib.util
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("architecture", ROOT / "scripts/architecture.py")
assert spec and spec.loader
architecture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(architecture)

LISTS = ("imports.txt", "two-way.txt", "runtime-names.txt")


def test_nothing_new_breaks_the_rules():
    found = architecture.new()
    assert not found, "\n".join(["", *found])


def test_the_lists_are_exact():
    gone = architecture.gone()
    assert not gone, "\n".join(
        [f"No longer in the code: run `{architecture.PRUNE}` and commit the lists.", *gone]
    )


@pytest.mark.parametrize("name", LISTS)
def test_a_list_is_sorted_and_has_no_entry_twice(name):
    entries = architecture.entries(name)
    keys = [e.rsplit("|", 2)[0] if name == "runtime-names.txt" else e for e in entries]
    assert entries == sorted(entries)
    assert len(keys) == len(set(keys))


def test_every_place_with_a_runtime_name_says_why():
    for entry in architecture.entries("runtime-names.txt"):
        _place, count, why = architecture.place_of(entry)
        verdict, _, reason = why.partition(": ")
        assert count > 0 and verdict in ("stays", "stage 1") and reason, entry


def test_the_layers_name_only_modules_that_exist():
    named = [name for group in architecture.LAYERS.values() for name in group]
    assert len(named) == len(set(named))
    assert set(named) <= set(architecture.modules())
    assert set(architecture.LAYERS) == set(architecture.MAY_IMPORT)


def test_the_longest_name_decides_the_layer():
    assert architecture.layer("core.store") == "core"
    assert architecture.layer("workloads.backends") == "contract"
    assert architecture.layer("workloads.backends.podman") == "adapter"
    assert architecture.layer("workloads.models") == "core"
    assert architecture.layer("workloads.move") == "domain"
    assert architecture.layer("something_new") == "domain"
    assert architecture.layer("") == "base"


# --- the check itself, on a small package --------------------------------------------------


@pytest.fixture
def small(tmp_path):
    """A package with one import upward, one pair and one runtime name, all listed."""
    src, web, lists = tmp_path / "opstend", tmp_path / "web", tmp_path / "lists"
    for folder in (src / "core", src / "workloads" / "backends", web, lists):
        folder.mkdir(parents=True)
    for package in ("", "core", "workloads", "workloads/backends"):
        (src / package / "__init__.py").write_text("")
    (src / "core/store.py").write_text("def f():\n    from opstend.workloads import move\n")
    (src / "workloads/move.py").write_text(
        "from ..core import store\n"
        "def a(w):\n    return w.runtime == 'proxmox-vm'\n"
        "def b(w):\n    x = w.runtime == 'podman'\n    return x or w.runtime in VM_RUNTIMES\n"
    )
    (web / "Page.tsx").write_text('if (runtime === "proxmox-lxc") {}\n')
    (lists / "imports.txt").write_text("# top\ncore.store -> workloads.move\n")
    (lists / "two-way.txt").write_text("# top\ncore <-> workloads\n")
    (lists / "runtime-names.txt").write_text(
        "# top\n"
        "web/src/Page.tsx | - | 1 | stage 1: c\n"
        "workloads/move.py | a | 1 | stage 1: a\n"
        "workloads/move.py | b | 2 | stays: b\n"
    )
    return lists, src, web


def test_what_is_listed_passes(small):
    assert architecture.new(*small) == []
    assert architecture.gone(*small) == []
    assert architecture.prune(*small) == 0


def test_new_violations_say_what_to_do(small):
    _lists, src, web = small
    (src / "workloads/new.py").write_text(
        "from opstend.workloads.backends import podman\nKIND = 'libvirt-vm'\n"
    )
    (src / "workloads/backends/podman.py").write_text("NAME = 'podman'\nOTHER = 'proxmox-vm'\n")
    (web / "New.ts").write_text('const r = "libvirt-vm";\n')
    imported, *named = architecture.new(*small)
    assert "workloads.new (domain) must not import workloads.backends.podman (adapter)" in imported
    assert "solve it without this import" in imported
    assert [line.split(" ")[0] for line in named] == ["web/src/New.ts", "workloads/new.py"]
    assert all("ask its backend what it can do" in line for line in named)


def test_one_more_name_in_a_listed_function_is_new(small):
    _lists, src, _web = small
    path = src / "workloads/move.py"
    path.write_text(
        path.read_text().replace("    return w", "    w.runtime == 'podman'\n    return w")
    )
    assert len(architecture.new(*small)) == 1


def test_an_import_for_type_checking_does_not_count(small):
    _lists, src, _web = small
    (src / "core/typed.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from opstend.workloads.move import a\nelse:\n    import json\n"
    )
    assert architecture.new(*small) == []


def test_program_names_do_not_count(small):
    _lists, src, _web = small
    (src / "core/run.py").write_text(
        "def f(argv):\n    return argv[0] == 'podman' or argv[:1] == ['podman']\n"
    )
    assert architecture.new(*small) == []


def test_pruning_strikes_and_lowers(small):
    lists, src, web = small
    (src / "core/store.py").write_text("")
    (src / "workloads/move.py").write_text("def b(w):\n    return w.runtime == 'podman'\n")
    (web / "Page.tsx").unlink()
    assert len(architecture.gone(*small)) == 5
    assert architecture.prune(*small) == 5
    assert (lists / "imports.txt").read_text() == "# top\n"
    assert (lists / "two-way.txt").read_text() == "# top\n"
    assert (lists / "runtime-names.txt").read_text() == (
        "# top\nworkloads/move.py | b | 1 | stays: b\n"
    )
    assert architecture.gone(*small) == []


def test_pruning_never_adds(small):
    """Also not where something new appears beside something that went away."""
    lists, src, web = small
    before = {n: architecture.entries(n, lists) for n in LISTS}
    (src / "core/other.py").write_text("from opstend.workloads import move\n")
    (src / "workloads/move.py").write_text(
        "from opstend import core\n"
        "def b(w):\n"
        "    return (w.runtime == 'podman',\n        w.runtime == 'proxmox-lxc',\n"
        "        w.runtime == 'proxmox-vm')\n"
        "def c(w):\n    return w.runtime == 'libvirt-vm'\n"
    )
    (web / "Other.tsx").write_text('const r = "proxmox-vm";\n')
    architecture.prune(*small)
    after = {n: architecture.entries(n, lists) for n in LISTS}
    assert after["imports.txt"] == before["imports.txt"]
    assert after["runtime-names.txt"] == [
        "web/src/Page.tsx | - | 1 | stage 1: c",
        "workloads/move.py | b | 2 | stays: b",
    ]
    assert architecture.new(*small), "what is new still fails"


def test_counts_are_places_not_words(small):
    _lists, src, web = small
    assert architecture.runtime_names(src, web) == Counter(
        {("workloads/move.py", "a"): 1, ("workloads/move.py", "b"): 2, ("web/src/Page.tsx", "-"): 1}
    )
