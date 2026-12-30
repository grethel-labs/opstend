"""The inner architecture as a check: which part of OpsTend may import which, and who asks
for a runtime by its name (docs/design-code-architecture.md).

    python3 scripts/architecture.py            # compare the code with the three lists
    python3 scripts/architecture.py --prune    # strike what is no longer in the code

What breaks the rules today stands in tests/architecture/*.txt, one entry a line, sorted.
The lists only get shorter: this script strikes entries and lowers counts, it never adds
one. After a rename the new name is written into the list by hand, for the old one.
`tests/test_architecture.py` runs the comparison in CI.

Imports for type checking only (`if TYPE_CHECKING:`) do not count; imports inside
functions do.
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "opstend"
WEB = ROOT / "web" / "src"
LISTS = ROOT / "tests" / "architecture"
PRUNE = "python3 scripts/architecture.py --prune"

# Every module belongs to the layer of the longest name here that it starts with; what is
# not named is a domain module.
LAYERS: dict[str, tuple[str, ...]] = {
    # Puts everything together; nothing below it imports it.
    "assembly": (
        "__main__",
        "actions",
        "agent",
        "agent_commands",
        "cli",
        "demo",
        "integrations",
        "runtime",
        "setup",
    ),
    # The ways in: web app and API, AI programs, command line client.
    "access": ("ai_tools", "api", "client", "declare", "metrics", "web_apps"),
    "domain": (
        # In a package of adapters, but they decide and make jobs.
        "proxmox.firewall_access",
        "proxmox.firewall_job",
    ),
    "core": (
        "carrier",
        "cluster",
        "console",
        "core",
        "core_move",
        "deploy",
        "secrets",
        "secrets_carry",
        "secrets_wait",
        "secretstore",
        "state",
        "workloads.models",
    ),
    "contract": (
        "adapters.base",
        "adapters.runner",
        "agent_rules",
        "network.sources",
        "workloads.backends",
    ),
    "adapter": (
        "adapters",
        "directory",
        "directory_vm",
        "distro_profiles",
        "forge",
        "host_storage",
        "libvirt_vm",
        "network.router",
        "network.unifi_firewall",
        "openbao",
        "openbao_rights",
        "packages",
        "proxmox",
        "realm",
        "resolver",
        "webpush",
        # The root side of the Podman runtime, still beside the domain modules.
        "workloads.app_rules",
        "workloads.bootgate",
        "workloads.guest_forward",
        "workloads.host_forward",
        "workloads.host_ufw",
        "workloads.hostprep",
        "workloads.ingress",
        "workloads.forwarding",
        "workloads.isolation",
        "workloads.plan",
        "workloads.sparse",
        "workloads.sparse_restore",
        "workloads.transfer",
        "workloads.volume_aside",
        "workloads.volume_owner",
    ),
    "base": (
        "",  # the package itself: its version
        "config",
        "i18n",
        "logtext",
        "refusals",
        "service_folder",
        "ssh_keys",
        "start_pause",
        "tlsgroups",
        "webtls",
    ),
}
# These packages are a contract in their `__init__` and hold the adapters that keep it.
CONTRACT_PACKAGES = ("network.sources", "workloads.backends")
# Besides its own layer, what each may import.
MAY_IMPORT: dict[str, frozenset[str]] = {
    "assembly": frozenset({"access", "domain", "core", "contract", "adapter", "base"}),
    "access": frozenset({"domain", "core", "contract", "base"}),
    "domain": frozenset({"core", "contract", "base"}),
    "core": frozenset({"contract", "base"}),
    "contract": frozenset({"base"}),
    "adapter": frozenset({"contract", "core", "base"}),
    "base": frozenset(),
}
# The words of the contracts: plain models that everybody shares.
MODELS = frozenset({"core.models", "deploy.spec", "workloads.models"})

# Runtimes other than Podman are never a program's name; "podman" counts where a runtime
# or a backend is compared with it (its argument lists: tests/test_backend_boundary.py).
GUEST_RUNTIMES = frozenset({"libvirt-vm", "proxmox-lxc", "proxmox-vm"})
RUNTIME_CONSTANTS = frozenset({"DEFAULT_RUNTIME", "VM_RUNTIMES"})
BACKEND_KINDS = frozenset(
    {"Kind.VM", "Kind.CONTAINER", "backends.Kind.VM", "backends.Kind.CONTAINER"}
)
WEB_NAME = re.compile(r"""["'`](?:libvirt-vm|proxmox-lxc|proxmox-vm)["'`]""")
WEB_PODMAN = re.compile(r"""runtime.*["'`]podman["'`]""", re.IGNORECASE)

Import = tuple[str, str]
Place = tuple[str, str]  # file, function


def layer(module: str) -> str:
    """The layer of a module, named without the leading "opstend."."""
    if module.startswith(tuple(f"{p}." for p in CONTRACT_PACKAGES)):
        return "adapter"
    names = {name: of for of, group in LAYERS.items() for name in group}
    at = module
    while at:
        if at in names:
            return names[at]
        at = at.rpartition(".")[0]
    return "domain" if module else names[""]


def modules(src: Path = SRC) -> dict[str, Path]:
    """Every module of the package, named without the leading "opstend."."""
    found = {}
    for path in sorted(src.rglob("*.py")):
        parts = path.relative_to(src).with_suffix("").parts
        found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return found


def _running(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes below this one, without the branches for type checking only."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If) and ast.unparse(child.test).endswith("TYPE_CHECKING"):
            for other in child.orelse:
                yield other
                yield from _running(other)
            continue
        yield child
        yield from _running(child)


def imports(src: Path = SRC) -> set[Import]:
    """Which module imports which, when the code runs."""
    known = modules(src)
    found = set()
    for name, path in known.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in _running(ast.parse(path.read_text(), filename=str(path))):
            wanted: list[str] = []
            if isinstance(node, ast.Import):
                wanted = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    up = ["opstend", *filter(None, package.split("."))]
                    up = up[: len(up) - node.level + 1]
                    base = ".".join([*up, *filter(None, [base])])
                wanted = [f"{base}.{a.name}" for a in node.names]
            for full in wanted:
                if full.partition(".")[0] != "opstend":
                    continue
                target = full.partition(".")[2]
                if target not in known:  # a name inside a module
                    target = target.rpartition(".")[0]
                if target in known and target != name:
                    found.add((name, target))
    return found


def upward(found: set[Import]) -> set[Import]:
    """The imports that go against the direction of the layers."""
    return {
        (a, b)
        for a, b in found
        if layer(a) != layer(b)
        and layer(b) not in MAY_IMPORT[layer(a)]
        and not (layer(a) == "contract" and b in MODELS)
    }


def two_way(found: set[Import]) -> set[Import]:
    """Pairs of packages (or modules beside them) that import each other."""
    units = {(a.partition(".")[0], b.partition(".")[0]) for a, b in found if a and b}
    return {(a, b) for a, b in units if a < b and (b, a) in units}


def runtime_names(src: Path = SRC, web: Path = WEB) -> Counter[Place]:
    """Lines outside the backends that name a runtime, for each function; in the web app
    for each file."""
    found: Counter[Place] = Counter()
    for path in modules(src).values():
        file = path.relative_to(src).as_posix()
        if file.startswith("workloads/backends/"):
            continue
        lines: set[tuple[str, int]] = set()

        def look(node: ast.AST, where: str, compared: str, lines: set[tuple[str, int]]) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                where = f"{where}.{node.name}".strip(".")
            elif isinstance(node, ast.Compare):
                compared = ast.unparse(node)
            elif isinstance(node, ast.Constant):
                about = "runtime" in compared or "backend.name" in compared
                named = isinstance(node.value, str) and node.value in GUEST_RUNTIMES
                if named or (node.value == "podman" and about):
                    lines.add((where, node.lineno))
            elif isinstance(node, (ast.Name, ast.Attribute)):
                word = node.id if isinstance(node, ast.Name) else node.attr
                if word in RUNTIME_CONSTANTS or ast.unparse(node) in BACKEND_KINDS:
                    lines.add((where, node.lineno))
            for child in ast.iter_child_nodes(node):
                look(child, where, compared, lines)

        look(ast.parse(path.read_text(), filename=str(path)), "", "", lines)
        found.update((file, where or "-") for where, _ in lines)
    for path in sorted((*web.rglob("*.ts"), *web.rglob("*.tsx"))):
        if ".test." in path.name:
            continue
        text = path.read_text().splitlines()
        count = sum(1 for line in text if WEB_NAME.search(line) or WEB_PODMAN.search(line))
        if count:
            found[f"web/src/{path.relative_to(web).as_posix()}", "-"] = count
    return found


# --- the lists -----------------------------------------------------------------------------


def _split(text: str) -> tuple[list[str], list[str]]:
    """The comment at the top of a list, and its entries."""
    lines = text.splitlines()
    top = [line for line in lines if line.startswith("#")]
    return top, [line for line in lines if line and not line.startswith("#")]


def entries(name: str, folder: Path = LISTS) -> list[str]:
    return _split((folder / name).read_text())[1]


def place_of(entry: str) -> tuple[Place, int, str]:
    """`file | function | lines | why` of tests/architecture/runtime-names.txt."""
    file, function, lines, why = (part.strip() for part in entry.split("|", 3))
    return (file, function), int(lines), why


def pruned_pairs(listed: list[str], now: set[Import], joint: str) -> list[str]:
    here = {f"{a} {joint} {b}" for a, b in now}
    return [line for line in listed if line in here]


def pruned_places(listed: list[str], now: Counter[Place]) -> list[str]:
    kept = []
    for line in listed:
        place, count, why = place_of(line)
        if left := min(count, now[place]):
            kept.append(line if left == count else f"{place[0]} | {place[1]} | {left} | {why}")
    return kept


def pruned(folder: Path = LISTS, src: Path = SRC, web: Path = WEB) -> dict[str, list[str]]:
    """Every list without what is no longer in the code."""
    found = imports(src)
    return {
        "imports.txt": pruned_pairs(entries("imports.txt", folder), upward(found), "->"),
        "two-way.txt": pruned_pairs(entries("two-way.txt", folder), two_way(found), "<->"),
        "runtime-names.txt": pruned_places(
            entries("runtime-names.txt", folder), runtime_names(src, web)
        ),
    }


def prune(folder: Path = LISTS, src: Path = SRC, web: Path = WEB) -> int:
    """Strike what is gone from the lists; how many entries changed."""
    changed = 0
    for name, left in pruned(folder, src, web).items():
        path = folder / name
        top, before = _split(path.read_text())
        if left != before:
            changed += len(set(before) - set(left))
            path.write_text("\n".join([*top, *left]) + "\n")
    return changed


def new(folder: Path = LISTS, src: Path = SRC, web: Path = WEB) -> list[str]:
    """What breaks a rule and is on no list, each with what to do."""
    found = imports(src)
    said = []
    listed = set(entries("imports.txt", folder))
    for a, b in sorted(upward(found)):
        if f"{a} -> {b}" not in listed:
            said.append(
                f"{a} ({layer(a)}) must not import {b} ({layer(b)}): solve it without this "
                "import, for example through a contract or a function handed in."
            )
    listed = set(entries("two-way.txt", folder))
    for a, b in sorted(two_way(found)):
        if f"{a} <-> {b}" not in listed:
            said.append(f"{a} and {b} now import each other: drop one of the two directions.")
    allowed = {
        place: count for place, count, _ in map(place_of, entries("runtime-names.txt", folder))
    }
    for (file, function), count in sorted(runtime_names(src, web).items()):
        if count > allowed.get((file, function), 0):
            said.append(
                f"{file} ({function}) asks for a runtime by its name: ask its backend what it "
                "can do instead (workloads/backends)."
            )
    return said


def gone(folder: Path = LISTS, src: Path = SRC, web: Path = WEB) -> list[str]:
    """Entries that are no longer in the code."""
    return [
        f"{name}: {line}"
        for name, left in pruned(folder, src, web).items()
        for line in entries(name, folder)
        if line not in left
    ]


def main() -> int:
    if "--prune" in sys.argv[1:]:
        print(f"{prune()} entries struck or lowered")
    for line in (problems := new()):
        print(line)
    if old := gone():
        print(f"No longer in the code, run `{PRUNE}`:", *old, sep="\n  ")
    return 1 if problems or old else 0


if __name__ == "__main__":
    sys.exit(main())
