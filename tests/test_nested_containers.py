"""A part that starts containers of its own (`ServiceSpec.nested_containers`).

A CI runner or a code checker starts sandboxes with rootless Podman inside its own
container. That needs the paths under /proc that Podman masks, and nothing else: the
part keeps its user namespace, its capabilities and its devices. Only a person grants it.
"""

import pytest
import yaml

from opstend import agent_rules
from opstend.agent import check as allowed_by_the_agent
from opstend.builder import draft
from opstend.deploy.spec import ServiceSpec
from opstend.workloads import hostprep, plan
from opstend.workloads.catalog import Adapter
from opstend.workloads.plan import (
    NESTED_CONTAINERS,
    NESTED_START,
    isolation_summary,
    one_off_args,
    service_args,
)


def checker(nested: bool = True) -> Adapter:
    return Adapter.model_validate(
        {
            "id": "checker",
            "name": "Checker",
            "version": "1.0.0",
            "description": "Checks code in sandboxes of its own.",
            "services": [
                {"name": "server", "image": "ghcr.io/acme/checker:1.0.0",
                 "ports": [{"container": 8445, "exposure": "lan"}]},
                {"name": "runner", "image": "ghcr.io/acme/checker:1.0.0", "read_only": False,
                 "nested_containers": nested, "command": ["runner"],
                 "volumes": [{"name": "work", "path": "/work", "backup": False}]},
            ],
        }
    )  # fmt: skip


def runner_args(nested: bool = True) -> tuple[list[str], list[str]]:
    w = checker(nested).instantiate("checker", "Checker", {}, {})
    runner = next(s for s in w.services if s.name == "runner")
    return service_args(w, runner, "0.0.0.0", [], False), one_off_args(
        w, runner, ["checker", "version"], "checker-runner-version"
    )


def test_the_flag_is_exactly_the_one_the_agent_allows():
    assert NESTED_CONTAINERS == "--security-opt=" + agent_rules.NESTED_UNMASK
    assert agent_rules.NESTED_UNMASK == "unmask=/proc/*"


def test_only_the_part_that_asks_gets_it_and_keeps_its_seal():
    nested, _ = runner_args(True)
    plain, _ = runner_args(False)
    assert NESTED_CONTAINERS in nested and NESTED_CONTAINERS not in plain
    # Started with the module that names its AppArmor profile; otherwise the same.
    assert nested[:4] == NESTED_START and plain[:2] == ["podman", "run"]
    assert ["podman", "run", *[a for a in nested[4:] if a != NESTED_CONTAINERS]] == plain
    for seal in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto"):
        assert seal in nested
    assert not [a for a in nested if a.startswith(("--privileged", "--device"))]
    w = checker().instantiate("checker", "Checker", {}, {})
    server = next(s for s in w.services if s.name == "server")
    assert NESTED_CONTAINERS not in service_args(w, server, "0.0.0.0", [], False)


def test_the_agent_runs_the_part_and_its_maintenance_commands():
    started, one_off = runner_args(True)
    allowed_by_the_agent(started)
    allowed_by_the_agent(one_off)
    assert NESTED_CONTAINERS in one_off and "--userns=container:checker-runner" in one_off
    assert one_off[:5] == [*NESTED_START, "--rm"]


def test_the_module_is_the_one_prepare_containers_writes():
    assert NESTED_START[2] == hostprep.NESTED_MODULE == agent_rules.NESTED_MODULE


SEALED = ["podman", "run", "--detach", "--cap-drop=ALL", "--security-opt=no-new-privileges"]


@pytest.mark.parametrize(
    "argv",
    [
        # Any other masked path, or all of them.
        [*SEALED, "--userns=auto", "--security-opt=unmask=ALL", "img:1"],
        [*SEALED, "--userns=auto", "--security-opt=unmask=/sys/*", "img:1"],
        [*SEALED, "--userns=auto", "--security-opt", "unmask=/proc/*:/sys/*", "img:1"],
        [*SEALED, "--userns=auto", "--security-opt=mask=/proc/kcore", "img:1"],
        # The host's user namespace, or none named.
        [*SEALED, "--security-opt=unmask=/proc/*", "img:1"],
        [*SEALED, "--userns=host", "--security-opt=unmask=/proc/*", "img:1"],
        [*SEALED, "--userns=keep-id", "--security-opt=unmask=/proc/*", "img:1"],
        [*SEALED, "--userns=auto", "--userns=host", "--security-opt=unmask=/proc/*", "img:1"],
        # Capabilities kept.
        ["podman", "run", "--userns=auto", "--security-opt=unmask=/proc/*", "img:1"],
        ["podman", "run", "--cap-drop=NET_RAW", "--userns=auto",
         "--security-opt=unmask=/proc/*", "img:1"],
        # The module: only that one, only to start a part with containers of its own.
        ["podman", "--module", "opstend-nested.conf", *SEALED[1:], "--userns=auto", "img:1"],
        ["podman", "--module", "other.conf", *SEALED[1:], "--userns=auto",
         "--security-opt=unmask=/proc/*", "img:1"],
        ["podman", "--module", "/tmp/opstend-nested.conf", *SEALED[1:], "--userns=auto",
         "--security-opt=unmask=/proc/*", "img:1"],
        ["podman", "--module", "opstend-nested.conf", "exec", "web", "sh"],
        ["podman", "--module", "opstend-nested.conf", "rm", "-f", "web"],
        ["podman", "--module", "opstend-nested.conf", "--root", "/tmp/x", *SEALED[1:],
         "--userns=auto", "--security-opt=unmask=/proc/*", "img:1"],
    ],
    ids=lambda a: " ".join(a)[:90],
)  # fmt: skip
def test_the_agent_refuses_every_other_way(argv):
    with pytest.raises(PermissionError):
        allowed_by_the_agent(argv)


def test_the_agent_allows_it_with_the_seal_in_either_order():
    allowed_by_the_agent(
        ["podman", "run", "--security-opt", "unmask=/proc/*", "--userns", "auto:size=65536",
         "--cap-drop", "ALL", "--security-opt=no-new-privileges", "img:1", "runner"]
    )  # fmt: skip
    allowed_by_the_agent(
        ["podman", "--module=opstend-nested.conf", "create", "--cap-drop=ALL", "--userns=auto",
         "--security-opt", "unmask=/proc/*", "--security-opt=no-new-privileges", "img:1"]
    )  # fmt: skip


def test_prepare_writes_the_module_on_every_host_and_the_profile_with_apparmor(tmp_path):
    apparmor, enabled, modules = tmp_path / "apparmor.d", tmp_path / "enabled", tmp_path / "m"
    (apparmor / "abi").mkdir(parents=True)
    loaded: list[list[str]] = []
    args = (apparmor, enabled, modules, loaded.append, lambda _label: True)
    # Without AppArmor: a module that changes nothing, so that a start never fails for it.
    assert "no profile" in hostprep.ensure_nested_confinement(*args)
    module = modules / hostprep.NESTED_MODULE
    assert "apparmor_profile" not in module.read_text() and "[containers]" in module.read_text()
    assert module.stat().st_mode & 0o777 == 0o644 and modules.stat().st_mode & 0o777 == 0o755
    assert not loaded
    enabled.write_text("Y\n")
    (apparmor / "abi" / "4.0").write_text("")
    assert "present" in hostprep.ensure_nested_confinement(*args)
    assert 'apparmor_profile = "opstend-nested"' in module.read_text()
    assert loaded == [["apparmor_parser", "--replace", str(apparmor / "opstend-nested")]]

    def broken(_argv):
        raise OSError("no parser")

    assert "could not" in hostprep.ensure_nested_confinement(apparmor, enabled, modules, broken)
    assert not module.exists() and not (apparmor / "opstend-nested").exists()


def test_the_nested_profile_differs_from_that_of_every_container_only_by_the_inner_ones():
    """Tried on Debian 13 with Podman 5.4.2 and AppArmor: the sandbox of quality-guard's
    runner started under this profile with no denial; under that of every container
    AppArmor refused userns_create, then the mounts."""
    base, nested = hostprep.apparmor_profile(True), hostprep.nested_profile(True)
    assert "profile opstend-nested " in nested and "opstend-containers" not in nested
    assert "deny mount," in base and "deny mount," not in nested
    assert "  userns,\n" in nested and "  pivot_root,\n" in nested
    for kept in ("deny @{PROC}/sysrq-trigger rwklx,", "deny @{PROC}/kcore rwklx,",
                 "deny /sys/firmware/** rwklx,", "deny @{PROC}/* w,"):  # fmt: skip
        assert kept in nested
    added = set(nested.splitlines()) - set(
        base.replace("opstend-containers", "opstend-nested").splitlines()
    )
    assert all(line.strip().startswith(("#", "userns,", "mount ", "pivot_root,")) for line in added)
    assert not [line for line in added if "fstype" in line and "ext4" in line]
    # A parser older than ABI 4.0 knows no userns rule (and does not mediate them).
    assert "userns," not in hostprep.nested_profile(False)


def test_a_part_may_use_bubblewrap_which_sets_silent_with_every_mount():
    """Found with repo-guard's runner: bwrap makes / a slave with rw, silent, rslave."""
    rules = [r for r in hostprep.nested_profile(True).splitlines() if "mount options in" in r]
    [propagation] = [r for r in rules if "rslave" in r]
    flags = set(propagation.split("(")[1].split(")")[0].split(","))
    assert {"rw", "silent", "rslave", "rprivate"} <= flags
    assert "bind" not in flags  # the propagation of a mount, never a mount


def test_a_service_that_does_not_ask_is_written_as_before():
    plain = ServiceSpec(name="web", image="img:1").model_dump(mode="json")
    assert "nested_containers" not in plain
    asked = ServiceSpec(name="web", image="img:1", nested_containers=True)
    assert asked.model_dump(mode="json")["nested_containers"] is True
    assert "nested_containers" not in checker(False).definition()["services"][1]


def test_the_preview_says_which_part_starts_containers():
    w = checker().instantiate("checker", "Checker", {}, {})
    said = [x for x in isolation_summary(w) if "containers of its own" in x["text"]]
    assert said == [
        {"ok": False,
         "text": "runner starts containers of its own, inside its container and its user "
                 "namespace."}
    ]  # fmt: skip
    plain = checker(False).instantiate("checker", "Checker", {}, {})
    assert not [x for x in isolation_summary(plain) if "containers of its own" in x["text"]]


def _as_draft(nested: bool, by_person: bool = False) -> str:
    """The adapter as a model replies (a few words, then the YAML block), or as the file
    a person wrote."""
    data = checker(nested).model_dump(mode="json", exclude={"status", "id"})
    data["resources"] = {"cpus": 2, "memory_mb": 2048, "storage_gb": 10}
    text = yaml.safe_dump(data)
    return text if by_person else "A checker.\n\n```yaml\n" + text + "```\n"


def test_a_models_draft_cannot_ask_for_it():
    found = draft.check(_as_draft(True), "", set(), "checker", None, by_person=False)
    assert "runner: only a person can let a part start containers of its own" in found.problems
    plain = draft.check(_as_draft(False), "", set(), "checker", None, by_person=False)
    assert not [p for p in plain.problems if "containers of its own" in p]


def test_a_person_may_write_it_into_an_adapter():
    found = draft.check(_as_draft(True, by_person=True), "", set(), "checker", None, by_person=True)
    assert not [p for p in found.problems if "containers of its own" in p]
    assert found.adapter is not None and found.adapter.services[1].nested_containers


def test_the_plan_module_names_the_flag_once():
    assert plan.NESTED_CONTAINERS.count("unmask") == 1
