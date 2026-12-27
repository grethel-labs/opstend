"""Every hosted service with a web interface of its own, and where to open it.

One answer for whoever shows a start page: the web app, bookmark folders, Zorec. A port
counts as a web interface only when its adapter says so (`web`) or a published web name
leads to it; nothing is guessed from a port number.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend import directory, system_services
from opstend.core.host_names import named
from opstend.core.models import Host, Publication, PublicationState
from opstend.entry import guard
from opstend.entry import service as entry
from opstend.workloads import holdback
from opstend.workloads.catalog import Adapter, WebInterface
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

# The node feature that limits an API token to this list (see `Session.only`).
TOKEN_FEATURE = "token-only"  # noqa: S105 - a feature name, not a secret
PATH = "/api/web-apps"

# Adapters OpsTend ships unchanged from their own repository, which do not say `web` yet.
VENDORED = {
    ident: WebInterface(service="gateway", port=9445, https=True, path="/ui/")
    for ident in ("inference-gateway", "inference-gateway-remote", "inference-gateway-vulkan")
} | {"repo-guard": WebInterface(service="server", port=8446, https=True)}


def declared(adapter: Adapter) -> WebInterface | None:
    """The web interface an adapter names, if it names one."""
    return adapter.web or VENDORED.get(adapter.id)


def _web(rt: Runtime, adapters: dict[str, Adapter], w: Workload) -> WebInterface | None:
    # From the catalog, never from the application's definition: what was installed before
    # an adapter said it counts as well. A followed version may be stored without `web`.
    for adapter in (adapters.get(w.adapter or ""), rt.catalog.get(w.adapter or "")):
        web = declared(adapter) if adapter else None
        if web and any(
            s.name == web.service and any(p.container == web.port for p in s.ports)
            for s in w.services
        ):
            return web
    return None


def _application(
    rt: Runtime,
    adapters: dict[str, Adapter],
    w: Workload,
    host: Host | None,
    published: list[Publication],
    down: set[str],
) -> dict[str, Any] | None:
    web = _web(rt, adapters, w)
    if web:
        published = [p for p in published if (p.service, p.port) == (web.service, web.port)]
    pub = published[0] if published else None
    if web:
        service, port, path = web.service, web.port, web.path
    elif pub:
        service, port, path = str(pub.service), int(pub.port or 0), "/"
    else:
        return None
    offered = any(
        s.name == service
        and any(
            p.container == port and p.protocol == "tcp" and p.exposure != "internal"
            for p in s.ports
        )
        for s in w.services
    )
    local_url = None
    at = host  # its server, where that passes the ports of its virtual machine on
    if w.reached_on() != w.host_id and (doc := rt.store.get("host", str(w.reached_on()))):
        at = Host.model_validate(doc)
    if offered and at and at.address:
        bind = w.bind(at.address)
        if bind == "0.0.0.0":  # noqa: S104 - compared, not bound
            bind = at.address
        https = web.https if web else bool(pub and pub.upstream_https)
        local_url = f"{'https' if https else 'http'}://{bind}:{w.host_port(port)}"
        local_url += path if path != "/" else ""
    return {
        "id": w.id,
        "name": w.name,
        "kind": "system-service"
        if system_services.role_of(adapters, w) == "system"
        else "application",
        "state": w.state,
        "url": f"https://{pub.hostname}{path if path != '/' else ''}" if pub else None,
        "local_url": local_url,
        "sign_in": bool(pub and guard.guarded(pub)),
        "site": host.site if host else None,
        "host_name": host.name if host else None,
        "host_down": w.host_id in down,
    }


def _directory(rt: Runtime, hosts: dict[str, Host], down: set[str]) -> dict[str, Any] | None:
    """The Directory, when OpsTend runs it itself: it is no application, yet has a page."""
    target = directory.managed(rt)
    if not target or directory.selected(rt) != "directory":
        return None
    node = rt.store.get("node", str(target.get("node") or "")) or {}
    host = hosts.get(str(node.get("host_id") or ""))
    seen = directory.observation(rt, directory.EXPIRES)
    state = {"connected": WorkloadState.RUNNING, "unavailable": WorkloadState.FAILED}.get(
        seen["state"] if seen else "", WorkloadState.DEPLOYING
    )
    return {
        "id": "system:directory",  # no application's id holds a colon
        "name": "FreeIPA",
        "kind": "system-service",
        "state": state,
        "url": None,
        "local_url": f"https://{target['hostname']}/ipa/ui/",
        "sign_in": False,
        "site": host.site if host else None,
        "host_name": node.get("name"),
        "host_down": bool(host and host.id in down),
    }


def listed(rt: Runtime) -> list[dict[str, Any]]:
    """The answer of `GET /api/web-apps`, ordered by name."""
    adapters = dict(rt.adapters())
    hosts = {
        h.id: h
        for h in named(
            [Host.model_validate(d) for d in rt.store.list("host")], rt.store.list("node")
        )
    }
    down = holdback.silent_hosts(rt)
    names: dict[str, list[Publication]] = {}
    if entry.provider(rt.store, adapters) != "none":
        for p in entry.publications(rt.store):
            if p.state == PublicationState.LIVE and p.protocol == "http" and p.workload_id:
                names.setdefault(p.workload_id, []).append(p)
    out = []
    for doc in rt.store.list("workload"):
        w = Workload.model_validate(doc)
        if (
            w.environment != Environment.PRODUCTION
            or w.state in (WorkloadState.DRAFT, WorkloadState.REMOVED)
            or w.listen_all  # the public entry itself
        ):
            continue
        found = _application(rt, adapters, w, hosts.get(w.host_id or ""), names.get(w.id, []), down)
        if found:
            out.append(found)
    if found := _directory(rt, hosts, down):
        out.append(found)
    return sorted(out, key=lambda a: (a["name"].casefold(), a["id"]))
