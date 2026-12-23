"""An image of your own for the public entry: what is accepted, and every refusal.

OpsTend's image is only the default. The contract an own image must keep is checked
before anything changes (see opstend.entry.image and docs/reference/interfaces.md).
"""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.agent import check as allowed_by_the_agent
from opstend.api.workloads import TEMPLATE
from opstend.builder import draft
from opstend.entry import caddy, image, service
from opstend.workloads import closeoff, updates
from opstend.workloads.plan import service_args
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry

OWN = "registry.example.org/ops/caddy@sha256:" + "ab" * 32
ADAPTER = CATALOG["caddy"]


class Host:
    """The entry's host as the check sees it: what `podman` answers there."""

    def __init__(self, **answers):
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.answers = {"pull": (0, "", ""), "version": (0, "v2.11.9 h1:abc=\n", ""),
                        "validate": (0, "", "Valid configuration\n"), **answers}  # fmt: skip

    async def run(self, argv, input_data=None, check=True, timeout=None, **_):
        allowed_by_the_agent(list(argv))  # what the agent would refuse fails here
        self.calls.append((list(argv), input_data))
        step = "pull" if argv[1] == "pull" else argv[-1] if argv[-1] == "version" else "validate"
        code, out, err = self.answers[step]
        return Result(list(argv), code, out, err)

    def steps(self) -> list[str]:
        return ["pull" if a[1] == "pull" else a[a.index(OWN) + 2] for a, _ in self.calls]


def the_entry(**settings):
    return service.candidate(CATALOG, "entry", EDGE, settings, OWN)


CONFIG = caddy.config([caddy.Route("media.example.org", "192.168.1.21:80")],
                      caddy.Options(acme_roots=True))  # fmt: skip


# --- its name -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    [OWN, "ghcr.io/me/caddy:2.11.9@sha256:" + "0" * 64, "localhost:5000/caddy@sha256:" + "f" * 64],
)
def test_an_image_named_by_its_digest_is_taken(reference):
    assert image.problem(reference) is None


@pytest.mark.parametrize(
    "reference, word",
    [
        ("registry.example.org/ops/caddy:2.11.9", "digest"),
        ("registry.example.org/ops/caddy:latest", "digest"),
        ("caddy@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org/ops/caddy@sha256:abc", "full image name"),
        ("registry.example.org/ops/caddy@sha256:" + "AB" * 32, "full image name"),
        ("registry.example.org/ops/caddy --privileged@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org//caddy@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org/Ops/caddy@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org/ops/caddy-@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org/ops/caddy:@sha256:" + "ab" * 32, "full image name"),
        ("registry.example.org/" + "a/" * 200 + "caddy@sha256:" + "ab" * 32, "full image name"),
        ("", "digest"),
    ],
)
def test_an_image_that_is_not_named_by_a_digest_is_refused_with_the_reason(reference, word):
    assert word in (image.problem(reference) or "")


def test_the_version_is_what_caddy_prints_first():
    assert image.version_of("v2.11.9 h1:Zx0=\n") == (2, 11, 9)
    assert image.version_of("v2.10.0-beta.1 h1:Zx0=") == (2, 10, 0)
    assert image.version_of("2.9.1") == (2, 9, 1)
    assert image.version_of("Caddy 0.11.5 (unofficial)") is None
    assert image.version_of("") is None
    assert image.default_version(ADAPTER) == "2.11.9"


# --- the check runs sealed in like the entry itself --------------------------------------------


def test_a_check_runs_with_the_seal_of_the_entry_and_without_a_network():
    w = the_entry()
    real = service_args(w, w.services[0], "0.0.0.0", [], False)
    seal = [o for o in real if o.startswith(("--cap-", "--security-opt", "--userns", "--read-only",
                                             "--sysctl", "--tmpfs", "--memory", "--pids-limit"))]  # fmt: skip
    assert "--read-only" in seal and "--cap-drop=ALL" in seal and "--userns=auto" in seal
    for stdin, command in ((False, ["caddy", "version"]),
                           (True, ["caddy", "validate", "--config", "-"])):  # fmt: skip
        argv = image.sealed_argv(w, OWN, command, stdin=stdin)
        assert argv[:3] == ["podman", "run", "--rm"] and ("-i" in argv) == stdin
        assert argv[argv.index("--network") + 1] == "none"
        assert "--timeout=60" in argv, "an image that ignores the command is stopped"
        assert all(option in argv for option in seal), "every option that seals the entry in"
        assert argv[-len(command) - 1 :] == [OWN, *command]
        # Nothing of the running entry: not its name, ports, volumes or files.
        assert not {"--name", "--publish", "--volume", "--secret", "--detach"} & set(argv)
        # Where the entry has its volumes, the check has empty folders that vanish.
        for path in ("/data", "/config", "/var/log/caddy"):
            assert f"--tmpfs={path}:rw,size=16m" in argv
        allowed_by_the_agent(argv)


def test_the_configuration_is_checked_without_the_one_file_only_the_entry_has():
    assert "trusted_roots_pem_files" in json.dumps(CONFIG)
    checked = image.for_check(CONFIG)
    assert "trusted_roots_pem_files" not in json.dumps(checked)
    assert "trusted_roots_pem_files" in json.dumps(CONFIG), "the original is left alone"
    del CONFIG_COPY["apps"]["tls"]["automation"]["policies"][0]["issuers"][0][
        "trusted_roots_pem_files"
    ]
    assert checked == CONFIG_COPY, "nothing else differs"


CONFIG_COPY = json.loads(json.dumps(CONFIG))


# --- accepted, and each refusal ---------------------------------------------------------------


async def test_an_own_image_with_caddy_2_that_takes_the_configuration_is_accepted():
    host = Host(version=(0, "v2.10.2 h1:abc=\n", ""))
    assert await image.check(host, the_entry(), OWN, CONFIG, ADAPTER) == "2.10.2"
    assert host.steps() == ["pull", "version", "validate"]
    assert host.calls[0][0] == ["podman", "pull", "-q", OWN]
    sent = json.loads(host.calls[2][1])
    assert sent == image.for_check(CONFIG), "the configuration OpsTend writes"
    assert sent["admin"] == {"listen": "unix//tmp/caddy-admin.sock"}


async def test_an_image_without_a_digest_is_refused_before_anything_runs():
    host = Host()
    with pytest.raises(image.Refused, match="digest"):
        await image.check(host, the_entry(), "registry.example.org/ops/caddy:2", CONFIG, ADAPTER)
    assert host.calls == []


async def test_an_image_the_host_cannot_fetch_is_refused():
    host = Host(pull=(125, "", "Error: initializing source: reading manifest: manifest unknown\n"))
    with pytest.raises(image.Refused, match=r"could not fetch this image.*manifest unknown"):
        await image.check(host, the_entry(), OWN, CONFIG, ADAPTER)
    assert host.steps() == ["pull"]


@pytest.mark.parametrize(
    "answer",
    [
        (127, "", "Error: crun: executable file `caddy` not found in $PATH: No such file\n"),
        (0, "nginx version: nginx/1.27.0\n", ""),  # an entry point that ignores the command
        (1, "", "Error: mkdir /root/.cache: read-only file system\n"),
    ],
)
async def test_an_image_that_does_not_answer_caddy_version_is_refused(answer):
    host = Host(version=answer)
    with pytest.raises(image.Refused, match="does not answer the command caddy version"):
        await image.check(host, the_entry(), OWN, CONFIG, ADAPTER)
    assert host.steps() == ["pull", "version"], "the configuration is not even tried"


async def test_an_image_that_never_comes_back_counts_as_one_that_did_not_answer():
    class Hangs(Host):
        async def run(self, argv, **kw):
            if argv[-1] == "version":
                self.calls.append((list(argv), None))
                raise TimeoutError
            return await super().run(argv, **kw)

    host = Hangs()
    with pytest.raises(image.Refused, match="does not answer the command caddy version"):
        await image.check(host, the_entry(), OWN, CONFIG, ADAPTER)
    assert host.steps() == ["pull", "version"]


@pytest.mark.parametrize("found", ["v1.0.5 h1:x=", "v3.0.0 h1:x="])
async def test_another_major_version_of_caddy_is_refused(found):
    host = Host(version=(0, found + "\n", ""))
    with pytest.raises(image.Refused) as refused:
        await image.check(host, the_entry(), OWN, CONFIG, ADAPTER)
    assert f"contains Caddy {found[1:6]}" in str(refused.value)
    assert "for Caddy 2" in str(refused.value)
    assert host.steps() == ["pull", "version"]


async def test_an_image_whose_caddy_refuses_the_configuration_is_refused_with_caddys_reason():
    host = Host(
        validate=(1, "", 'Error: loading http app module: unknown field "strict_sni_host"\n')
    )
    with pytest.raises(image.Refused) as refused:
        await image.check(host, the_entry(), OWN, CONFIG, ADAPTER)
    assert "refuses the configuration OpsTend writes" in str(refused.value)
    assert 'unknown field "strict_sni_host"' in str(refused.value)


# --- through the entry's own service ----------------------------------------------------------


class Checked(World):
    """A world whose hosts also answer the checks of an image."""

    def __init__(self, *workloads, host: Host | None = None):
        super().__init__(*workloads)
        self.checks = host or Host()
        answers = self.hosts.run

        async def run(argv, **kw):
            if argv[:2] in (["podman", "pull"], ["podman", "run"]) and "--connect-to" not in argv:
                return await self.checks.run(argv, **kw)
            return await answers(argv, **kw)

        self.hosts.run = run  # type: ignore[method-assign]
        self.switched: list[tuple[str, str]] = []

        async def use_image(workload_id, reference):
            self.switched.append((workload_id, reference))
            doc = self.store.get("workload", workload_id)
            doc["services"][0]["image"] = reference
            self.store.put("workload", workload_id, doc)

        self.ctx.use_image = use_image


async def test_a_new_entry_is_checked_with_the_configuration_it_would_get():
    world = Checked(app("media", HOME))
    world.store.put("publication", "pub-media-example-org", {
        **world.new()["document"], "state": "live", "proxy_host": "", "target": "x:80",
        "service_id": "wl-media",
    })  # fmt: skip
    would_be = service.candidate(CATALOG, "entry", EDGE, {"acme_email": "ops@example.org"}, OWN)
    assert await service.check_image(world.ctx, would_be, OWN) == "2.11.9"
    sent = json.loads(world.checks.calls[-1][1])
    names = [r["match"][0]["host"][0] for r in sent["apps"]["http"]["servers"]["entry"]["routes"]
             if "match" in r]  # fmt: skip
    assert names == ["media.example.org"], "what it would serve, although it does not exist yet"
    assert world.store.get("workload", "entry") is None, "nothing was stored"


async def test_switching_an_entry_is_a_step_with_a_way_back():
    world = Checked(entry(), app("media", HOME))
    await world.publish()
    default = image.default(ADAPTER)
    p = {"workload": "entry", "image": OWN, "version": "2.11.9"}
    result = await service.run(world.ctx, "entry.image", p)
    assert result == {"before": default, "image": OWN} and world.switched == [("entry", OWN)]
    assert await service.verify(world.ctx, "entry.image", p, result)
    shown = service.overview(world.store, CATALOG)["entries"][0]
    assert shown["image"] == OWN and shown["own_image"] and shown["caddy_version"] == "2.11.9"
    # The way back is the image it ran before, on the same careful path.
    await service.undo(world.ctx, "entry.image", p, result)
    assert world.switched[-1] == ("entry", default)
    assert not service.overview(world.store, CATALOG)["entries"][0]["own_image"]
    # Empty means OpsTend's default; the same image again changes nothing.
    count = len(world.switched)
    back = await service.run(world.ctx, "entry.image", {"workload": "entry", "image": ""})
    assert back == {"before": default, "image": default} and len(world.switched) == count


async def test_the_step_itself_refuses_what_is_not_named_by_a_digest():
    world = Checked(entry(), app("media", HOME))
    for reference in ("registry.example.org/ops/caddy:2", "caddy@sha256:" + "ab" * 32):
        with pytest.raises(service.EntryError):
            await service.run(world.ctx, "entry.image", {"workload": "entry", "image": reference})
    with pytest.raises(service.EntryError, match="not a public entry"):
        await service.run(world.ctx, "entry.image", {"workload": "media", "image": OWN})
    assert world.switched == []


async def test_the_version_shown_is_the_one_caddy_in_the_container_reports():
    world = Checked(entry(), app("media", HOME))
    world.hosts.version = "2.10.2"
    await world.publish()
    assert service.versions(world.store) == {"entry": "2.10.2"}
    assert world.hosts.did("exec", "entry-server", "caddy", "version")
    # An entry that does not answer for a moment keeps what was known.
    world.hosts.refuse = "version"
    await service.note_versions(world.ctx, service.entries(world.store, CATALOG))
    assert service.versions(world.store) == {"entry": "2.10.2"}


async def test_opstend_offers_no_update_for_an_image_named_by_its_digest():
    class Registry:
        async def tags(self, reference):
            raise AssertionError("an image of your own is not looked up")

        digest = tags

    world = Checked(entry(), app("media", HOME))
    doc = world.store.get("workload", "entry")
    doc["services"][0]["image"] = OWN
    from opstend.workloads.models import Workload

    found = await updates.find(Workload.model_validate(doc), "minor", Registry(), world.hosts)
    assert found.items == [] and not found.error


# --- an adapter of one's own cannot be the entry; another proxy reads the list ---------------------


def test_an_adapter_of_your_own_cannot_be_the_public_entry():
    text = TEMPLATE.read_text() + "\nprovides: [public-entry]\n"
    found = draft.check(text, text, set(), "my-proxy", None, by_person=True)
    assert any("cannot be the public entry" in str(p) for p in found.problems), found.problems
    assert any("image of your own" in str(p) for p in found.problems)


def test_only_opstends_own_adapter_fills_the_slot_and_listens_on_every_address():
    other = ADAPTER.model_copy(update={"id": "my-proxy", "status": "approved"})
    w = other.instantiate("mine", "Mine", {}, {})
    assert not w.listen_all, "an adapter that is not OpsTend's never binds every address"
    world = World(entry(), app("media", HOME))
    doc = {**entry("mine", HOME), "adapter": "my-proxy"}
    world.store.put("workload", "mine", doc)
    found = service.entries(world.store, {**CATALOG, "my-proxy": other})
    assert [e.id for e in found] == ["entry"]


async def test_a_proxy_of_your_own_reads_where_each_name_leads_as_things_are_now():
    world = World(app("media", HOME), app("notes", HOME, "lan"))
    world.store.set_meta(service.PROVIDER, "external")
    await world.publish()
    await world.publish(workload_id="notes", hostname="notes.example.org",
                        access=["192.168.1.0/24"], max_upload_mb=50)  # fmt: skip
    listed = service.external_routes(world.store, CATALOG)
    assert listed == [
        {"hostname": "media.example.org", "upstream": "192.168.1.21:80", "scheme": "http",
         "application": "media", "access": [], "max_upload_mb": 1024,
         "blocked_paths": []},
        {"hostname": "notes.example.org", "upstream": "192.168.1.21:80", "scheme": "http",
         "application": "notes", "access": ["192.168.1.0/24"], "max_upload_mb": 50,
         "blocked_paths": []},
    ]  # fmt: skip
    # The application moved: the list follows, without anybody publishing again.
    doc = world.store.get("workload", "media")
    world.store.put("workload", "media", {**doc, "host_id": EDGE})
    assert service.external_routes(world.store, CATALOG)[0]["upstream"] == "192.168.1.20:80"
    # Withdrawn, or closed off: no longer in the list, so the proxy stops serving it.
    await service.run(world.ctx, "publication.withdraw", {"publication": "pub-media-example-org"})
    doc = world.store.get("workload", "notes")
    closeoff.close(doc)
    world.store.put("workload", "notes", doc)
    assert service.external_routes(world.store, CATALOG) == []
