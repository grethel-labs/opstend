import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from opstend.agent import check
from opstend.updates.selfupdate import (
    ANNOUNCE_SECONDS,
    Layout,
    UpdateError,
    announced,
    expected_hash,
    newer,
    parse_version,
    pick_release,
)


def rel(tag, prerelease=False, complete=True):
    v = tag.lstrip("v")
    names = [f"opstend-{v}-py3-none-any.whl", "SHA256SUMS"]
    if complete:
        names.append("SHA256SUMS.sigstore.json")
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "assets": [{"name": n, "browser_download_url": f"https://x/{n}"} for n in names],
    }


def test_versions():
    assert newer("0.3.0", "0.2.9") and not newer("0.2.0-rc.1", "0.2.0")
    assert parse_version("v1.2.3-rc.2") < parse_version("1.2.3")


def test_a_build_of_your_own_is_offered_the_next_release():
    """Build metadata ("+…") does not hide newer releases and does not count as newer."""
    from opstend.updates.releases import behind

    assert behind("0.37.5+mine.6", "0.38.0") and newer("0.38.0", "0.37.5+mine.6")
    assert not newer("0.38.0+mine", "0.38.0") and not newer("0.38.0", "0.38.0+mine")
    assert parse_version("1.2.3-rc.1+b5") < parse_version("1.2.3")


def test_release_needs_signature_and_respects_channel():
    releases = [rel("v0.4.0", complete=False), rel("v0.3.1"), rel("v0.5.0-rc.1", prerelease=True)]
    assert pick_release(releases).version == "0.3.1"
    assert pick_release(releases, "preview").version == "0.5.0-rc.1"


def test_expected_hash():
    digest = hashlib.sha256(b"x").hexdigest()
    sums = f"{digest}  opstend-0.3.1-py3-none-any.whl\n{'0' * 64}  install.sh\n"
    assert expected_hash(sums, "opstend-0.3.1-py3-none-any.whl") == digest
    with pytest.raises(UpdateError):
        expected_hash(sums, "other.whl")


def test_layout_switch_is_atomic_and_prunes(tmp_path: Path):
    layout = Layout(tmp_path)
    for v in ("0.1.0", "0.2.0", "0.3.0", "0.4.0"):
        (layout.releases / v).mkdir(parents=True)
    assert layout.switch("0.3.0") is None
    assert layout.switch("0.4.0") == "0.3.0"
    assert layout.active_version() == "0.4.0"
    layout.prune(keep=2)
    assert sorted(p.name for p in layout.releases.iterdir()) == ["0.3.0", "0.4.0"]


def test_builds_of_your_own_are_pruned_like_releases(tmp_path: Path):
    layout = Layout(tmp_path)
    for v in ("0.37.5", "0.37.5+mine.1", "0.37.5+mine.2", "0.38.0"):
        (layout.releases / v).mkdir(parents=True)
    layout.switch("0.38.0")
    layout.prune(keep=1)
    assert [p.name for p in layout.releases.iterdir()] == ["0.38.0"]


def test_the_command_is_found_by_sudo_on_every_distribution(tmp_path: Path):
    layout = Layout(tmp_path / "opt")
    debian = tmp_path / "debian"
    debian.write_text('Defaults\tsecure_path="/usr/local/sbin:/usr/local/bin:/usr/bin"\n')
    redhat = tmp_path / "redhat"
    redhat.write_text("Defaults    secure_path = /sbin:/bin:/usr/sbin:/usr/bin\n")
    for sudoers, where in ((debian, "local/bin"), (redhat, "sbin"), (tmp_path / "no", "local/bin")):
        bins = tmp_path / f"{sudoers.name}-root" / "usr"
        layout.link_command(sudoers, bins)
        layout.link_command(sudoers, bins)  # again: nothing changes
        assert (bins / where / "opstend").readlink() == layout.current / "bin" / "opstend"
    own = tmp_path / "own" / "usr" / "local/bin" / "opstend"
    own.parent.mkdir(parents=True)
    own.write_text("someone else's")
    layout.link_command(tmp_path / "no", tmp_path / "own" / "usr")
    assert own.read_text() == "someone else's", "a file that is not our link stays"


def test_agent_allows_only_plain_self_update():
    check(["/opt/opstend/current/bin/opstend", "self-update", "--version", "0.3.1"])
    for bad in (
        ["opstend", "serve"],
        ["opstend", "self-update", "--version", "1; rm -rf /"],
        ["opstend", "self-update", "--channel", "x"],
    ):
        with pytest.raises(PermissionError):
            check(bad)


def updater(tmp_path, healthy_after, monkeypatch, ran):
    from opstend.updates import selfupdate

    layout = Layout(tmp_path)
    for v in ("0.1.0", "0.2.0"):
        (layout.releases / v).mkdir(parents=True)
    layout.switch("0.1.0")
    up = selfupdate.SelfUpdater(layout, "0.1.0")
    monkeypatch.setattr(up, "stage", lambda rel: layout.releases / rel.version)
    monkeypatch.setattr(selfupdate, "restart_service", lambda name="opstend": ran.append(name))
    monkeypatch.setattr(selfupdate, "healthy", lambda url, version="": healthy_after == version)
    up.wait = lambda seconds: ran.append(f"waited {seconds}")
    return up, layout


def release(version):
    return pick_release([rel(f"v{version}")])


def test_an_update_restarts_the_agent_too_and_says_how_it_went(tmp_path, monkeypatch):
    from opstend.updates.selfupdate import read_result

    ran: list = []
    up, _ = updater(tmp_path, "0.2.0", monkeypatch, ran)
    assert up.apply(release("0.2.0"), "https://x") == "0.2.0"
    assert ran == [
        f"waited {ANNOUNCE_SECONDS}",
        "opstend",
        "opstend-agent",
    ], "announced first; the agent last: it may have started this"
    result = read_result(tmp_path)
    assert result["ok"] and result["version"] == "0.2.0"
    assert (tmp_path / "update-result.json").stat().st_mode & 0o777 == 0o644


def test_the_restart_is_announced_before_it_happens(tmp_path, monkeypatch):
    """The web app tells everyone signed in that OpsTend updates, and when."""
    from opstend.updates import selfupdate

    seen: list = []
    up, _ = updater(tmp_path, "0.2.0", monkeypatch, [])
    path = tmp_path / selfupdate.ANNOUNCED
    monkeypatch.setattr(
        up, "wait", lambda seconds: seen.append((announced(tmp_path), path.stat().st_mode))
    )
    up.apply(release("0.2.0"), "https://x")
    told, mode = seen[0]
    assert told["version"] == "0.2.0"
    at = datetime.fromisoformat(told["at"])
    assert timedelta(0) < at - datetime.now(UTC) <= timedelta(seconds=ANNOUNCE_SECONDS)
    assert mode & 0o777 == 0o644
    assert announced(tmp_path) is None, "gone once the update is done"


def test_an_old_or_broken_announcement_is_not_shown(tmp_path):
    from opstend.updates import selfupdate

    path = tmp_path / selfupdate.ANNOUNCED
    long_ago = datetime.now(UTC) - timedelta(minutes=10)
    path.write_text(json.dumps({"version": "0.2.0", "at": long_ago.isoformat()}))
    assert announced(tmp_path) is None
    for broken in ("{", "[]", '{"version": "0.2.0"}', '{"version": 3, "at": "x"}'):
        path.write_text(broken)
        assert announced(tmp_path) is None


def test_a_release_that_does_not_answer_is_taken_back_and_reported(tmp_path, monkeypatch):
    from opstend.updates.selfupdate import read_result

    ran: list = []
    up, layout = updater(tmp_path, "something else", monkeypatch, ran)
    with pytest.raises(UpdateError, match=r"returned to 0\.1\.0"):
        up.apply(release("0.2.0"), "https://x")
    assert layout.active_version() == "0.1.0"
    assert ran == [f"waited {ANNOUNCE_SECONDS}", "opstend", "opstend"]
    assert announced(tmp_path) is None
    assert read_result(tmp_path)["ok"] is False


def test_from_the_web_app_the_update_runs_apart_from_what_it_restarts(monkeypatch, tmp_path):
    from opstend.updates import selfupdate

    monkeypatch.setattr(selfupdate, "SYSTEMD", tmp_path)
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return type("R", (), {"returncode": 0, "stderr": ""})()

    assert selfupdate.start_in_background("0.2.0", run) == "update started"
    assert ran[-1][:4] == ["systemd-run", "--collect", "--quiet", "--unit=opstend-self-update"]
    assert ran[-1][-3:] == ["self-update", "--version", "0.2.0"], "without --background"
    check([selfupdate.COMMAND, "self-update", "--version", "0.2.0", "--background"])
    for bad in (["--background", "--channel"], ["--version", "0.2.0", "--health-url"]):
        with pytest.raises(PermissionError):
            check([selfupdate.COMMAND, "self-update", *bad])


def test_new_releases_are_offered_to_the_nodes_that_lag_behind():
    import json

    import httpx

    from opstend.core.models import Node
    from opstend.updates import releases

    def answer(request):
        return httpx.Response(200, json=[rel("v0.3.0"), rel("v0.4.0-rc.1", prerelease=True)])

    record = releases.look(client=httpx.Client(transport=httpx.MockTransport(answer)))
    assert record["latest"] == "0.3.0" and not record["error"]
    nodes = [Node(id=f"node-{v}", name=v, address="x", version=v) for v in ("0.2.0", "0.3.0", "")]
    offered = releases.offers(json.dumps(record), nodes)
    assert [(u.target, u.current, u.available) for u in offered] == [
        ("node-0.2.0", "0.2.0", "0.3.0")
    ]
    assert releases.offers(None, nodes) == []

    def broken(request):
        raise httpx.ConnectError("no network")

    failed = releases.look(client=httpx.Client(transport=httpx.MockTransport(broken)))
    assert failed["latest"] == "" and "ConnectError" in failed["error"]


def test_a_node_on_the_newest_release_but_an_older_python_is_offered_the_move():
    """A node updated while the leader still ran code that did not know about Python
    (the leader is the last to update) is left on its old interpreter. The next rollout
    must offer it the move, otherwise nothing ever does."""
    import json

    from opstend.core.models import Node
    from opstend.updates import releases, selfupdate

    note = json.dumps({"latest": "0.3.0"})

    def node(name, python, features=(selfupdate.RUNTIME_FEATURE,)):
        return Node(
            id=f"node-{name}",
            name=name,
            address="x",
            version="0.3.0",
            features=list(features),
            python=python,
        )

    old = {"version": "3.13.18", "own": True}
    nodes = [
        node("behind", old),
        node("current", {"version": selfupdate.PYTHON, "own": True}),
        node("distribution", {**old, "own": False}),  # its own Python: nothing to move
        node("unknown", None),  # reported by a leader that does not store it
        node("old-code", old, features=("self-update",)),  # cannot move itself
    ]
    offered = releases.offers(note, nodes)
    assert [(u.target, u.current, u.available) for u in offered] == [
        ("node-behind", "0.3.0", "0.3.0")
    ]
    assert selfupdate.PYTHON in offered[0].notes and "3.13.18" in offered[0].notes


async def test_the_update_step_waits_for_the_version_or_the_reason(monkeypatch):
    from opstend import actions
    from opstend.core.store import Store

    store = Store()
    node = {
        "id": "node-b",
        "name": "b",
        "version": "0.1.0",
        "state": "healthy",
        "features": ["self-update"],
    }
    store.put("node", "node-b", node)
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience = 0.001, 0.2
    params = {"node": "node-b", "version": "0.2.0"}
    reports: list = [{"version": "0.2.0"}]

    async def start(node_id, version):
        store.put("node", node_id, {**node, **reports.pop(0)})
        return {"code": 0}

    backend.node_update = start
    assert await backend.call("opstend.self_update", params) == {"updated": True}
    assert await backend.verify("opstend.self_update", params, {})
    assert await backend.call("opstend.self_update", params) == {"already": True}
    store.put("node", "node-b", node)
    reports.append(
        {
            "update_result": {
                "version": "0.2.0",
                "ok": False,
                "at": "2030",
                "message": "0.2.0 did not become healthy",
            }
        }
    )
    with pytest.raises(RuntimeError, match="did not become healthy"):
        await backend.call("opstend.self_update", params)
    store.put("node", "node-b", {**node, "features": ["fence"]})
    with pytest.raises(RuntimeError, match="too old"):
        await backend.call("opstend.self_update", params)
    store.put("node", "node-b", node)
    reports.append({})
    with pytest.raises(RuntimeError, match="in time"):
        await backend.call("opstend.self_update", params)


async def test_a_node_another_job_took_further_counts_as_updated():
    """Seen live: a rollout waited for 1.93.0 while the next one already had the node on
    1.101.0, and failed after its whole patience.
    """
    from opstend import actions
    from opstend.core.store import Store

    store = Store()
    node = {
        "id": "node-b",
        "name": "b",
        "version": "1.92.4",
        "state": "healthy",
        "features": ["self-update"],
    }
    store.put("node", "node-b", node)
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience = 0.001, 0.2
    params = {"node": "node-b", "version": "1.93.0"}
    asked: list[str] = []

    async def overtaken(node_id, version):
        asked.append(version)
        store.put("node", node_id, {**node, "version": "1.101.0"})
        return {"code": 0}

    backend.node_update = overtaken
    assert await backend.call("opstend.self_update", params) == {"updated": True}
    assert await backend.verify("opstend.self_update", params, {})
    # Run again by a new leader: the node is not asked for the older version.
    assert await backend.call("opstend.self_update", params) == {"already": True}
    assert asked == ["1.93.0"]
    # Older, not comparable, or another build of the same version: not there yet.
    for runs in ("1.92.4", "unknown", "", "1.93.0+mine.1"):
        store.put("node", "node-b", {**node, "version": runs})
        assert not await backend.verify("opstend.self_update", params, {})


async def test_a_newer_node_moves_python_on_the_version_it_runs():
    """Asking for the job's older version there would take the node back."""
    from opstend import actions
    from opstend.core.store import Store
    from opstend.updates import selfupdate

    store = Store()
    old = {"version": "3.13.18", "own": True}
    node = {
        "id": "node-b",
        "name": "b",
        "version": "1.101.0",
        "state": "healthy",
        "python": old,
        "features": ["self-update", selfupdate.RUNTIME_FEATURE],
    }
    store.put("node", "node-b", node)
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience = 0.001, 0.2
    asked: list[str] = []

    async def start(node_id, version):
        asked.append(version)
        store.put("node", node_id, {**node, "python": {**old, "version": selfupdate.PYTHON}})
        return {"code": 0}

    backend.node_update = start
    params = {"node": "node-b", "version": "1.93.0"}
    assert await backend.call("opstend.self_update", params) == {"python": selfupdate.PYTHON}
    assert asked == ["1.101.0"]


async def test_a_node_that_cannot_answer_just_now_is_asked_again():
    """A new leader asks again about the update of the old one, which may be restarting
    into the new version at that very moment. Seen in the lab: one 500 failed the job.
    """
    from opstend import actions
    from opstend.core.store import Store

    store = Store()
    node = {
        "id": "node-b",
        "name": "b",
        "version": "0.1.0",
        "state": "healthy",
        "features": ["self-update"],
    }
    store.put("node", "node-b", node)
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience, backend.ask_patience = 0.001, 0.2, 0.2
    params = {"node": "node-b", "version": "0.2.0"}
    asked: list[int] = []

    async def restarting(node_id, version):
        asked.append(1)
        if len(asked) < 3:
            raise httpx.ConnectError("refused")
        store.put("node", "node-b", {**node, "version": "0.2.0"})
        return {"code": 0}

    backend.node_update = restarting
    assert await backend.call("opstend.self_update", params) == {"updated": True}
    assert len(asked) == 3

    store.put("node", "node-b", node)

    async def updated_meanwhile(node_id, version):
        store.put("node", "node-b", {**node, "version": "0.2.0"})
        raise httpx.ReadError("gone")

    backend.node_update = updated_meanwhile
    assert await backend.call("opstend.self_update", params) == {"updated": True}

    store.put("node", "node-b", node)

    async def never(node_id, version):
        raise httpx.ConnectError("refused")

    backend.node_update = never
    with pytest.raises(RuntimeError, match="did not answer"):
        await backend.call("opstend.self_update", params)


def test_without_the_api_the_release_pages_tell_the_newest_release():
    """Many machines behind one address use up GitHub's 60 API questions an hour; the
    release pages, which have no such limit, still tell what is new."""
    import httpx

    from opstend.updates import releases, selfupdate

    asked = []

    def answer(request):
        asked.append(f"{request.method} {request.url.path}")
        if request.url.host == "api.github.com":
            return httpx.Response(
                403, headers={"x-ratelimit-remaining": "0"}, text="API rate limit exceeded"
            )
        if request.url.path.endswith("/releases/latest"):
            return httpx.Response(
                302, headers={"location": "https://github.com/x/y/releases/tag/v0.5.1"}
            )
        if request.url.path.endswith("/releases.atom"):
            return httpx.Response(
                200,
                text='<feed><entry><link href="https://github.com/x/y/releases/tag/v0.6.0-rc.1"/>',
            )
        if request.method == "HEAD" and request.url.path.endswith("/SHA256SUMS"):
            return httpx.Response(
                200 if "/v0.5.1/" in request.url.path or "rc" in request.url.path else 404
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=True)
    record = releases.look(client=client)
    assert record["latest"] == "0.5.1" and not record["error"]
    assert releases.look("preview", client=client)["latest"] == "0.6.0-rc.1"
    updater = selfupdate.SelfUpdater(selfupdate.Layout(), "0.5.0", client=client)
    found = updater.find("0.5.1")
    assert found is not None and found.sums_bundle_url.endswith("/v0.5.1/SHA256SUMS.sigstore.json")
    assert updater.find("0.5.2") is None, "not published"
    # Not a limit, a real refusal: still an error to show.
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403, text="no")))
    assert "403" in releases.look(client=client)["error"]


def _wheel(path: Path, with_lock: bool) -> Path:
    import zipfile

    root = Path(__file__).resolve().parents[1]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("opstend/__init__.py", "")
        if with_lock:
            z.write(root / "uv.lock", "opstend/service/locked/uv.lock")
            z.write(root / "pyproject.toml", "opstend/service/locked/pyproject.toml")
    return path


def test_an_update_takes_every_dependency_at_its_tested_version(tmp_path: Path):
    import os
    import re
    import shutil

    from opstend.updates.selfupdate import tested_versions

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    root = Path(__file__).resolve().parents[1]
    pins = tested_versions(
        _wheel(tmp_path / "w.whl", True), tmp_path / "locked", uv, dict(os.environ)
    )
    assert pins[0] == "-c"
    named = Path(pins[1]).read_text()
    locked = re.search(r'name = "fastapi"\nversion = "([^"]+)"', (root / "uv.lock").read_text())
    assert locked and f"fastapi=={locked.group(1)}" in named
    assert "cryptography==" in named  # the extra "signing" is pinned too
    assert "opstend" not in re.findall(r"^([a-z0-9_.-]+)==", named, re.M)


def test_an_older_package_without_tested_versions_installs_as_before(tmp_path: Path):
    from opstend.updates.selfupdate import tested_versions

    assert tested_versions(_wheel(tmp_path / "w.whl", False), tmp_path / "locked", "uv", {}) == []


# --- OpsTend's Python ---------------------------------------------------------------


def test_the_installer_and_the_update_bring_the_same_python():
    import re

    from opstend.updates import selfupdate

    script = (Path(__file__).resolve().parents[1] / "packaging" / "install.sh").read_text()
    assert re.search(r"^PYTHON=(\S+)$", script, re.M).group(1) == selfupdate.PYTHON
    assert selfupdate.PYTHON.startswith("3.15.")  # chooses TLS groups per connection


def on_python(monkeypatch, root: Path, version: tuple[int, int, int], own: bool) -> None:
    from opstend.updates import selfupdate

    base = (root / "python" if own else Path("/usr")) / "cpython-x" / "bin" / "python3"
    monkeypatch.setattr(selfupdate.sys, "_base_executable", str(base), raising=False)
    monkeypatch.setattr(selfupdate.sys, "version_info", (*version, "final", 0))


def test_a_node_says_what_it_runs_on_and_whether_it_can_move(tmp_path, monkeypatch):
    from opstend.updates import selfupdate

    on_python(monkeypatch, tmp_path, (3, 13, 18), own=True)
    found = selfupdate.runtime(tmp_path)
    assert found == {"version": "3.13.18", "own": True} and selfupdate.should_move(found)
    assert not selfupdate.should_move({"version": "3.13.18", "own": False})  # the distribution's
    assert not selfupdate.should_move({"version": selfupdate.PYTHON, "own": True})
    assert not selfupdate.should_move(None)  # an earlier version says nothing


def test_the_next_release_goes_onto_opstends_python(tmp_path, monkeypatch):
    import subprocess

    from opstend.updates import selfupdate

    ran: list = []

    def run(argv, **kw):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(selfupdate.subprocess, "run", run)
    up = selfupdate.SelfUpdater(Layout(tmp_path), "1.0.0")
    on_python(monkeypatch, tmp_path, (3, 13, 18), own=True)
    current = str(tmp_path / "python" / "cpython-x" / "bin" / "python3")
    assert up.interpreters("uv", {}) == [selfupdate.PYTHON, current]
    assert ran == [["uv", "python", "install", "-q", selfupdate.PYTHON]]

    # Where it cannot be had (no network, no build): the release runs on what is there.
    def fails(argv, **kw):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(selfupdate.subprocess, "run", fails)
    assert up.interpreters("uv", {}) == [current]
    # The distribution's Python (32-bit x86): nothing to download.
    on_python(monkeypatch, tmp_path, (3, 13, 5), own=False)
    assert up.interpreters("uv", {}) == ["/usr/cpython-x/bin/python3"]


def test_a_dependency_that_does_not_build_keeps_the_release_on_the_old_python(
    tmp_path, monkeypatch
):
    import subprocess

    from opstend.updates import selfupdate

    up = selfupdate.SelfUpdater(Layout(tmp_path), "1.0.0")
    monkeypatch.setattr(up, "interpreters", lambda uv, env: [selfupdate.PYTHON, "/old/python"])
    tried: list = []

    def environment(uv, env, python, dest, wheel, pins):
        tried.append(python)
        if python == selfupdate.PYTHON:
            raise subprocess.CalledProcessError(1, ["uv", "pip", "install"])

    monkeypatch.setattr(up, "_environment", environment)
    assert up.build("uv", {}, tmp_path / "r", tmp_path / "w.whl", []) == "/old/python"
    assert tried == [selfupdate.PYTHON, "/old/python"]
    # Moving the running version, there is nothing to gain from the old Python.
    tried.clear()
    with pytest.raises(subprocess.CalledProcessError):
        up.build("uv", {}, tmp_path / "r", tmp_path / "w.whl", [], moving=True)
    monkeypatch.setattr(up, "interpreters", lambda uv, env: ["/old/python"])
    with pytest.raises(UpdateError, match="cannot be installed here"):
        up.build("uv", {}, tmp_path / "r", tmp_path / "w.whl", [], moving=True)


def test_the_running_version_moves_onto_the_new_python_and_can_go_back(tmp_path, monkeypatch):
    from opstend.updates import selfupdate

    layout = Layout(tmp_path)
    (layout.releases / "1.1.0").mkdir(parents=True)
    layout.switch("1.1.0")
    old_python = tmp_path / "python" / "cpython-3.13.18-linux-x86_64-gnu"
    old_python.mkdir(parents=True)
    on_python(monkeypatch, tmp_path, (3, 13, 18), own=True)
    up = selfupdate.SelfUpdater(layout, "1.1.0")
    up.wait = lambda seconds: None  # the announcement
    assert up._wanted("1.1.0") and not up._wanted("1.0.0")
    moved = f"1.1.0+python{selfupdate.PYTHON}"

    def stage(rel):
        dest = layout.releases / moved
        dest.mkdir()
        return dest

    ran: list = []
    monkeypatch.setattr(up, "stage", stage)
    monkeypatch.setattr(selfupdate, "restart_service", lambda name="opstend": ran.append(name))
    monkeypatch.setattr(selfupdate, "healthy", lambda url, version="": False)
    with pytest.raises(UpdateError, match=r"returned to 1\.1\.0"):
        up.apply(release("1.1.0"), "https://x")
    # Back on the release that runs on the old Python, which is still there.
    assert layout.active_version() == "1.1.0" and old_python.is_dir()
    (layout.releases / moved).rmdir()
    monkeypatch.setattr(selfupdate, "healthy", lambda url, version="": version == "1.1.0")
    assert up.apply(release("1.1.0"), "https://x") == "1.1.0"
    assert layout.active_version() == moved
    assert (layout.releases / "1.1.0").is_dir() and old_python.is_dir()


async def test_a_node_updated_by_its_older_code_then_moves_onto_the_new_python():
    from opstend import actions
    from opstend.core.store import Store
    from opstend.updates import selfupdate

    store = Store()
    old = {"version": "3.13.18", "own": True}
    node = {
        "id": "node-b",
        "name": "b",
        "version": "1.0.0",
        "state": "healthy",
        "features": ["self-update"],
    }
    store.put("node", "node-b", node)
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.update_every, backend.update_patience = 0.001, 0.2
    params = {"node": "node-b", "version": "1.1.0"}
    asked: list = []
    # 1.0.0 installs 1.1.0 on its own Python; 1.1.0 can move and is asked again.
    reports: list = [
        {"version": "1.1.0", "features": [selfupdate.RUNTIME_FEATURE], "python": old},
        {"python": {"version": selfupdate.PYTHON, "own": True}},
    ]

    async def start(node_id, version):
        asked.append(version)
        current = store.get("node", node_id)
        store.put("node", node_id, {**current, **reports.pop(0)})
        return {"code": 0}

    backend.node_update = start
    found = await backend.call("opstend.self_update", params)
    assert found == {"updated": True, "python": selfupdate.PYTHON}
    assert asked == ["1.1.0", "1.1.0"]
    assert await backend.call("opstend.self_update", params) == {"already": True}
    # A node that cannot get the new Python stays as it is; the update goes on.
    store.put("node", "node-b", {**store.get("node", "node-b"), "python": old})
    reports.append(
        {
            "update_result": {
                "version": "1.1.0",
                "ok": False,
                "at": "2030",
                "message": "Python 3.15.2 cannot be installed here",
            }
        }
    )
    found = await backend.call("opstend.self_update", params)
    assert found["python"] == "3.13.18" and "cannot be installed" in found["python_kept"]
    # The distribution's Python: nothing to move.
    store.put("node", "node-b", {**store.get("node", "node-b"), "python": {**old, "own": False}})
    assert await backend.call("opstend.self_update", params) == {"already": True}


def test_what_a_node_says_about_its_python_is_checked():
    from opstend.cluster.node import _python_of

    assert _python_of({"version": "3.15.2", "own": True}) == {"version": "3.15.2", "own": True}
    assert _python_of({"version": "3.13.18", "own": "yes"}) == {"version": "3.13.18", "own": False}
    assert _python_of({"version": "3.15; rm -rf /"}) is None
    assert _python_of(None) is None


def test_piwheels_only_for_the_pythons_it_builds_for(tmp_path, monkeypatch):
    """Regression: on armv7, piwheels (no cp315 builds) shadowed PyPI's armv7 wheels
    and the source of PyYAML, and the install on 3.15 failed.
    """
    import subprocess

    from opstend.updates import selfupdate

    def venv(version: str) -> Path:
        dest = tmp_path / version
        dest.mkdir()
        (dest / "pyvenv.cfg").write_text(f"implementation = CPython\nversion_info = {version}\n")
        return dest

    assert selfupdate.piwheels_builds_for(venv("3.13.18"))
    assert not selfupdate.piwheels_builds_for(venv("3.15.2"))
    ran: list = []

    envs: list = []

    def run(argv, **kw):
        ran.append(argv)
        envs.append(kw.get("env") or {})
        if argv[1] == "venv":  # what uv writes into a new environment
            dest = Path(argv[-1])
            dest.mkdir(parents=True)
            (dest / "pyvenv.cfg").write_text(f"version_info = {dest.name}\n")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(selfupdate.subprocess, "run", run)
    monkeypatch.setattr(selfupdate.platform, "machine", lambda: "armv7l")
    up = selfupdate.SelfUpdater(Layout(tmp_path), "1.0.0")
    for python, version in ((selfupdate.PYTHON, "3.15.2"), ("/old/python3", "3.13.18")):
        up._environment("uv", {}, python, tmp_path / "r" / version, tmp_path / "w.whl", [])
        uses = "--extra-index-url" in ran[-1]
        assert uses == (version != "3.15.2")
        assert ("CC" in envs[-1]) == (version == "3.15.2")  # see the next test
    script = (Path(__file__).resolve().parents[1] / "packaging" / "install.sh").read_text()
    assert "sys.version_info >= (3, 14)" in script.split("piwheels.org")[0][-400:]


def test_packages_build_on_armv7_with_gcc_despite_clangs_flags(tmp_path, monkeypatch):
    """Regression: cffi did not build for Python 3.15 on armv7, whose flags hold two
    that only clang knows.
    """
    import subprocess

    from opstend.updates import selfupdate

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cc").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (bin_dir / "cc").chmod(0o755)
    wrapper = selfupdate.arm_compiler(tmp_path)
    args = ["-fno-omit-frame-pointer", "-mno-omit-leaf-frame-pointer", "-marm", "-mno-thumb"]
    out = subprocess.run(
        [wrapper, *args, "-c", "a b.c"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert out == ["-fno-omit-frame-pointer", "-marm", "-c", "a b.c"]
    script = (Path(__file__).resolve().parents[1] / "packaging" / "install.sh").read_text()
    assert "|".join(selfupdate.CLANG_ONLY) in script


def test_the_restart_is_announced_five_minutes_ahead_unless_a_test_setting_says_less(
    tmp_path, monkeypatch
):
    """The owner's rule: five minutes, so that people can finish what they do. Only a
    documented test setting (`updates.announce_seconds`) shortens it."""
    from opstend.config import Config, UpdatesConfig

    assert ANNOUNCE_SECONDS == 300
    assert Config().updates.announce_seconds == 300
    with pytest.raises(ValueError):
        UpdatesConfig(announce_seconds=5)
    ran: list = []
    up, _ = updater(tmp_path, "0.2.0", monkeypatch, ran)
    up.announce_seconds = 20
    up.apply(release("0.2.0"), "https://x")
    assert ran[0] == "waited 20"


def waiting_updater(tmp_path, monkeypatch, ran, running):
    """An updater whose service reports, round by round, the jobs that still run."""
    from opstend.updates import selfupdate

    up, _ = updater(tmp_path, "0.2.0", monkeypatch, ran)
    up.holds = tmp_path / "data" / selfupdate.HOLDS
    up.holds.parent.mkdir()
    clock = [0.0]
    up.clock = lambda: clock[0]
    seen: list = []

    def wait(seconds):
        ran.append(f"waited {seconds}")
        clock[0] += seconds
        seen.append(announced(tmp_path))
        selfupdate.hold(up.holds, next(running, []))

    up.wait = wait
    return up, seen


def test_after_the_countdown_running_jobs_finish_before_the_restart(tmp_path, monkeypatch):
    """A job that would break when the service restarts gets to finish first; the
    announcement stays up meanwhile and says until when OpsTend waits at the latest."""
    from opstend.updates import selfupdate

    ran: list = []
    running = iter([[{"id": "j1", "title": "Back up files"}]] * 2 + [[]])
    up, seen = waiting_updater(tmp_path, monkeypatch, ran, running)
    up.apply(release("0.2.0"), "https://x")
    every = selfupdate.JOB_POLL
    assert ran == [
        f"waited {ANNOUNCE_SECONDS}",
        f"waited {every}",
        f"waited {every}",
        "opstend",
        "opstend-agent",
    ]
    told = seen[-1]
    assert told is not None, "still announced while the jobs finish"
    at, latest = datetime.fromisoformat(told["at"]), datetime.fromisoformat(told["latest"])
    assert latest - at == timedelta(seconds=selfupdate.JOB_GRACE)


def test_jobs_that_run_too_long_keep_the_node_as_it_is(tmp_path, monkeypatch):
    """After the limit nothing is switched or restarted, and the result names the jobs."""
    from opstend.updates import selfupdate

    ran: list = []
    forever = iter(lambda: [{"id": "j1", "title": "Back up files"}], None)
    up, _ = waiting_updater(tmp_path, monkeypatch, ran, forever)
    before = up.layout.active_version()
    with pytest.raises(UpdateError, match="Back up files"):
        up.apply(release("0.2.0"), "https://x")
    waits = [r for r in ran if r.startswith("waited")]
    assert len(waits) == 1 + selfupdate.JOB_GRACE // selfupdate.JOB_POLL
    assert ran == waits, "neither the service nor its agent restarted"
    assert up.layout.active_version() == before
    assert announced(tmp_path) is None, "no longer announced: held jobs may start"
    told = selfupdate.read_result(tmp_path)
    assert told["ok"] is False and told["jobs"] == ["Back up files"]


def test_only_a_fresh_list_of_jobs_holds_the_restart(tmp_path):
    """The service writes the list every few seconds. One it left behind (it stopped, or
    lost the lead) holds nothing; nor does a broken one."""
    from opstend.updates import selfupdate

    path = tmp_path / selfupdate.HOLDS
    assert selfupdate.running_jobs(path) == []
    selfupdate.hold(path, [{"id": "j1", "title": "Back up files"}])
    assert selfupdate.running_jobs(path) == ["Back up files"]
    assert path.stat().st_mode & 0o777 == 0o600
    old = datetime.now(UTC) - timedelta(minutes=5)
    path.write_text(json.dumps({"at": old.isoformat(), "jobs": [{"id": "j", "title": "x"}]}))
    assert selfupdate.running_jobs(path) == []
    for broken in ("{", "[]", '{"at": "x", "jobs": 3}'):
        path.write_text(broken)
        assert selfupdate.running_jobs(path) == []


def test_the_announcement_stays_until_the_agent_has_restarted_too(tmp_path, monkeypatch):
    """Regression (lab): the new service started a held job at once, and the agent's
    restart a second later cut it off."""
    from opstend.updates import selfupdate

    up, _ = updater(tmp_path, "0.2.0", monkeypatch, [])
    seen: list = []
    monkeypatch.setattr(
        selfupdate,
        "restart_service",
        lambda name="opstend": seen.append((name, announced(tmp_path))),
    )
    up.apply(release("0.2.0"), "https://x")
    assert [name for name, _ in seen] == ["opstend", "opstend-agent"]
    assert all(told is not None for _, told in seen), "announced through both restarts"
    assert announced(tmp_path) is None


ASSET = "https://github.com/grethel-labs/opstend/releases/download/v9.9.9/SHA256SUMS"


def downloads(*answers):
    """An updater whose download gets one answer after the other: a status, or an error
    of the transport. Returns it with what was asked and how long it waited."""
    from opstend.updates import selfupdate

    left, asked, waited = list(answers), [], []

    def answer(request):
        asked.append(str(request.url))
        now = left.pop(0)
        if isinstance(now, type):
            raise now("broken", request=request)
        return httpx.Response(now, content=b"data")

    client = httpx.Client(transport=httpx.MockTransport(answer))
    updater = selfupdate.SelfUpdater(selfupdate.Layout(), "0.5.0", client=client)
    updater.wait = waited.append
    return updater, asked, waited


@pytest.mark.parametrize(
    "passing", [403, 408, 429, 500, 503, httpx.ConnectError, httpx.ReadError, httpx.ReadTimeout]
)
def test_a_passing_download_failure_is_tried_again(passing):
    updater, asked, waited = downloads(passing, passing, 200)
    assert updater._get(ASSET, 1024) == b"data"
    assert len(asked) == 3 and waited == [5, 20]


@pytest.mark.parametrize(
    ("lasting", "says"),
    [
        (503, "HTTP 503 after 3 attempts; try the update again in a few minutes"),
        (429, "HTTP 429 after 3 attempts; try the update again in a few minutes"),
        (httpx.ConnectError, "no answer after 3 attempts (ConnectError); check this node's"),
        (httpx.ReadError, "no answer after 3 attempts (ReadError); check this node's"),
    ],
)
def test_a_lasting_download_failure_names_the_address_and_what_to_do(lasting, says):
    updater, asked, _ = downloads(lasting, lasting, lasting)
    with pytest.raises(UpdateError) as failed:
        updater._get(ASSET + "?token=hidden", 1024)
    assert str(failed.value).startswith(f"download of {ASSET} failed: {says}")
    assert "hidden" not in str(failed.value) and len(asked) == 3


def test_a_missing_file_is_not_asked_for_again():
    updater, asked, waited = downloads(404)
    with pytest.raises(UpdateError) as failed:
        updater._get(ASSET, 1024)
    assert str(failed.value) == (
        f"download of {ASSET} failed: HTTP 404; check that this version's release has the file"
    )
    assert len(asked) == 1 and not waited


def test_a_download_over_the_size_limit_is_not_tried_again():
    updater, asked, waited = downloads(200)
    with pytest.raises(UpdateError, match="size limit"):
        updater._get(ASSET, 3)
    assert len(asked) == 1 and not waited
