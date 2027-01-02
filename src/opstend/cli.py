"""`opstend` command line."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import secrets
import ssl
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend import __version__

RESTART_EXIT = 75


def _serve(args: argparse.Namespace, demo: bool) -> int:
    """The service. Under systemd or OpenRC, one that keeps failing to start is started
    again less and less often (`start_pause`)."""
    if demo or sys.stderr.isatty():
        return _web(args, demo)
    from opstend import start_pause
    from opstend.config import Config

    data = Path(Config().data_dir)
    with contextlib.suppress(Exception):  # a broken configuration fails in the start itself
        data = Path(Config.load(args.config).data_dir)
    return start_pause.run(data, lambda: _web(args, demo, data))


def _web(args: argparse.Namespace, demo: bool, data: Path | None = None) -> int:
    import uvicorn

    from opstend import tlsgroups
    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    config = Config.load(args.config)
    scale = getattr(args, "scale", 0) if demo else 0
    rt = Runtime(config, demo=demo, demo_delay=args.demo_delay if demo else 0.6, scale=scale)
    host, _, port = (args.listen or config.listen.web).rpartition(":")
    tls: dict[str, Any] = {}
    if args.tls_cert and args.tls_key:
        rt.web_certificate_file, rt.web_key = Path(args.tls_cert), Path(args.tls_key)
        rt.web_certificate, key = _web_files(
            Path(config.data_dir), rt.web_certificate_file, rt.web_key
        )
        tls = {"ssl_certfile": str(rt.web_certificate), "ssl_keyfile": str(key)}
    config_web = uvicorn.Config(
        build_app(rt),
        host=host or "127.0.0.1",
        port=int(port),
        log_level="info",
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=5,
        **tls,
    )
    # The post-quantum hybrid key exchange first; older clients still get in.
    tlsgroups.load_public(config_web)
    rt.web_context = config_web.ssl

    class Server(uvicorn.Server):
        async def startup(self, sockets: Any = None) -> None:
            await super().startup(sockets=sockets)
            if self.started and data is not None:
                from opstend import start_pause

                start_pause.started(data)

    server = Server(config_web)

    # A start that fails for an expected reason has said it in one line: the traceback the
    # web server would add says nothing more. Every other failed start keeps its own.
    def said_already(record: logging.LogRecord) -> bool:
        return not (rt.join_refused and record.getMessage().startswith("Traceback"))

    logging.getLogger("uvicorn.error").addFilter(said_already)
    rt.restart_hook = lambda: setattr(server, "should_exit", True)
    try:
        server.run()
    finally:
        logging.getLogger("uvicorn.error").removeFilter(said_already)
    # A non-zero exit makes systemd (Restart=on-failure) and OpenRC start us again.
    return RESTART_EXIT if rt.restart_requested else 0


CANNOT_TELL = 3  # no store here, or it cannot be read


def _newer_settings(args: argparse.Namespace) -> int:
    import sqlite3
    from pathlib import Path

    from opstend.config import Config
    from opstend.workloads import going_back

    try:
        data = Path(Config.load(args.config).data_dir)
        found = going_back.lost(going_back.Reader(data / "state.db"), args.than)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"cannot tell: {type(exc).__name__}", file=sys.stderr)
        return CANNOT_TELL
    if args.json:
        print(json.dumps(found))
    else:
        for name, code in found:
            print(f"{name}: {going_back.what(code)}")
    return 0


def _self_update(args: argparse.Namespace) -> int:
    from opstend import __version__
    from opstend.config import Config
    from opstend.updates import selfupdate

    if args.background:
        if not args.version:
            print("--background needs --version")
            return 2
        try:
            print(selfupdate.start_in_background(args.version))
        except selfupdate.UpdateError as exc:
            print(f"update failed: {exc}")
            return 1
        return 0
    layout = selfupdate.Layout()
    updater = selfupdate.SelfUpdater(layout, __version__)

    def failed(message: str) -> int:
        print(f"update failed: {message}")
        if args.version and not args.check:  # the node that asked waits for an answer
            with contextlib.suppress(OSError):
                selfupdate.write_result(layout.root, args.version, False, message)
        return 1

    import httpx

    try:
        rel = updater.find(args.version) if args.version else updater.check(args.channel)
    except (httpx.HTTPError, selfupdate.UpdateError, ValueError) as exc:
        return failed(f"could not read the releases: {exc}")
    if rel is None:
        # Asked for what already runs: a leader that took over asks again about a node
        # that just updated itself. A failure here would replace how that update went.
        if args.version and args.version != __version__:
            return failed(f"version {args.version} is not available as a newer signed release")
        print(f"opstend {__version__} is up to date")
        return 0
    if args.check:
        print(f"update available: {__version__} -> {rel.version}")
        return 0
    config = Config.load("/etc/opstend/opstend.yaml")
    port = config.listen.web.rpartition(":")[2]
    updater.announce_seconds = config.updates.announce_seconds
    updater.holds = Path(config.data_dir) / selfupdate.HOLDS
    health_url = args.health_url or f"https://127.0.0.1:{port}/api/session"
    try:
        print(f"updated to {updater.apply(rel, health_url)}")
    except Exception as exc:  # apply wrote the result already
        print(f"update failed: {exc}")
        return 1
    return 0


def _check(args: argparse.Namespace) -> int:
    from opstend.config import Config

    config = Config.load(args.config)
    print(json.dumps(config.model_dump(mode="json"), indent=2))
    return 0


def _verify_scanner(args: argparse.Namespace) -> int:
    import asyncio
    from dataclasses import asdict

    from opstend.security import images, scanner_trust

    if args.version or args.index:
        try:
            entry = asyncio.run(
                scanner_trust.candidate(
                    args.version or "", args.index or "", args.registry or scanner_trust.REGISTRY
                )
            )
        except Exception as exc:
            print(json.dumps({"verified": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}))
            return 1
        print(json.dumps({"verified": True, "approve": entry}, indent=2))
        return 0
    status = scanner_trust.assess(images.TRIVY)
    print(json.dumps(asdict(status), indent=2))
    return 0 if status.state == "verified" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opstend", description="OpsTend node")
    parser.add_argument("--version", action="version", version=f"opstend {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run this node (web app, API, automation)")
    serve.add_argument("--config", default="/etc/opstend/opstend.yaml")
    serve.add_argument("--listen", help="host:port for the web app, overrides the config")
    serve.add_argument("--tls-cert")
    serve.add_argument("--tls-key")
    serve.add_argument("--demo", action="store_true", help="run with example data")
    serve.add_argument("--demo-delay", type=float, default=0.6)

    demo = sub.add_parser("demo", help="try OpsTend with example data on http://127.0.0.1:8080")
    demo.add_argument("--listen", default="127.0.0.1:8080")
    demo.add_argument("--config", default=None)
    demo.add_argument("--tls-cert")
    demo.add_argument("--tls-key")
    demo.add_argument("--demo-delay", type=float, default=0.6)
    demo.add_argument(
        "--scale", type=int, default=0, metavar="MACHINES",
        help="add this many machines with VMs, updates and findings, and 50 applications",
    )  # fmt: skip

    sub.add_parser("agent", help="run the privileged host agent (root, Unix socket only)")

    older = sub.add_parser(
        "newer-settings",
        help="list what an earlier version would not keep of what is stored here (root)",
    )
    older.add_argument("--than", required=True, help="the earlier version")
    older.add_argument("--json", action="store_true", help="names and codes as JSON")
    older.add_argument("--config", default="/etc/opstend/opstend.yaml")

    upd = sub.add_parser("self-update", help="install a newer signed release (root)")
    upd.add_argument("--check", action="store_true", help="only report whether an update exists")
    upd.add_argument("--version", help="install exactly this version")
    upd.add_argument("--channel", default="stable", choices=["stable", "preview"])
    upd.add_argument("--health-url", help="default: the local web app")
    upd.add_argument(
        "--background", action="store_true", help="start it apart from the running service"
    )

    sub.add_parser(
        "prepare-containers", help="install Podman and user namespaces for workloads (root)"
    )

    sub.add_parser("ssh-keys-only", help="allow SSH sign-in with keys only (root)")
    sub.add_parser("vpn-apply", help="apply a VPN configuration given as JSON on stdin (root)")
    sub.add_parser("vpn-up", help="bring up the stored VPN configuration (root, used at boot)")
    sub.add_parser("vpn-status", help="show VPN peers and handshakes as JSON (root)")
    sub.add_parser("vpn-keygen", help="create this host's VPN key and print the public key (root)")

    sub.add_parser("isolate", help="rebuild the firewall around workload networks (root)")
    sub.add_parser(
        "container-dns",
        help="let containers resolve names on a Proxmox host; print what changed (root)",
    )
    sub.add_parser(
        "container-dns-check",
        help="the same, only printing what stood in the way (root)",
    )
    sub.add_parser(
        "id-range-widen",
        help="widen a too small range of user ids for application containers "
        "(the approved change as JSON on stdin, root)",
    )
    sub.add_parser(
        "router-apply", help="set the blocks between networks of this router (JSON on stdin, root)"
    )
    sub.add_parser(
        "entry-apply",
        help="set the firewall rules of the public entry on this host (JSON on stdin, root)",
    )
    sub.add_parser(
        "entry-forward-apply",
        help="set the TCP and UDP ports the public entry forwards on this host (JSON on stdin, root)",
    )
    sub.add_parser(
        "uses-apply",
        help="set the ways of applications to the services they use on this host (JSON on stdin, root)",
    )
    sub.add_parser(
        "reach-probe",
        help="which names (on port 443) or TCP targets given as JSON on stdin this machine reaches",
    )
    sub.add_parser(
        "ingress-probe",
        help="check a published workload TCP port on this host (JSON on stdin, root)",
        description="Supply workload, address and port as JSON on stdin. Set backend_ready to false "
        "during a delayed first start to check only the forwarder and its published port.",
    )
    sub.add_parser(
        "entry-requests",
        help="count the requests in the public entry's access log (JSON on stdin, root)",
    )
    sub.add_parser(
        "entry-certificate",
        help="read the certificate of a published target in a private network (JSON on stdin, root)",
    )
    sub.add_parser(
        "service-address", help="add or release a workload's fixed address (JSON on stdin, root)"
    )
    sub.add_parser(
        "build-source",
        help="fetch the source of one commit for an image build, or remove it (JSON on stdin, root)",
    )
    sub.add_parser("host-zfs-boot", help="manage update boot environments (JSON on stdin, root)")
    pve_token = sub.add_parser(
        "proxmox-token",
        help="create OpsTend's role, user and API token on this Proxmox VE server and print them (root)",
    )
    pve_token.add_argument(
        "--prune",
        metavar="NAME",
        help="remove OpsTend's other API tokens and keep this one (after it was stored)",
    )
    pve_firewall = sub.add_parser(
        "proxmox-firewall",
        help="arm, confirm or take back the way back of a firewall change on this Proxmox VE "
        "server (JSON on stdin, root)",
    )
    pve_firewall.add_argument("--rollback", metavar="ID", help=argparse.SUPPRESS)
    sub.add_parser(
        "openbao-rights",
        help="give OpsTend's policy in the OpenBao on this host its rights, over OpenBao's "
        "local socket (JSON on stdin, root)",
    )
    sub.add_parser(
        "resolver-apply",
        help="ask the Directory for the names of its zone on this host (JSON on stdin, root)",
    )
    sub.add_parser(
        "proxmox-repositories",
        help="switch APT between Proxmox's enterprise and no-subscription repositories "
        "(JSON on stdin, root)",
    )
    sub.add_parser(
        "guest-vm",
        help="create, finish or remove a service's own VM on this Proxmox VE server "
        "(JSON on stdin, root)",
    )
    sub.add_parser(
        "libvirt-vm",
        help="create, finish or remove a service's own VM with libvirt on this host "
        "(JSON on stdin, root)",
    )
    sub.add_parser(
        "guest-forward",
        help="pass a port of this server on to a virtual machine it runs with libvirt "
        "(JSON on stdin, root)",
    )
    sub.add_parser(
        "config-address",
        help="write this node's followed address into its configuration (JSON on stdin, root)",
    )
    where = sub.add_parser(
        "node-address",
        help="after a change of addresses: tell this machine where another node is now (root)",
    )
    where.add_argument("node", help="the other node's name")
    where.add_argument("address", help="its address now")
    where.add_argument("--config", default="/etc/opstend/opstend.yaml")
    sub.add_parser(
        "boot-start",
        help="before the containers at boot: firewall, then what may start (root)",
    )
    sub.add_parser(
        "boot-containers",
        help="start the containers that boot-start left to do (root)",
    )
    sub.add_parser(
        "directory-vm",
        help="create, finish or remove the Directory's own VM on this Proxmox VE server "
        "(JSON on stdin, root)",
    )
    core = sub.add_parser(
        "core-guest",
        help="OpsTend's own container on this Proxmox VE server: make it, move the controller "
        "into it, take the move back (JSON on stdin, root)",
    )
    core.add_argument(
        "--run",
        nargs="+",
        metavar="STEP",
        help="a step of the host's own timers (work, poll, deadline, sweep) and the move's id",
    )
    facts = sub.add_parser(
        "memory-facts",
        help="say who holds the memory of this host (reads only; root)",
    )
    facts.add_argument("--quick", action="store_true", help="only free memory and guest settings")
    facts.add_argument(
        "--events", action="store_true", help='only what was ended since {"since": …} on stdin'
    )
    guard = sub.add_parser(
        "memory-guard-apply",
        help="what the kernel ends first on this host: look, switch on or off "
        "(JSON on stdin, root)",
    )
    guard.add_argument("--inspect", action="store_true", help="only look, write nothing")
    sub.add_parser(
        "lxc-guest",
        help="containers of applications on this Proxmox VE server: make, start, stop, "
        "check and remove them (JSON on stdin, root)",
    )
    sub.add_parser(
        "directory-serve",
        help="install or check FreeIPA in the Directory's own VM (JSON on stdin, root)",
    )
    sub.add_parser(
        "realm-apply",
        help="enroll this host in the Directory's realm, or leave it (JSON on stdin, root)",
    )
    sub.add_parser("backup-delete", help="delete one backup from this host (JSON on stdin, root)")
    sub.add_parser(
        "backup-store",
        help="keep the backups on this host in restic repositories (JSON on stdin, root)",
    )
    sub.add_parser(
        "offsite", help="copy backups to storage outside the fleet and back (JSON on stdin, root)"
    )
    sub.add_parser(
        "volume-room",
        help="measure a volume and the free space beside another (JSON on stdin, root)",
    )
    sub.add_parser(
        "volume-aside",
        help="keep a copy of the data a restore overwrites (JSON on stdin, root)",
    )
    back = sub.add_parser(
        "volume-aside-back",
        help="put the data kept from before a restore back into a volume (root)",
    )
    back.add_argument("copy", help="the kept copy, opstend-aside-…")
    back.add_argument("volume", help="the application's volume, opstend-<application>-<name>")
    back.add_argument(
        "--replace", action="store_true", help="yes: what the volume holds now is not kept"
    )
    sub.add_parser(
        "storage-mounts",
        help="say whether the file systems of the volumes are mounted (reads only, root)",
    )
    sub.add_parser(
        "storage-facts",
        help="say how the disks of this host are divided (reads only; root)",
    )
    sub.add_parser(
        "volume-owner",
        help="give a volume's files to the user range of its container (JSON on stdin, root)",
    )
    for name, text in (("volume-export", "write"), ("volume-import", "read")):
        volume = sub.add_parser(name, help=f"{text} a workload volume as a stream (root)")
        volume.add_argument("volume")

    off = sub.add_parser(
        "second-factor-off",
        help="turn off a person's second factor when phone and recovery codes are lost (root)",
    )
    off.add_argument("user")
    off.add_argument("--config", default="/etc/opstend/opstend.yaml")

    reset = sub.add_parser(
        "emergency-reset",
        help="set a new password for the emergency account when it is lost (root, on a node with a vote)",
    )
    reset.add_argument(
        "--user", default=None, help="another local administrator instead of the emergency account"
    )
    reset.add_argument(
        "--confirm", default="", help="the word to type for confirmation, for scripts"
    )
    reset.add_argument("--config", default="/etc/opstend/opstend.yaml")

    from opstend.disaster import cli as disaster_cli

    disaster_cli.add_parser(sub)

    code = sub.add_parser("setup-code", help="show the code that sets up a new installation (root)")
    code.add_argument("--config", default="/etc/opstend/opstend.yaml")

    carry = sub.add_parser(
        "carrier",
        help="a join code for the Proxmox server that carries OpsTend's own guest (root)",
    )
    carry.add_argument("--config", default="/etc/opstend/opstend.yaml")
    carry.add_argument("--node", default="", help="the node id the server will have")
    carry.add_argument("--address", default="", help="and its address")
    carry.add_argument("--vmid", default="", help="the Proxmox number of this guest")
    carry.add_argument("--guest", default="", help="and its name there")
    carry.add_argument("--joined", action="store_true", help="say whether it has joined")

    island = sub.add_parser(
        "island",
        help="show what this node did for its own machine while cut off from the cluster (root)",
    )
    island.add_argument("--config", default="/etc/opstend/opstend.yaml")

    cert = sub.add_parser(
        "web-certificate",
        help="show the web app's certificate, or make a new one for this machine's addresses",
    )
    cert.add_argument("--renew", action="store_true", help="replace it (root)")
    cert.add_argument(
        "--own", action="store_true", help="stop using OpsTend's web authority here (root)"
    )
    cert.add_argument("--address", action="append", default=[], help="a further name or address")
    cert.add_argument("--folder", default="/etc/opstend")
    cert.add_argument("--config", default="/etc/opstend/opstend.yaml")

    from opstend.declare.cli import add_commands

    add_commands(sub)

    verify = sub.add_parser(
        "verify-scanner",
        help="check the pinned vulnerability scanner (Trivy) against upstream's signature, "
        "or a candidate release before it is approved",
    )
    verify.add_argument("--version", help="candidate: the release, like 0.77.0")
    verify.add_argument("--index", help="candidate: digest of its multi-architecture index")
    verify.add_argument("--registry", help="read the evidence from this registry or mirror")

    check = sub.add_parser("check-config", help="validate the configuration file")
    check.add_argument("--config", default="/etc/opstend/opstend.yaml")

    panel = sub.add_parser("panel", help="tools for service builders: the pages an adapter brings")
    panel_sub = panel.add_subparsers(dest="panel_command", required=True)
    panel_check = panel_sub.add_parser(
        "check",
        help="check the panel of an adapter file (exit 0 valid, 1 with one line per problem)",
    )
    panel_check.add_argument(
        "adapter", help="the adapter file, e.g. integration/opstend/adapter.yaml"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if (sys.argv[1:] if argv is None else argv) == ["lxc-guest"]:
        # Asked many times for one job, often while an application stands: nothing else
        # is loaded, which would take longer than most of its answers.
        from opstend.proxmox import lxc_guest

        return lxc_guest.cli()
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("OPSTEND_DEBUG") else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.command == "serve":
        return _serve(args, demo=args.demo)
    if args.command == "demo":
        return _serve(args, demo=True)
    if args.command == "agent":
        from opstend.agent import main as agent_main

        return agent_main()
    if args.command == "check-config":
        return _check(args)
    if args.command == "panel":
        from opstend.workloads import panel

        problems = panel.check_file(Path(args.adapter))
        for problem in problems:
            print(problem)
        if not problems:
            print("The panel is valid.")
            if needed := panel.needs(Path(args.adapter)):
                print(
                    f"It uses panel 1.1 (a section id or draw): OpsTend {needed} or newer reads "
                    "this file, an earlier one refuses it."
                )
        return 1 if problems else 0
    if args.command == "verify-scanner":
        return _verify_scanner(args)
    if args.command == "setup-code":
        return _setup_code(args)
    if args.command == "carrier":
        return _carrier(args)
    if args.command == "web-certificate":
        return _web_certificate(args)
    if args.command == "island":
        return _island(args)
    if args.command == "recovery":
        from opstend.disaster import cli as disaster_cli

        return disaster_cli.run(args)
    if args.command == "second-factor-off":
        return _second_factor_off(args)
    if args.command == "emergency-reset":
        return _emergency_reset(args)
    if args.command in ("plan", "apply"):
        from opstend.declare.cli import run_plan_or_apply

        return run_plan_or_apply(args)
    if args.command == "fingerprint":
        from opstend.declare.cli import run_fingerprint

        return run_fingerprint(args)
    if args.command == "self-update":
        return _self_update(args)
    if args.command == "newer-settings":
        return _newer_settings(args)
    if args.command.startswith("vpn-"):
        return _vpn(args.command)
    if args.command in ("container-dns", "container-dns-check"):
        from opstend.workloads import container_dns

        problem = container_dns.keep_up()
        # A check leaves the changes to whoever writes them into the audit log.
        for line in container_dns.report() if args.command == "container-dns" else []:
            print(line)
        if problem:
            print(container_dns.said(problem))
        return 0
    if args.command == "isolate":
        import socket
        import subprocess

        from opstend.workloads import hostprep, isolation, prep_diagnostics

        try:
            print(isolation.apply())
        except hostprep.PackagePreparationError as exc:
            # What is missing in plain words; the job shows it, not a traceback.
            print(prep_diagnostics.message(exc.failure, socket.gethostname()), file=sys.stderr)
            return int(exc.failure)
        except subprocess.CalledProcessError as exc:
            said = (exc.stderr or "").strip() if isinstance(exc.stderr, str) else ""
            print(f"{exc.cmd[0]}: {said[-600:] or exc.returncode}", file=sys.stderr)
            return 1
        return 0
    if args.command == "id-range-widen":
        import json
        import socket

        from opstend.i18n import tr
        from opstend.workloads import hostprep

        try:
            print("; ".join(hostprep.widen(json.loads(sys.stdin.read(4096)))))
        except hostprep.RangeChanged:
            print(
                tr(
                    "The range of user ids on {host} is no longer as it was when this was "
                    "approved, so nothing was changed. Try again.",
                    host=socket.gethostname(),
                ),
                file=sys.stderr,
            )
            return 1
        return 0
    if args.command == "router-apply":
        from opstend.network import router

        print(router.apply(router.State.model_validate_json(sys.stdin.read(64 * 1024))))
        return 0
    if args.command == "entry-apply":
        from opstend.entry import hostside

        print(hostside.apply(hostside.HostRules.model_validate_json(sys.stdin.read(256 * 1024))))
        return 0
    if args.command == "entry-forward-apply":
        import json
        import subprocess

        from opstend.entry import forward, hostside

        forwards = forward.Forwards.model_validate_json(sys.stdin.read(256 * 1024))
        try:
            if forwards.look:
                print(json.dumps({"bridged": hostside.bridged(forwards.forwards)}))
                return 0
            applied = hostside.apply_forwards(forwards)
        except (subprocess.CalledProcessError, RuntimeError, OSError) as exc:
            print(getattr(exc, "stderr", None) or exc, file=sys.stderr)
            return 1
        print(json.dumps({"forwards": applied}))
        return 0
    if args.command == "uses-apply":
        from opstend.entry import hostside

        rules = hostside.HostRules.model_validate_json(sys.stdin.read(256 * 1024))
        print(hostside.apply(rules, hostside.USES))
        return 0
    if args.command == "reach-probe":
        import json

        from opstend import reach

        wanted = reach.Request.model_validate_json(sys.stdin.read(64 * 1024))
        print(json.dumps(reach.answer(wanted)))
        return 0
    if args.command == "ingress-probe":
        import json

        from opstend import i18n
        from opstend.workloads import ingress

        problem = ingress.probe(ingress.Probe.model_validate_json(sys.stdin.read(4096)))
        if problem:
            print(json.dumps(i18n.with_text({}, "problem", problem)))
            return 1
        return 0
    if args.command == "entry-certificate":
        import signal

        from opstend.entry import trust

        signal.alarm(trust.LIMIT)  # a target that answers slowly holds nothing up
        look = trust.Look.model_validate_json(sys.stdin.read(64 * 1024))
        print(trust.look(look).model_dump_json())
        return 0
    if args.command == "entry-requests":
        import json

        from opstend.entry import hostside

        asked = hostside.Counting.model_validate_json(sys.stdin.read(256 * 1024))
        print(json.dumps(hostside.count(asked)))
        return 0
    if args.command == "service-address":
        from opstend.workloads import address

        print(address.apply(address.Request.model_validate_json(sys.stdin.read(4096))))
        return 0
    if args.command == "offsite":
        from opstend.workloads import offsite

        return offsite.cli()
    if args.command == "proxmox-repositories":
        from opstend.workloads import proxmox_repos

        return proxmox_repos.cli()
    if args.command == "host-zfs-boot":
        from opstend.updates import zfs_boot

        return zfs_boot.cli()
    if args.command == "proxmox-token":
        from opstend.proxmox import hostside as pve_host

        return pve_host.cli(prune_keep=args.prune)
    if args.command == "proxmox-firewall":
        from opstend.proxmox import firewall_guard

        return firewall_guard.cli(rollback=args.rollback)
    if args.command == "realm-apply":
        from opstend import realm

        return realm.cli()
    if args.command == "openbao-rights":
        from opstend import openbao_rights

        return openbao_rights.cli()
    if args.command == "resolver-apply":
        from opstend import resolver

        return resolver.cli()
    if args.command == "guest-vm":
        from opstend.proxmox import guest_vm

        return guest_vm.cli()
    if args.command == "libvirt-vm":
        from opstend import libvirt_vm

        return libvirt_vm.cli()
    if args.command == "guest-forward":
        from opstend.workloads import host_forward

        return host_forward.cli()
    if args.command == "config-address":
        from opstend.cluster import own_address

        return own_address.cli()
    if args.command == "node-address":
        from opstend.cluster import moved

        return moved.command(args.config, args.node, args.address)
    if args.command == "boot-start":
        from opstend.workloads import bootgate

        return bootgate.boot_start("/etc/opstend/opstend.yaml")
    if args.command == "boot-containers":
        from opstend.workloads import bootgate

        return bootgate.boot_containers()
    if args.command == "directory-vm":
        from opstend.proxmox import directory_vm

        return directory_vm.cli()
    if args.command == "core-guest":
        from opstend.proxmox import core_guest

        return core_guest.cli(run=args.run)
    if args.command == "lxc-guest":
        from opstend.proxmox import lxc_guest

        return lxc_guest.cli()
    if args.command == "memory-guard-apply":
        from opstend.memory_guard import apply, inspect

        return inspect.cli() if args.inspect else apply.cli()
    if args.command == "memory-facts":
        from opstend.memory_guard import collect

        return collect.cli(args.events, args.quick)
    if args.command == "directory-serve":
        from opstend import directory_serve

        return directory_serve.cli()
    if args.command == "build-source":
        from opstend.builder import hostside as build_host

        return build_host.cli_source()
    if args.command == "backup-store":
        from opstend.workloads import backup_store, sparse_restore

        return backup_store.cli(sparse_restore)
    if args.command == "backup-delete":
        from opstend.workloads import transfer

        return transfer.cli_delete_backup()
    if args.command == "volume-room":
        from opstend.workloads import transfer

        return transfer.cli_room()
    if args.command == "volume-aside":
        from opstend.workloads import volume_aside

        return volume_aside.cli()
    if args.command == "volume-aside-back":
        from opstend.workloads import volume_aside

        return volume_aside.cli_back(args.copy, args.volume, args.replace)
    if args.command == "storage-mounts":
        from opstend.workloads import storage_mounts

        return storage_mounts.cli()
    if args.command == "storage-facts":
        from opstend import host_storage

        return host_storage.cli()
    if args.command == "volume-owner":
        from opstend.workloads import volume_owner

        return volume_owner.cli()
    if args.command in ("volume-export", "volume-import"):
        from opstend.workloads import transfer

        run = transfer.cli_export if args.command == "volume-export" else transfer.cli_import
        return run(args.volume)
    if args.command == "ssh-keys-only":
        from opstend import ssh_keys

        return ssh_keys.main()
    if args.command == "prepare-containers":
        import socket
        import subprocess

        from opstend.workloads import hostprep, prep_diagnostics

        try:
            print("; ".join(hostprep.prepare()))
        except hostprep.PackagePreparationError as exc:
            print(prep_diagnostics.message(exc.failure, socket.gethostname()), file=sys.stderr)
            return int(exc.failure)
        except subprocess.CalledProcessError as exc:
            said = (exc.stderr or b"").decode(errors="replace").strip()
            print(
                f"{' '.join(map(str, exc.cmd))}: {said[-600:] or exc.returncode}", file=sys.stderr
            )
            return 1
        return 0
    parser.print_help()
    return 2


def _web_files(data: Path, own: Path, own_key: Path) -> tuple[Path, Path]:
    """The certificate and key the web app serves: those of OpsTend's web authority
    where this node took one, else the files it was started with. A broken copy never
    keeps the web app from starting.
    """
    from opstend import webtls

    cert = webtls.served(data, own)
    if cert is not None:
        key = cert.with_name("tls.key")
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
            return cert, key
        except (OSError, ssl.SSLError) as exc:
            logging.getLogger("opstend").warning("using the own web certificate: %s", exc)
    return own, own_key


def _web_certificate(args: argparse.Namespace) -> int:
    from opstend import webtls
    from opstend.config import Config

    folder = Path(args.folder)
    try:
        if args.renew:
            configured = Config.load(args.config).node.address
            webtls.write(folder, [*webtls.own_addresses(configured), *args.address])
        pem = (folder / "tls.crt").read_bytes()
        data = webtls.DATA
        with contextlib.suppress(Exception):
            data = Path(Config.load(args.config).data_dir)
        if args.own:
            webtls.go_back(data)
        issued = webtls.served(data, folder / "tls.crt")
        if issued is not None:
            pem = issued.read_bytes()
        authority = webtls.fingerprint(issued.with_name("ca.crt").read_bytes()) if issued else None
        before = (data / webtls.ADOPTED).exists()
    except PermissionError:
        print("Run this with sudo.", file=sys.stderr)
        return 1
    print("names:       " + ", ".join(webtls.names(pem)))
    print("fingerprint: " + webtls.fingerprint(pem))
    if authority:
        print("authority:   " + authority)
    if args.own:
        print("Restart OpsTend to serve this certificate: sudo systemctl restart opstend")
        print("It takes one of the authority again when you turn it on in the web app.")
    if args.renew:
        print("Restart OpsTend to use it: sudo systemctl restart opstend")
        if before:
            print("This computer then takes a certificate of OpsTend's authority again.")
        else:
            print("Browsers and programs that trusted the old one must trust this one.")
    return 0


def _setup_code(args: argparse.Namespace) -> int:
    from pathlib import Path

    from opstend.config import Config
    from opstend.setup import CODE_FILE

    config = Config.load(args.config)
    try:
        code = (Path(config.data_dir) / CODE_FILE).read_text().strip()
    except FileNotFoundError:
        print("This node is already set up.", file=sys.stderr)
        return 1
    except PermissionError:
        print("Run this with sudo.", file=sys.stderr)
        return 1
    port = config.listen.web.rpartition(":")[2]
    print(code)
    print(f"https://{config.node.address}:{port}/#/setup?code={code}", file=sys.stderr)
    return 0


def _carrier(args: argparse.Namespace) -> int:
    """Asks the OpsTend running here through its local door (`api.carrier_api`)."""
    from pathlib import Path

    import httpx

    from opstend import carrier
    from opstend.api.carrier_api import PATH
    from opstend.config import Config

    config = Config.load(args.config)
    port = config.listen.web.rpartition(":")[2]
    data = Path(config.data_dir)
    try:
        key = carrier.key(data)
        context = ssl.create_default_context(cafile=str(Path(args.config).parent / "tls.crt"))
        with httpx.Client(verify=context, timeout=30, headers={carrier.HEADER: key}) as client:
            url = f"https://127.0.0.1:{port}{PATH}"
            if args.joined:
                answer = client.get(url).raise_for_status()
                print("yes" if answer.json()["joined"] else "no")
            else:
                body = {
                    "node": args.node,
                    "address": args.address,
                    "vmid": args.vmid,
                    "guest": args.guest,
                }
                print(client.post(url, json=body).raise_for_status().json()["token"])
    except (OSError, httpx.HTTPError) as exc:
        print(f"could not ask OpsTend: {exc}", file=sys.stderr)
        return 1
    return 0


def _island(args: argparse.Namespace) -> int:
    """The journal of island mode, also on a machine where nobody signs in."""
    from pathlib import Path

    from opstend.config import Config
    from opstend.selfmanage import island

    config = Config.load(args.config)
    path = Path(config.data_dir) / island.FILE
    try:
        exists = path.exists()
    except PermissionError:
        exists = True
    if exists and not os.access(path, os.R_OK):
        print("Run this with sudo.", file=sys.stderr)
        return 1
    journal = island.Journal(path if exists else None)
    data = journal.data
    if data.get("since") and not data.get("until"):
        print(f"Cut off from the cluster since {data['since']}; state from {data['state_from']}.")
    elif not journal.entries:
        print("Nothing to report: this node was not cut off, or it has handed everything back.")
    for entry in journal.entries:
        by = f" [{entry['by']}]" if entry.get("by") else ""
        print(f"{entry['at']}  {island.describe(entry)}{by}")
    if data.get("dropped"):
        print(f"{data['dropped']} older entries did not fit and were dropped.")
    for copy in data.get("backups", []):
        folder = f"/var/lib/opstend-backups/{copy['workload']}"
        if copy.get("format") == "restic":  # a snapshot in the application's repository
            where = f"{folder}/.repository, tag backup={copy['id']}"
        else:  # a full copy as plain files
            where = f"{folder}/{copy['id']}"
        print(f"Copy made while cut off: {where} ({copy['at']})")
    return 0


def _second_factor_off(args: argparse.Namespace) -> int:
    from opstend import service_folder
    from opstend.api.account import REQUEST
    from opstend.config import Config

    data = Config.load(args.config).data_dir
    try:
        if os.geteuid() != 0:
            raise PermissionError
        # The data directory is the service's: nothing in it is followed (see service_folder).
        with service_folder.Folder.data_dir(data) as top, top.folder("requests") as folder:
            folder.put(REQUEST, (args.user + "\n").encode())
    except PermissionError:
        print("Run this with sudo.", file=sys.stderr)
        return 1
    except service_folder.Unsafe as exc:
        print(f"Nothing was changed: {exc}.", file=sys.stderr)
        return 1
    print(f"The running service turns it off for {args.user} within a few seconds.")
    return 0


RESET_WORD = "reset"
RESET_WAIT = 30.0  # seconds the running service gets to pick the request up
RESET_TAKEN_WAIT = 60.0  # and to carry it out once it has taken it


def _on_terminal() -> bool:
    """Whether a secret can be shown to a person: output goes to a terminal, and the
    terminal itself can be opened (see `_show_secret`)."""
    try:
        os.close(os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY))
    except OSError:
        return False
    return sys.stdout.isatty()


def _show_secret(text: str) -> None:
    """Write to the terminal device itself, never to the output stream: a redirection,
    a pipe, a log of the service manager or `script` of a wrapper never sees it."""
    fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def _emergency_reset(args: argparse.Namespace) -> int:
    """A new random password for the emergency account. Like `second-factor-off`, this
    leaves a request in the data directory for the running service, which alone reaches
    the cluster's data. Unlike it, the answer comes back, because the password must be
    shown only when it is really set. The password is hashed here: the request holds no
    clear text, and the clear text is printed on the terminal and nowhere else.
    """

    from opstend import accounts, i18n, service_folder
    from opstend.api.auth import hash_password
    from opstend.config import Config
    from opstend.i18n import tr

    i18n.current.set(
        i18n.pick(
            os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG")
        )
    )

    def say(text: str, file: Any = None) -> None:
        print(text, file=file or sys.stdout)

    if os.geteuid() != 0:
        say(tr("Run this with sudo."), sys.stderr)
        return 1
    if not _on_terminal():
        say(
            tr(
                "The new password is shown on the terminal only, so that it cannot end up in a file or a log. Run this in a terminal."
            ),
            sys.stderr,
        )
        return 1
    data = Path(Config.load(args.config).data_dir)
    if args.user:
        say(
            tr(
                "This gives the account {user} a new random password, ends its sessions on every node and turns off its second factor.",
                user=args.user,
            )
        )
    else:
        say(
            tr(
                "This gives the emergency account a new random password, ends its sessions on every node and turns off its second factor."
            )
        )
    typed = args.confirm
    if not typed:
        say(tr("Type {word} to go on, anything else stops.", word=RESET_WORD))
        try:
            typed = input("> ")
        except EOFError:
            typed = ""
    if typed.strip().lower() != RESET_WORD:
        say(tr("Nothing was changed."))
        return 1

    password = accounts.new_password()
    request = {
        "id": secrets.token_hex(8),
        "user": args.user,
        "password_hash": hash_password(password),
    }
    # The data directory is the service's: nothing in it is followed (see service_folder).
    try:
        top = service_folder.Folder.data_dir(data)
        with top:
            folder = top.folder("requests")
    except service_folder.Unsafe as exc:
        say(f"{exc}.", sys.stderr)
        say(tr("Nothing was changed."), sys.stderr)
        return 1
    with folder:
        return _reset_through(folder, request, password, bool(args.user), say)


def _reset_through(
    folder: Any,
    request: dict[str, Any],
    password: str,
    named: bool,
    say: Callable[..., None],
) -> int:
    """Leave the reset request in `folder` and wait for the service's answer."""
    from opstend.api.account import RESET, RESET_ANSWER
    from opstend.i18n import tr

    folder.unlink(RESET_ANSWER, missing_ok=True)
    folder.put(RESET, json.dumps(request).encode())
    say(tr("Waiting for the OpsTend service on this machine to carry it out ..."))

    def answer() -> dict[str, Any] | None:
        try:
            found = json.loads(folder.read(RESET_ANSWER) or b"")
        except ValueError:
            return None
        return found if isinstance(found, dict) and found.get("id") == request["id"] else None

    result = _wait(answer, RESET_WAIT, lambda: not folder.exists(RESET))
    if result is None:
        try:
            folder.unlink(RESET)  # still untouched: withdraw it, so that it cannot happen later
        except FileNotFoundError:  # the service took it just now: wait for what it did
            result = _wait(answer, RESET_TAKEN_WAIT)
        else:
            say(
                tr(
                    "The OpsTend service did not answer. Is it running on this machine? Nothing was changed."
                )
            )
            return 1
    if result is None:
        say(
            tr(
                "The OpsTend service has not said whether it worked. Check its log and the audit log."
            )
        )
        return 1
    folder.unlink(RESET_ANSWER, missing_ok=True)
    status, user = result.get("status"), str(result.get("user", ""))
    if status != "done":
        say(_reset_refusal(str(status), user, named))
        return 1
    say(tr("Done. The new password of {user} is:", user=user))
    _show_secret(f"\n    {password}\n\n")
    say(
        tr(
            "It is shown only now and kept nowhere. Sign in with it and change it under Sign-in security."
        )
    )
    say(tr("Its sessions on every node have ended."))
    if result.get("second_factor_removed"):
        say(tr("Its second factor was turned off: set it up again after signing in."))
    return 0


def _wait(
    answer: Callable[[], dict[str, Any] | None],
    seconds: float,
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any] | None:
    """Look for the service's answer until it comes, `stop` says so or the time is up."""
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = answer()
        if found is not None or (stop is not None and stop()):
            return found
        time.sleep(0.2)
    return answer()


def _reset_refusal(status: str, user: str, named: bool) -> str:
    from opstend.i18n import tr

    if status == "restricted":
        return tr(
            "This machine has no vote in the cluster, so it does not decide about accounts. Nothing was changed. Run this on a machine with a vote."
        )
    if status == "unknown":
        return (
            tr("There is no such account. Nothing was changed.")
            if named
            else tr("There is no emergency account yet. Nothing was changed.")
        )
    if status == "not_local_admin":
        return tr(
            "{user} is not a local administrator, and only those can be reset here. Nothing was changed.",
            user=user,
        )
    if status == "no_majority":
        return tr(
            "This machine is cut off from the cluster and cannot store the change. Nothing was changed. Run this on a machine that is connected."
        )
    return tr(
        "The request could not be carried out; the log of the OpsTend service says why. Nothing was changed."
    )


def _vpn(command: str) -> int:
    import json

    from opstend.vpn import system

    if command == "vpn-apply":
        import subprocess

        wanted = system.SystemConfig.model_validate_json(sys.stdin.read(256 * 1024))
        try:
            done = system.apply(wanted)
        except (subprocess.CalledProcessError, RuntimeError, OSError) as exc:
            # The caller (an onboarding task, a job) shows these words: say what failed,
            # e.g. WireGuard's own message, not a traceback.
            print(exc, file=sys.stderr)
            return 1
        print("; ".join(done))
    elif command == "vpn-up":
        from opstend.workloads import address, isolation

        # First of all: containers must never run without their firewall.
        print(isolation.apply())
        from opstend.network import router

        print(router.restore())
        from opstend.entry import hostside

        print(hostside.restore_forwards())

        stored = system.read_config()
        if stored is not None:
            print("; ".join(system.up(stored)))
        print("; ".join(address.restore()))
    elif command == "vpn-status":
        print(json.dumps(system.status()))
    elif command == "vpn-keygen":
        print(system.keygen())
    return 0


if __name__ == "__main__":
    sys.exit(main())
