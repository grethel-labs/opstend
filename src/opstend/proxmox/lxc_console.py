"""The console and the one command of Zorec in an application's Proxmox container.

The same as for Podman (`console.command_for`, `console.shell_argv`): a shell in the
running container, as the user of its image, for an administrator only. Each use is
written to the audit log of this server, like every other reach into a container.
"""

from __future__ import annotations

from opstend.proxmox import lxc_guest
from opstend.workloads.backends.podman import INTERACTIVE

# The exit code that says "this image has no shell"; the web app says it in the reader's
# language (`ConsolePanel`).
NO_SHELL = 113
NO_SHELL_TEXT = "The image of this application has no shell, so there is no console in it."


def argv(name: str, command: str | None, ctx: lxc_guest.Ctx | None = None) -> list[str] | None:
    """What opens a shell (`command` None) or runs one command in the container of the
    unit `name`; None when this server has no Proxmox container of that name."""
    ctx = ctx or lxc_guest.real_ctx()
    if not any(m.get("unit") == name and not m.get("replaced") for m in lxc_guest.all_meta(ctx)):
        return None
    entry = lxc_guest.guest_of(ctx, name)  # ours: also in the pool
    vmid = int(entry["vmid"])
    if lxc_guest.status_of(ctx, vmid) != "running":
        raise lxc_guest.Refused(f"{name} is not running")
    env = lxc_guest.base_env(lxc_guest.read_conf(ctx.conf(vmid)))
    found = ["lxc-attach", "-n", str(vmid), "-u", str(entry["uid"]), "-g", str(entry["gid"]),
             "--clear-env"]  # fmt: skip
    for key in ("PATH", "HOME", "LANG"):
        if key in env:
            found += ["-v", f"{key}={env[key]}"]
    look = ctx.run([*found, "--", "/bin/sh", "-c", ":"], check=False, timeout=15)
    if look.code in (126, 127):  # there is no /bin/sh to run
        echo = 'echo "$1" >&2; exit "$2"'
        return ["/bin/sh", "-c", echo, "sh", NO_SHELL_TEXT, str(NO_SHELL)]
    if command is None:
        found += ["-v", "TERM=xterm-256color"]
    lxc_guest.audit(ctx, "console" if command is None else "command", unit=name, vmid=entry["vmid"])
    return [*found, "--", "/bin/sh", "-c", INTERACTIVE if command is None else command]
