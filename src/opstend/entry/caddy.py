"""Caddy's configuration, generated from the publications.

The whole configuration is one JSON document (Caddy's native format). It is a pure
function of the publications and the entry's settings: the same input always gives the
same bytes, so a digest tells whether an entry is up to date, and a rollback is the
configuration of the state before.

What it sets, and why:

* **Admin interface on a Unix socket inside the container.** Nothing outside the
  container can change Caddy; OpsTend loads a configuration with `caddy reload` run
  inside it.
* **One HTTPS server on 443**, HTTP/1.1 and HTTP/2 (WebSockets work in both). No
  HTTP/3: it would need UDP 443 open as well. Port 80 only redirects to HTTPS and
  answers ACME's HTTP-01 challenge; Caddy creates that server itself.
* **A route per host name** to exactly one address and port. Limited publications
  refuse every address outside their ranges with 403 before anything is forwarded.
  The application sees the name the person asked for in `Host`, also over HTTPS
  (where Caddy would put the target's address there by itself), so that addresses it
  builds, such as a sign-in callback, are its public ones.
* **The certificate of a target that speaks HTTPS** is checked against what was confirmed
  for the name (`opstend.entry.trust`); a target that shows another one gets no request,
  and the name answers 502. Unchecked only where a person chose it, or until they decide
  about a name published before the check existed.
* **Sign-in in front of a name** (`Route.guard`): every request first goes to the
  identity service's check (Caddy's `forward_auth`: the request's method and address in
  headers, no body); a 2xx answer lets it through to the application with the headers
  the service names, any other answer goes back to the person (its sign-in page). Paths
  under the service's prefix go to the service itself. When the service does not answer,
  the name answers 503 and never the application. Headers of those names sent by a
  client are removed first.
* **Paths of a name** (`opstend.entry.paths`): a blocked path answers 403 before anything is
  forwarded; a path with sign-in asks the identity service as above while the rest of the
  name does not. Each is compared with the decoded path as it was sent and as it reads
  once cleaned of "//", "." and "..", whatever its case, so another spelling of the same
  place is treated the same. Path parameters (";x") and "\\" count as applications may read
  them, and a path sent with ".." is closed as soon as it names the rule's segments. The
  application gets the path as it was sent.
* **A last route that answers 421** for every other name, so that a name that was
  withdrawn serves nothing of any application.
* **Certificates** per name: from the ACME CA of the entry (RFC 8555, HTTP-01 and
  TLS-ALPN-01), or from Caddy's own CA for names that are not public.
* **Access log** as JSON lines in a file that rotates. OpsTend counts the requests of
  each name from it (`opstend.entry.hostside.count`). Caddy's own request counters per
  host name are not used: they keep one set of numbers for every spelling of a name
  with a port, which anyone could use to fill the entry's memory.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from dataclasses import dataclass
from typing import Any

from opstend.entry import paths
from opstend.entry.trust import TargetTrust
from opstend.workloads.backends import TOLD

ADMIN = "unix//tmp/caddy-admin.sock"
HTTP_PORT = 80
HTTPS_PORT = 443
LETS_ENCRYPT = "https://acme-v02.api.letsencrypt.org/directory"
# Written from the entry's setting `acme_root`; named in the configuration only when filled.
ACME_ROOTS = "/etc/caddy/acme-roots.pem"
ACCESS_LOG = "/var/log/caddy/access.log"
SERVER = "entry"
NO_ROUTE = 421  # Misdirected Request: this server does not answer for the name
NO_ROUTE_TEXT = "No application is published under this name.\n"
DENIED_TEXT = "This address may not open this application.\n"
CLOSED_TEXT = "Nobody can open this application here at the moment. OpsTend says why.\n"
BLOCKED_TEXT = "This part of the application is not reachable under this name.\n"
NO_SIGN_IN = 503
NO_SIGN_IN_TEXT = "Sign-in is not available right now.\n"
CHECK_TIMEOUT = "10s"  # for the identity service to say whether a request may pass
HSTS = "max-age=15552000"  # 180 days, for the one name only
# Set only where the application does not send the header itself.
DEFAULT_HEADERS = {
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
}
READ_HEADER_TIMEOUT = "10s"
IDLE_TIMEOUT = "5m"
MAX_HEADER_BYTES = 64 * 1024
DIAL_TIMEOUT = "5s"
RESPONSE_HEADER_TIMEOUT = "5m"
LOG_ROLL_MB = 20
LOG_KEEP_FILES = 5
LOG_KEEP_DAYS = 30


@dataclass(frozen=True)
class Guard:
    """Sign-in in front of a name: how the entry asks the identity service."""

    dial: str  # its address:port, plain HTTP; empty: there is none now, nothing passes
    path: str  # the check
    prefix: str  # paths that belong to the identity service itself
    copy_headers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Route:
    """One publication as the entry serves it."""

    hostname: str
    upstream: str  # address:port or name:port, plain HTTP unless `upstream_tls`
    ranges: tuple[str, ...] = ()  # who may open it; empty: anyone
    certificate: str = "acme"  # acme | internal
    hsts: bool = False  # only once a certificate was seen working
    max_upload_mb: int = 1024
    # The target speaks HTTPS with a certificate of its own (a hypervisor's web interface,
    # for instance), checked against `trust`; without one the connection is encrypted and
    # the certificate is not checked.
    upstream_tls: bool = False
    trust: TargetTrust | None = None
    guard: Guard | None = None  # sign-in in front of it
    blocked: tuple[str, ...] = ()  # paths that answer 403
    # Paths that alone ask for sign-in through `guard`; empty: `guard` is for the whole name.
    sign_in_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Options:
    """What an entry was set up with."""

    acme_directory: str = LETS_ENCRYPT
    acme_email: str = ""
    acme_roots: bool = False  # the file ACME_ROOTS holds the CA's own root
    access_log: str = ACCESS_LOG  # empty: no access log (the tests' temporary folders)
    http_port: int = HTTP_PORT
    https_port: int = HTTPS_PORT
    admin: str = ADMIN


def _static(status: int, body: str) -> dict[str, Any]:
    return {"handler": "static_response", "status_code": status, "body": body}


def _under(found: tuple[str, ...]) -> list[dict[str, Any]]:
    """Matches a request under one of these paths. `path_regexp` looks at the path cleaned
    of "//", "." and ".."; the others at the path as the application gets it. The third one
    is for a path with "..": it needs both expressions, and since one matcher takes any of
    its expressions, the second stands behind a double "not"."""
    sent = "{http.request.uri.path}"
    upwards = {"vars_regexp": {sent: {"pattern": paths.UPWARDS}}}
    out: list[dict[str, Any]] = []
    for path in sorted(found):
        said = {"pattern": paths.pattern(path)}
        out.append({"path_regexp": said})
        out.append({"vars_regexp": {sent: said}})
        out.append(
            {
                "vars_regexp": {sent: {"pattern": paths.loose(path)}},
                "not": [{"not": [upwards]}],
            }
        )
    return out


def _target_check(trust: TargetTrust | None) -> dict[str, Any]:
    """What the target's certificate must be. Given no authority of its own, Caddy takes the
    public ones; given one certificate, only what that one vouches for passes."""
    if trust is None or not trust.checked:
        return {"insecure_skip_verify": True}
    out: dict[str, Any] = {"server_name": trust.name}
    if trust.check != "public":
        out["ca"] = {"provider": "inline", "trusted_ca_certs": [trust.der()]}
    return out


def closed(part: Any) -> Any:
    """A configuration in which nobody passes where address ranges say who may: for an
    entry that does not see who asks (`opstend.entry.callers`)."""
    if isinstance(part, list):
        return [closed(p) for p in part]
    if not isinstance(part, dict):
        return part
    if any("remote_ip" in no for m in _matches(part) for no in _none_of(m)):
        return {"handle": [_static(403, CLOSED_TEXT)], "terminal": True}
    return {k: closed(v) for k, v in part.items()}


def told(document: dict[str, Any], forwarder: str) -> dict[str, Any]:
    """A configuration for an entry behind a forwarder that says who asks, ahead of the
    bytes (PROXY protocol). Only `forwarder` may say so: whoever else tries is cut off
    (`REJECT`; `REQUIRE` would believe anyone). Without the header everything is served as
    before, but a name with address ranges opens only where it was said: what comes without
    it has an address of the server, whoever asks. That does not depend on the address the
    forwarder comes from, which may change. The same again changes nothing."""
    out: dict[str, Any] = _where_told(document)
    server = out["apps"]["http"]["servers"][SERVER]
    server["listener_wrappers"] = [
        {
            "wrapper": "proxy_protocol",
            "timeout": READ_HEADER_TIMEOUT,
            "allow": [f"{ipaddress.IPv4Address(forwarder)}/32"],
            "fallback_policy": "REJECT",
        },
        {"wrapper": "tls"},
    ]
    return out


_UNTOLD = {"not": [{"vars": {"{http.request.local.host}": [TOLD]}}]}


def _where_told(part: Any) -> Any:
    if isinstance(part, list):
        return [_where_told(p) for p in part]
    if not isinstance(part, dict):
        return part
    match = _matches(part)
    if any("remote_ip" in no for m in match for no in _none_of(m)) and _UNTOLD not in match:
        return {**part, "match": [*match, _UNTOLD]}
    return {k: _where_told(v) for k, v in part.items()}


def _matches(part: dict[str, Any]) -> list[Any]:
    found = part.get("match")
    return found if isinstance(found, list) else []


def _none_of(match: Any) -> list[Any]:
    """What a matcher says must not be so."""
    found = match.get("not") if isinstance(match, dict) else None
    return found if isinstance(found, list) else []


def _host_route(route: Route) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    # Without a guard nobody can sign in there: closed, never open.
    blocked = route.blocked if route.guard else (*route.blocked, *route.sign_in_paths)
    if route.ranges:
        steps.append(
            {
                "match": [{"not": [{"remote_ip": {"ranges": sorted(route.ranges)}}]}],
                "handle": [_static(403, DENIED_TEXT)],
                "terminal": True,
            }
        )
    if blocked:
        steps.append(
            {
                "match": _under(blocked),
                "handle": [_static(403, BLOCKED_TEXT)],
                "terminal": True,
            }
        )
    handlers: list[dict[str, Any]] = []
    if route.hsts:
        handlers.append(
            {
                "handler": "headers",
                "response": {"deferred": True, "set": {"Strict-Transport-Security": [HSTS]}},
            }
        )
    for name, value in sorted(DEFAULT_HEADERS.items()):
        handlers.append(
            {
                "handler": "headers",
                "response": {"require": {"headers": {name: None}}, "set": {name: [value]}},
            }
        )
    handlers.append({"handler": "request_body", "max_size": route.max_upload_mb * 1024 * 1024})
    transport: dict[str, Any] = {
        "protocol": "http",
        "dial_timeout": DIAL_TIMEOUT,
        "response_header_timeout": RESPONSE_HEADER_TIMEOUT,
    }
    application: dict[str, Any] = {
        "handler": "reverse_proxy",
        "upstreams": [{"dial": route.upstream}],
        "transport": transport,
    }
    if route.upstream_tls:
        transport["tls"] = _target_check(route.trust)
        # Over HTTPS Caddy sends the target's address as Host; the application must see
        # the public name, as it does over plain HTTP.
        application["headers"] = {"request": {"set": {"Host": ["{http.request.host}"]}}}
    if route.guard is None:
        steps.append({"handle": [*handlers, application]})
    else:
        steps += _guarded(route.guard, handlers, application, route.sign_in_paths)
    return {
        "match": [{"host": [route.hostname]}],
        "handle": [{"handler": "subroute", "routes": steps}],
        "terminal": True,
    }


def _no_sign_in() -> dict[str, Any]:
    return _static(NO_SIGN_IN, NO_SIGN_IN_TEXT)


def _closed_on_error(routes: list[dict[str, Any]]) -> dict[str, Any]:
    """These routes; when one of them fails (the identity service does not answer), 503."""
    return {
        "handler": "subroute",
        "routes": routes,
        "errors": {"routes": [{"handle": [_no_sign_in()]}]},
    }


def _guarded(
    guard: Guard,
    handlers: list[dict[str, Any]],
    application: dict[str, Any],
    only: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """The steps of a name with sign-in in front, after its address ranges. With `only`,
    these paths ask for sign-in and the rest of the name goes to the application."""
    there: dict[str, Any] = {"match": _under(only), "terminal": True} if only else {}
    rest = [{"handle": [*handlers, application]}] if only else []
    steps: list[dict[str, Any]] = []
    if guard.copy_headers and (guard.dial or only):
        # What only the identity service may say is never taken from the client, also while
        # there is no such service: the rest of the name still reaches the application.
        steps.append(
            {"handle": [{"handler": "headers", "request": {"delete": list(guard.copy_headers)}}]}
        )
    if not guard.dial:
        return [*steps, {**there, "handle": [_no_sign_in()], "terminal": True}, *rest]
    service = {
        "handler": "reverse_proxy",
        "upstreams": [{"dial": guard.dial}],
        "transport": {
            "protocol": "http",
            "dial_timeout": DIAL_TIMEOUT,
            "response_header_timeout": CHECK_TIMEOUT,
        },
    }
    allowed: list[dict[str, Any]] = []
    for name in guard.copy_headers:
        said = "{http.reverse_proxy.header." + name + "}"
        allowed.append(
            {
                "match": [{"not": [{"vars": {said: [""]}}]}],
                "handle": [{"handler": "headers", "request": {"set": {name: [said]}}}],
            }
        )
    # The application runs inside the check's answer: its own failures must not read as
    # "sign-in is not available", so they end here, as Caddy answers them by itself.
    allowed.append(
        {
            "handle": [
                {
                    "handler": "subroute",
                    "routes": [{"handle": [application]}],
                    "errors": {
                        "routes": [
                            {
                                "handle": [
                                    {
                                        "handler": "static_response",
                                        "status_code": "{http.error.status_code}",
                                    }
                                ]
                            }
                        ]
                    },
                }
            ]
        }
    )
    check = {
        **service,
        # The method and address of the request in headers; GET carries no body.
        "rewrite": {"method": "GET", "uri": guard.path},
        "headers": {
            "request": {
                "set": {
                    "X-Forwarded-Method": ["{http.request.method}"],
                    "X-Forwarded-Uri": ["{http.request.uri}"],
                }
            }
        },
        # 2xx: on to the application. Anything else is the service's answer to the person.
        "handle_response": [{"match": {"status_code": [2]}, "routes": allowed}],
    }
    steps.append(
        {
            "match": [{"path": [guard.prefix + "*"]}],
            "handle": [_closed_on_error([{"handle": [service]}])],
            "terminal": True,
        }
    )
    steps.append({**there, "handle": [*handlers, _closed_on_error([{"handle": [check]}])]})
    return [*steps, *rest]


def _issuer(options: Options) -> dict[str, Any]:
    issuer: dict[str, Any] = {"module": "acme", "ca": options.acme_directory}
    if options.acme_email:
        issuer["email"] = options.acme_email
    if options.acme_roots:
        issuer["trusted_roots_pem_files"] = [ACME_ROOTS]
    return issuer


def config(routes: list[Route], options: Options | None = None) -> dict[str, Any]:
    """The complete configuration for these routes."""
    options = options or Options()
    routes = sorted(routes, key=lambda r: r.hostname)
    names = [r.hostname for r in routes]
    if len(set(names)) != len(names):
        raise ValueError("two publications use the same host name")
    servers: dict[str, Any] = {
        SERVER: {
            "listen": [f":{options.https_port}"],
            "protocols": ["h1", "h2"],
            "read_header_timeout": READ_HEADER_TIMEOUT,
            "idle_timeout": IDLE_TIMEOUT,
            "max_header_bytes": MAX_HEADER_BYTES,
            # The name in the request must be the name the connection was opened for.
            "strict_sni_host": True,
            "tls_connection_policies": [{}],
            "routes": [
                *(_host_route(r) for r in routes),
                {"handle": [_static(NO_ROUTE, NO_ROUTE_TEXT)]},
            ],
        }
    }
    if options.access_log:
        servers[SERVER]["logs"] = {}
    http: dict[str, Any] = {"servers": servers}
    if options.http_port != HTTP_PORT:
        http["http_port"] = options.http_port
    if options.https_port != HTTPS_PORT:
        http["https_port"] = options.https_port
    apps: dict[str, Any] = {"http": http}
    policies = []
    acme = [r.hostname for r in routes if r.certificate != "internal"]
    internal = [r.hostname for r in routes if r.certificate == "internal"]
    if acme:
        policies.append({"subjects": acme, "issuers": [_issuer(options)]})
    if internal:
        policies.append({"subjects": internal, "issuers": [{"module": "internal"}]})
    if policies:
        apps["tls"] = {"automation": {"policies": policies}}
    if internal:
        # Caddy's own authority stays inside its volume: it never tries to add its root
        # to the trust store of whatever it runs on.
        apps["pki"] = {"certificate_authorities": {"local": {"install_trust": False}}}
    out: dict[str, Any] = {"admin": {"listen": options.admin}, "apps": apps}
    if options.access_log:
        out["logging"] = {
            "logs": {
                "default": {"exclude": ["http.log.access"]},
                "access": {
                    "include": ["http.log.access"],
                    "encoder": {"format": "json"},
                    "writer": {
                        "output": "file",
                        "filename": options.access_log,
                        "roll_size_mb": LOG_ROLL_MB,
                        "roll_keep": LOG_KEEP_FILES,
                        "roll_keep_days": LOG_KEEP_DAYS,
                    },
                },
            }
        }
    return out


def text(document: dict[str, Any]) -> str:
    """The configuration as the bytes Caddy gets: sorted keys, so equal means equal."""
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def digest(document: Any) -> str:
    blob = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
