"""Read OpsTend's service contracts and optionally collect a GitHub snapshot as JSON."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from opstend.builder import draft
from opstend.system_services import Slot
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import USABLE_SLOTS

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Draft202012Validator(json.loads((ROOT / "docs/reference/adapter.schema.json").read_text()))
# Fallback scope if the tracking issue is unavailable. Also follow new service issues.
SERVICES = {"opstend", "directory", "identity", "gateway", "inference", "advisories", "storage"}
ISSUE = re.compile(r"https://github\.com/grethel-labs/([a-zA-Z0-9][\w.-]*)/issues/(\d+)\b")


def command(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, timeout=60, check=True
    ).stdout.strip()


def revision(folder: Path) -> dict[str, Any]:
    try:
        return {
            "branch": command("git", "branch", "--show-current", cwd=folder) or None,
            "sha": command("git", "rev-parse", "HEAD", cwd=folder),
            "dirty": bool(command("git", "status", "--porcelain", cwd=folder)),
        }
    except (OSError, subprocess.SubprocessError):
        return {"gap": "revision unavailable"}


def contract(adapter: Adapter) -> dict[str, Any]:
    volumes = [v for service in adapter.services for v in service.volumes]
    return {
        "id": adapter.id,
        "version": adapter.version,
        "provides": adapter.provides,
        "uses": [use.slot for use in adapter.uses],
        "volumes": len(volumes),
        "marked_for_backup": sum(v.backup for v in volumes),
    }


class AdapterLoader(yaml.SafeLoader):
    """Keep ambiguous declarations from silently replacing earlier values."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value) or any(not isinstance(k, str) for k in mapping):
            raise yaml.YAMLError("duplicate or non-string key")
        return mapping


def documents(root: Path, directory: Path) -> dict[str, str]:
    """Collect Markdown evidence in the repo, without following links out of it."""
    sources = {}
    paths = [root / "README.md", *directory.glob("*.md"), *(root / "docs").rglob("*.md")]
    for path in sorted(paths):
        try:
            if path.resolve().is_relative_to(root.resolve()) and path.is_file():
                sources[str(path.relative_to(root))] = path.read_text().lower()
        except (OSError, ValueError, RuntimeError):
            continue
    return sources


def documentation(path: Path, sources: dict[str, str], adapter: Adapter | None) -> dict[str, Any]:
    """Identifier mentions are leads for review, never proof the instructions work."""
    # A generic adapter.yaml must not match another project's release-adapter.yaml.
    filename = re.compile(r"(?<![\w.-])" + re.escape(path.name.lower()) + r"(?![\w-])")
    refs = {
        name: text
        for name, text in sources.items()
        if (path.name.lower() in text and filename.search(text))
        or (adapter and f"`{adapter.id.lower()}`" in text and "adapter" in text)
    }
    result: dict[str, Any] = {"references": list(refs)}
    if adapter:
        words = set(re.findall(r"[\w-]+", "\n".join(refs.values())))
        result.update(
            description_present=bool(adapter.description.strip()),
            actions_without_help=[a.id for a in adapter.actions if not a.help.strip()],
            settings_without_help=[s.name for s in adapter.settings if not s.help.strip()],
            unmentioned_settings=[s.name for s in adapter.settings if s.name.lower() not in words],
            unmentioned_actions=[a.id for a in adapter.actions if a.id.lower() not in words],
            unmentioned_slots=[
                slot
                for slot in [*adapter.provides, *(u.slot for u in adapter.uses)]
                if slot not in words
            ],
        )
    return result


def draft_rules(text: str, adapter: Adapter, *, published: bool) -> dict[str, Any]:
    """Only offline draft checks. Published sources, images and trust need their own checks."""
    checked = draft.check(text, text, set(), adapter.id, None, by_person=True, published=published)
    return {"usable": checked.usable, "problems": len(checked.problems)}


def inspect_adapters(
    root: Path, directory: Path, *, check_draft: bool = False
) -> tuple[dict[str, dict[str, Any]], dict[str, Adapter]]:
    """Check original YAML before model coercion, for built-ins and provider exports alike."""
    sources = documents(root, directory)
    rows: dict[str, dict[str, Any]] = {}
    models: dict[str, Adapter] = {}
    owners: dict[str, str] = {}
    for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
        row: dict[str, Any] = {"file": path.name}
        rows[path.name] = row
        adapter = None
        try:
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError
            text = path.read_text()
            if any(isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(text)):
                row["gap"] = "YAML anchors or aliases"
                row["documentation"] = documentation(path, sources, None)
                continue
            raw = yaml.load(text, Loader=AdapterLoader)  # noqa: S506
            row["schema_errors"] = [
                {"field": list(e.path), "rule": e.validator} for e in SCHEMA.iter_errors(raw)
            ]
            if row["schema_errors"]:
                row["gap"] = "incompatible schema"
            adapter = Adapter.model_validate(raw)
            row.update(contract(adapter))
            if check_draft:
                # The API also checks reserved ids and runtime readiness separately.
                row["manual_draft"] = draft_rules(text, adapter, published=False)
                row["published_draft"] = draft_rules(text, adapter, published=True)
            if adapter.id in owners:
                row["gap"] = rows[owners[adapter.id]]["gap"] = "duplicate adapter id"
                models.pop(adapter.id, None)
            else:
                owners[adapter.id] = path.name
                models[adapter.id] = adapter
        except ValidationError as exc:
            row["gap"] = "incompatible adapter"
            row["errors"] = [
                {"field": e["loc"], "type": e["type"]}
                for e in exc.errors(include_input=False, include_context=False)
            ]
        except (OSError, ValueError, RuntimeError, yaml.YAMLError):
            row["gap"] = "unreadable or ambiguous YAML"
        row["documentation"] = documentation(path, sources, adapter)
    return rows, models


def compare_exports(folder: Path, directory: Path, catalog: dict[str, Adapter]) -> dict[str, Any]:
    adapters, models = inspect_adapters(folder, directory, check_draft=True)
    for row in adapters.values():
        adapter = models.get(row.get("id", ""))
        if not adapter:
            continue
        shipped = catalog.get(adapter.id)
        row.update(
            catalog="absent"
            if shipped is None
            else ("equal" if shipped == adapter else "different"),
            catalog_version=shipped.version if shipped else None,
            changed_fields=[
                key
                for key in Adapter.model_fields
                if shipped and getattr(shipped, key) != getattr(adapter, key)
            ],
        )
    return adapters


def checkout(folder: Path, catalog: dict[str, Adapter]) -> dict[str, Any]:
    """Read declarations only. Never run provider code or print invalid field values."""
    result = {"name": folder.name, **revision(folder)}
    if not (folder / ".git").exists():
        return {"name": folder.name, "gap": "expected a checkout root"}
    manifest = folder / "service.yaml"
    if manifest.is_file():
        try:
            service = yaml.safe_load(manifest.read_text())
            result["declared"] = {
                key: service.get(key) for key in ("status", "dependencies", "capabilities")
            }
        except (OSError, ValueError, AttributeError, yaml.YAMLError):
            result["gap"] = "invalid service.yaml"
    directory = folder / "integration/opstend"
    adapters = compare_exports(folder, directory, catalog)
    copy = directory / "adapter.schema.json"
    if copy.is_file() and copy.resolve().is_relative_to(folder.resolve()):
        try:
            result["schema_copy"] = (
                "equal" if json.loads(copy.read_text()) == SCHEMA.schema else "different"
            )
        except (OSError, ValueError):
            result["schema_copy"] = "unreadable"
    result["adapters"] = adapters
    return result


def github(path: str, *, pages: bool = False) -> Any:
    args = ["gh", "api", "--hostname", "github.com", f"repos/grethel-labs/{path}"]
    if pages:
        args += ["--paginate", "--slurp"]
    try:
        data = json.loads(command(*args))
        return [item for page in data for item in page] if pages else data
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def repository(name: str) -> dict[str, Any]:
    repo = github(name)
    issues = github(f"{name}/issues?state=open&per_page=100", pages=True)
    pulls = github(f"{name}/pulls?state=open&per_page=100", pages=True)
    branches = github(f"{name}/branches?per_page=100", pages=True)
    return {
        "default": repo["default_branch"] if repo else None,
        "issues": [
            {"number": i["number"], "title": i["title"]} for i in issues if "pull_request" not in i
        ]
        if issues is not None
        else None,
        "pulls": [
            {
                "number": p["number"],
                "title": p["title"],
                "draft": p["draft"],
                "base": p["base"]["ref"],
                "head": p["head"]["label"],
                "sha": p["head"]["sha"],
            }
            for p in pulls
        ]
        if pulls is not None
        else None,
        "branches": {b["name"]: b["commit"]["sha"] for b in branches}
        if branches is not None
        else None,
    }


def snapshot(extra: list[str]) -> dict[str, Any]:
    tracker = github("opstend/issues/259")
    links = set(ISSUE.findall(tracker.get("body") or "")) if tracker else set()
    names = SERVICES.union(extra, (name for name, _ in links))
    repos = {name: repository(name) for name in sorted(names)}
    recovery = {}
    for name, number in sorted(links | {("opstend", "259")}):
        issue = (
            tracker if (name, number) == ("opstend", "259") else github(f"{name}/issues/{number}")
        )
        recovery[f"{name}#{number}"] = issue["state"] if issue else None
    gaps = [
        f"{name}/{key}"
        for name, repo in repos.items()
        for key, value in repo.items()
        if value is None
    ]
    gaps.extend(key for key, state in recovery.items() if not state)
    if not links:
        gaps.append("no recovery links found")
    return {"recovery": recovery, "repositories": repos, "gaps": gaps}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github", action="store_true", help="read open work and branches using gh"
    )
    parser.add_argument(
        "--repo", action="append", default=[], help="extra grethel-labs repository name"
    )
    parser.add_argument(
        "--checkout", action="append", default=[], type=Path, help="provider repo root"
    )
    parser.add_argument(
        "--release-dir",
        action="append",
        default=[],
        type=Path,
        help="directory of downloaded adapter YAML files from one release",
    )
    args = parser.parse_args()
    if args.repo and (
        not args.github or any(not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", name) for name in args.repo)
    ):
        parser.error("--repo requires --github and a repository name without owner")
    builtins, catalog = inspect_adapters(ROOT, ROOT / "src/opstend/catalog")
    providers = {
        match[1]
        for a in catalog.values()
        if (
            match := re.fullmatch(
                r"https://github\.com/grethel-labs/([a-zA-Z0-9][\w.-]*)/?", a.homepage or ""
            )
        )
    }
    pillars = yaml.safe_load((ROOT / "docs/pillars.yaml").read_text())["pillars"]
    checkouts = [checkout(folder, catalog) for folder in args.checkout]
    report = {
        "started": datetime.now(UTC).isoformat(),
        "opstend": revision(ROOT),
        "declared_pillars": {p["id"]: p["status"] for p in pillars},
        "slots": list(Slot),
        "usable_by_apps": USABLE_SLOTS,
        "catalog": list(builtins.values()),
        "catalog_gaps": [name for name, row in builtins.items() if "gap" in row],
        "catalog_repositories": sorted(providers),
        "checkouts": checkouts,
        "releases": [
            {"name": folder.name, "adapters": rows, "empty": not rows}
            for folder in args.release_dir
            for rows in [compare_exports(folder, folder, catalog)]
        ],
        "missing_adapter_references": [
            f"{repo}/{name}"
            for repo, entries in [
                ("catalog", builtins),
                *((r["name"], r.get("adapters", {})) for r in checkouts),
            ]
            for name, row in entries.items()
            if not row["documentation"]["references"]
        ],
        "checkout_gaps": [
            f"{repo['name']}/{name}"
            for repo in checkouts
            for name, row in {"checkout": repo, **repo.get("adapters", {})}.items()
            if "gap" in row
        ],
        "github": snapshot([*args.repo, *providers]) if args.github else None,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
