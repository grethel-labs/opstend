"""`opstend openbao-rights`: OpsTend's own policy in the OpenBao it runs gets the rights
of this version, once, for an installation made before them (see opstend.appaccess).

Run as root by the host agent on the host where OpenBao runs, with JSON on standard
input: the application that runs OpenBao and the unseal key shares. It speaks to
OpenBao over a Unix socket in OpenBao's data volume (`SOCKET`, set in
catalog/openbao.yaml). That socket belongs to OpenBao's own user, mode 0600, so only
root on this host reaches it; OpsTend's service, which runs as its own user, does not.
Only that listener lets OpenBao generate a root token without signing in; on the
network OpenBao refuses it (`disable_unauthed_generate_root_endpoints`, the default
since OpenBao 2.5.3).

The whole sequence runs here, so the root token never leaves this process:

1. generate a root token with a one-time password, giving the shares;
2. decode it;
3. write OpsTend's policy - only `openbao.OPSTEND_RULES`, as compiled into this version,
   under the name `opstend`; the request cannot name another text or another policy -
   and read it back;
4. revoke the token in any case, also when a step failed; an attempt that did not
   finish is cancelled.

The answer names the steps that were done and, if one failed, a reason code and
OpenBao's words. It never holds the token, the one-time password or a share.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from opstend import openbao
from opstend.i18n import said

# The socket's path inside the container is /openbao/data/<SOCKET>.
SOCKET = "opstend-root.sock"
VOLUMES = "/var/lib/containers/storage/volumes/"
STEPS = ("start", "shares", "policy", "revoke")
ADDRESS = "http://openbao.socket"  # the name is not used: the transport is the socket
MAX_REQUEST = 16384

Share = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9+/=_-]+$")]


class Request(BaseModel):
    """What the server may say. No policy and no path: what is written is compiled in."""

    model_config = ConfigDict(extra="forbid")
    workload: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    shares: list[Share] = Field(min_length=1, max_length=10)
    # Cancel a root token generation someone else started.
    restart: bool = False


class Refused(RuntimeError):
    """The socket is not OpenBao's, or not there."""


def volume_directory(workload: str) -> str:
    from opstend.workloads import transfer

    return transfer.volume_path(f"opstend-{workload}-data")


@contextlib.contextmanager
def opened(workload: str) -> Iterator[httpx.BaseTransport]:
    """A transport to OpenBao's socket. The socket's own name is opened without following
    a link (OpenBao's user can write the volume, so it could put a link there) and must
    be a socket owned by the user who owns the volume; it is then reached through that
    open file, so it cannot be swapped in between.
    """
    directory = volume_directory(workload)
    if not os.path.realpath(directory).startswith(VOLUMES):
        raise Refused(f"the data of {workload} is not in a Podman volume")
    owner = os.stat(directory, follow_symlinks=False).st_uid
    try:
        fd = os.open(os.path.join(directory, SOCKET), os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise Refused(f"OpenBao has no local socket ({type(exc).__name__})") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISSOCK(info.st_mode):
            raise Refused("the local socket of OpenBao is not a socket")
        if info.st_uid != owner or info.st_uid == 0:
            raise Refused("the local socket of OpenBao belongs to another user")
        with httpx.HTTPTransport(uds=f"/proc/self/fd/{fd}") as transport:
            yield transport
    finally:
        os.close(fd)


def give(bao: openbao.Client, shares: list[str], restart: bool) -> dict[str, Any]:
    """The sequence, over `bao` (the socket). Returns {done, problem, detail}; `problem`
    is "" when every step was done."""
    done: list[str] = []
    state: dict[str, Any] = {}
    answer: dict[str, Any] = {"done": done, "problem": "", "detail": ""}

    def fail(problem: str, detail: str = "") -> dict[str, Any]:
        answer["problem"], answer["detail"] = problem, detail[:300]
        return answer

    try:
        if bao.status().sealed:
            return fail("sealed")
        if bao.root_attempt().get("started"):
            if not restart:
                return fail("under_way")
            bao.cancel_root()
        state["nonce"], state["otp"] = bao.start_root()
        state["started"] = True
        done.append("start")
        for share in shares:
            given = bao.give_root_share(share, state["nonce"])
            if given.get("complete"):
                encoded = str(given.get("encoded_token") or given.get("encoded_root_token"))
                state["token"] = openbao.decode_root(encoded, state["otp"])
                break
        else:
            return fail("shares")
        done.append("shares")
        root = openbao.Client(bao.address, "", token=state["token"], transport=bao.transport)
        root.put_policy(openbao.POLICY, openbao.OPSTEND_RULES)
        if root.policy(openbao.POLICY).strip() != openbao.OPSTEND_RULES.strip():
            return fail("different")
        done.append("policy")
    except openbao.Unavailable as exc:
        refused = "invalid key" in str(exc) or "unseal key" in str(exc)
        return fail("shares" if refused and "shares" not in done else "refused", str(exc))
    except KeyError as exc:
        return fail("refused", f"OpenBao does not know {exc}")
    finally:
        had_token = bool(state.get("token"))
        problem = _give_up(bao, state)
        state.clear()
        if problem is None:
            if had_token:
                done.append("revoke")
        elif not answer["problem"]:
            fail("revoke", problem)
        else:
            answer["revoke"] = problem[:300]
    return answer


def _give_up(bao: openbao.Client, state: dict[str, Any]) -> str | None:
    """Revoke the root token, or cancel an attempt that did not finish. None when that
    worked (or nothing was started), else OpenBao's words. Never says the token."""
    if state.get("token"):
        root = openbao.Client(bao.address, "", token=state["token"], transport=bao.transport)
        reason = ""
        for _ in range(3):
            try:
                root.revoke_self()
                return None
            except (openbao.Unavailable, KeyError) as exc:
                reason = said(exc)
        return reason or "OpenBao did not revoke it"
    if state.get("started"):
        with contextlib.suppress(openbao.Unavailable, KeyError):
            bao.cancel_root()
    return None


def handle(
    raw: bytes, connect: Callable[[str], contextlib.AbstractContextManager[httpx.BaseTransport]]
) -> tuple[int, dict[str, Any]]:
    """The command without its standard input and output: (exit code, answer)."""
    try:
        if len(raw) > MAX_REQUEST:
            raise ValueError("too long")
        req = Request.model_validate_json(raw)
    except (ValidationError, ValueError):
        # Never the validation's words: they would repeat what was sent.
        return 2, {"done": [], "problem": "request", "detail": ""}
    try:
        with connect(req.workload) as transport:
            bao = openbao.Client(ADDRESS, "", transport=transport)
            answer = give(bao, req.shares, req.restart)
    except (Refused, OSError, ValueError, subprocess.CalledProcessError) as exc:
        return 1, {"done": [], "problem": "socket", "detail": said(exc, 300)}
    except openbao.Unavailable as exc:
        return 1, {"done": [], "problem": "refused", "detail": said(exc, 300)}
    finally:
        req.shares.clear()
    return (1 if answer["problem"] else 0), answer


def cli() -> int:
    code, answer = handle(sys.stdin.buffer.read(MAX_REQUEST + 1), opened)
    print(json.dumps(answer))
    return code
