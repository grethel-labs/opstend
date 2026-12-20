"""rclone remotes for backups: a checked remote section and a pinned rclone program.

OpsTend reaches WebDAV, Internxt and any other rclone backend through restic's rclone
support, and restic runs as root on a node. So a person's pasted remote section is never
trusted: `parse` takes exactly one section and refuses everything that would let root
start a program or read a file of the node. The rclone program itself is installed by
OpsTend in a pinned version, verified by SHA-256 for its architecture; any mismatch fails
closed and nothing is installed.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import re
import subprocess
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from opstend import __version__

VERSION = "1.76.1"
ROOT = "/usr/local/lib/opstend/rclone"
PROGRAM = f"{ROOT}/{VERSION}/rclone"
SHA256 = {
    "amd64": "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31",
    "arm64": "3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698",
}
_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
# The same pinned file from two places, checked against the same sum: rclone's own server
# first, its GitHub release second (rclone's server has refused downloads it took for bots).
_URLS = (
    "https://downloads.rclone.org/v{v}/rclone-v{v}-linux-{arch}.zip",
    "https://github.com/rclone/rclone/releases/download/v{v}/rclone-v{v}-linux-{arch}.zip",
)
_PLACES = ("https://downloads.rclone.org/", "https://github.com/rclone/rclone/releases/download/")
_MAX_VALUES = 8192  # bytes of all values together
_MAX_ZIP = 100 * 1024 * 1024
_MAX_BINARY = 200 * 1024 * 1024

# Types that reach the local disk or other remotes: refused.
REFUSED_TYPES = frozenset(
    {
        "local",
        "alias",
        "union",
        "combine",
        "chunker",
        "crypt",
        "compress",
        "hasher",
        "cache",
        "archive",
        "memory",
    }
)
# Keys that start programs as root: refused.
_REFUSED_KEYS = frozenset({"ssh", "program"})
# Keys that make rclone use the machine's own identity: refused.
_IDENTITY_KEYS = frozenset(
    {
        "use_az",
        "use_msi",
        "msi_client_id",
        "msi_object_id",
        "msi_mi_res_id",
        "kerberos_ccache",
        "service_principal_name",  # hdfs: root's Kerberos ticket cache
        "profile",
        "config_profile",
    }
)
# Keys that may only be "false": true would use the machine's own credentials.
# smb's `use_kerberos` loads root's Kerberos ticket cache.
_FALSE_ONLY_KEYS = frozenset({"env_auth", "key_use_agent", "use_kerberos"})
_QUOTES = ('"', "'", "`")  # rclone's config reader unquotes such values, over several lines

# The backend names of rclone 1.76.1, taken from its source; refused ones included, so
# they are known but refused. Two names hold a space.
KNOWN_TYPES = frozenset(
    {
        "alias",
        "archive",
        "azureblob",
        "azurefiles",
        "b2",
        "box",
        "cache",
        "chunker",
        "cloudinary",
        "combine",
        "compress",
        "crypt",
        "doi",
        "dosya",
        "drime",
        "drive",
        "dropbox",
        "fichier",
        "filefabric",
        "filelu",
        "filen",
        "filescom",
        "ftp",
        "gofile",
        "google cloud storage",
        "google photos",
        "hasher",
        "hdfs",
        "hidrive",
        "http",
        "huaweidrive",
        "iclouddrive",
        "imagekit",
        "internetarchive",
        "internxt",
        "jottacloud",
        "kdrive",
        "koofr",
        "linkbox",
        "local",
        "mailru",
        "mega",
        "memory",
        "netstorage",
        "onedrive",
        "opendrive",
        "oracleobjectstorage",
        "pcloud",
        "pikpak",
        "pixeldrain",
        "premiumizeme",
        "protondrive",
        "putio",
        "qingstor",
        "quatrix",
        "s3",
        "seafile",
        "sftp",
        "shade",
        "sharefile",
        "sia",
        "smb",
        "storj",
        "sugarsync",
        "swift",
        "ulozto",
        "union",
        "webdav",
        "yandex",
        "zoho",
    }
)

_TYPE = re.compile(r"[a-z0-9]+( [a-z0-9]+)*")
_KEY = re.compile(r"[a-z0-9_]{1,64}")
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # all but tab; "\r" and "\n" included


class RemoteError(ValueError):
    """A remote section, name or download that OpsTend refuses."""


def _refuse_key(key: str, value: str, kind: str) -> None:
    if key.endswith("_command") or key in _REFUSED_KEYS:
        raise RemoteError(f"'{key}' is refused: it would start a program as root")
    if key.endswith("_file"):
        if key == "key_file":
            hint = "use key_pem instead of key_file"
        elif key == "service_account_file":
            hint = "use service_account_credentials instead of service_account_file"
        else:
            hint = "paste the file's content into the matching option"
        raise RemoteError(f"'{key}' is refused: it would read a file of the node; {hint}")
    if key.endswith("_path"):
        raise RemoteError(f"'{key}' is refused: it would read or write a file of the node")
    if key in _IDENTITY_KEYS:
        raise RemoteError(f"'{key}' is refused: it would use the machine's own identity")
    if key in _FALSE_ONLY_KEYS and value != "false":
        raise RemoteError(f"'{key}' must be false: it would use the machine's own credentials")
    if kind == "oracleobjectstorage" and key == "provider" and value != "no_auth":
        raise RemoteError("'provider' must be no_auth: others use the machine's own credentials")


def _check(options: dict[str, str]) -> None:
    kind = options.get("type", "")
    if not kind:
        raise RemoteError("the remote needs exactly one 'type' line")
    if not _TYPE.fullmatch(kind):
        raise RemoteError("the type is not an rclone backend name")
    if kind in REFUSED_TYPES:
        raise RemoteError(f"type '{kind}' is refused: it reaches local files or other remotes")
    if kind not in KNOWN_TYPES:
        raise RemoteError(f"type '{kind}' is not an rclone backend")
    for key, value in options.items():
        if not _KEY.fullmatch(key):
            raise RemoteError(f"option name '{key[:20]}' is not allowed (a-z, 0-9 and _ only)")
        _refuse_key(key, value, kind)
        if value.startswith(_QUOTES):
            raise RemoteError(f"the value of '{key}' must not start with a quote character")
        if _CONTROL.search(value):
            raise RemoteError(f"the value of '{key}' must be one line")
    if sum(len(k) + len(v.encode()) for k, v in options.items()) > _MAX_VALUES:
        raise RemoteError("the remote is too large (8 KB at most)")


def parse(text: str) -> dict[str, str]:
    """Read one pasted rclone remote section into checked key/value pairs."""
    options: dict[str, str] = {}
    headers = 0
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip(" \t")
        if not line or line[0] in "#;":
            continue
        if line[0] == "[":
            headers += 1
            if headers > 1 or not line.endswith("]") or not _NAME.fullmatch(line[1:-1]):
                raise RemoteError("paste exactly one remote section ([name] and its options)")
            continue
        key, sep, value = line.partition("=")
        key, value = key.strip(" \t"), value.strip(" \t")
        if not sep:
            raise RemoteError("every line must be 'key = value' on one line")
        if not _KEY.fullmatch(key):
            raise RemoteError(f"option name '{key[:20]}' is not allowed (a-z, 0-9 and _ only)")
        if key in options:
            raise RemoteError(f"'{key}' appears twice")
        options[key] = value
    _check(options)
    return options


def render(name: str, options: dict[str, str]) -> str:
    """An rclone.conf text with one section, after the same checks as `parse`."""
    if not _NAME.fullmatch(name):
        raise RemoteError("the remote name is not allowed")
    _check(options)
    return f"[{name}]\n" + "".join(f"{k} = {v}\n" for k, v in options.items())


def obscure(
    secret: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    program: str = PROGRAM,
) -> str:
    """Obscure a password the way rclone wants it; the secret goes in on standard input."""
    if "\r" in secret or "\n" in secret:
        raise RemoteError("the password must be one line")
    done = run([program, "obscure", "-"], input=secret, capture_output=True, text=True, check=False)
    out = done.stdout.strip()
    if done.returncode != 0 or not out:
        raise RemoteError("rclone could not obscure the password")
    return out


def _download(url: str) -> bytes:
    if not url.startswith(_PLACES):
        raise RemoteError("refusing to download from another place")
    request = urllib.request.Request(  # noqa: S310 - https, pinned places
        url,
        headers={"User-Agent": f"OpsTend/{__version__} (+https://github.com/grethel-labs/opstend)"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - https, pinned
        data: bytes = response.read(_MAX_ZIP + 1)
    if len(data) > _MAX_ZIP:
        raise RemoteError("the rclone download is too large")
    return data


def ensure(
    fetch: Callable[[str], bytes] = _download,
    root: str = ROOT,
    machine: str | None = None,
) -> str:
    """Return the path of the pinned rclone, installing it first if it is missing."""
    path = f"{root}/{VERSION}/rclone"
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    arch = _ARCH.get(machine or platform.machine())
    if arch is None:
        raise RemoteError("rclone is not available for this machine's architecture")
    data, problem = b"", ""
    for url in _URLS:
        try:
            data = fetch(url.format(v=VERSION, arch=arch))
        except (OSError, RemoteError) as exc:
            data, problem = b"", f"rclone could not be downloaded: {str(exc)[:200]}"
            continue
        if hashlib.sha256(data).hexdigest() == SHA256[arch]:
            break
        data, problem = b"", "the rclone download does not match its checksum; nothing installed"
    if not data:
        raise RemoteError(problem)
    member = f"rclone-v{VERSION}-linux-{arch}/rclone"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = next((i for i in archive.infolist() if i.filename == member), None)
            if info is None or info.file_size > _MAX_BINARY:
                raise RemoteError("the rclone download does not hold the expected program")
            binary = archive.read(info)
    except zipfile.BadZipFile as exc:
        raise RemoteError("the rclone download is not a valid archive") from exc
    folder = Path(path).parent
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".rclone.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(binary)
        Path(temp).chmod(0o755)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return path
