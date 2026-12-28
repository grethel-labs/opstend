"""Record the demo's answers for the online demo, in every language.

    uv run python scripts/online_demo.py <output directory>

Each language is recorded from a fresh demo of exactly this commit, run in this process:
nothing listens on a port, so no other program can answer in its place. The answers are
written as `<lang>.json` for `web/src/demo/online.ts`, which plays them back.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote

from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

LANGUAGES = ("en", "de", "fr", "it", "es")
# The address the recordings were always made at; some answers name it.
BASE = "http://127.0.0.1:8095"

LISTS = (
    "/api/session", "/api/overview", "/api/hosts", "/api/guests", "/api/services", "/api/network",
    "/api/security", "/api/updates", "/api/app-updates", "/api/jobs", "/api/events?limit=200",
    "/api/island", "/api/settings/index", "/api/catalog", "/api/workloads", "/api/kept-data",
    "/api/adapter-builds", "/api/cluster", "/api/vpn",
    "/api/catalog/sources", "/api/catalog/published", "/api/catalog/look",
    "/api/apps/overview", "/api/apps/update-default",
    "/api/policy", "/api/integrations", "/api/notifications", "/api/users", "/api/identity/oidc",
    "/api/tokens", "/api/web-certificate", "/api/account/security", "/api/system-services",
    "/api/web-certificate/authority", "/api/web-certificate/authority?scope=fleet",
    "/api/directory", "/api/directory/vm",
    "/api/disaster", "/api/offsite", "/api/storage", "/api/data-key", "/api/onboarding",
    "/api/tokens/settings",
    "/api/onboarding/vpn-plan", "/api/proxmox", "/api/zorec/status", "/api/zorec/settings",
    "/api/zorec/selection", "/api/push", "/api/secrets", "/api/secrets/access", "/api/secrets/apps",
    "/api/secrets/apps/workstation/values", "/api/subscriptions", "/api/subscriptions/mine",
    "/api/people/mine", "/api/people/sign-ins",
    "/api/secrets/applications",
    "/api/model-service", "/api/vulnerability-data", "/api/network/sources",
    "/api/network/source-types",
    "/api/public-entry", "/api/publications", "/api/first-steps", "/api/web-apps",
    "/api/disaster/inventory", "/api/disaster/drills", "/api/relocation",
)  # fmt: skip


# --- the keys of web/src/demo/online.ts, so that recording and playing back agree ------


def _form(value: str) -> str:
    """One value as URLSearchParams writes it (application/x-www-form-urlencoded)."""
    return quote_plus(value, safe="*").replace("~", "%7E")


def key(path: str) -> str:
    route, _, query = path.partition("?")
    params = parse_qsl(query, keep_blank_values=True)
    layers = next((v for k, v in params if k == "layers"), None)
    if layers:
        at = next(i for i, (k, _) in enumerate(params) if k == "layers")
        params = [p for p in params if p[0] != "layers"]
        params.insert(at, ("layers", ",".join(sorted(layers.split(",")))))
    params.sort(key=lambda p: p[0].encode("utf-16-be"))
    rest = "&".join(f"{_form(k)}={_form(v)}" for k, v in params)
    return unquote(route) + (f"?{rest}" if rest else "")


def write_key(method: str, path: str, body: dict[str, Any] | None) -> str:
    b = body or {}
    steps = b.get("steps")
    asks = b.get("action")
    if asks is None:
        asks = b.get("adapter")
    if asks is None and isinstance(steps, list) and steps:
        asks = steps[0].get("action")
    asks = asks if asks is not None else ""
    return f"{method} {key(path)}{f' {asks}' if asks else ''}"


def enc(value: str) -> str:
    """encodeURIComponent."""
    return quote(value, safe="!'()*~")


# --- recording ---------------------------------------------------------------------------


def record(lang: str) -> dict[str, Any]:
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    with TestClient(build_app(rt), base_url=BASE, client=("127.0.0.1", 50000)) as client:
        return Recorder(client, lang).run()


class Recorder:
    def __init__(self, client: TestClient, lang: str) -> None:
        self.client, self.lang = client, lang
        self.cookie = ""
        self.csrf = ""
        self.get: dict[str, Any] = {}
        self.write: dict[str, Any] = {}

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        headers = {"accept-language": self.lang, "cookie": self.cookie, "x-csrf-token": self.csrf}
        self.client.cookies.clear()  # only the session cookie below, as a browser keeps it
        res = self.client.request(method, path, headers=headers, json=body)
        if found := res.headers.get("set-cookie"):
            self.cookie = found.split(";")[0]
        try:
            data = res.json() if res.content else None
        except ValueError:
            data = None
        return {"status": res.status_code, "body": data}

    def read(self, path: str) -> Any:
        found = self.call("GET", path)
        if found["status"] < 500:
            self.get[key(path)] = found
        return found["body"] if found["status"] == 200 else None

    def preview(self, path: str, body: dict[str, Any] | None = None) -> None:
        found = self.call("POST", path, body)
        if found["status"] < 400:
            self.write[write_key("POST", path, body)] = found
            made = found["body"] if isinstance(found["body"], dict) else {}
            if made.get("id") and made.get("fingerprint"):
                self.read(f"/api/jobs/{made['id']}")

    def run(self) -> dict[str, Any]:
        self.csrf = self.call("GET", "/api/session")["body"]["csrf"]
        self.call("PUT", "/api/session/lang", {"lang": self.lang})
        lists = {path: self.read(path) for path in LISTS}

        def ids(value: Any) -> list[str]:
            return [x["id"] for x in (value if isinstance(value, list) else []) if x.get("id")]

        def of(path: str, field: str) -> list[Any]:
            found = lists.get(path)
            return (found.get(field) or []) if isinstance(found, dict) else []

        for i in ids(lists["/api/hosts"]):
            self.read(f"/api/hosts/{enc(i)}")
            self.read(f"/api/hosts/{enc(i)}/memory")
        for host in of("/api/model-service", "hosts"):
            self.read(f"/api/model-service/choices?host={enc(host['id'])}")
        for i in ids(lists["/api/guests"]):
            self.read(f"/api/guests/{enc(i)}")
            self.read(f"/api/proxmox/guests/{enc(i)}/ha")
        for i in ids(lists["/api/jobs"]):
            self.read(f"/api/jobs/{i}")
        for i in ids(lists["/api/catalog"]):
            self.read(f"/api/catalog/{i}")
        for i in ids(lists["/api/adapter-builds"]):
            self.read(f"/api/adapter-builds/{i}")
        for node in of("/api/cluster", "nodes"):
            self.read(f"/api/cluster/nodes/{enc(node['id'])}/removal")
            self.read(f"/api/cluster/nodes/{enc(node['id'])}/port")
            for may in ("true", "false"):
                self.read(f"/api/cluster/nodes/{enc(node['id'])}/controller?may={may}")
        # The pages of the Applications shop: each program and where it would fit.
        for i in ids(of("/api/apps/overview", "programs")):
            for part in ("", "/fit"):
                self.read(f"/api/apps/programs/{enc(i)}{part}")
        for i in ids(lists["/api/workloads"]):
            for part in ("", "/backups", "/recovery", "/updates", "/move-targets", "/publications", "/emergency", "/config", "/firewall"):
                self.read(f"/api/workloads/{i}{part}")
            # The pages the application brings, and what their read commands answer.
            shown = self.read(f"/api/workloads/{i}/panel") or {}
            for action, about in (shown.get("actions") or {}).items():
                if about.get("read"):
                    self.read(f"/api/workloads/{i}/panel/data/{action}")
        # Every way the network map can be asked for.
        layers = ["access", "network", "physical"]
        for mask in range(1, 8):
            chosen = ",".join(name for i, name in enumerate(layers) if mask & (1 << i))
            for clients in ("false", "true"):
                for dark in ("false", "true"):
                    self.read(
                        f"/api/network/topology?layers={chosen}&clients={clients}&dark={dark}"
                    )

        # Previews of the things people try: each makes a job that can be approved.
        for guest in lists["/api/guests"] or []:
            for action in ("snapshot", "start", "stop", "shutdown", "reboot", "backup"):
                self.preview(
                    f"/api/guests/{enc(guest['id'])}/jobs",
                    {"action": action, "params": {"name": "demo", "description": ""}},
                )
        for w in lists["/api/workloads"] or []:
            for action in ("start", "stop", "restart", "test", "backup", "remove", "promote"):
                self.preview(f"/api/workloads/{w['id']}/actions", {"action": action})
        for adapter in lists["/api/catalog"] or []:
            secrets = {
                s["name"]: "demo-password-123"
                for s in adapter["settings"]
                if s["type"] == "secret"
                and s.get("required")
                and not s.get("generate")
                and not s.get("template")
            }
            request = {
                "adapter": adapter["id"],
                "id": f"{adapter['id']}-demo",
                "name": adapter["name"],
                "settings": {},
                "secrets": secrets,
                "environment": "sandbox",
            }
            self.preview("/api/workloads/preview", request)
            self.preview("/api/workloads", request)
        for insight in of("/api/network", "insights"):
            self.preview(f"/api/network/insights/{enc(insight['id'])}/fix")
        for device in of("/api/network", "devices"):
            if device.get("upgrade_to"):
                self.preview(
                    "/api/jobs",
                    {
                        "title": f"Firmware {device['name']}",
                        "target": device["id"],
                        "steps": [
                            {"action": "network.device_upgrade", "params": {"device": device["id"]}}
                        ],
                    },
                )
        catalog = {} if self.lang == "en" else i18n.catalog(self.lang)
        return {"catalog": catalog, "get": self.get, "write": self.write}


def main(argv: list[str]) -> int:
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    for lang in LANGUAGES:
        recording = record(lang)
        (out / f"{lang}.json").write_text(
            json.dumps(recording, ensure_ascii=False, separators=(",", ":"))
        )
        print(f"{lang}: {len(recording['get'])} answers, {len(recording['write'])} previews")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
