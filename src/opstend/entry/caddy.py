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
* **A last route that answers 421** for every other name, so that a name that was
  withdrawn serves nothing of any application.
* **Certificates** per name: from the ACME CA of the entry (RFC 8555, HTTP-01 and
  TLS-ALPN-01), or from Caddy's own CA for names that are not public.
* **Access log** as JSON lines in a file that rotates, and request counters per host
  name on a status port that is not published.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

ADMIN = "unix//tmp/caddy-admin.sock"
HTTP_PORT = 80
HTTPS_PORT = 443
STATUS_PORT = 9180
LETS_ENCRYPT = "https://acme-v02.api.letsencrypt.org/directory"
# Written from the entry's setting `acme_root`; named in the configuration only when filled.
ACME_ROOTS = "/etc/caddy/acme-roots.pem"
ACCESS_LOG = "/var/log/caddy/access.log"
SERVER = "entry"
NO_ROUTE = 421  # Misdirected Request: this server does not answer for the name
NO_ROUTE_TEXT = "No application is published under this name.\n"
DENIED_TEXT = "This address may not open this application.\n"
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
class Route:
    """One publication as the entry serves it."""

    hostname: str
    upstream: str  # address:port or name:port, plain HTTP
    ranges: tuple[str, ...] = ()  # who may open it; empty: anyone
    certificate: str = "acme"  # acme | internal
    hsts: bool = False  # only once a certificate was seen working
    max_upload_mb: int = 1024


@dataclass(frozen=True)
class Options:
    """What an entry was set up with."""

    acme_directory: str = LETS_ENCRYPT
    acme_email: str = ""
    acme_roots: bool = False  # the file ACME_ROOTS holds the CA's own root
    status_path: str = ""  # request counters under this path; empty: no status port
    access_log: str = ACCESS_LOG  # empty: no access log (the tests' temporary folders)
    http_port: int = HTTP_PORT
    https_port: int = HTTPS_PORT
    status_port: int = STATUS_PORT
    admin: str = ADMIN


def _static(status: int, body: str) -> dict[str, Any]:
    return {"handler": "static_response", "status_code": status, "body": body}


def _host_route(route: Route) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    if route.ranges:
        steps.append(
            {
                "match": [{"not": [{"remote_ip": {"ranges": sorted(route.ranges)}}]}],
                "handle": [_static(403, DENIED_TEXT)],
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
    handlers.append(
        {
            "handler": "reverse_proxy",
            "upstreams": [{"dial": route.upstream}],
            "transport": {
                "protocol": "http",
                "dial_timeout": DIAL_TIMEOUT,
                "response_header_timeout": RESPONSE_HEADER_TIMEOUT,
            },
        }
    )
    steps.append({"handle": handlers})
    return {
        "match": [{"host": [route.hostname]}],
        "handle": [{"handler": "subroute", "routes": steps}],
        "terminal": True,
    }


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
    if options.status_path:
        http["metrics"] = {"per_host": True}
        servers["status"] = {
            "listen": [f":{options.status_port}"],
            "automatic_https": {"disable": True},
            "routes": [
                {
                    "match": [{"path": [f"/{options.status_path}"]}],
                    "handle": [{"handler": "metrics"}],
                    "terminal": True,
                },
                {"handle": [_static(404, "")]},
            ],
        }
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


def requests_by_host(metrics: str) -> dict[str, int]:
    """Requests per host name since Caddy started, from its Prometheus text."""
    out: dict[str, int] = {}
    for line in metrics.splitlines():
        if not line.startswith("caddy_http_request_duration_seconds_count{"):
            continue
        labels, _, value = line.partition("} ")
        fields = dict(
            part.split("=", 1) for part in labels.split("{", 1)[1].split(",") if "=" in part
        )
        if fields.get("server", "").strip('"') != SERVER:
            continue
        host = fields.get("host", "").strip('"')
        try:
            count = int(float(value.split()[0]))
        except (ValueError, IndexError):
            continue
        if host:
            out[host] = out.get(host, 0) + count
    return out
