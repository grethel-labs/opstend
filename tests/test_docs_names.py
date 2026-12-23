"""Public documents do not name lab hosts or machine numbers (#727)."""

import importlib.util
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
        "the entry node grethel-xyz",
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
