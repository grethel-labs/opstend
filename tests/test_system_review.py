"""Offline checks for the contributor review tool."""

import importlib.util
import json
from pathlib import Path

import yaml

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
    data = review.checkout(tmp_path, load_builtin())
    adapters = data["adapters"]
    assert adapters["adapter.yaml"]["catalog"] == "equal"
    assert adapters["bad.yaml"]["errors"]
    assert "private-invalid-value" not in json.dumps(data)
    edited = yaml.safe_load(source)
    edited["name"] = "Changed upstream"
    (directory / "adapter.yaml").write_text(yaml.safe_dump(edited))
    changed = review.checkout(tmp_path, load_builtin())["adapters"]["adapter.yaml"]
    assert changed["catalog"] == "different"
    assert changed["changed_fields"] == ["name"]


def test_catalog_source_format_and_inline_documentation():
    rows, models = review.inspect_adapters(ROOT, ROOT / "src/opstend/catalog")
    assert set(models) == set(load_builtin())
    assert len(rows) == len(models)
    for name, row in rows.items():
        assert "gap" not in row, (name, row.get("schema_errors"))
        assert row["documentation"]["description_present"], name


def test_provider_raw_yaml_and_duplicate_ids(tmp_path):
    source = (ROOT / "src/opstend/catalog/whoami.yaml").read_text()
    # Coercion into a boolean by the runtime would hide this wire-format error.
    (tmp_path / "source.yml").write_text(source.replace("read_only: true", 'read_only: "true"'))
    (tmp_path / "duplicate.yaml").write_text(source.replace("port: 80,", "port: 80, port: 81,"))
    (tmp_path / "alias.yaml").write_text("private: &a value\nother: *a\n")
    rows, _ = review.inspect_adapters(tmp_path, tmp_path)
    assert rows["source.yml"]["schema_errors"] == [
        {"field": ["services", 0, "read_only"], "rule": "type"}
    ]
    assert rows["duplicate.yaml"]["gap"] == "unreadable or ambiguous YAML"
    assert rows["alias.yaml"]["gap"] == "YAML anchors or aliases"
    (tmp_path / "second.yaml").write_text(source)
    rows, models = review.inspect_adapters(tmp_path, tmp_path)
    assert rows["source.yml"]["gap"] == rows["second.yaml"]["gap"] == "duplicate adapter id"
    assert not models


def test_provider_documentation_is_checked_independently(tmp_path):
    (tmp_path / ".git").mkdir()
    directory = tmp_path / "integration/opstend"
    directory.mkdir(parents=True)
    (directory / "adapter.yaml").write_text(
        (ROOT / "src/opstend/catalog/advisories.yaml").read_text()
    )
    (directory / "adapter.schema.json").write_text("{}")
    (tmp_path / "README.md").write_text("See release-adapter.yaml instead.")
    provider = review.checkout(tmp_path, {})
    assert provider["schema_copy"] == "different"
    entry = provider["adapters"]["adapter.yaml"]
    assert not entry["schema_errors"]
    assert entry["manual_draft"]["usable"]
    assert not entry["documentation"]["references"]
    (directory / "README.md").write_text("Use adapter.yaml for vulnerability-data. Run refresh.")
    row = review.checkout(tmp_path, {})["adapters"]["adapter.yaml"]
    docs = row["documentation"]
    assert docs["references"] == ["integration/opstend/README.md"]
    assert not docs["unmentioned_slots"]
    assert "api_key" in docs["unmentioned_settings"]
    assert "refresh" not in docs["unmentioned_actions"]
    assert "connection" in docs["unmentioned_actions"]
    (directory / "adapter.yaml").write_text("id: invalid")
    row = review.checkout(tmp_path, {})["adapters"]["adapter.yaml"]
    assert row["gap"] == "incompatible adapter"
    assert row["documentation"]["references"] == docs["references"]


def test_valid_format_does_not_imply_a_usable_manual_draft(tmp_path):
    source = yaml.safe_load((ROOT / "src/opstend/catalog/whoami.yaml").read_text())
    source["settings"] = [{"name": "title", "label": "Site name", "required": True}]
    (tmp_path / "example.yaml").write_text(yaml.safe_dump(source))
    rows, _ = review.inspect_adapters(tmp_path, tmp_path, check_draft=True)
    entry = rows["example.yaml"]
    assert not entry["schema_errors"]
    assert "gap" not in entry
    assert not entry["manual_draft"]["usable"]
    assert entry["manual_draft"]["problems"] >= 1
    assert entry["documentation"]["settings_without_help"] == ["title"]
    assert entry["published_draft"]["usable"]


def test_release_assets_are_compared_independently(tmp_path):
    source = (ROOT / "src/opstend/catalog/advisories.yaml").read_text()
    (tmp_path / "opstend-adapter.yaml").write_text(source)
    rows = review.compare_exports(tmp_path, tmp_path, load_builtin())
    assert rows["opstend-adapter.yaml"]["catalog"] == "equal"
