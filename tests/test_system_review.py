"""Offline checks for the contributor review tool."""

import importlib.util
import json
from pathlib import Path

from opstend.workloads.catalog import load_builtin

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("system_review", ROOT / "scripts/system_review.py")
assert spec and spec.loader
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def test_partial_github_and_new_recovery_repo(monkeypatch):
    def fake(path, *, pages=False):
        if path == "opstend/issues/259":
            return {"body": "https://github.com/grethel-labs/extra/issues/5", "state": "open"}
        if path == "extra/issues/5":
            return {"state": "closed"}
        if not pages:
            return {"default_branch": "trunk"}
        if path.startswith("extra/branches"):
            return None
        if "/issues?" in path:
            return [{"number": 2, "title": "test"}, {"pull_request": {}}]
        if "/pulls?" in path:
            return [
                {
                    "number": 3,
                    "title": "work",
                    "draft": True,
                    "base": {"ref": "trunk"},
                    "head": {"label": "fork:dev", "sha": "abc"},
                }
            ]
        return [{"name": "trunk", "commit": {"sha": "abc"}}]

    monkeypatch.setattr(review, "github", fake)
    data = review.snapshot([])
    assert data["gaps"] == ["extra/branches"]
    assert data["recovery"]["extra#5"] == "closed"
    extra = data["repositories"]["extra"]
    assert extra["branches"] is None
    assert extra["issues"] == [{"number": 2, "title": "test"}]
    assert extra["pulls"][0]["draft"]
    assert extra["pulls"][0]["head"] == "fork:dev"
    assert data["repositories"]["opstend"]["branches"] == {"trunk": "abc"}


def test_github_pages_and_unavailable_source(monkeypatch):
    def fake(*args):
        assert "--paginate" in args
        return '[[{"id": 1}], [{"id": 2}]]'

    monkeypatch.setattr(review, "command", fake)
    assert review.github("test/branches", pages=True) == [{"id": 1}, {"id": 2}]

    def unavailable(*args):
        raise FileNotFoundError

    monkeypatch.setattr(review, "command", unavailable)
    assert review.github("test") is None


def test_provider_contract_and_invalid_data(tmp_path):
    (tmp_path / ".git").mkdir()
    directory = tmp_path / "integration/opstend"
    directory.mkdir(parents=True)
    (directory / "bad.yaml").write_text("id: private-invalid-value")
    source = (ROOT / "src/opstend/catalog/advisories.yaml").read_text()
    (directory / "adapter.yaml").write_text(source)
    (directory / "changed.yaml").write_text(source + '\nnotes: ["Changed upstream"]\n')
    data = review.checkout(tmp_path, load_builtin())
    adapters = data["adapters"]
    assert adapters["adapter.yaml"]["catalog"] == "equal"
    assert adapters["changed.yaml"]["catalog"] == "different"
    assert adapters["changed.yaml"]["changed_fields"] == ["notes"]
    assert adapters["bad.yaml"]["errors"]
    assert "private-invalid-value" not in json.dumps(data)
