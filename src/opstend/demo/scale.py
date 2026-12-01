"""A large fleet for the demo: `opstend demo --scale 200` adds machines with VMs and
containers, updates and findings, and applications, so that pages and the API can be
measured at the size of a real fleet. Made from the demo's own examples, the same on
every start.
"""

from __future__ import annotations

import random
from typing import Any

from opstend.core.store import Store

GUESTS_PER_HOST = 4
FINDINGS_PER_HOST = 6


def grow(store: Store, hosts: int, apps: int = 50) -> None:
    """Add `hosts` Linux machines and `apps` applications spread over them."""
    rng = random.Random(hosts * 1000 + apps)  # noqa: S311 - example data, the same each start
    host_examples = [h for h in store.list("host") if h["platform"] == "linux"]
    guest_examples = [g for g in store.list("guest") if g["kind"] == "vm"] or store.list("guest")
    update_examples = [u for u in store.list("update") if u["kind"] == "package"]
    finding_examples = store.list("finding")
    added: list[str] = []
    for n in range(hosts):
        base: dict[str, Any] = rng.choice(host_examples)
        name = f"srv-{n:03d}"
        host_id = f"linux:{name}"
        site = ("Werkstatt", "Büro", "Rechenzentrum")[n % 3]
        usage = dict(base["usage"])
        usage["cpu_pct"] = round(rng.uniform(2, 95), 1)
        store.put(
            "host",
            host_id,
            {
                **base,
                "id": host_id,
                "name": name,
                "address": f"10.{30 + n // 250}.{n % 250}.10",
                "site": site,
                "usage": usage,
                "health": rng.choice(["ok"] * 8 + ["warning", "critical"]),
                "devices": [],
            },
        )
        added.append(host_id)
        for g in range(GUESTS_PER_HOST):
            example = rng.choice(guest_examples)
            guest_id = f"{host_id}:vm:{100 + g}"
            store.put(
                "guest",
                guest_id,
                {
                    **example,
                    "id": guest_id,
                    "host_id": host_id,
                    "native_id": str(100 + g),
                    "name": f"{name}-vm{g}",
                },
            )
        for u, example in enumerate(rng.sample(update_examples, min(3, len(update_examples)))):
            store.put(
                "update",
                f"{host_id}:u{u}",
                {**example, "id": f"{host_id}:u{u}", "target": host_id},
            )
        for f, example in enumerate(
            rng.sample(finding_examples, min(FINDINGS_PER_HOST, len(finding_examples)))
        ):
            store.put(
                "finding",
                f"{host_id}:f{f}",
                {**example, "id": f"{host_id}:f{f}", "target": host_id},
            )
    _apps(store, added, apps, rng)


def _apps(store: Store, hosts: list[str], count: int, rng: random.Random) -> None:
    from opstend.workloads.catalog import load_builtin
    from opstend.workloads.models import WorkloadState

    catalog = load_builtin()
    simple = [
        a for a in catalog.values()
        if not any(s.required and s.default is None and not s.generate for s in a.settings)
    ]  # fmt: skip
    for n in range(count):
        adapter = simple[n % len(simple)]
        wl = adapter.instantiate(f"app-{n:02d}", f"{adapter.name} {n:02d}", {}, {})
        wl.host_id = rng.choice(hosts) if hosts else None
        wl.state = WorkloadState.RUNNING
        wl.created_by = "anna"
        store.put("workload", wl.id, wl.model_dump(mode="json"))
