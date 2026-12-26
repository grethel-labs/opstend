"""`opstend recovery …`: for the days when the web app cannot help.

All of it runs as root on the machine concerned, with the OpsTend service stopped.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from opstend import service_folder
from opstend.cluster.enrollment import EnrollmentError
from opstend.config import Config
from opstend.disaster import archive, auditlogs, outside, rebuild
from opstend.workloads import offsite, rclone_remote


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    recovery = sub.add_parser(
        "recovery", help="bring OpsTend back after a disaster (root, service stopped)"
    )
    actions = recovery.add_subparsers(dest="recovery_action", required=True)
    show = actions.add_parser("show", help="what a copy of the state says about itself")
    show.add_argument("file")
    show.add_argument("--code-file", help="read the recovery code from this file")
    show.add_argument("--open", action="store_true", help="also open it and list what is in it")
    restore = actions.add_parser(
        "restore", help="build a controller on this fresh machine from a copy of the state"
    )
    restore.add_argument("file")
    restore.add_argument(
        "--as", dest="take_over", default="", help="take this lost controller's name"
    )
    restore.add_argument("--code-file", help="read the recovery code from this file")
    fetch = actions.add_parser(
        "fetch",
        help="fetch a copy of the state from the storage outside the fleet (restic)",
    )
    where = fetch.add_mutually_exclusive_group(required=True)
    where.add_argument("--s3", metavar="URL", help="https://server[:port]/bucket[/folder]")
    where.add_argument("--sftp", metavar="USER@HOST:/FOLDER")
    where.add_argument(
        "--webdav", metavar="URL", help="https://server[:port]/folder (needs --user)"
    )
    where.add_argument("--rclone-config", metavar="FILE", help="an rclone config with the remote")
    where.add_argument("--internxt", metavar="EMAIL", help="an Internxt account")
    where.add_argument("--rest", metavar="URL", help="https://server[:port]/ (restic REST server)")
    fetch.add_argument("--path", default="", help="WebDAV, rclone, Internxt, REST: the folder")
    fetch.add_argument("--user", default="", help="WebDAV, REST: the user name")
    fetch.add_argument("--vendor", default="other", help="WebDAV: nextcloud, owncloud, other …")
    fetch.add_argument("--rclone-remote", default="", help="rclone: the section, if several")
    fetch.add_argument("--cacert", help="REST: a PEM file with the server's CA certificate")
    fetch.add_argument(
        "--login-file",
        help="WebDAV, REST: read the server's password from this file (or OPSTEND_STORAGE_LOGIN)",
    )
    fetch.add_argument("--region", default="", help="S3: only if your provider asks for one")
    fetch.add_argument("--port", type=int, default=22, help="SFTP: the server's port")
    fetch.add_argument("--host-key", default="", help="SFTP: the server's host key, ssh-ed25519 …")
    fetch.add_argument("--ssh-key-file", help="SFTP: the private key that logs in")
    fetch.add_argument(
        "--password-file", help="read the repository password from this file (or RESTIC_PASSWORD)"
    )
    fetch.add_argument("--list", action="store_true", help="only list the copies there")
    fetch.add_argument("--copy", default="", help="this copy (from --list); default: the newest")
    fetch.add_argument("--to", default=".", help="the folder to save it in")
    quorum = actions.add_parser(
        "quorum", help="carry on with this voter alone; the others are gone for good"
    )
    quorum.add_argument("--force", action="store_true", help="even if another voter answers")
    for parser in (restore, quorum):
        parser.add_argument("--config", default="/etc/opstend/opstend.yaml")
        parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")


def _code(path: str | None) -> str:
    if path:
        return Path(path).read_text().strip()
    return os.environ.get("OPSTEND_RECOVERY_CODE") or getpass.getpass("Recovery code: ")


def _answers(address: str, port: int) -> bool:
    try:
        with socket.create_connection((address, port), timeout=3):
            return True
    except OSError:
        return False


def _confirm(args: argparse.Namespace, question: str) -> bool:
    if args.yes:
        return True
    try:
        return input(f"{question} Type 'yes' to go on: ").strip().lower() == "yes"
    except EOFError:  # no terminal to ask (a script, ssh without -t)
        raise SystemExit(
            "Nobody could be asked to confirm: run it in a terminal, or add --yes."
        ) from None


def _config(args: argparse.Namespace) -> Config:
    from opstend.setup import apply_node_name

    config = Config.load(args.config)
    apply_node_name(Path(config.data_dir), config)
    return config


def _service_runs(config: Config) -> bool:
    port = int(config.listen.web.rpartition(":")[2])
    return _answers("127.0.0.1", port)


# What restore and recovery write into the data directory by path, as root.
WRITTEN = [
    "cluster",
    "node.json",
    *(f"{n}{s}" for n in ("state.db", "raft.db", "setup-code") for s in ("", "-wal", "-shm")),
    "audit.db",
    "audit-restored",
]


def _no_links(data: Path) -> None:
    """The data directory is the service's: a link it left where root writes would
    send root's writes elsewhere (see service_folder)."""
    with service_folder.Folder.data_dir(data) as top:
        service_folder.no_links(top.path, WRITTEN, top.uid)


def _give_back(data: Path, owner: os.stat_result) -> None:
    """Everything written as root belongs to the service again."""
    for path in [data, *data.rglob("*")]:
        os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)


def run(args: argparse.Namespace) -> int:
    # Each question to the other controllers would show as an httpx INFO line.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return _run(args)
    except (
        archive.ArchiveError,
        rebuild.RebuildError,
        EnrollmentError,
        offsite.OffsiteError,
        service_folder.Unsafe,
        subprocess.TimeoutExpired,
        OSError,
    ) as exc:
        print(f"opstend recovery: {exc}", file=sys.stderr)
        return 1


def _secret(variable: str, path: str | None, prompt: str) -> str:
    if path:
        return Path(path).read_text().strip()
    return os.environ.get(variable) or getpass.getpass(prompt)


def _folder(args: argparse.Namespace, flag: str) -> str:
    if not args.path:
        raise offsite.OffsiteError(f"{flag} needs --path, the folder that holds the copies")
    return str(args.path)


def _target(args: argparse.Namespace) -> dict[str, Any]:
    """The storage as OpsTend's off-site settings describe it."""
    if args.webdav:
        if not args.user:
            raise offsite.OffsiteError("--webdav needs --user")
        return {
            "kind": "webdav",
            "url": args.webdav,
            "vendor": args.vendor,
            "user": args.user,
            "path": _folder(args, "--webdav"),
        }
    if args.rclone_config:
        return {"kind": "rclone", "path": _folder(args, "--rclone-config")}
    if args.internxt:
        return {"kind": "internxt", "email": args.internxt, "path": _folder(args, "--internxt")}
    if args.rest:
        target: dict[str, Any] = {"kind": "rest", "url": args.rest, "path": args.path}
        if args.user:
            target["user"] = args.user
        if args.cacert:
            target["cacert"] = Path(args.cacert).read_text()
        return target
    if args.s3:
        url = urlsplit(args.s3)
        bucket, _, prefix = url.path.strip("/").partition("/")
        return {
            "kind": "s3",
            "endpoint": f"{url.scheme}://{url.netloc}",
            "bucket": bucket,
            "prefix": prefix,
            "region": args.region,
        }
    found = re.fullmatch(r"([^@]+)@(\[[^\]]+\]|[^:]+):(.+)", args.sftp)
    if not found:
        raise offsite.OffsiteError("--sftp looks like user@server:/folder")
    if not args.host_key or not args.ssh_key_file:
        raise offsite.OffsiteError("SFTP needs --host-key and --ssh-key-file")
    return {
        "kind": "sftp",
        "host": found[2].strip("[]"),
        "port": args.port,
        "user": found[1],
        "path": found[3],
        "host_key": args.host_key,
    }


def _section(path: str, name: str) -> str:
    """The text of one remote in an rclone config file: `name`, or the only one."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in Path(path).read_text().replace("\r\n", "\n").split("\n"):
        text = line.strip()
        if text.startswith("[") and text.endswith("]"):
            if text[1:-1] in sections:
                raise offsite.OffsiteError(f"the rclone config names [{text[1:-1]}] twice")
            current = sections.setdefault(text[1:-1], [])
        elif text and text[0] not in "#;" and current is None:
            raise offsite.OffsiteError("the rclone config has settings before any [remote]")
        if current is not None:
            current.append(line)
    if not sections:
        raise offsite.OffsiteError("the rclone config holds no remote")
    if not name:
        if len(sections) > 1:
            names = ", ".join(sorted(sections))
            raise offsite.OffsiteError(
                f"the rclone config holds several remotes ({names}): name one with --rclone-remote"
            )
        name = next(iter(sections))
    if name not in sections:
        raise offsite.OffsiteError(
            f"the rclone config has no remote [{name}]; it has: {', '.join(sorted(sections))}"
        )
    text = "\n".join(sections[name]) + "\n"
    try:
        rclone_remote.parse(text)
    except rclone_remote.RemoteError as exc:
        raise offsite.OffsiteError(f"the remote [{name}] is not usable: {exc}") from exc
    return text


def _perform(
    target: dict[str, Any], secrets: dict[str, str], request: dict[str, Any]
) -> dict[str, Any]:
    """One operation; a remote that rclone changed meanwhile (a rotated token) is kept."""
    try:
        answer = offsite.perform(target, secrets, request)
    except offsite.OffsiteError as exc:
        if exc.remote:
            secrets["remote"] = exc.remote
        raise
    if answer.get("remote"):
        secrets["remote"] = str(answer["remote"])
    return answer


def _sign_in(target: dict[str, Any]) -> str:
    """Sign in to Internxt; the two-factor code is asked only when Internxt wants it."""
    values = {"login": _secret("OPSTEND_STORAGE_LOGIN", None, "Internxt password: ")}
    try:
        answer = offsite.perform(target, values, {"op": "sign-in"})
    except offsite.OffsiteError as exc:
        if exc.kind != "code":
            raise
        values["code"] = _secret("OPSTEND_STORAGE_CODE", None, "Two-factor code: ")
        answer = offsite.perform(target, values, {"op": "sign-in"})
    if not answer.get("remote"):
        raise offsite.OffsiteError("Internxt did not keep the sign-in")
    return str(answer["remote"])


def _secrets(args: argparse.Namespace, target: dict[str, Any]) -> dict[str, str]:
    """Kept in memory for this command only, apart from the storage's settings."""
    secrets = {"password": _secret("RESTIC_PASSWORD", args.password_file, "Repository password: ")}
    kind = target["kind"]
    if kind == "webdav" or (kind == "rest" and args.user):
        secrets["login"] = _secret("OPSTEND_STORAGE_LOGIN", args.login_file, "Server password: ")
    elif kind == "rclone":
        secrets["remote"] = _section(args.rclone_config, args.rclone_remote)
    elif kind == "internxt":
        secrets["remote"] = _sign_in(target)
    elif kind == "rest":
        pass
    elif args.s3:
        secrets["access_key"] = _secret("AWS_ACCESS_KEY_ID", None, "Access key: ")
        secrets["secret_key"] = _secret("AWS_SECRET_ACCESS_KEY", None, "Secret key: ")
    else:
        secrets["ssh_key"] = Path(args.ssh_key_file).read_text()
    return secrets


def _size(count: int) -> str:
    return f"{max(1, round(count / 1024))} KiB" if count < 1048576 else f"{count / 1048576:.1f} MiB"


def _next_steps(path: Path) -> None:
    print("Restore it on this fresh machine, with the recovery code:")
    print("  sudo systemctl stop opstend")
    print(f"  sudo opstend recovery restore {path} --as <name of a lost controller>")
    print("  sudo systemctl start opstend")


def _holds(path: Path, blob: bytes) -> bool:
    """Whether the file at `path` (never through a link) holds exactly `blob`."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as handle:
        if os.fstat(handle.fileno()).st_size != len(blob):
            return False
        return handle.read(len(blob) + 1) == blob


def _fetch(args: argparse.Namespace) -> int:
    """List OpsTend's copies outside the fleet, or save one: `recovery restore` opens it."""
    target = _target(args)
    secrets = _secrets(args, target)
    offsite.ensure_restic()
    found = outside.listed(_perform(target, secrets, {"op": "states"}))
    if not found:
        print(
            "There is no copy of OpsTend there. Check the folder: it is the one in "
            "OpsTend's off-site settings.",
            file=sys.stderr,
        )
        return 1
    if args.list:
        for item in found:
            when = item["time"][:19].replace("T", " ")
            mark = "  verified" if item.get("verified") else ""
            print(f"{item['snapshot'][:12]}  {when}  {_size(item['bytes'])}{mark}")
        return 0
    chosen = [c for c in found if c["snapshot"].startswith(args.copy)] if args.copy else found[:1]
    if len(chosen) != 1:
        print(
            f"No single copy there starts with {args.copy!r}; --list shows them.", file=sys.stderr
        )
        return 1
    folder = Path(args.to)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    request = {"op": "state-fetch", "snapshot": chosen[0]["snapshot"], "limit": archive.MAX_ARCHIVE}
    blob = outside.decoded(_perform(target, secrets, request), archive.MAX_ARCHIVE)
    facts = archive.facts(blob)
    path = folder / chosen[0]["name"]
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if _holds(path, blob):
            print(f"This copy is saved already: {path} (cluster {facts['cluster']}).")
            _next_steps(path)
            return 0
        print(
            f"{path} exists and holds something else. Move it away, or name another folder "
            "with --to.",
            file=sys.stderr,
        )
        return 1
    with os.fdopen(fd, "wb") as handle:
        handle.write(blob)
    print(f"Saved {path}: cluster {facts['cluster']}, saved {facts['created']}.")
    _next_steps(path)
    return 0


def _run(args: argparse.Namespace) -> int:
    if args.recovery_action == "fetch":
        return _fetch(args)
    if args.recovery_action == "show":
        blob = Path(args.file).read_bytes()
        found = archive.facts(blob)
        print(f"Cluster {found['cluster']}, saved {found['created']} by OpsTend {found['version']}")
        if args.open:
            payload = archive.open_copy(blob, _code(args.code_file))
            docs = payload["state"]["docs"]
            print("Controllers then:", ", ".join(payload["voters"]))
            print("Nodes:", ", ".join(sorted(docs.get("node", {}))))
            for kind, label in (("user", "Accounts"), ("workload", "Applications")):
                print(f"{label}: {', '.join(sorted(docs.get(kind, {}))) or '-'}")
            print(f"Stored secrets: {len(docs.get('secret', {}))}")
        return 0

    config = _config(args)
    data = Path(config.data_dir)
    if _service_runs(config):
        print("Stop OpsTend first: sudo systemctl stop opstend", file=sys.stderr)
        return 1
    owner = data.stat()
    _no_links(data)
    if args.recovery_action == "restore":
        blob = Path(args.file).read_bytes()
        found = archive.facts(blob)
        payload = archive.open_copy(blob, _code(args.code_file))
        print(f"This copy of cluster {found['cluster']} was saved {found['created']}.")
        print("Everything decided after that is not in it.")
        if not _confirm(args, "Restore it onto this machine?"):
            return 1
        done = rebuild.restore(
            data,
            payload,
            address=config.node.address,
            cluster_port=int(config.listen.cluster.rpartition(":")[2]),
            take_over=args.take_over,
        )
        _give_back(data, owner)
        print(done["checked"])
        print(f"Restored. This machine is now the controller '{done['node']}'.")
        for line in auditlogs.in_words(done["audit"]):
            print(line)
    else:
        if not args.force:
            peers = json.loads(rebuild.state_of(data)[0].meta("peers") or "{}")
            voters = rebuild.state_of(data)[4]
            for voter in voters:
                url = str(peers.get(voter, ""))
                host, _, port = url.removeprefix("https://").rpartition(":")
                if voter != config.node.id and host and _answers(host, int(port)):
                    print(
                        f"{voter} answers at {host}. If enough voters run, the cluster needs "
                        "no recovery; two histories could come out of this. Use --force only "
                        "if you know it is cut off for good.",
                        file=sys.stderr,
                    )
                    return 1
        print("Carry on with this node alone only if the other voters are gone for good.")
        print("Changes they accepted after this node last heard from them are lost.")
        if not _confirm(args, "Carry on with this node alone?"):
            return 1
        done = rebuild.recover_quorum(data, config.node.id)
        _give_back(data, owner)
        print(f"Done. Given up for now: {', '.join(done['given_up']) or 'none'}.")
        if not done["can_add_nodes"]:
            print("This node does not hold the certificate authority: it cannot add nodes.")
    if done["interrupted_jobs"]:
        print(f"{done['interrupted_jobs']} job(s) that were running are marked as failed.")
    if done.get("cancelled_jobs"):
        print(
            f"{done['cancelled_jobs']} scheduled job(s) are cancelled: they may have run "
            "since the copy was made."
        )
    print("Start OpsTend: sudo systemctl start opstend")
    return 0
