import hashlib
from pathlib import Path

import httpx
import pytest

from opstend.agent import check
from opstend.updates.selfupdate import (
    Layout,
    UpdateError,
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
    return up, layout


def release(version):
    return pick_release([rel(f"v{version}")])


def test_an_update_restarts_the_agent_too_and_says_how_it_went(tmp_path, monkeypatch):
    from opstend.updates.selfupdate import read_result

    ran: list = []
    up, _ = updater(tmp_path, "0.2.0", monkeypatch, ran)
    assert up.apply(release("0.2.0"), "https://x") == "0.2.0"
    assert ran == ["opstend", "opstend-agent"], "the agent last: it may have started this"
    result = read_result(tmp_path)
    assert result["ok"] and result["version"] == "0.2.0"
    assert (tmp_path / "update-result.json").stat().st_mode & 0o777 == 0o644


def test_a_release_that_does_not_answer_is_taken_back_and_reported(tmp_path, monkeypatch):
    from opstend.updates.selfupdate import read_result

    ran: list = []
    up, layout = updater(tmp_path, "something else", monkeypatch, ran)
    with pytest.raises(UpdateError, match=r"returned to 0\.1\.0"):
        up.apply(release("0.2.0"), "https://x")
    assert layout.active_version() == "0.1.0" and ran == ["opstend", "opstend"]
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
