"""The applications page in the demo (docs/design-app-shop.md): a program in several
variants from one repository, and an update that did not work."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.core.store import Store
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Environment, UpdatePolicy, Workload, WorkloadState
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
            # Small and without ports, so that it takes from the demo's hosts nothing
            # that a guide or a test counts on.
            "services": [{"name": "speech", "image": "ghcr.io/grethel-labs/speech:1.2.0"}],
            "resources": {"cpus": 0.05, "memory_mb": 32, "storage_gb": 1},
            "tests": [{"name": "Answers", "service": "speech", "command": ["speech", "--check"]}],
            **more,
        }
    )


def _installed(store: Store, newer: Adapter, workload_id: str, name: str) -> Workload:
    """An application of the version before `newer`: the newer adapter is offered."""
    older = newer.model_copy(deep=True, update={"version": "1.1.0"})
    older.services[0].image = "ghcr.io/grethel-labs/speech:1.1.0"
    w = older.instantiate(workload_id, name, {}, {})
    w.host_id, w.state, w.created_by = "linux:host-b", WorkloadState.RUNNING, "anna"
    w.updates = UpdatePolicy.OFF  # offered, not proposed: the guide's decisions stay
    w.tests = [{**t, "ok": True, "detail": "0"} for t in w.tests]
    store.put("workload", w.id, w.model_dump(mode="json"))
    digests = {str(newer.services[0].image): f"sha256:{'6' * 64}"}
    store.put(
        "app_update", w.id, AppUpdates(id=w.id, adapter_digests=digests).model_dump(mode="json")
    )
    return w


def _update_job(workload_id: str, title: str, state: JobState, hours: int) -> Job:
    when = datetime.now(UTC) - timedelta(hours=hours)
    return Job(
        id=f"demo-{workload_id}-update",
        title=title,
        category="workload",
        target=f"workload/{workload_id}",
        state=state,
        requested_by="anna",
        approved_by="anna",
        created_at=when,
        updated_at=when + timedelta(minutes=4),
        message="The trial on a copy did not pass its checks; nothing was changed.",
        steps=[
            Step(
                action="workload.update",
                params={"workload": workload_id, "adapter": "1.2.0", "images": {}},
                state=StepState.FAILED if state == JobState.FAILED else StepState.ROLLED_BACK,
                error="The trial on a copy did not pass its checks.",
            )
        ],
    )


def _sandbox(
    store: Store, adapter: Adapter, base: str, name: str, state: JobState, hours: int
) -> None:
    """A sandbox that was asked for and not started: its job waits for approval, or was
    rejected (`Instance.job`)."""
    w = adapter.instantiate(f"{base}-sbx", f"{name} (sandbox)", {}, {})
    w.environment, w.state = Environment.SANDBOX, WorkloadState.DRAFT
    w.host_id, w.created_by = "linux:host-b", "anna"
    store.put("workload", w.id, w.model_dump(mode="json"))
    when = datetime.now(UTC) - timedelta(hours=hours)
    job = Job(
        id=f"demo-{w.id}-start",
        title=f"{name} in a sandbox",
        category="deploy",
        target=f"workload/{w.id}",
        state=state,
        requested_by="anna",
        created_at=when,
        updated_at=when + timedelta(minutes=2),
        steps=[
            Step(
                action="workload.deploy",
                params={"workload": w.id, "host": "linux:host-b", "fresh": True},
                title=f"{name} in a sandbox on host-b",
            )
        ],
    )
    store.put("job", job.id, job.model_dump(mode="json"))


def _found(store: Store) -> None:
    """A service a source offers that nobody took yet."""
    from opstend.builder import published

    if published.kept(store) is not None:
        return
    item = published.Found(
        key="grethel-labs:recipes",
        source="grethel-labs",
        kind=published.SourceKind.GITHUB,
        adapter="recipes",
        name="Recipes",
        version="0.4.0",
        description="Collects the family's recipes and plans the week's meals.",
        category="productivity",
        repository="https://github.com/grethel-labs/recipes",
        release="v0.4.0",
        file="opstend-adapter.yaml",
        file_url="https://github.com/grethel-labs/recipes/releases/tag/v0.4.0",
        sha256="7" * 64,
        images=[
            published.ImageCheck(
                service="recipes",
                image="ghcr.io/grethel-labs/recipes:0.4.0",
                signature="verified",
            )
        ],
    )
    report = published.Report(checked_at=datetime.now(UTC), found=[item])
    store.set_meta(published.REPORT, report.model_dump_json())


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
    cpu = variants[1]
    _installed(store, cpu, "speech", "Speech")
    # Two sandboxes that were asked for: one waits for approval, one was rejected.
    _sandbox(store, cpu, "speech-try", "Speech try", JobState.AWAITING_APPROVAL, 1)
    _sandbox(store, cpu, "speech-old", "Speech old", JobState.REJECTED, 50)
    # Its update was tried on a copy and taken back.
    _installed(store, cpu, "speech-lab", "Speech lab")
    back = _update_job("speech-lab", "Update Speech lab", JobState.ROLLED_BACK, 30)
    store.put("job", back.id, back.model_dump(mode="json"))
    # The last update of ntfy did not work; its newer adapter is still offered.
    failed = _update_job("push", "Update ntfy", JobState.FAILED, 20)
    failed.steps[0].params["adapter"] = "1.0.0"
    store.put("job", failed.id, failed.model_dump(mode="json"))
    _found(store)
