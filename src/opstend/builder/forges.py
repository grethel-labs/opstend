"""Forges of your own, and the read-only access to private repositories on them.

A forge that is not GitHub, GitLab.com or Codeberg (a Forgejo, Gitea or GitLab of your own)
is named once: its address, its kind, the certificate to trust if it is your own, and, for
private repositories, a read-only access token. Only a named forge is built from.

The token is held like any secret of a service: in OpenBao (`services/source/<host>/`), and
only OpsTend reads it there. For one fetch the node that builds may read it too - a grant
for just that area, taken away again when the fetch is over - and the node's own
`opstend build-source` puts it in one header of the request to that forge. It never goes
to the build container, to a log, to a job or to another host: the Containerfile is read
from the fetched source on that host as well. A fleet that has no OpenBao yet keeps the
token sealed in OpsTend's state, and the node that leads hands it over.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from opstend import secretstore
from opstend.adapters.runner import Result, Runner
from opstend.forge import BUILT_IN, KINDS, Repository
from opstend.i18n import tr
from opstend.secrets import HELD_OUTSIDE
from opstend.workloads.plan import OPSTEND

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "build_source"  # store: the forges that may be built from
FEATURE = "source-image-build-private"
TEMPORARY = "build"  # a grant made for one fetch
STALE_S = 3600.0
HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,250}[a-z0-9])?(:[0-9]{1,5})?")


@dataclass(frozen=True)
class Source:
    """A named forge. `secret` is the id of its access token, or "" for public repositories."""

    host: str
    kind: str
    ca_pem: str = ""
    secret: str = ""
    label: str = ""


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=3, max_length=260, description="forge.example.org or host:port")
    kind: str = Field(default="gitea", description="gitea (also Forgejo), gitlab or github")
    token: str = Field(default="", max_length=1000, repr=False)
    ca_pem: str = Field(default="", max_length=20000)


def owner_of(host: str) -> str:
    return "source/" + host.replace(":", "-")


def secret_id(host: str) -> str:
    return "source-" + re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-")


def get(store: Any, host: str) -> Source | None:
    doc = store.get(KIND, host.lower())
    return (
        Source(**{k: doc.get(k, "") for k in ("host", "kind", "ca_pem", "secret", "label")})
        if doc
        else None
    )


def listing(store: Any) -> list[dict[str, Any]]:
    """What the page shows: never a value, only whether there is a token."""
    return [
        {
            "host": d["host"],
            "kind": d["kind"],
            "token": bool(d.get("secret")),
            "own_certificate": bool(d.get("ca_pem")),
        }
        for d in sorted(store.list(KIND), key=lambda d: d["host"])
    ]


def resolve(store: Any, repository: str) -> tuple[Repository, Source | None]:
    """The repository with the kind of its forge, and the forge's registration if it needs
    one. Raises ValueError with a sentence for the reader."""
    try:
        plain = Repository.parse(repository)
    except ValueError as exc:
        raise ValueError(
            tr("Use a public GitHub, GitLab.com, or Codeberg repository URL.")
        ) from exc
    found = get(store, plain.host)
    if found is None:
        if plain.known:
            return plain, None
        raise ValueError(
            tr(
                "{host} is not a known forge yet. Add it under the sources of images "
                "(address, kind and, for private repositories, a read-only access token), "
                "then build again.",
                host=plain.host[:80],
            )
        )
    return Repository.parse(repository, found.kind), found


async def register(rt: Runtime, body: Registration, user: str) -> Source:
    import asyncio

    host = body.host.strip().lower()
    if not HOST.fullmatch(host) or body.kind not in KINDS:
        raise ValueError(tr("This is not the address of a forge."))
    if host in BUILT_IN and not body.token:
        raise ValueError(tr("{host} needs only a token; none was given.", host=host))
    secret = ""
    before = rt.store.get(KIND, host)
    if body.token:
        secret = secret_id(host)
        doc = await asyncio.to_thread(
            rt.vault.seal, secret, body.token.strip(), label=f"source: {host}", owner=owner_of(host)
        )
        await rt.write({"op": "put", "kind": "secret", "id": secret, "data": doc})
    elif before:
        secret = str(before.get("secret", ""))
    kind = BUILT_IN.get(host, body.kind)
    source = Source(host, kind, body.ca_pem.strip(), secret, host)
    await rt.write({"op": "put", "kind": KIND, "id": host, "data": asdict(source)})
    rt.audit.record(user, "build_source.add", f"source/{host}", detail={"kind": kind})
    return source


async def forget(rt: Runtime, host: str, user: str) -> bool:
    import asyncio

    found = get(rt.store, host)
    if found is None:
        return False
    if found.secret:
        await asyncio.to_thread(rt.vault.discard, found.secret)
        await rt.write({"op": "delete", "kind": "secret", "id": found.secret})
    await rt.write({"op": "delete", "kind": KIND, "id": found.host})
    rt.audit.record(user, "build_source.remove", f"source/{found.host}")
    return True


# -- fetching with the token -------------------------------------------------------------


def _line(body: str) -> bytes:
    return body.encode() + b"\n"


async def fetch(rt: Runtime, runner: Runner, host_id: str, body: str, source: Source) -> Result:
    """Run `opstend build-source` for a fetch on the host of `runner`, giving it the token.

    The node reads the token from OpenBao itself where it can, with a grant for only this
    area, which ends with the fetch. Otherwise (a node out of OpenBao's reach, or no OpenBao
    yet) the node that leads passes it on over the same mutual-TLS connection.
    """
    import asyncio

    argv = [OPSTEND, "build-source"]
    doc = rt.store.get("secret", source.secret) if source.secret else None
    if doc is None:
        return await runner.run(argv, input_data=_line(body), check=False, timeout=900)
    direct = (
        doc.get("held") == HELD_OUTSIDE
        and getattr(runner, "reads_secrets", False)
        and secretstore.nodes_ready(rt)
    )
    if direct:
        node = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
        area = str(doc["path"]).rsplit("/", 1)[0] + "/"
        grant_id = f"{node['id']}:{area}" if node else ""
        try:
            if node:
                await rt.write(
                    {
                        "op": "put",
                        "kind": secretstore.GRANT,
                        "id": grant_id,
                        "data": {
                            "id": grant_id,
                            "node": node["id"],
                            "area": area,
                            "access": "read",
                            "reason": TEMPORARY,
                            "temporary": True,
                            "by": "opstend",
                            "at": time.time(),
                        },
                    }
                )
                await secretstore.keep_nodes(rt)
                try:
                    return await runner.run_with_secret(  # type: ignore[attr-defined]
                        argv, doc["path"], input_data=_line(body)
                    )
                except ConnectionRefusedError:
                    pass  # that node cannot reach OpenBao: the leader passes it on
        finally:
            if node:
                await rt.write({"op": "delete", "kind": secretstore.GRANT, "id": grant_id})
                await secretstore.keep_nodes(rt)
    token = await asyncio.to_thread(rt.vault.reveal, source.secret)
    return await runner.run(argv, input_data=_line(body) + token.encode(), check=False, timeout=900)


def refusal(stderr: str, source: Source | None, host: str) -> str:
    """What a failed fetch says, in the reader's language, from the first word the host
    side printed (it never carries a value)."""
    word = (stderr.strip().splitlines() or [""])[-1].removeprefix("build-source:").strip()
    if word.startswith("token"):
        return tr(
            "{host} refused the access token: it is wrong, expired or revoked, or may not read "
            "this repository. Store a new read-only token for it and build again.",
            host=host[:80],
        )
    if word.startswith("missing"):
        return (
            tr(
                "{host} has no such repository or commit for this token. Check the address, "
                "the commit and that the token may read it.",
                host=host[:80],
            )
            if source is not None and source.secret
            else tr("{host} has no such repository or commit.", host=host[:80])
        )
    if word.startswith("certificate"):
        return tr(
            "The certificate of {host} is not trusted. Add the certificate authority that "
            "signed it to the forge's entry.",
            host=host[:80],
        )
    return tr("{host} could not be reached or did not answer.", host=host[:80])


__all__ = ["Registration", "Source"]
