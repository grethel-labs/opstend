"""The applications page in the demo (docs/design-app-shop.md): a program in several
variants from one repository, and an update that did not work."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.core.store import Store
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import UpdatePolicy, WorkloadState
from opstend.workloads.updates import AppUpdates

REPOSITORY = "https://github.com/grethel-labs/speech"


def _speech(adapter_id: str, program: dict[str, Any], **more: Any) -> Adapter:
    return Adapter.model_validate(
        {
            "id": adapter_id,
            "name": "Speech",
            "version": "1.2.0",
            "description": "Speech to text and text to speech for your own assistants.",
            "category": "ai",
            "status": "approved",
            "origin": REPOSITORY,
            "program": {"id": "speech", **program},
            "services": [
                {
                    "name": "speech",
                    "image": "ghcr.io/grethel-labs/speech:1.2.0",
                    "ports": [{"container": 8080, "exposure": "lan"}],
                }
            ],
            "resources": {"cpus": 2, "memory_mb": 2048, "storage_gb": 10},
            "tests": [{"name": "Answers", "service": "speech", "port": 8080, "path": "/health"}],
            **more,
        }
    )


def load(store: Store) -> None:
    variants = [
        _speech(
            "speech-gpu",
            {"variant": "GPU (Vulkan)", "summary": "Fast; uses the graphics card.", "order": 10},
            devices=[{"kind": "gpu", "reason": "Runs the speech models"}],
        ),
        _speech(
            "speech-cpu",
            {"variant": "CPU", "summary": "Runs on any host, more slowly.", "order": 20},
        ),
        _speech(
            "speech-engine",
            {
                "variant": "Engine only",
                "summary": "For a gateway on another host.",
                "order": 30,
                "part": True,
            },
        ),
    ]
    for adapter in variants:
        store.put("adapter", adapter.id, adapter.model_dump(mode="json"))
    # Installed from the version before: the newer adapter is offered.
    cpu = variants[1]
    older = cpu.model_copy(deep=True, update={"version": "1.1.0"})
    older.services[0].image = "ghcr.io/grethel-labs/speech:1.1.0"
    speech = older.instantiate("speech", "Speech", {}, {})
    speech.host_id, speech.state, speech.created_by = "linux:nuc-c", WorkloadState.RUNNING, "anna"
    speech.updates = UpdatePolicy.OFF  # offered, not proposed: the guide's decisions stay
    speech.tests = [{**t, "ok": True, "detail": "200"} for t in speech.tests]
    store.put("workload", speech.id, speech.model_dump(mode="json"))
    store.put(
        "app_update",
        speech.id,
        AppUpdates(
            id=speech.id,
            adapter_digests={str(cpu.services[0].image): f"sha256:{'6' * 64}"},
        ).model_dump(mode="json"),
    )
    # The last update of ntfy did not work; its newer adapter is still offered.
    when = datetime.now(UTC) - timedelta(hours=20)
    failed = Job(
        id="demo-push-update",
        title="Update ntfy to adapter version 1.0.0",
        category="workload",
        target="workload/push",
        state=JobState.FAILED,
        requested_by="anna",
        approved_by="anna",
        created_at=when,
        updated_at=when + timedelta(minutes=4),
        message="The trial on a copy did not pass its checks; nothing was changed.",
        steps=[
            Step(
                action="workload.update",
                params={"workload": "push", "adapter": "1.0.0", "images": {}},
                state=StepState.FAILED,
                error="The trial on a copy did not pass its checks.",
            )
        ],
    )
    store.put("job", failed.id, failed.model_dump(mode="json"))
