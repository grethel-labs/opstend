"""At boot, before Podman starts its containers: the firewall rules are loaded (#946) and
what the fleet's leader says now runs elsewhere is not started (#979). Anything else, and
the distribution's own command runs unchanged."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from opstend.workloads import bootgate, fence

UBUNTU = (
    "{ path=/usr/bin/podman ; argv[]=/usr/bin/podman $LOGGING start --all --filter "
    "restart-policy=always ; ignore_errors=no ; start_time=[n/a] ; status=0/0 }"
)
NEWER = UBUNTU.replace(
    "restart-policy=always ;",
    "restart-policy=always --filter=restart-policy=unless-stopped ;",
)


def test_the_distributions_own_filters_are_taken_over():
    assert bootgate.distro_filters(UBUNTU) == ["--filter", "restart-policy=always"]
    assert bootgate.distro_filters(NEWER) == [
        "--filter",
        "restart-policy=always",
        "--filter",
        "restart-policy=unless-stopped",
    ]


@pytest.mark.parametrize(
    "shown",
    ["", "{ argv[]=/usr/local/bin/mine --all ; }", UBUNTU + " " + UBUNTU,
     UBUNTU.replace("--filter restart-policy=always", ""),
     UBUNTU.replace("start --all", "start --all --attach")],
    ids=["nothing", "somebody's own command", "two commands", "no filter", "more than we know"],
)  # fmt: skip
def test_a_command_that_is_not_recognised_is_left_to_itself(shown):
    assert bootgate.distro_filters(shown) is None


def podman(*, containers, fail=()):
    """`containers`: id -> application ("" for a container of somebody else)."""
    ran = []

    def run(argv):
        ran.append(argv)
        if argv[:2] == ["podman", "ps"]:
            labels = [a.split("=", 2)[2] for a in argv if a.startswith("label=")]
            found = [i for i, app in containers.items() if not labels or app in labels]
            return 0, "\n".join(found)
        return (1 if argv[-1] in fail else 0), ""

    return run, ran


def started(ran):
    return [argv[-1] for argv in ran if argv[:2] == ["podman", "start"]]


def test_everything_but_what_moved_away_is_started():
    run, ran = podman(containers={"a1": "mail", "f1": "", "w1": "web"}, fail={"f1"})
    assert bootgate.start(run, ["--filter", "restart-policy=always"], ["mail"]) is True
    assert started(ran) == ["f1", "w1"]  # one that fails fails for the distribution too
    assert ran[0][-2:] == ["--filter", "restart-policy=always"]


@pytest.mark.parametrize("withheld", [[], ["not-here"]], ids=["nothing", "no containers of it"])
def test_with_nothing_to_withhold_nothing_is_started_here(withheld):
    run, ran = podman(containers={"w1": "web"})
    assert bootgate.start(run, ["--filter", "restart-policy=always"], withheld) is False
    assert started(ran) == []


def test_a_listing_that_fails_leaves_everything_to_the_distribution():
    def run(argv):
        return 125, ""

    assert bootgate.start(run, ["--filter", "restart-policy=always"], ["mail"]) is False


def store(*docs, nodes=()):
    found = {"workload": list(docs), "node": list(nodes)}
    return SimpleNamespace(
        list=lambda k: found.get(k, []),
        get=lambda k, i: next((d for d in found.get(k, []) if d["id"] == i), None),
    )


def test_the_leader_names_only_what_left_the_asking_computer():
    fleet = store(
        {"id": "mail", "host_id": "linux:b", "abandoned_on": ["linux:a"]},
        {"id": "back", "host_id": "linux:a", "abandoned_on": ["linux:a"]},
        {"id": "other", "host_id": "linux:b", "abandoned_on": ["linux:c"]},
        {"id": "web", "host_id": "linux:a"},
        nodes=[{"id": "node-a", "host_id": "linux:a"}],
    )
    assert bootgate.moved_from(fleet, "node-a") == ["mail"]
    assert bootgate.moved_from(fleet, "node-x") == []


async def test_only_an_answer_of_the_leader_counts():
    async def post(url):
        return {"a": {"leader": False, "apps": ["web"]}, "b": {"leader": True, "apps": ["mail"]}}[
            url
        ]

    assert await bootgate.ask(post, ["a", "b"], deadline=1) == ["mail"]


async def test_after_a_power_cut_nobody_leads_and_the_wait_ends():
    asked = []

    async def post(url):
        asked.append(url)
        if url == "a":
            raise OSError("still booting")
        return {"leader": False}

    assert await bootgate.ask(post, ["a", "b"], deadline=0.3, pause=0.05) is None
    assert len(asked) > 2  # a leader that appears within the time is still heard


async def test_a_computer_that_never_answers_does_not_hold_the_boot():
    async def post(url):
        await asyncio.sleep(60)

    before = asyncio.get_running_loop().time()
    assert await bootgate.ask(post, ["a"], deadline=0.2) is None
    assert asyncio.get_running_loop().time() - before < 2


def test_a_single_computer_asks_nobody():
    nodes = [{"id": "node-a", "voter": True}]
    assert bootgate.others(store(nodes=nodes), {"node-a": "https://x"}, "node-a") == []


def test_only_the_other_voters_are_asked():
    nodes = [
        {"id": "node-a", "voter": True},
        {"id": "node-b", "voter": True},
        {"id": "node-vm", "voter": False},
    ]
    peers = {"node-a": "https://a", "node-b": "https://b", "node-vm": "https://vm"}
    assert bootgate.others(store(nodes=nodes), peers, "node-a") == ["https://b"]


def held(tmp_path, monkeypatch, *applications):
    path = tmp_path / "withheld.json"
    path.write_text(json.dumps(list(applications)), encoding="utf-8")
    monkeypatch.setattr(bootgate, "WITHHELD", path)


def machine():
    ran = []

    async def run(argv, **_):
        ran.append(argv)
        return SimpleNamespace(code=0, stdout="", stderr="")

    return SimpleNamespace(run=run), ran


def says(apps):
    async def moved():
        return apps

    return moved


def here(**changes):
    doc = {"id": "mail", "name": "mail", "host_id": "linux:a", "state": "running", **changes}
    doc.setdefault("services", [{"name": "app", "image": "docker.io/library/nginx:1"}])
    return store(doc)


@pytest.mark.parametrize(
    ("doc", "answer", "starts"),
    [
        ({}, [], True),
        ({}, ["mail"], False),  # the leader still says it lives elsewhere
        ({}, None, False),  # nobody to believe
        ({"host_id": "linux:b"}, [], False),
        ({"state": "stopped"}, [], False),
    ],
    ids=["belongs here", "moved away", "no answer", "runs elsewhere", "stopped"],
)
async def test_what_was_held_back_starts_once_it_belongs_here_after_all(
    tmp_path, monkeypatch, doc, answer, starts
):
    held(tmp_path, monkeypatch, "mail")
    monkeypatch.setattr(fence, "_released", set())
    runner, ran = machine()
    await fence.release(here(**doc), "linux:a", runner, says(answer))
    assert bool([a for a in ran if a[:2] == ["podman", "start"]]) is starts
    await fence.release(here(**doc), "linux:a", runner, says(answer))
    assert len([a for a in ran if a[:2] == ["podman", "start"]]) == int(starts)  # once
