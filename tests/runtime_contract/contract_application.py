"""The small application the contract tests run: one service with a volume, a secret, a
published port and a check. It is HAProxy, whose image the tests have anyway, answering by
itself:

    /        how often it was started with this volume, one line each
    /secret  its secret, which shows that it reached the program (a throwaway value)
"""

from __future__ import annotations

from typing import Any

from opstend import secrets
from opstend.workloads import ingress
from opstend.workloads.models import Workload

ID, SERVICE, UNIT, PORT = "contract", "web", "contract-web", 8080
VOLUME, SECRET = f"opstend-{ID}-data", f"opstend-{ID}-app-key"
STARTED = "the application starts"
CHECK = ["wget", "-q", "-O", "/dev/null", f"http://127.0.0.1:{PORT}/"]

_CONFIG = r"\n".join(
    [
        "defaults",
        " mode http",
        " timeout client 5s",
        " timeout connect 5s",
        " timeout server 5s",
        "frontend web",
        f" bind :{PORT}",
        ' http-request return status 200 content-type text/plain lf-string "%[env(APP_KEY)]"'
        " if { path /secret }",
        " http-request return status 200 content-type text/plain file /data/starts",
        "",
    ]
)
SCRIPT = (
    f"echo {STARTED}; echo start >> /data/starts; printf '%b' '{_CONFIG}' > /tmp/h.cfg; "
    "exec haproxy -db -f /tmp/h.cfg"
)


class Vault(secrets.Vault):
    """One throwaway secret, made up for each run."""

    def __init__(self) -> None:
        import secrets as random

        self.value = random.token_hex(16)

    def reveal(self, secret_id: str) -> str:
        assert secret_id == "contract-key"
        return self.value


def application(runtime: str) -> Workload:
    definition: dict[str, Any] = {
        "id": ID,
        "name": "Contract",
        "runtime": "" if runtime == "podman" else runtime,
        "secrets": {"APP_KEY": "contract-key"},
        "tests": [{"service": SERVICE, "command": CHECK}],
        "services": [
            {
                "name": SERVICE,
                "image": ingress.IMAGE,
                "command": ["sh", "-c", SCRIPT],
                "user": "0",
                "memory_mb": 128,
                "ports": [{"container": PORT, "exposure": "lan"}],
                "volumes": [{"name": "data", "path": "/data"}],
                "env": [{"name": "APP_KEY", "secret": True}],
            }
        ],
    }
    return Workload.model_validate(definition)
