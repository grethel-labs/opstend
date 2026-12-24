"""One-time SSH access for adding a host.

The person first confirms the host key fingerprint; only then is the password or
key sent, and only to a server presenting exactly that key. Credentials live in
memory for the duration of the onboarding task and are never stored, logged or
replicated.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Any

import asyncssh


class SSHError(RuntimeError):
    pass


# The host key to show and pin, strongest first: Ed25519 where the server has one. Its
# fingerprint is the one people know (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`).
HOST_KEY_ORDER = [
    "ssh-ed25519",
    "ecdsa-sha2-nistp521",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp256",
    "rsa-sha2-512",
    "rsa-sha2-256",
    "ssh-rsa",  # old servers that sign only this way
]


async def host_key(address: str, port: int = 22) -> dict[str, str]:
    """The server's host key and fingerprint, without sending any credentials."""
    try:
        key = await asyncssh.get_server_host_key(address, port, server_host_key_algs=HOST_KEY_ORDER)
    except (OSError, asyncssh.Error) as exc:
        raise SSHError(f"no SSH server answers on {address}:{port} ({exc})") from exc
    if key is None:
        raise SSHError(f"{address}:{port} sent no host key")
    return {
        "key": key.export_public_key("openssh").decode().strip(),
        "fingerprint": key.get_fingerprint("sha256"),
        "algorithm": key.get_algorithm(),
    }


@dataclass
class Output:
    code: int
    stdout: str
    stderr: str


class Session:
    def __init__(self, conn: Any, user: str, password: str | None) -> None:
        self.conn = conn
        self.user = user
        self.password = password
        self._asks: bool | None = None

    async def _sudo_asks(self) -> bool:
        """Whether sudo wants the password for what we run (`-k`: whatever it remembers).
        A sudo that does not ask reads nothing: the password would reach the command."""
        if self._asks is None:
            self._asks = (await self.run("sudo -k -n sh -c true", check=False)).code != 0
        return self._asks

    @classmethod
    async def connect(
        cls,
        address: str,
        pinned_key: str,
        user: str = "root",
        password: str | None = None,
        private_key: str | None = None,
        port: int = 22,
    ) -> Session:
        known = asyncssh.import_known_hosts(
            f"[{address}]:{port} {pinned_key}\n{address} {pinned_key}\n"
        )
        keys = [asyncssh.import_private_key(private_key)] if private_key else []
        try:
            conn = await asyncssh.connect(
                address,
                port,
                username=user,
                password=password,
                client_keys=keys or None if private_key else None,
                known_hosts=known,
                agent_path=None,
                config=None,
                connect_timeout=15,
            )
        except asyncssh.HostKeyNotVerifiable as exc:
            raise SSHError("the host key changed since you confirmed it; nothing was sent") from exc
        except asyncssh.PermissionDenied as exc:
            raise SSHError("the user name or password was not accepted") from exc
        except (OSError, asyncssh.Error) as exc:
            raise SSHError(f"SSH connection failed: {exc}") from exc
        return cls(conn, user, password)

    async def run(
        self,
        command: str,
        *,
        root: bool = False,
        timeout: float = 600,
        check: bool = True,
        stdin: str | None = None,
    ) -> Output:
        """Run a shell command; `root=True` uses sudo when the login user is not root."""
        wrapped = f"sh -c {shlex.quote(command)}"
        input_data = stdin
        if root and self.user != "root":
            if self.password and await self._sudo_asks():
                wrapped = f"sudo -S -k -p '' {wrapped}"
                input_data = f"{self.password}\n{stdin or ''}"
            else:
                wrapped = f"sudo -n {wrapped}"
        try:
            result = await self.conn.run(wrapped, input=input_data, timeout=timeout, check=False)
        except (OSError, asyncssh.Error, TimeoutError) as exc:
            raise SSHError(f"command failed: {exc}") from exc
        out = Output(
            result.exit_status if result.exit_status is not None else -1,
            str(result.stdout or ""),
            str(result.stderr or ""),
        )
        if check and out.code != 0:
            tail = (out.stderr.strip() or out.stdout.strip()).splitlines()[-3:]
            raise SSHError(" / ".join(tail)[:400] or f"exit {out.code}")
        return out

    async def upload(self, data: bytes, path: str, mode: int = 0o600) -> None:
        try:
            async with self.conn.start_sftp_client() as sftp, sftp.open(path, "wb") as fh:
                await fh.write(data)
            async with self.conn.start_sftp_client() as sftp:
                await sftp.chmod(path, mode)
        except (OSError, asyncssh.Error) as exc:
            raise SSHError(f"upload failed: {exc}") from exc

    async def close(self) -> None:
        self.conn.close()
        await self.conn.wait_closed()
