"""What a service, and each part of it, needs from a host is data in the adapter, and one
function checks it (docs/design-requirements.md, step 1a)."""

import itertools
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from opstend import i18n
from opstend.adapters.linux import ARCH_ALIASES, DEVICE_NODES
from opstend.adapters.runner import Result
from opstend.agent import check as agent_check
from opstend.builder import draft
from opstend.core.models import Facts, Host, HostDevice, Node, Platform, Resources, Usage
from opstend.workloads import holdback, manager, redefine, requirements
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload, promote, sandbox_from
from opstend.workloads.plan import OPSTEND, candidates, podman_plan
from wired import followed

ENGINE = """
id: engine
name: Engine
version: "1.0.0"
description: Runs local models.
architectures: [amd64, arm64]
resources: {cpus: 8, memory_mb: 8192}
requires:
  arch: [amd64, arm64]
  os: {podman_min: "4.9", kernel_min: "6.1"}
  reach: {internet: [huggingface.co, "*.hf.co"]}
network: {egress: allowlist, egress_hosts: [huggingface.co, "*.hf.co"]}
prefers:
  apart_from: [{adapter: engine}]
services:
  - name: proxy
    image: docker.io/library/nginx:1.27-alpine
  - name: engine
    image: docker.io/library/nginx:1.27-alpine
    requires:
      cpu_features: [avx2]
      storage_gb: 40
      devices:
        - {kind: gpu, vendor: [amd, intel], api: vulkan, reason: Runs local models on the GPU.}
"""
NOTES = """
id: notes
name: Notes
version: "1.0.0"
description: A small application.
services:
  - {name: web, image: "docker.io/library/nginx:1.27-alpine", memory_mb: 64}
"""


def adapter(text: str = ENGINE) -> Adapter:
    return Adapter.model_validate(yaml.safe_load(text))


def engine() -> Workload:
    return adapter().instantiate("engine", "Engine", {}, {})


def gpu(vendor="1002", n=128) -> HostDevice:
    path = f"/dev/dri/renderD{n}"
    return HostDevice(id=path, kind="gpu", name="GPU", path=path, vendor=vendor, product="73bf")


def facts(**over) -> Facts:
    values = {
        "cpu_features": ["avx", "avx2", "fma"],
        "podman": "5.4.2",
        "storage_free_gb": 500,
        "labels": {},
        "reach": {"huggingface.co": True},
    }
    return Facts(**{**values, **over})


def host(
    name="gpu-host", *, devices=None, version="6.12.4-amd64", arch="amd64", fact=..., mem=32768
):
    return Host(
        id=f"linux:{name}",
        name=name,
        platform=Platform.LINUX,
        address="10.0.0.5",
        version=version,
        capacity=Resources(cpu_cores=16, memory_mb=mem),
        usage=Usage(memory_mb=1000),
        tags=[f"arch={arch}"],
        devices=[gpu()] if devices is None else devices,
        facts=facts() if fact is ... else fact,
    )


def judged(w: Workload, h: Host, others=()):
    return candidates(w, [h], [], {}, None, list(others))[0]


# -- the format -------------------------------------------------------------------------


def test_an_adapter_says_what_it_and_its_parts_need():
    w = engine()
    assert w.needs is not None
    parts = {p.part: p for p in w.needs.parts}
    assert parts[""].requires.os.podman_min == "4.9"
    assert parts["engine"].requires.cpu_features == ["avx2"]
    # The device a part asks for is the application's to approve, and that part's alone.
    (device,) = w.devices
    assert (device.kind, device.vendor, device.api, device.service) == (
        "gpu", ["amd", "intel"], "vulkan", "engine"
    )  # fmt: skip


@pytest.mark.parametrize(
    "change",
    [
        {"requires": {"cpu_features": ["avx3"]}},  # a typo must not make it unplaceable
        {"requires": {"cpu_feature": ["avx2"]}},
        {"requires": {"arch": ["amd-sixty-four"]}},
        {"requires": {"os": {"podman_min": "new"}}},
        {"requires": {"reach": {"internet": ["10.0.0.1"]}}},
        {"requires": {"devices": [{"kind": "gpu", "vendor": ["matrox"]}]}},
        {"prefers": {"apart_from": [{}]}},
        {"prefers": {"apart_from": [{"slot": "ai-model", "adapter": "x"}]}},
        {"prefers": {"with": [{"slot": "no-such-slot"}]}},
    ],
)
def test_what_is_not_understood_is_refused(change):
    with pytest.raises(ValidationError):
        Adapter.model_validate({**yaml.safe_load(NOTES), **change})


def test_with_keeps_its_name():
    found = Adapter.model_validate(
        {**yaml.safe_load(NOTES), "prefers": {"with": [{"slot": "ai-model"}]}}
    )
    assert found.model_dump(mode="json")["prefers"]["with"] == [{"slot": "ai-model"}]


def test_a_node_of_an_earlier_version_can_still_read_what_is_stored():
    """It reads adapters, definitions and the services of an application strictly."""
    w = engine()
    doc = w.model_dump(mode="json")
    for part in [doc["definition"], *doc["definition"]["services"], *doc["services"]]:
        assert "requires" not in part and "prefers" not in part
    plain = adapter(NOTES)
    dumped = plain.model_dump(mode="json")
    assert "requires" not in dumped and "prefers" not in dumped
    assert all("requires" not in s and "prefers" not in s for s in dumped["services"])
    assert plain.instantiate("notes", "Notes", {}, {}).needs is None
    there = followed({"op": "put", "kind": "workload", "id": w.id, "data": doc})
    assert Workload.model_validate(there["data"]).needs == w.needs


def test_a_stored_definition_with_a_key_of_a_newer_version_is_still_read():
    w = engine()
    w.definition["a_field_of_tomorrow"] = {"x": 1}
    assert redefine.stored(w) is not None
    doc = w.model_dump(mode="json")
    doc["needs"]["parts"][0]["requires"]["something_new"] = 1
    assert Workload.model_validate(doc).needs is not None


def test_an_adapter_with_requirements_waits_until_every_node_knows_them():
    def rt(*features):
        nodes = [Node(id="b", name="node-b", address="10.0.0.2", features=list(features))]
        return SimpleNamespace(demo=False, fleet=lambda: SimpleNamespace(nodes=lambda: nodes))

    def put(doc):
        return {"op": "put", "kind": "adapter", "id": doc["id"], "data": doc}

    needs = adapter().model_dump(mode="json")
    holdback.hold_back(rt(requirements.FEATURE), put(needs))
    holdback.hold_back(rt(), put(adapter(NOTES).model_dump(mode="json")))
    with pytest.raises(RuntimeError, match="node-b"):
        holdback.hold_back(rt(), put(needs))
    for part in (
        {"prefers": {"labels": {"zone": "a"}}},
        {"devices": [{"kind": "gpu", "vendor": ["amd"]}]},
        {"services": [{"name": "web", "requires": {"storage_gb": 2}}]},
    ):
        with pytest.raises(RuntimeError, match="node-b"):
            holdback.hold_back(rt(), put({**adapter(NOTES).model_dump(mode="json"), **part}))


def test_a_models_draft_may_narrow_but_not_pin():
    text = yaml.safe_load(NOTES)
    text["network"] = {"egress": "allowlist", "egress_hosts": ["files.example-software.org"]}
    text["requires"] = {
        "labels": {"site": "x"},
        "cpu_features": ["avx2"],
        "reach": {"internet": ["files.example-software.org", "elsewhere.org"]},
    }
    text["prefers"] = {"with": [{"slot": "ai-model"}], "cpu_features": ["avx512f"]}
    text["services"][0]["requires"] = {"labels": {"site": "x"}, "storage_gb": 3}
    text["services"][0]["prefers"] = {"apart_from": [{"slot": "ai-model"}], "labels": {"a": "b"}}
    reply = f"```yaml\n{yaml.safe_dump(text)}```"
    found = draft.check(reply, "docker.io/library/nginx", set(), "notes", None).adapter
    assert found is not None
    assert not found.requires.labels and not found.prefers.together
    assert found.requires.cpu_features == ["avx2"] and found.prefers.cpu_features == ["avx512f"]
    assert found.requires.reach.internet == ["files.example-software.org"]
    part = found.services[0]
    assert not part.requires.labels and not part.prefers.apart_from and not part.prefers.labels
    assert part.requires.storage_gb == 3
    person = draft.check(yaml.safe_dump(text), "", set(), "notes", None, by_person=True).adapter
    assert person is not None and person.requires.labels == {"site": "x"}
    text["requires"] = {"storage_gb": 100000}
    assert draft.check(f"```yaml\n{yaml.safe_dump(text)}```", "", set(), "n", None).problems


# -- the checks -------------------------------------------------------------------------


def test_a_host_that_meets_everything_takes_it():
    found = judged(engine(), host())
    assert found.fits, found.reasons
    assert {c["kind"] for c in found.checks if c["outcome"] == "met"} >= {
        "cpu_features", "storage", "podman", "kernel", "reach"
    }  # fmt: skip


CASES = [
    ("cpu_features", host(fact=facts(cpu_features=["avx"])), "unmet", "engine: ", "avx2"),
    ("cpu_features", host(fact=facts(cpu_features=None)), "unknown", "engine: ", "read"),
    ("storage", host(fact=facts(storage_free_gb=12)), "unmet", "", "12 GB"),
    ("storage", host(fact=facts(storage_free_gb=None)), "unknown", "", "read"),
    ("podman", host(fact=facts(podman="4.4.1")), "unmet", "", "4.4.1"),
    ("podman", host(fact=facts(podman=None)), "unknown", "", "read"),
    ("kernel", host(version="5.15.0-1"), "unmet", "", "5.15.0-1"),
    ("kernel", host(version=""), "unknown", "", "read"),
    ("reach", host(fact=facts(reach={"huggingface.co": False})), "unmet", "", "huggingface.co"),
    ("reach", host(fact=facts(reach=None)), "unknown", "", "huggingface.co"),
    ("devices", host(devices=[]), "unmet", "engine: ", "gpu"),
    ("devices", host(devices=[gpu("10de")]), "unmet", "engine: ", "AMD"),
    ("devices", host(devices=[gpu(None)]), "unknown", "engine: ", "maker"),
    ("cpu_features", host(fact=None), "unknown", "engine: ", "update OpsTend on gpu-host"),
]


@pytest.mark.parametrize(("kind", "where", "outcome", "part", "said"), CASES)
def test_every_unmet_or_unknown_requirement_keeps_the_host_out_and_says_why(
    kind, where, outcome, part, said
):
    found = judged(engine(), where)
    assert not found.fits
    check = next(c for c in found.checks if c["kind"] == kind and c["outcome"] != "met")
    assert check["outcome"] == outcome
    text = str(check["text"])
    assert text.startswith(part) and said in text, text
    assert text in [str(r) for r in found.reasons]
    for lang in i18n.languages():
        if lang != "en":
            assert i18n.localize(check["text"], lang) != text, (lang, text)


def test_a_requirement_that_is_met_is_not_worded_as_lacking():
    """The API and the AI tools hand on every check, also the met ones."""
    w = adapter(ENGINE + "").instantiate("engine", "Engine", {}, {})
    w.needs.parts[0].requires.labels = {"tier": "test"}
    found = judged(w, host(fact=facts(labels={"tier": "test"})))
    assert found.fits, found.reasons
    met = {c["kind"]: c["text"] for c in found.checks if c["outcome"] == "met"}
    assert str(met["reach"]) == "it reaches huggingface.co"
    assert str(met["cpu_features"]) == "engine: its processor has avx2"
    assert str(met["storage"]) == "engine: 500 GB free for containers, 40 GB needed"
    assert str(met["labels"]) == "its node has the label tier=test"
    for lang in i18n.languages():
        if lang != "en":
            for kind in ("reach", "cpu_features", "storage", "labels"):
                assert i18n.localize(met[kind], lang) != str(met[kind]), (lang, kind)


def test_a_host_without_podman_is_offered_and_told_what_it_will_need():
    """Podman is installed with the first application of a host, so a host that has none
    yet must not be left out: no application with a Podman version could ever be the first."""
    found = judged(engine(), host(fact=facts(podman="")))
    assert found.fits, found.reasons
    check = next(c for c in found.checks if c["kind"] == "podman")
    assert check["outcome"] == "advice" and "not installed" in str(check["text"])
    assert "4.9" in str(check["text"])
    for lang in i18n.languages():
        if lang != "en":
            assert i18n.localize(check["text"], lang) != str(check["text"]), lang


@pytest.mark.parametrize("arch", sorted(set(ARCH_ALIASES.values())))
def test_architectures_are_named_as_hosts_report_them(arch):
    w = adapter(NOTES + f"requires: {{arch: ['{arch}']}}").instantiate("n", "N", {}, {})
    assert judged(w, host(arch=arch)).fits


def test_a_sealed_sandbox_asks_for_no_way_to_the_internet():
    """A sandbox has no internet, and the names of an adapter that is not approved are not
    probed: asking would keep every own adapter with `reach` out of its own sandbox."""
    sandbox = sandbox_from(engine())
    unread = host(fact=facts(reach=None))
    assert judged(sandbox, unread).fits, judged(sandbox, unread).reasons
    assert requirements.reach_names([], [sandbox]) == []
    assert not judged(promote(sandbox), unread).fits  # in production it is asked again


def test_labels_are_those_of_the_node():
    w = adapter(NOTES + "requires: {labels: {gpu: 'yes'}}").instantiate("n", "N", {}, {})
    assert judged(w, host(fact=facts(labels={"gpu": "yes"}))).fits
    assert not judged(w, host(fact=facts(labels={"gpu": "no"}))).fits
    unknown = judged(w, host(fact=facts(labels=None)))
    assert [c["outcome"] for c in unknown.checks if c["kind"] == "labels"] == ["unknown"]


def test_arm_and_amd_hosts_by_part():
    w = adapter(NOTES.replace("memory_mb: 64", "memory_mb: 64, requires: {arch: [arm64]}"))
    w = w.instantiate("n", "N", {}, {})
    assert judged(w, host(arch="arm64")).fits
    assert "web: " in str(judged(w, host()).reasons[0])


def test_device_memory_is_advice_until_it_can_be_read():
    w = adapter(NOTES + "devices: [{kind: gpu, memory_mb: 24000, vendor: [amd]}]").instantiate(
        "n", "N", {}, {}
    )
    found = judged(w, host())
    assert found.fits
    assert any(c["outcome"] == "advice" and "24000" in str(c["text"]) for c in found.checks)


def test_parts_of_one_application_share_a_card():
    text = yaml.safe_load(NOTES)
    ask = {"devices": [{"kind": "gpu"}]}
    text["services"] = [
        {**text["services"][0], "name": n, "requires": ask} for n in ("web", "worker")
    ]
    w = Adapter.model_validate(text).instantiate("n", "N", {}, {})
    assert judged(w, host()).fits


def test_a_device_goes_only_to_the_part_that_asked_for_it():
    from opstend.workloads.plan import match_devices

    w = engine()
    devices, missing = match_devices(w.devices, [gpu()], w.id)
    assert not missing
    runs = {
        c.argv[c.argv.index("--name") + 1]: c.argv
        for c in podman_plan(w, "10.0.0.5", devices)
        if c.argv[:2] == ["podman", "run"] and "--name" in c.argv
    }
    assert any("/dev/dri/renderD128" in a for a in runs["engine-engine"])
    assert not any("/dev/dri/renderD128" in a for a in runs["engine-proxy"])


def test_without_requirements_nothing_is_asked_of_a_host():
    w = adapter(NOTES).instantiate("n", "N", {}, {})
    found = judged(w, host(fact=None, devices=[], version=""))
    assert found.fits and not [c for c in found.checks if c["outcome"] != "met"]


def test_a_further_requirement_never_makes_more_hosts_fit():
    hosts = [
        host("a"),
        host("b", fact=None, devices=[]),
        host("c", fact=facts(podman="4.4.0", labels={"gpu": "yes"}), arch="arm64"),
        host("d", fact=facts(cpu_features=[], storage_free_gb=1), version="5.4"),
    ]
    extra = [
        {"arch": ["amd64"]},
        {"cpu_features": ["avx2"]},
        {"storage_gb": 10},
        {"os": {"podman_min": "5"}},
        {"os": {"kernel_min": "6"}},
        {"reach": {"internet": ["huggingface.co"]}},
        {"labels": {"gpu": "yes"}},
        {"devices": [{"kind": "gpu"}]},
    ]
    base = yaml.safe_load(NOTES)

    def fitting(parts):
        merged = {}
        for p in parts:
            merged.update(p if "os" not in p else {"os": {**merged.get("os", {}), **p["os"]}})
        w = Adapter.model_validate({**base, "requires": merged}).instantiate("n", "N", {}, {})
        return {c.host_id for c in candidates(w, hosts, [], {}) if c.fits}

    for n in range(len(extra)):
        for some in itertools.combinations(extra, n):
            for one in extra:
                if one not in some:
                    assert fitting([*some, one]) <= fitting(some)


def test_preferences_change_the_order_and_never_exclude():
    apart = Adapter.model_validate(
        {
            **yaml.safe_load(NOTES),
            "id": "second",
            "prefers": {"apart_from": [{"adapter": "engine"}], "labels": {"fast": "yes"}},
        }
    ).instantiate("second", "Second", {}, {})
    running = engine().model_copy(update={"host_id": "linux:a", "state": "running"})
    big = host("a", mem=262144)
    small = host("b", mem=8192)
    ranked = candidates(apart, [big, small], [], {}, None, [running])
    assert [c.name for c in ranked] == ["b", "a"] and all(c.fits for c in ranked)
    labelled = host("a", mem=8192, fact=facts(labels={"fast": "yes"}))
    ranked = candidates(apart, [host("b", mem=262144), labelled], [], {})
    assert [c.name for c in ranked] == ["a", "b"] and all(c.fits for c in ranked)


# -- where it is asked ------------------------------------------------------------------


def test_a_preview_says_why_no_host_takes_it():
    found = manager.preview(engine(), adapter(), [host("small", devices=[])], [])
    assert found["host"] is None
    assert "small: " in str(found["problems"][0]) and "engine: " in str(found["problems"][0])
    assert found["candidates"][0]["checks"]


def test_a_changed_fact_of_the_chosen_host_makes_an_approval_stale():
    from opstend.actions import FACTS
    from opstend.core.store import Store

    store = Store()
    w = engine()
    store.put("workload", w.id, w.model_dump(mode="json"))
    here = host()
    store.put("host", here.id, here.model_dump(mode="json"))
    ask = {"workload": w.id, "host": here.id}
    before = FACTS["workload.deploy"](ask, store)
    here.facts.storage_free_gb = 480  # still enough
    store.put("host", here.id, here.model_dump(mode="json"))
    assert FACTS["workload.deploy"](ask, store) == before
    here.facts.podman = "4.0.0"
    store.put("host", here.id, here.model_dump(mode="json"))
    assert FACTS["workload.deploy"](ask, store) != before


class Real:
    """The host as it answers now, whatever the inventory last said."""

    def __init__(self, cpuinfo="flags : avx avx2 fma\n", podman="podman version 5.4.2"):
        self.cpuinfo, self.podman, self.calls = cpuinfo, podman, []

    async def run(self, argv, check=True, **kw):
        self.calls.append(argv)
        out = {
            ("cat", "/proc/cpuinfo"): self.cpuinfo,
            ("podman", "--version"): self.podman,
            ("uname", "-r"): "6.12.4",
            ("df",): "F 1K-blocks Used A U M\n/dev/a 209715200 10485760 1 5% /var/lib\n",
            ("udevadm", "info", "--export-db"): (
                "P: /d/0000:03:00.0\nE: DEVPATH=/d/0000:03:00.0\nE: PCI_ID=1002:73BF\n\n"
                "E: DEVNAME=/dev/dri/renderD128\nE: DEVPATH=/d/0000:03:00.0/drm/renderD128\n"
                "E: SUBSYSTEM=drm\n"
            ),
        }.get(tuple(argv), "")
        return Result(argv, 0, out, "")


class Bare(Real):
    """A host without Podman until `opstend prepare-containers` installs the distribution's.
    It takes only what the host's agent would run."""

    def __init__(self, installs="podman version 5.4.2"):
        super().__init__(podman="")
        self.installs = installs

    async def run(self, argv, check=True, **kw):
        if argv[0] == OPSTEND:
            agent_check(argv)
            assert argv == [OPSTEND, "prepare-containers"]
            self.calls.append(argv)
            self.podman = self.installs
            return Result(argv, 0, "", "")
        return await super().run(argv, check, **kw)


async def test_podman_is_installed_before_its_version_is_judged():
    runner = Bare()
    await requirements.verify(engine(), host(fact=facts(podman="")), runner)
    assert [OPSTEND, "prepare-containers"] in runner.calls
    with pytest.raises(RuntimeError, match=r"4\.3\.1"):
        await requirements.verify(engine(), host(), Bare("podman version 4.3.1"))
    with pytest.raises(RuntimeError, match="not installed"):
        await requirements.verify(engine(), host(), Bare(""))
    # Something else is missing: nothing is installed for an application that is refused.
    lacking = Bare()
    lacking.cpuinfo = "flags : avx\n"
    with pytest.raises(RuntimeError, match="avx2"):
        await requirements.verify(engine(), host(), lacking)
    assert [OPSTEND, "prepare-containers"] not in lacking.calls


async def test_a_card_without_its_file_does_not_count_when_the_host_is_asked():
    class NoCard(Real):
        async def run(self, argv, check=True, **kw):
            if argv == DEVICE_NODES:
                return Result(argv, 0, "/dev/null\n", "")
            return await super().run(argv, check, **kw)

    with pytest.raises(RuntimeError, match="gpu"):
        await requirements.verify(engine(), host(), NoCard())


async def test_the_host_itself_is_asked_before_the_first_command():
    await requirements.verify(engine(), host(), Real())
    for runner, said in (
        (Real(cpuinfo="flags : avx\n"), "avx2"),
        (Real(podman="podman version 4.3.0"), "4.3.0"),
    ):
        with pytest.raises(RuntimeError, match=said):
            await requirements.verify(engine(), host(), runner)
        assert all(
            c[0] in ("cat", "podman", "uname", "df", "udevadm", "find") for c in runner.calls
        )
        assert ["podman", "--version"] in runner.calls
    quiet = Real()
    await requirements.verify(adapter(NOTES).instantiate("n", "N", {}, {}), host(), quiet)
    assert not quiet.calls  # nothing is required: nothing is asked


# -- adapter updates ---------------------------------------------------------------------


def _newer(change) -> Adapter:
    text = yaml.safe_load(ENGINE)
    text["version"] = "1.1.0"
    change(text)
    return Adapter.model_validate(text)


def test_an_update_brings_the_new_requirements_and_devices():
    w = engine()
    new = _newer(
        lambda t: t["services"][1]["requires"].update(
            cpu_features=["avx2", "avx512f"],
            devices=[{"kind": "gpu", "vendor": ["amd"], "api": "vulkan"}],
        )
    )
    target, _ = redefine.rebuilt(w, new, redefine.stored(w), digests=DIGESTS)
    assert {p.part: p.requires.cpu_features for p in target.needs.parts}["engine"] == [
        "avx2", "avx512f"
    ]  # fmt: skip
    assert [(d.vendor, d.service) for d in target.devices] == [(["amd"], "engine")]
    # A person's own choice of devices stays.
    mine = w.model_copy(deep=True)
    mine.devices = []
    target, _ = redefine.rebuilt(mine, new, redefine.stored(mine), digests=DIGESTS)
    assert target.devices == []


DIGESTS = {"docker.io/library/nginx:1.27-alpine": "sha256:" + "a" * 64}


def test_an_update_the_host_cannot_take_says_so_and_names_where_it_can_go():
    here, there = host("old"), host("new", fact=facts(cpu_features=["avx2", "avx512f"]))
    w = engine().model_copy(update={"host_id": here.id, "state": "running", "has_data": True})
    new = _newer(lambda t: t["services"][1]["requires"].update(cpu_features=["avx512f"]))
    offered = redefine.offer(w, new, DIGESTS, hosts=[here, there], others=[])
    assert "old" in str(offered.blocked) and "new" in str(offered.blocked)
    assert "avx512f" in str(offered.blocked)
    moved = w.model_copy(update={"host_id": there.id})
    assert not redefine.offer(moved, new, DIGESTS, hosts=[here, there], others=[]).blocked
    # What already lies there is not asked for again.
    full = host("old", fact=facts(storage_free_gb=1))
    same = _newer(lambda t: None)
    assert not redefine.offer(w, same, DIGESTS, hosts=[full], others=[]).blocked


# -- whether a host reaches what is needed -----------------------------------------------


def test_the_probe_takes_names_and_nothing_else():
    from opstend import reach

    assert reach.Request.model_validate({"hosts": ["huggingface.co"]}).hosts
    for bad in (
        ["10.0.0.1"], ["localhost"], ["a.b; rm -rf /"], ["*.hf.co"], ["http://a.org"],
        ["a.org:22"], [f"n{i}.example.org" for i in range(65)],
    ):  # fmt: skip
        with pytest.raises(ValidationError):
            reach.Request.model_validate({"hosts": bad})
    with pytest.raises(ValidationError):
        reach.Request.model_validate({"hosts": ["a.org"], "port": 22})


def test_the_probe_never_connects_into_the_machine_itself(monkeypatch):
    from opstend import reach

    tried = []

    class Open:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def connect(address, timeout):
        tried.append(address)
        return Open()

    answers = {
        "good.example.org": "93.184.215.14",
        "self.example.org": "127.0.0.1",
        "metadata.example.org": "169.254.169.254",
    }
    monkeypatch.setattr(
        reach.socket,
        "getaddrinfo",
        lambda name, port, **kw: [(2, 1, 6, "", (answers[name], port))],
    )
    monkeypatch.setattr(reach.socket, "create_connection", connect)
    assert reach.probe(list(answers)) == {
        "good.example.org": True,
        "self.example.org": False,
        "metadata.example.org": False,
    }
    assert tried == [("93.184.215.14", 443)]


def test_the_agent_runs_the_probe_only_as_it_is():
    from opstend.agent import check as agent_check
    from opstend.workloads.plan import OPSTEND

    agent_check([OPSTEND, "reach-probe"])
    for argv in ([OPSTEND, "reach-probe", "a.org"], [OPSTEND, "reach-probe", "--port=22"]):
        with pytest.raises(PermissionError):
            agent_check(argv)


async def test_the_inventory_asks_for_the_names_that_are_needed():
    import json

    from opstend.adapters.linux import Linux

    asked = []

    class Machine:
        async def run(self, argv, check=True, input_data=None, **kw):
            if argv[-1] == "reach-probe":
                names = json.loads(input_data)["hosts"]
                asked.append(names)
                return Result(argv, 0, json.dumps({n: n == "a.example.org" for n in names}), "")
            return Result(argv, 1, "", "")

    box = Linux("linux:box", "10.0.0.5", Machine())  # type: ignore[arg-type]
    clock = [1000.0]
    box.clock = lambda: clock[0]
    assert await box.reaches() is None and not asked  # nobody needs anything
    box.reach_names = ["a.example.org", "b.example.org"]
    assert await box.reaches() == {"a.example.org": True, "b.example.org": False}
    clock[0] += 60
    await box.reaches()
    assert len(asked) == 1  # kept for a while
    box.reach_names = [*box.reach_names, "c.example.org"]
    await box.reaches()
    assert asked[-1] == ["c.example.org"]  # a new name at once
    clock[0] += 3600
    await box.reaches()
    assert asked[-1] == box.reach_names
    box.forget_reach()
    await box.reaches()
    assert len(asked) == 4


def test_names_that_are_needed():
    found = requirements.reach_names([adapter()], [])
    assert found == ["huggingface.co"]
    assert requirements.reach_names([], [engine()]) == ["huggingface.co"]
    default = adapter(
        NOTES + "network: {egress: allowlist, egress_hosts: [a.example.org]}\n"
        "requires: {reach: {}}\n"
    )
    assert requirements.reach_names([default], []) == ["a.example.org"]


def test_the_devices_a_person_approves_keep_what_the_adapter_says_of_them():
    """The app sends the kinds a person ticked: maker, interface and part come along."""
    ask = {"adapter": "engine", "id": "engine", "name": "Engine", "environment": "production"}
    built = manager.build(
        manager.InstallRequest(**ask, devices=[{"kind": "gpu", "reason": "x"}]), adapter(), {}
    )
    assert [(d.vendor, d.api, d.service) for d in built.devices] == [
        (["amd", "intel"], "vulkan", "engine")
    ]
    # Unticked stays unticked; a kind the adapter does not name is the person's own.
    assert manager.build(manager.InstallRequest(**ask, devices=[]), adapter(), {}).devices == []
    built = manager.build(
        manager.InstallRequest(**ask, devices=[{"kind": "usb", "selector": "10c4:ea60"}]),
        adapter(),
        {},
    )
    assert [(d.kind, d.selector, d.service) for d in built.devices] == [("usb", "10c4:ea60", None)]


async def test_a_person_can_ask_for_a_machine_to_be_read_now(monkeypatch):
    from opstend.cluster.consensus import Role
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True)
    collected = []

    async def write(command):
        followed(command)
        rt.store.set_meta(command["key"], command["value"])

    async def own():
        collected.append("own")

    async def far():
        collected.append("far")

    forgot = []
    box = SimpleNamespace(forget_reach=lambda: forgot.append(1))
    monkeypatch.setattr(rt, "write", write)
    monkeypatch.setattr(rt, "_collect_own", own)
    monkeypatch.setattr(rt, "_collect", far)
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:me"])
    monkeypatch.setattr(rt.integrations, "linux", {"linux:me": box, "linux:far": box})
    monkeypatch.setattr(rt.integrations, "local", {"linux:me"})
    monkeypatch.setattr(rt.raft, "role", Role.LEADER)
    await rt._read_when_asked()
    assert not collected
    await rt.ask_to_read("linux:me")
    await rt._read_when_asked()
    await rt._read_when_asked()
    assert collected == ["own"] and forgot == [1]  # once
    await rt.ask_to_read("linux:far")
    await rt._read_when_asked()
    assert collected == ["own", "far"]


def test_a_held_back_adapter_is_refused_in_words_not_as_a_fault(monkeypatch):
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    monkeypatch.setattr(holdback, "old_nodes", lambda rt, feature: ["alt"])
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt), raise_server_exceptions=False) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        text = NOTES.replace("id: notes", "id: my-notes") + (
            "requires: {os: {podman_min: '4.9'}}\n"
            "tests: [{name: Answers, service: web, port: 80, path: /, expect_status: [200]}]\n"
        )
        r = c.post("/api/catalog/import", json={"adapter_yaml": text})
    assert r.status_code == 409, r.text
    assert "alt" in r.json()["detail"]


def test_a_sandbox_keeps_the_address_a_person_gave_it():
    """The way past a port that the installed application already holds on the host: the
    refusal asks for a fixed address, so the sandbox must run on it."""
    ask = {"adapter": "engine", "id": "engine-new", "name": "Engine", "host": "linux:a"}
    built = manager.build(
        manager.InstallRequest(**ask, environment="sandbox", address="10.10.1.240/16"),
        adapter(),
        {},
    )
    assert built.environment == "sandbox"
    assert built.address == "10.10.1.240/16"
    # Without one it has none, and a copy of an application never takes its address.
    assert manager.build(manager.InstallRequest(**ask), adapter(), {}).address is None
    running = engine()
    running.address = "10.10.1.50/16"
    assert sandbox_from(running).address is None
