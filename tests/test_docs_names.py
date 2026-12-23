"""Public documents do not name lab hosts or machine numbers (#727)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("docs_reference", ROOT / "scripts/docs_reference.py")
docs_reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docs_reference)


@pytest.mark.parametrize(
    "text",
    [
        "tested live on cn-9999",
        "as ipa07 is run by hand",
        "on VM 9999, then destroyed",
        "throwaway VMs 9900-9919",
        "VM ids 9900–9919",
        "VMs (range 9900–9919)",
        "VMID 12345",
    ],
)
def test_an_internal_name_is_found(tmp_path, text):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/page.md").write_text(f"# Page\n\n{text}\n")
    assert [line.split(" ")[0] for line in docs_reference.internal_names(tmp_path)] == [
        "docs/page.md:3"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "address 192.0.2.10 and https://ai.example.org/v1",
        "the host ipa01.ipa.home.arpa",
        "qm start 100 starts VM 100",
        "a VM with 4096 MB",
        "the next free VM id from 9300 upwards",
        "container port 9444, API 9446",
        "RFC 9745",
        "Grethel Labs Directory at https://github.com/grethel-labs/opstend",
        "import grethel_labs.opstend as grethellabs-bot",
    ],
)
def test_a_made_up_example_passes(tmp_path, text):
    (tmp_path / "README.md").write_text(text)
    assert docs_reference.internal_names(tmp_path) == []


def test_the_documents_here_have_none():
    assert docs_reference.internal_names(ROOT) == []


def test_no_file_of_the_repository_names_the_lab():
    assert docs_reference.lab_name(ROOT) == []


def test_the_lab_is_found_in_any_tracked_file_but_the_history(tmp_path):
    name = "gret" + "hel-xyz"  # joined: the check reads this file too
    for file in ("src/a.py", "web/e2e/b.ts", "CHANGELOG.md", "untracked.py"):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text(f"see {name}\n")
    (tmp_path / "fine.md").write_text("Grethel Labs, grethel-labs, grethel_labs, grethellabs-bot\n")
    (tmp_path / "picture.png").write_bytes(b"\x89PNG\x00\xff")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)  # noqa: S607
    tracked = ["src/a.py", "web/e2e/b.ts", "CHANGELOG.md", "picture.png", "fine.md"]
    subprocess.run(["git", "add", *tracked], cwd=tmp_path, check=True)  # noqa: S607
    found = [line.split(" ")[0] for line in docs_reference.lab_name(tmp_path)]
    assert found == ["src/a.py:1", "web/e2e/b.ts:1"]
