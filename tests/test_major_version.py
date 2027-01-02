"""An installation updates itself only within its own major version; a newer major is
only reported."""

import io
import shutil
import subprocess
import zipfile
from pathlib import Path

import httpx
import pytest

from opstend.updates import releases, selfupdate
from opstend.updates.releases import join_release
from opstend.updates.selfupdate import SelfUpdater, UpdateError, pick_release

INSTALLER = Path(__file__).resolve().parent.parent / "packaging/install.sh"
ASSETS = ("opstend-{}-py3-none-any.whl", "SHA256SUMS", "SHA256SUMS.sigstore.json")


@pytest.fixture(autouse=True)
def running_1x(monkeypatch):
    monkeypatch.setattr(selfupdate, "OWN_MAJOR", 1)


def entry(version, prerelease=False):
    return {
        "tag_name": f"v{version}",
        "prerelease": prerelease,
        "assets": [
            {"name": n.format(version), "browser_download_url": f"https://x/{n.format(version)}"}
            for n in ASSETS
        ],
    }


def github(published, *, limited=False, tags=None, refused=()):
    """GitHub as far as the updater asks it. `published`: versions, newest first."""

    def answer(request):
        url = request.url
        if url.host == "api.github.com":
            if limited:
                return httpx.Response(
                    403, headers={"x-ratelimit-remaining": "0"}, text="rate limit"
                )
            if "/releases/tags/v" in url.path:
                version = url.path.rpartition("/v")[2]
                if version not in published:
                    return httpx.Response(404)
                return httpx.Response(200, json=entry(version, "-" in version))
            per, page = int(url.params["per_page"]), int(url.params.get("page", 1))
            part = published[(page - 1) * per : page * per]
            return httpx.Response(200, json=[entry(v, "-" in v) for v in part])
        if url.path.endswith("/releases/latest"):
            stable = next(v for v in published if "-" not in v)
            return httpx.Response(302, headers={"location": f"https://g/r/releases/tag/v{stable}"})
        if url.path.endswith("/releases.atom"):
            return httpx.Response(200, text=f'<a href="/releases/tag/v{published[0]}"/>')
        if url.path.endswith("/info/refs"):
            if "refs" in refused:
                return httpx.Response(500)
            lines = "".join(
                f"003f{'0' * 40} refs/tags/v{v}\n003f{'1' * 40} refs/tags/v{v}^{{}}\n"
                for v in (published if tags is None else tags)
            )
            return httpx.Response(200, text=lines)
        version = url.path.split("/download/v")[-1].partition("/")[0]
        return httpx.Response(200 if version in published else 404)

    return httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=True)


def updater(client, current="1.5.0"):
    return SelfUpdater(selfupdate.Layout(), current, client=client)


# Twenty-five releases of the next major sit in front of the newest of this one.
MANY = [f"2.0.{n}" for n in range(125, -1, -1)] + ["1.6.0", "1.5.0"]


def test_only_releases_of_the_own_major_are_picked():
    found = pick_release([entry("2.0.0"), entry("1.6.0")])
    assert found is not None and found.version == "1.6.0"


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("published", [["2.0.0", "1.6.0", "1.5.0"], MANY])
def test_the_update_stays_within_the_own_major(published, limited):
    up = updater(github(published, limited=limited))
    found = up.check()
    assert found is not None and found.version == "1.6.0"
    assert up.newer_major == published[0]


@pytest.mark.parametrize("limited", [False, True])
def test_nothing_newer_of_the_own_major_is_up_to_date(limited):
    up = updater(github(["2.0.0", "1.5.0"], limited=limited), "1.5.0")
    assert up.check() is None and up.newer_major == "2.0.0"


def test_a_tag_without_a_release_is_passed_over():
    client = github(["2.0.0", "1.6.0"], limited=True, tags=["2.0.0", "1.8.0", "1.7.0", "1.6.0"])
    found = updater(client).check()
    assert found is not None and found.version == "1.6.0"


def test_previews_only_on_the_preview_channel():
    client = github(["2.0.0", "1.7.0-rc.1", "1.6.0"], limited=True)
    assert updater(client).check().version == "1.6.0"
    assert updater(client).check("preview").version == "1.7.0-rc.1"


@pytest.mark.parametrize(
    "client",
    [
        github(["2.0.0", "1.6.0"], limited=True, refused=("refs",)),
        github(["2.0.0"], limited=True, tags=[]),
        github(["2.0.0"], limited=True, tags=[f"1.{n}.0" for n in range(6, 40)]),
    ],
)
def test_a_look_that_fails_never_says_up_to_date(client):
    record = releases.look(client=client)
    assert record["error"] and not record["latest"]
    with pytest.raises((UpdateError, httpx.HTTPError)):
        updater(client).check()


def test_naming_the_next_major_still_works():
    found = updater(github(["2.0.0", "1.6.0"])).find("2.0.0")
    assert found is not None and found.version == "2.0.0"


def test_a_newer_major_is_noted_not_offered():
    client = github(["2.0.0", "1.6.0", "1.5.0"])
    for since in ("", "1.5.0"):
        record = releases.look(client=client, since=since)
        assert record["latest"] == "1.6.0"
        assert record["major"] == "2.0.0"
        assert "2.0.0" not in [v for v, _ in record.get("releases", [])]
    assert "major" not in releases.look(client=github(["1.6.0"]))


def _wheel(version):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"opstend-{version}.dist-info/METADATA", f"Version: {version}\n")
    return out.getvalue()


def test_a_package_of_another_major_than_its_name_is_not_installed(tmp_path):
    import hashlib

    wheel = _wheel("2.0.0")
    rel = pick_release([entry("1.9.9")])
    sums = f"{hashlib.sha256(wheel).hexdigest()}  {rel.wheel_name}\n".encode()

    def answer(request):
        name = request.url.path.rpartition("/")[2]
        return httpx.Response(200, content=wheel if name.endswith(".whl") else sums)

    up = SelfUpdater(
        selfupdate.Layout(tmp_path),
        "1.5.0",
        client=httpx.Client(transport=httpx.MockTransport(answer)),
        verify=lambda *_: None,
    )
    with pytest.raises(UpdateError, match=r"2\.0\.0"):
        up.stage(rel)
    assert not (tmp_path / "releases").exists()


@pytest.mark.parametrize(
    ("published", "limited", "expected"),
    [
        (["2.0.0", "1.6.0", "1.5.0"], False, ("1.5.0", False)),
        (["2.0.0", "1.6.0"], False, ("1.6.0", True)),
        (["2.0.0", "1.6.0"], True, ("1.6.0", True)),
    ],
)
def test_the_version_a_new_node_installs(published, limited, expected):
    assert join_release("1.5.0", github(published, limited=limited)) == expected


def test_the_version_of_the_fleet_where_github_cannot_be_asked():
    def answer(request):
        raise httpx.ConnectError("no network")

    client = httpx.Client(transport=httpx.MockTransport(answer))
    assert join_release("1.5.0", client) == ("1.5.0", False)


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a POSIX shell")
@pytest.mark.parametrize(
    ("latest", "expected"), [("1.6.0", "1.6.0"), ("2.0.0", "1.10.0")]
)  # fmt: skip
def test_the_installer_takes_the_newest_of_its_own_major(tmp_path, latest, expected):
    text = INSTALLER.read_text()
    block = text[text.index("# newest-release: begin") : text.index("# newest-release: end")]
    refs = "".join(
        f"003f{'0' * 40} refs/tags/v{v}\\n"
        for v in ("1.9.0", "1.10.0", "1.11.0", "1.12.0-rc.1", "2.0.0")
    )
    script = f"""
set -eu
REPO=o/r VERSION=latest TMP={tmp_path}
die() {{ echo "$*" >&2; exit 1; }}
say() {{ :; }}
fetch() {{
  case "$1" in
    */releases/latest) FETCHED=https://github.com/o/r/releases/tag/v{latest} ;;
    */info/refs*) printf '{refs}' > "$2" ;;
    */v1.11.0/*) return 1 ;;
    *) : > "$2" ;;
  esac
}}
{block}
printf %s "$VERSION"
"""
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)  # noqa: S607
    assert out.stdout == expected


def test_the_installer_names_the_major_of_this_package():
    assert f"\n  MAJOR={selfupdate.OWN_MAJOR} " in INSTALLER.read_text()
