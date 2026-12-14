"""The rclone remote helper: what it takes, what it refuses, how rclone is installed."""

from __future__ import annotations

import hashlib
import io
import subprocess
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from opstend.workloads import rclone_remote as rr


def test_parse_takes_one_section() -> None:
    text = "[nas]\ntype = webdav\nurl = https://192.0.2.5/dav\nuser = bob\n"
    assert rr.parse(text) == {"type": "webdav", "url": "https://192.0.2.5/dav", "user": "bob"}
    assert rr.parse("type = s3\nregion = eu") == {"type": "s3", "region": "eu"}
    assert rr.parse("type = sftp\npass = a=b==")["pass"] == "a=b=="


@pytest.mark.parametrize(
    "kind",
    [
        "local",
        "alias",
        "union",
        "combine",
        "chunker",
        "crypt",
        "compress",
        "hasher",
        "archive",
        "cache",
        "memory",
    ],
)
def test_refuses_local_and_wrappers(kind: str) -> None:
    assert kind in rr.KNOWN_TYPES
    with pytest.raises(rr.RemoteError, match=kind):
        rr.parse(f"[x]\ntype = {kind}\n")


@pytest.mark.parametrize("key", ["bearer_token_command", "ssh", "server_command", "program"])
def test_refuses_command_and_file_keys(key: str) -> None:
    with pytest.raises(rr.RemoteError, match=key):
        rr.parse(f"type = webdav\n{key} = /bin/sh\n")


@pytest.mark.parametrize(
    ("key", "hint"),
    [
        ("key_file", "key_pem"),
        ("service_account_file", "service_account_credentials"),
        ("ca_file", "paste the file's content"),
    ],
)
def test_refuses_file_keys_with_inline_hint(key: str, hint: str) -> None:
    with pytest.raises(rr.RemoteError, match=key) as err:
        rr.parse(f"type = sftp\n{key} = /etc/shadow\n")
    assert hint in str(err.value)


def test_refuses_second_section() -> None:
    with pytest.raises(rr.RemoteError):
        rr.parse("[a]\ntype = webdav\n[b]\ntype = local\n")
    with pytest.raises(rr.RemoteError):
        rr.parse("[a]\ntype = webdav\n[a]\ntype = webdav\n")


def test_refuses_unknown_type_and_missing_or_duplicate_type() -> None:
    with pytest.raises(rr.RemoteError, match="nonsense"):
        rr.parse("type = nonsense")
    with pytest.raises(rr.RemoteError, match="type"):
        rr.parse("url = https://192.0.2.5")
    with pytest.raises(rr.RemoteError, match="type"):
        rr.parse("type = webdav\ntype = local\n")
    with pytest.raises(rr.RemoteError, match="type"):
        rr.parse("type = local\ntype = webdav\n")


@pytest.mark.parametrize("line", ["Type = x", "my key = x", "key-x = x", "k" * 65 + " = x", "= x"])
def test_refuses_bad_keys(line: str) -> None:
    with pytest.raises(rr.RemoteError):
        rr.parse(f"type = webdav\n{line}\n")


def test_refuses_multiline_and_oversized_values() -> None:
    with pytest.raises(rr.RemoteError):
        rr.parse("type = webdav\nkey_pem = -----BEGIN\nMIIB...\n")  # continuation line
    with pytest.raises(rr.RemoteError):
        rr.parse("type = webdav\nuser = a\rb\n")
    with pytest.raises(rr.RemoteError):
        rr.parse("type = webdav\nuser = a\x00b\n")
    with pytest.raises(rr.RemoteError):
        rr.parse("type = webdav\nuser = " + "x" * 8200)


def test_crlf_and_comments() -> None:
    text = "# note\r\n[x]\r\n; other\r\ntype = webdav\r\n\r\nurl = https://192.0.2.5\r\n"
    assert rr.parse(text) == {"type": "webdav", "url": "https://192.0.2.5"}


def test_render_one_section_and_checks() -> None:
    out = rr.render("loc", {"type": "webdav", "url": "https://192.0.2.5"})
    assert out == "[loc]\ntype = webdav\nurl = https://192.0.2.5\n"
    assert rr.parse(out) == {"type": "webdav", "url": "https://192.0.2.5"}
    with pytest.raises(rr.RemoteError):
        rr.render("a]\n[b", {"type": "webdav"})
    with pytest.raises(rr.RemoteError):
        rr.render("loc", {"type": "webdav", "user": "a\nb"})
    with pytest.raises(rr.RemoteError):
        rr.render("loc", {"type": "local"})


def test_obscure_uses_stdin() -> None:
    seen: dict[str, object] = {}

    def fake(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen["argv"], seen["input"] = argv, kw.get("input")
        return subprocess.CompletedProcess(argv, 0, stdout="OBSCURED\n", stderr="")

    assert rr.obscure("s3cret!", run=fake) == "OBSCURED"  # type: ignore[arg-type]
    assert seen["argv"] == [rr.PROGRAM, "obscure", "-"]
    assert seen["input"] == "s3cret!"

    def broken(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")

    with pytest.raises(rr.RemoteError) as err:
        rr.obscure("s3cret!", run=broken)  # type: ignore[arg-type]
    assert "s3cret!" not in str(err.value)


def _zip(arch: str, body: bytes = b"#!rclone", member: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(member or f"rclone-v1.76.1-linux-{arch}/rclone", body)
        z.writestr(f"rclone-v1.76.1-linux-{arch}/README.txt", b"hi")
    return buf.getvalue()


def test_ensure_refuses_wrong_checksum(tmp_path: Path) -> None:
    with pytest.raises(rr.RemoteError, match="checksum"):
        rr.ensure(root=str(tmp_path), fetch=lambda url: b"not rclone", machine="x86_64")
    assert not any(tmp_path.rglob("rclone"))
    assert not list(tmp_path.rglob("*.tmp*"))


def test_ensure_installs_pinned_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _zip("arm64", b"BINARY")
    monkeypatch.setitem(rr.SHA256, "arm64", hashlib.sha256(data).hexdigest())
    urls: list[str] = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return data

    path = rr.ensure(root=str(tmp_path), fetch=fetch, machine="aarch64")
    assert path == f"{tmp_path}/1.76.1/rclone"
    assert urls == ["https://downloads.rclone.org/v1.76.1/rclone-v1.76.1-linux-arm64.zip"]
    assert Path(path).read_bytes() == b"BINARY"
    assert Path(path).stat().st_mode & 0o777 == 0o755
    # present already: no second download
    assert (
        rr.ensure(root=str(tmp_path), fetch=lambda u: pytest.fail("fetched"), machine="aarch64")
        == path
    )


def test_ensure_falls_back_to_the_release_on_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rclone's own server refused OpsTend's download in the lab (403): the same pinned
    file from rclone's GitHub release is the second source, checked against the same sum."""
    data = _zip("amd64", b"BINARY")
    monkeypatch.setitem(rr.SHA256, "amd64", hashlib.sha256(data).hexdigest())
    urls: list[str] = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        if urlsplit(url).hostname == "downloads.rclone.org":
            raise OSError("HTTP Error 403: Forbidden")
        return data

    path = rr.ensure(root=str(tmp_path), fetch=fetch, machine="x86_64")
    assert Path(path).read_bytes() == b"BINARY"
    assert urls == [
        "https://downloads.rclone.org/v1.76.1/rclone-v1.76.1-linux-amd64.zip",
        "https://github.com/rclone/rclone/releases/download/v1.76.1/rclone-v1.76.1-linux-amd64.zip",
    ]


def test_ensure_says_why_when_no_source_works(tmp_path: Path) -> None:
    def fetch(url: str) -> bytes:
        raise OSError("HTTP Error 403: Forbidden")

    with pytest.raises(rr.RemoteError, match=r"could not be downloaded.*403"):
        rr.ensure(root=str(tmp_path), fetch=fetch, machine="x86_64")
    assert not any(tmp_path.rglob("rclone"))


def test_the_download_names_opstend_and_stays_with_the_pinned_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class Answer(io.BytesIO):
        def __enter__(self) -> Answer:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def urlopen(request: object, timeout: float) -> Answer:
        seen["request"] = request
        return Answer(b"zip")

    monkeypatch.setattr(rr.urllib.request, "urlopen", urlopen)
    assert (
        rr._download("https://github.com/rclone/rclone/releases/download/v1.76.1/x.zip") == b"zip"
    )
    request = seen["request"]
    assert isinstance(request, rr.urllib.request.Request)
    assert request.get_header("User-agent", "").startswith("OpsTend/")
    with pytest.raises(rr.RemoteError, match="another place"):
        rr._download("https://example.com/rclone.zip")


def test_ensure_refuses_wrong_member_and_architecture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _zip("amd64", member="../../evil")
    monkeypatch.setitem(rr.SHA256, "amd64", hashlib.sha256(data).hexdigest())
    with pytest.raises(rr.RemoteError):
        rr.ensure(root=str(tmp_path), fetch=lambda u: data, machine="x86_64")
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
    with pytest.raises(rr.RemoteError, match="architecture"):
        rr.ensure(root=str(tmp_path), fetch=lambda u: b"", machine="riscv64")


def test_defaults() -> None:
    assert rr.PROGRAM == "/usr/local/lib/opstend/rclone/1.76.1/rclone"
    assert rr.VERSION == "1.76.1"
    assert {"internxt", "webdav", "s3", "sftp", "local", "crypt"} <= rr.KNOWN_TYPES


def test_type_with_spaces_and_exact_known_types() -> None:
    assert (
        rr.parse("type = google cloud storage\nproject_number = 1")["type"]
        == "google cloud storage"
    )
    assert rr.parse("type = google photos")["type"] == "google photos"
    with pytest.raises(rr.RemoteError, match="archive"):
        rr.parse("type = archive")
    for bad in ("gcs", "gphotos", "uptobox", "google  photos"):
        with pytest.raises(rr.RemoteError):
            rr.parse(f"type = {bad}")
    assert len(rr.KNOWN_TYPES) == 70
    assert {"google cloud storage", "shade", "kdrive", "internxt", "archive"} <= rr.KNOWN_TYPES
    assert not {"gcs", "gphotos", "uptobox"} & rr.KNOWN_TYPES


@pytest.mark.parametrize(
    "key",
    [
        "client_certificate_path", "db_path", "chunk_path", "tmp_upload_path",
        "use_az", "use_msi", "msi_client_id", "msi_object_id", "msi_mi_res_id",
        "kerberos_ccache", "service_principal_name", "profile", "config_profile",
    ],
)  # fmt: skip
def test_refuses_path_and_identity_keys(key: str) -> None:
    with pytest.raises(rr.RemoteError, match=key):
        rr.parse(f"type = s3\n{key} = x")


@pytest.mark.parametrize("key", ["env_auth", "key_use_agent", "use_kerberos"])
@pytest.mark.parametrize("value", ["true", "1", "", "False", "yes"])
def test_refuses_machine_credentials(key: str, value: str) -> None:
    with pytest.raises(rr.RemoteError, match=f"{key}.*machine's own credentials"):
        rr.parse(f"type = s3\n{key} = {value}")


def test_allows_false_credential_flags_and_oracle_no_auth() -> None:
    assert rr.parse("type = s3\nenv_auth = false\nkey_use_agent = false")["env_auth"] == "false"
    assert rr.parse("type = smb\nuse_kerberos = false")["use_kerberos"] == "false"
    assert rr.parse("type = oracleobjectstorage\nprovider = no_auth")["provider"] == "no_auth"
    for provider in ("instance_principal_auth", "user_principal_auth", "env_auth"):
        with pytest.raises(rr.RemoteError, match="provider"):
            rr.parse(f"type = oracleobjectstorage\nprovider = {provider}")
    assert rr.parse("type = s3\nprovider = AWS")["provider"] == "AWS"


@pytest.mark.parametrize("value", ['"a"', "'a'", "`a", '"""a', "`a`"])
def test_refuses_quoted_values(value: str) -> None:
    with pytest.raises(rr.RemoteError, match="quote"):
        rr.parse(f"type = webdav\npass = {value}")


@pytest.mark.parametrize("secret", ["a\nb", "a\rb", "x\r\n"])
def test_obscure_refuses_multiline_secret(secret: str) -> None:
    def fake(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        pytest.fail("rclone must not run")

    with pytest.raises(rr.RemoteError) as err:
        rr.obscure(secret, run=fake)  # type: ignore[arg-type]
    assert secret not in str(err.value)
