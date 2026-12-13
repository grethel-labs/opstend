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
from pydantic import ValidationError

from opstend.system_services import Slot
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.models import USABLE_SLOTS

ROOT = Path(__file__).resolve().parents[1]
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
    adapters = {}
    for path in sorted((folder / "integration/opstend").glob("*.yaml")):
        try:
            adapter = Adapter.model_validate(yaml.safe_load(path.read_text()))
            shipped = catalog.get(adapter.id)
            adapters[path.name] = {
                **contract(adapter),
                "catalog": "absent"
                if shipped is None
                else ("equal" if shipped == adapter else "different"),
                "catalog_version": shipped.version if shipped else None,
                "changed_fields": [
                    key
                    for key in Adapter.model_fields
                    if shipped and getattr(shipped, key) != getattr(adapter, key)
                ],
            }
        except ValidationError as exc:
            adapters[path.name] = {
                "gap": "incompatible adapter",
                "errors": [
                    {"field": e["loc"], "type": e["type"]}
                    for e in exc.errors(include_input=False, include_context=False)
                ],
            }
        except (OSError, ValueError, yaml.YAMLError):
            adapters[path.name] = {"gap": "unreadable adapter"}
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
    args = parser.parse_args()
    if args.repo and (
        not args.github or any(not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", name) for name in args.repo)
    ):
        parser.error("--repo requires --github and a repository name without owner")
    catalog = load_builtin()
    pillars = yaml.safe_load((ROOT / "docs/pillars.yaml").read_text())["pillars"]
    checkouts = [checkout(folder, catalog) for folder in args.checkout]
    report = {
        "started": datetime.now(UTC).isoformat(),
        "opstend": revision(ROOT),
        "declared_pillars": {p["id"]: p["status"] for p in pillars},
        "slots": list(Slot),
        "usable_by_apps": USABLE_SLOTS,
        "catalog": [contract(a) for a in catalog.values() if a.provides or a.uses],
        "checkouts": checkouts,
        "checkout_gaps": [
            f"{repo['name']}/{name}"
            for repo in checkouts
            for name, row in {"checkout": repo, **repo.get("adapters", {})}.items()
            if "gap" in row
        ],
        "github": snapshot(args.repo) if args.github else None,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
