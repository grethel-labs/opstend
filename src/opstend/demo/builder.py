"""The adapter build in the demo: a scripted model and a pretend sandbox.

The loop, its checks and the web app are the real ones. The first draft asks for a
page that does not exist; the second one is corrected. Nothing runs anywhere.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from opstend.adapters.runner import Runner
from opstend.builder import image
from opstend.builder.trial import Outcome
from opstend.i18n import trn
from opstend.workloads.models import Workload
from opstend.zorec.providers import Kind, ProviderConfig, Reply

if TYPE_CHECKING:
    from opstend.builder.service import Trial

DRAFT = """\
name: {name}
version: "1.0.0"
description: Shows the readings of a weather station.
category: iot
services:
  - name: web
    image: docker.io/library/nginx:1.27-alpine
    ports: [{{container: 80, exposure: lan}}]
    volumes: [{{name: data, path: /usr/share/nginx/html, backup: true}}]
    read_only: false
    memory_mb: 128
settings:
  - {{name: admin_password, label: Admin password, type: secret, generate: true, env: ADMIN_PASSWORD}}
resources: {{cpus: 0.5, memory_mb: 128, storage_gb: 1}}
network: {{egress: none}}
tests:
  - {{name: Web interface answers, service: web, port: 80, path: {path}}}
backup_paths: [/usr/share/nginx/html]
"""


class DemoWriter:
    def __init__(self) -> None:
        self.config = ProviderConfig(
            id="demo-writer",
            label="Demo model (scripted)",
            kind=Kind.OPENAI,
            url="http://demo.invalid/v1",
            local=True,
            context_tokens=32000,
        )

    @property
    def model(self) -> str:
        return "demo"

    async def models(self) -> list[str]:
        return ["demo"]

    async def complete(
        self, system: str, messages: list[dict[str, str]], max_tokens: int | None = None
    ) -> Reply:
        found = re.search(
            r"Write the adapter for this software: (.{1,60}?)\.(\n|$)", messages[0]["content"]
        )
        name = re.sub(r"[^\w .-]", "", found.group(1) if found else "Application") or "Application"
        corrected = len(messages) > 1
        summary = (
            "The server has no page at /healthz, so the test now asks for the start page."
            if corrected
            else "A first draft from the project's files."
        )
        draft = DRAFT.format(name=name, path="/" if corrected else "/healthz")
        return Reply(f"{summary}\n```yaml\n{draft}```", "demo")


def demo_trial(delay: float) -> Trial:
    async def run(
        w: Workload, _secrets: dict[str, str], _runner: Runner, *, dns: Sequence[str] = ()
    ) -> Outcome:
        await asyncio.sleep(delay * 5)
        ok = all(t.get("path") != "/healthz" for t in w.tests)
        outcome = Outcome(
            ok=ok,
            error="" if ok else trn("{count} check failed", "{count} checks failed", count=1),
            checks=[{**t, "ok": ok, "detail": "200" if ok else "404"} for t in w.tests],
            containers=[
                {
                    "name": w.container(s.name),
                    "status": "running",
                    "exit": 0,
                    "restarts": 0,
                    "oom": False,
                }
                for s in w.services
            ],
        )
        if not ok:
            outcome.logs = {"web": '"GET /healthz HTTP/1.1" 404 153 "-" "curl/8.16.0"'}
        return outcome

    return run


# -- images built from source, pretended -------------------------------------------------

DEMO_CONTAINERFILE = """FROM docker.io/library/python:3.13-alpine
RUN pip install --no-cache-dir flask==3.1.0
COPY . /app
EXPOSE 8080
CMD ["python", "/app/app.py"]
"""


async def demo_containerfile(_repository: str, _commit: str, _path: str) -> str:
    return DEMO_CONTAINERFILE


async def demo_image_build(
    _runner: Runner, req: image.Request, _containerfile: str, host_id: str
) -> image.Outcome:
    """A build that pretends to succeed, with an ID made from what was asked for."""
    await asyncio.sleep(0.05)
    ident = hashlib.sha256(f"{req.repository}{req.commit}{req.image}".encode()).hexdigest()
    record = image.BuiltImage(
        id=ident,
        image=req.image,
        image_id=f"sha256:{ident}",
        repository=req.repository,
        commit=req.commit,
        version=req.version,
        context=req.context,
        containerfile=req.containerfile,
        target=req.target,
        hosts=[host_id],
        built_on=host_id,
        allowed=list(req.hosts),
        reached=list(req.hosts[:2]),
        components=42,
    )
    return image.Outcome(ok=True, image=record, reached=record.reached)
