"""A copy of a container on a Linux host (#652).

`podman container clone` keeps volumes and devices but drops the user namespace, the
dropped capabilities and no-new-privileges (seen with Podman 5.7), so the agent refuses
it. OpsTend instead creates the copy anew from the command that made the original, and the
agent checks it like every other new container.
"""

import itertools
import json

import pytest

from opstend import agent_rules
from opstend.adapters import linux
from opstend.adapters.runner import CommandError, Result
from opstend.agent import check
from opstend.core.models import Guest, GuestKind
from opstend.workloads.catalog import load_builtin
from opstend.workloads.plan import podman_plan


def _made(*, verb: str = "create") -> list[str]:
    """What OpsTend really sends to make the container of an app."""
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    plan = podman_plan(w, "10.0.0.2", [], start=False)
    argv = next(c.argv for c in plan if c.argv[:2] == ["podman", "create"])
    return argv if verb == "create" else ["podman", "run", "--detach", *argv[2:]]


class Podman:
    """Answers `inspect` with a container's configuration and lets the agent's rules
    judge everything else."""

    def __init__(
        self,
        made,
        *,
        code: int = 0,
        text: str | None = None,
        networks=None,
        restart: str = "",
        fails: str = "",
        ids=None,
    ) -> None:
        self.fails = fails
        found = {
            "id": "f" * 64,
            "command": made,
            "networks": networks or {},
            "restart": restart,
            "ids": ids,
        }
        self.text = json.dumps(found) if text is None else text
        self.code = code
        self.calls: list[list[str]] = []

    async def run(self, argv, check=True, **kw):
        if argv == ["podman", "--version"]:
            return Result(argv, 0, "podman version 5.7.0\n", "")
        if argv[1:3] == ["container", "inspect"]:
            return Result(argv, self.code, self.text, "")
        agent_check(argv)
        self.calls.append(argv)
        if self.fails and argv[1] == self.fails:
            raise CommandError(argv, 125, "cannot set up s3cret-value here")
        return Result(argv, 0, "", "")


agent_check = check


def _guest() -> Guest:
    return Guest(
        id="c", host_id="linux:h", kind=GuestKind.CONTAINER, native_id="kuma-app", name="kuma-app"
    )


async def _clone(podman: Podman, *, calls: int = 1) -> list[str]:
    adapter = linux.Linux("linux:h", "10.0.0.5", podman)  # type: ignore[arg-type]
    assert await adapter.clone(_guest(), "kuma-copy") == "kuma-copy"
    assert len(podman.calls) == calls
    return podman.calls[0]


@pytest.mark.parametrize("verb", ["create", "run"])
async def test_a_copy_is_created_anew_with_the_same_hardening_under_its_new_name(verb):
    made = _made(verb=verb)
    copy = await _clone(Podman(made))
    assert copy[:4] == ["podman", "create", "--name", "kuma-copy"]
    assert "--replace" not in copy and "--detach" not in copy
    for option in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto"):
        assert option in copy
    assert copy[-1] == made[-1]


async def test_a_container_with_nested_containers_keeps_its_module():
    made = _made()
    made = [*made[:1], "--module", agent_rules.NESTED_MODULE, *made[1:]]
    made.insert(made.index("--userns=auto"), f"--security-opt={agent_rules.NESTED_UNMASK}")
    copy = await _clone(Podman(made))
    assert copy[:4] == ["podman", "--module", agent_rules.NESTED_MODULE, "create"]


@pytest.mark.parametrize(
    "missing", ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto"]
)
async def test_a_source_without_its_hardening_is_not_copied(missing):
    with pytest.raises(RuntimeError, match="was not copied: "):
        await _clone(Podman([a for a in _made() if a != missing]))


@pytest.mark.parametrize(
    "extra",
    ["--privileged", "--volume=/etc:/h", "--device=/dev/sda", "--network=host", "--pid=host"],
)
async def test_a_source_with_access_to_the_host_is_not_copied(extra):
    made = _made()
    made.insert(2, extra)
    with pytest.raises(RuntimeError, match="was not copied: "):
        await _clone(Podman(made))


HANDMADE = ["podman", "create", "--name", "mine", "docker.io/library/alpine:3", "sleep", "9"]


async def test_a_hardened_container_made_by_hand_is_copied():
    hardened = ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto"]
    copy = await _clone(Podman([*HANDMADE[:2], *hardened, *HANDMADE[2:]]))
    assert copy == ["podman", "create", "--name", "kuma-copy", *hardened, *HANDMADE[4:]]


async def test_an_unprotected_container_made_by_hand_is_refused_with_the_reason():
    with pytest.raises(RuntimeError, match=r"was not copied: .*drops all capabilities"):
        await _clone(Podman(HANDMADE))


@pytest.mark.parametrize(
    "podman",
    [
        Podman(None),
        Podman(None, text="not json"),
        Podman(None, text="[]"),
        Podman(_made(), code=125),
        Podman(["podman", "container", "clone", "a", "b"]),
    ],
    ids=["no command", "unreadable", "no object", "inspect fails", "not made by create"],
)
async def test_a_source_that_cannot_be_read_is_not_copied(podman):
    with pytest.raises(RuntimeError, match="cannot be read"):
        await _clone(podman)
    assert podman.calls == []


async def test_a_copy_keeps_volumes_ports_secrets_and_is_not_started():
    """What Podman's clone took along for the caller: the job only reports the new name,
    the copy is created, not started."""
    made = _made()
    copy = await _clone(Podman(made))
    for flag in ("--volume", "--publish", "--secret", "--network", "--label", "--env"):
        assert [b for a, b in itertools.pairwise(copy) if a == flag] == [
            b for a, b in itertools.pairwise(made) if a == flag
        ]
    assert copy[1] == "create"


async def test_a_copy_sees_the_shared_volume_with_the_originals_ids():
    """Its own user namespace starts elsewhere: without the original's mapping it could
    not open the data, and changing the owners would take it from the original."""
    ids = {"UidMap": ["0:2147483647:1024"], "GidMap": ["0:2147483647:1024"]}
    copy = await _clone(Podman(_made(), ids=ids))
    volume = copy[copy.index("--volume") + 1]
    assert volume == (
        "opstend-kuma-data:/app/data:Z,idmap=uids=@2147483647-0-1024;gids=@2147483647-0-1024"
    )
    again = await _clone(Podman(copy, ids={"UidMap": ["0:9999:1024"], "GidMap": ["0:9999:1024"]}))
    assert again[again.index("--volume") + 1] == volume


async def test_a_copy_gets_the_networks_joined_later_and_the_restart_policy_of_now():
    made = _made()
    at = made.index("--network")
    first = made[at + 1].split(":")[0]
    networks = {first: {"Aliases": ["app"]}, "opstend-link": {"Aliases": ["extra", "f" * 12]}}
    podman = Podman(made, networks=networks, restart="no")
    copy = await _clone(podman, calls=2)
    assert "--restart=no" in copy and "--restart=always" not in copy
    assert podman.calls[1] == [
        "podman", "network", "connect", "--alias", "extra", "opstend-link", "kuma-copy",
    ]  # fmt: skip


@pytest.mark.parametrize("fails", ["create", "network"])
async def test_a_failed_copy_leaves_nothing_behind_and_tells_no_secret(fails):
    made = _made()
    made[made.index("create") + 1 : made.index("create") + 1] = ["--env", "PW=s3cret-value"]
    podman = Podman(made, networks={"opstend-link": {}}, fails=fails)
    with pytest.raises(RuntimeError) as failed:
        await _clone(podman)
    assert "s3cret-value" not in str(failed.value) and "was not copied" in str(failed.value)
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    if fails == "network":
        assert podman.calls[-1] == ["podman", "rm", "kuma-copy"]


def test_the_agent_refuses_podmans_own_clone():
    with pytest.raises(PermissionError, match="loses its protection"):
        check(["podman", "container", "clone", "tpl", "copy"])


HARDENED = ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=auto"]


@pytest.mark.parametrize(
    "volume, said",
    [
        (["--volume", "data:/data:idmap=uids=0-1000-10;gids=0-1000-10"], "user mapping of its own"),
        (["--mount", "source=data,target=/data,idmap"], "user mapping of its own"),
        (["--volume", "data:/data:shared"], "shared or slave"),
        (["--mount", "source=data,target=/data,bind-propagation=rslave"], "shared or slave"),
    ],
)
async def test_a_volume_a_copy_cannot_keep_is_named(volume, said):
    """(#849) Said in a sentence, before the agent refuses something it cannot read."""
    podman = Podman([*HANDMADE[:2], *HARDENED, *volume, *HANDMADE[-1:]])
    with pytest.raises(RuntimeError, match=said):
        await _clone(podman)
    assert podman.calls == []


# -- Podman before 5 (#901) ------------------------------------------------

OWNER = {"UidMap": ["0:2147483647:65536"], "GidMap": ["0:2147483647:65536"]}
PROBED = 2147614719


class OldPodman(Podman):
    """Podman before 5: it says its version, shows the range of a probe and lists the
    other containers, `others` being what they hold at each look."""

    def __init__(self, made, *, version: str = "4.9.3", others=(), **kw) -> None:
        super().__init__(made, **kw)
        self.version = version
        self.others = list(others)

    async def run(self, argv, check=True, **kw):
        if argv == ["podman", "--version"]:
            return Result(argv, 0, f"podman version {self.version}\n", "")
        if argv[1:2] == ["ps"]:
            return Result(argv, 0, "aaaa\n", "")
        if argv[1:3] == ["container", "inspect"] and argv[-1] == "probe":
            ids = {"UidMap": [f"0:{PROBED}:65536"], "GidMap": [f"0:{PROBED}:65536"]}
            return Result(argv, 0, json.dumps(ids), "")
        if argv[1:3] == ["container", "inspect"] and argv[-1] == "aaaa":
            held = self.others.pop(0) if self.others else None
            ids = {"UidMap": [held], "GidMap": [held]} if held else None
            return Result(argv, 0, json.dumps({"name": "other", "ids": ids}) + "\n", "")
        done = await super().run(argv, check, **kw)
        return Result(argv, 0, "probe\n", "") if "true" == argv[-1] else done


@pytest.fixture
def subids(monkeypatch):
    class Ids:
        def ranges(self, path):
            return [(2147483647, 2147483648)]

    monkeypatch.setattr(agent_rules, "SUBIDS", Ids())


def _creates(podman: Podman) -> list[list[str]]:
    return [c for c in podman.calls if "create" in c and c[-1] != "true"]


@pytest.mark.parametrize("version", ["4.3.1", "4.9.3"])
async def test_before_podman_5_the_shared_volume_is_written_out_for_a_range_of_its_own(
    version, subids
):
    podman = OldPodman(_made(), version=version, ids=OWNER)
    await linux.Linux("linux:h", "10.0.0.5", podman).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    (copy,) = _creates(podman)
    mine = f"0:{PROBED}:65536"
    assert copy[copy.index("--uidmap") + 1] == mine == copy[copy.index("--gidmap") + 1]
    assert not any(a.startswith("--userns") for a in copy)
    assert copy[copy.index("--volume") + 1] == (
        f"opstend-kuma-data:/app/data:Z,idmap=uids=2147483647-{PROBED}-65536;"
        f"gids=2147483647-{PROBED}-65536"
    )
    assert ["podman", "rm", "probe"] in podman.calls


async def test_from_podman_5_the_mapping_stays_relative(subids):
    podman = OldPodman(_made(), version="5.7.0", ids=OWNER)
    await linux.Linux("linux:h", "10.0.0.5", podman).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    (copy,) = _creates(podman)
    assert "--userns=auto" in copy and "--uidmap" not in copy
    assert len(podman.calls) == 1  # no probe


async def test_a_range_another_container_took_meanwhile_is_chosen_again(subids):
    overlapping = f"0:{PROBED + 65535}:10"  # only the last ID of the range
    podman = OldPodman(_made(), ids=OWNER, others=[overlapping])
    await linux.Linux("linux:h", "10.0.0.5", podman).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    assert len(_creates(podman)) == 2
    assert ["podman", "rm", "kuma-copy"] in podman.calls


async def test_after_three_taken_ranges_the_copy_is_given_up(subids):
    taken = f"0:{PROBED}:65536"
    podman = OldPodman(_made(), ids=OWNER, others=[taken] * 3)
    with pytest.raises(RuntimeError, match="each user range"):
        await linux.Linux("linux:h", "10.0.0.5", podman).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    assert podman.calls.count(["podman", "rm", "kuma-copy"]) == 3


async def test_a_copy_of_a_written_out_copy_keeps_the_originals_ids_on_either_podman(subids):
    """Also after the host got Podman 5: the data stays in the original's range."""
    first = OldPodman(_made(), ids=OWNER)
    await linux.Linux("linux:h", "10.0.0.5", first).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    (made,) = _creates(first)
    mine = {"UidMap": [f"0:{PROBED}:65536"], "GidMap": [f"0:{PROBED}:65536"]}
    new = OldPodman(made, version="5.7.0", ids=mine)
    await linux.Linux("linux:h", "10.0.0.5", new).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    (copy,) = _creates(new)
    assert "--userns=auto:size=65536" in copy and "--uidmap" not in copy
    assert copy[copy.index("--volume") + 1].endswith(
        "idmap=uids=@2147483647-0-65536;gids=@2147483647-0-65536"
    )


def test_a_range_given_by_hand_is_not_taken_over_by_a_copy():
    made = [*HANDMADE[:2], "--uidmap", "0:100000:65536", "--gidmap", "0:100000:65536",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", *HANDMADE[2:]]  # fmt: skip
    assert agent_rules.copy_of(made, "x") is None


def _fixed(*, uid: str, idmap: str, extra: tuple[str, ...] = ()) -> list[str]:
    return ["podman", "create", "--name", "c", "--uidmap", uid, "--gidmap", uid,
            "--cap-drop=ALL", "--security-opt=no-new-privileges", *extra,
            "--volume", f"data:/d:idmap=uids={idmap};gids={idmap}",
            "docker.io/library/alpine:3"]  # fmt: skip


def test_the_agent_takes_a_range_of_the_hosts_own_with_its_mapping(subids):
    check(_fixed(uid=f"0:{PROBED}:65536", idmap=f"2147483647-{PROBED}-65536"))


@pytest.mark.parametrize(
    "uid, idmap, extra",
    [
        ("0:0:65536", "2147483647-0-65536", ()),  # the host's users
        ("0:100000:65536", "2147483647-100000-65536", ()),  # outside what containers get
        ("1:2147614719:65536", "2147483647-2147614719-65536", ()),
        (f"0:{PROBED}:65536", "2147483647-2147549183-65536", ()),  # another range
        (f"0:{PROBED}:1024", f"2147483647-{PROBED}-65536", ()),
        (f"0:{PROBED}:65536", f"0-{PROBED}-65536", ()),
        (f"0:{PROBED}:65536", f"2147483647-{PROBED}-65536", ("--userns=auto",)),
    ],
)
def test_the_agent_refuses_any_other_range(subids, uid, idmap, extra):
    with pytest.raises(PermissionError):
        check(_fixed(uid=uid, idmap=idmap, extra=extra))


def test_the_agent_refuses_a_written_out_mapping_without_its_range(subids):
    mapping = f"2147483647-{PROBED}-65536"
    with pytest.raises(PermissionError):
        check(["podman", "create", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--userns=auto", "--volume", f"data:/d:idmap=uids={mapping};gids={mapping}",
               "docker.io/library/alpine:3"])  # fmt: skip


async def test_the_probe_is_removed_also_when_it_cannot_be_looked_at(subids):
    class Blind(OldPodman):
        async def run(self, argv, check=True, **kw):
            if argv[1:3] == ["container", "inspect"] and argv[-1] == "probe":
                raise CommandError(argv, 125, "no")
            return await super().run(argv, check, **kw)

    podman = Blind(_made(), ids=OWNER)
    with pytest.raises(RuntimeError, match="was not copied"):
        await linux.Linux("linux:h", "10.0.0.5", podman).clone(_guest(), "kuma-copy")  # type: ignore[arg-type]
    assert ["podman", "rm", "probe"] in podman.calls and not _creates(podman)
