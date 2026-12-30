"""Podman's argument lists for applications live in their backend.

Every operation on an application's containers goes through `workloads.backends`
(`backend_for(w)`); only the Podman backend builds `["podman", ...]` for them. The files
below still build such lists for other things: images and trials of the builder, the
public entry, scanners, root-side host preparation and the agent's rules. A new file
with a Podman argument list fails here: use the backend instead. An allowed file that no
longer has one fails as well, so that this list stays exact.
"""

import ast
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "opstend"

ALLOWED_PODMAN = {
    # The backend itself, and the plans it delegates to.
    "workloads/backends/podman.py",
    "workloads/backends/podman_restart.py",  # its part that runs in the host's agent
    "workloads/plan.py",
    # Root-side preparation and checks on the host (Podman's alone for now).
    "workloads/hostprep.py",
    # At boot, as root and before the service: the distribution's own start of all
    # containers, without those of applications that moved away.
    "workloads/bootgate.py",
    "workloads/app_rules.py",
    "workloads/isolation.py",
    "workloads/requirements.py",
    "workloads/transfer.py",
    "workloads/volume_owner.py",  # which containers use a volume, and their user ranges
    # Root-side on the host like transfer.py and volume_owner.py, behind
    # `opstend volume-aside`: the copy of a volume before a restore.
    "workloads/volume_aside.py",
    "workloads/guest_forward.py",  # the forwarder Podman runs inside a guest
    "workloads/host_forward.py",  # root-side: the server's forwarder to its libvirt machine
    "workloads/relocate.py",  # puts the old Podman forwarders back after a failed move
    "resolver.py",  # Podman's networks and their DNS on this host
    "runtime.py",  # which Podman version a host runs (health checks of forwarders)
    # Images, trials and builds from source.
    "builder/built.py",
    "builder/catalog_trials.py",
    "builder/image.py",
    "builder/trial.py",
    # The public entry, scanners and other systems' containers.
    "entry/image.py",
    "entry/service.py",
    "directory_serve.py",  # FreeIPA in the Directory's own VM, a system service there
    "security/isolated.py",
    "security/scanner_trust.py",
    # Hosts as integrations, the agent's rules, and what a spec may run.
    "adapters/linux.py",
    "agent_places.py",
    "agent_rules.py",
    "deploy/spec.py",
}


def podman_lists() -> dict[str, list[int]]:
    """Each source file with a list literal that starts with "podman", and its lines."""
    found: dict[str, list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        lines = sorted(
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.List)
            and node.elts
            and isinstance(node.elts[0], ast.Constant)
            and node.elts[0].value == "podman"
        )
        if lines:
            found[path.relative_to(SRC).as_posix()] = lines
    return found


def test_podman_argument_lists_stay_in_the_backend():
    found = podman_lists()
    outside = {name: lines for name, lines in found.items() if name not in ALLOWED_PODMAN}
    assert not outside, "use workloads.backends instead: " + ", ".join(
        f"{name}:{lines[0]}" for name, lines in sorted(outside.items())
    )


def test_the_allowed_list_is_exact():
    gone = sorted(ALLOWED_PODMAN - set(podman_lists()))
    assert not gone, f"no Podman argument list left, remove from ALLOWED_PODMAN: {gone}"


def test_the_migrated_modules_have_none():
    """The modules that run an application's containers through the backend."""
    found = podman_lists()
    for name in (
        "actions.py",
        "console.py",
        "selfmanage/workloads.py",
        "updates/host_update_ops.py",
        "workloads/backup_ops.py",
        "workloads/backups.py",
        "workloads/fence.py",
        "workloads/first_start.py",
        "workloads/manager.py",
        "workloads/move.py",
        "workloads/operations.py",
        "workloads/update_ops.py",
        "workloads/updates.py",
    ):
        assert name not in found, f"{name}:{found.get(name)}"
