"""`opstend plan`, `opstend apply` and `opstend fingerprint`."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import hashlib
import logging
import os
import ssl
import sys
import time
from pathlib import Path

import httpx
import yaml
from pydantic import ValidationError

from opstend import webtls
from opstend.client import ApiError, Client, pinned_certificate
from opstend.declare import apply as engine
from opstend.declare.schema import File, load
from opstend.onboarding.scan import certificate_fingerprint
from opstend.refusals import plain

LOCAL_CONFIG = Path("/etc/opstend/opstend.yaml")
LOCAL_CERT = Path("/etc/opstend/tls.crt")
SETUP_CODE = Path("/var/lib/opstend/setup-code")


def local_url() -> str:
    """The web app of the OpsTend on this machine, wherever its configuration puts it."""
    port = "8443"
    with contextlib.suppress(OSError, ValueError, yaml.YAMLError):
        listen = (yaml.safe_load(LOCAL_CONFIG.read_text()) or {}).get("listen") or {}
        port = str(listen.get("web") or port).rpartition(":")[2]
    return f"https://127.0.0.1:{port}"


SYMBOLS = {"create": "+", "move": "→", "differs": "!", "unchanged": " "}


def add_commands(sub: argparse._SubParsersAction) -> None:
    for name, text in (
        ("plan", "show what `apply` would change"),
        ("apply", "set up or change an OpsTend as described in a YAML file"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("-f", "--file", required=True, help="the YAML file")
        p.add_argument("--url", help="the web app (default: the one on this machine)")
        p.add_argument(
            "--fingerprint", help="SHA-256 fingerprint of its certificate, if self-signed"
        )
        p.add_argument("--token-file", help="API token; or set OPSTEND_TOKEN")
        p.add_argument("--user", help="sign in with a user instead of a token")
        p.add_argument("--password-file", help="its password; or OPSTEND_PASSWORD, or a prompt")
        p.add_argument(
            "--setup-code", help="for a fresh installation (read automatically on the node)"
        )
        if name == "apply":
            p.add_argument("-y", "--yes", action="store_true", help="do not ask before applying")
    fp = sub.add_parser("fingerprint", help="show the identity of a host before adding it")
    fp.add_argument("kind", choices=["ssh", "https"])
    fp.add_argument("address")
    fp.add_argument("--port", type=int, help="default: 22 (ssh), 8443 (https)")


async def _certificate(args: argparse.Namespace) -> str | None:
    if args.fingerprint:
        return await pinned_certificate(args.url, args.fingerprint)
    if args.url == local_url() and LOCAL_CERT.exists():
        # On the node itself: trust exactly the certificates the web app may present.
        found = [
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(file.read_text())).hexdigest()
            for file in webtls.presented(LOCAL_CERT)
        ]
        if found:
            return await pinned_certificate(args.url, *found)
    return None  # the system's trust store


def _password(args: argparse.Namespace) -> str:
    if args.password_file:
        return Path(args.password_file).read_text().strip()
    return os.environ.get("OPSTEND_PASSWORD") or getpass.getpass(f"Password for {args.user}: ")


def _setup_code(args: argparse.Namespace) -> str:
    if args.setup_code:
        return str(args.setup_code)
    try:
        return SETUP_CODE.read_text().strip()
    except OSError as exc:
        raise ApiError(
            401, "this OpsTend is not set up yet: pass --setup-code (sudo opstend setup-code)"
        ) from exc


async def _sign_in(
    client: Client, args: argparse.Namespace, file: File, base: Path, change: bool
) -> bool:
    """Signed in and ready for the rest of the file; False when nothing is left to do."""
    token = os.environ.get("OPSTEND_TOKEN")
    if args.token_file:
        token = Path(args.token_file).read_text().strip()
    session = await client.session()
    if session.get("setup"):
        if file.setup is None:
            raise ApiError(409, "this OpsTend is not set up yet: add a 'setup:' section")
        if file.setup.join:
            print("+ setup: join the existing OpsTend of the connection code")
            if not change:
                return False
            await client.post(
                "/api/setup/join",
                {
                    "code": _setup_code(args),
                    "connection_code": file.setup.join.read(base),
                    "name": file.setup.name,
                },
            )
            print("✓ setup: joined; the node restarts. Sign in there with your existing account.")
            return False
        admin = file.setup.admin
        if admin is None:
            raise ApiError(422, "setup needs 'admin' or 'join'")
        print(f"+ setup: create the first administrator {admin.name}")
        if not change:
            print("  (the rest of the plan can be shown once the account exists)")
            return False
        await client.create_first_admin(
            admin.name, admin.password.read(base), _setup_code(args), directory=admin.directory
        )
        print("✓ setup")
        return True
    if session.get("joining"):
        raise ApiError(503, "the node is still receiving the cluster's state; try again shortly")
    if token:
        client.http.headers["authorization"] = f"Bearer {token}"
        return True
    user = args.user or (file.setup.admin.name if file.setup and file.setup.admin else None)
    if not user:
        raise ApiError(401, "set OPSTEND_TOKEN, or pass --token-file or --user")
    if file.setup and file.setup.admin and not args.user and not args.password_file:
        password = file.setup.admin.password.read(base)
    else:
        args.user = user
        password = _password(args)
    await client.login(user, password)
    return True


def _show(changes: list[engine.Change]) -> None:
    if not changes:
        print("The file describes nothing to add.")
    for c in changes:
        print(f"{SYMBOLS[c.op]} {c.section}/{c.name}: {c.detail}")
    pending = sum(c.pending for c in changes)
    notes = sum(c.op == "differs" for c in changes)
    print(f"{pending} change(s), {notes} difference(s) that are not applied automatically.")


async def _wait_until_up(url: str, cert: str | None) -> None:
    end = time.monotonic() + 90
    while True:
        try:
            async with Client(url, cert_pem=cert) as client:
                await client.session()
            return
        except httpx.HTTPError:
            if time.monotonic() > end:
                raise
            await asyncio.sleep(2)


async def _run(args: argparse.Namespace, change: bool) -> int:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    path = Path(args.file)
    file = load(path)
    base = path.resolve().parent
    args.url = args.url or local_url()
    cert = await _certificate(args)
    async with Client(args.url, cert_pem=cert) as client:
        if not await _sign_in(client, args, file, base, change):
            return 0
        changes = await engine.plan(client, file, base)
        _show(changes)
        if not change or not any(c.pending for c in changes):
            return 0
        if not args.yes:
            if not sys.stdin.isatty():
                print("Run with --yes to apply without asking.", file=sys.stderr)
                return 2
            if input("Apply these changes? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        await engine.apply(client, changes, print)
    return 0


def run_plan_or_apply(args: argparse.Namespace) -> int:
    try:
        return asyncio.run(_run(args, change=args.command == "apply"))
    except ValidationError as exc:
        print(f"{args.file} is not valid:", file=sys.stderr)
        for error in exc.errors():
            place = ".".join(str(p) for p in error["loc"]) or "file"
            print(f"  {place}: {plain(error['msg'])}", file=sys.stderr)
        return 2
    except (ApiError, ValueError, OSError, httpx.HTTPError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def run_fingerprint(args: argparse.Namespace) -> int:
    async def read() -> str:
        if args.kind == "ssh":
            from opstend.onboarding.ssh import host_key

            return str((await host_key(args.address, args.port or 22))["fingerprint"])
        return (await certificate_fingerprint(args.address, args.port or 8443))[0]

    try:
        print(asyncio.run(read()))
    except (OSError, TimeoutError, RuntimeError) as exc:
        print(f"Error: {exc or 'the host does not answer'}", file=sys.stderr)
        return 1
    print(
        "Compare it with the value shown on that machine itself before you use it.", file=sys.stderr
    )
    return 0
