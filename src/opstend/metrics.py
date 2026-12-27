"""`/metrics`: OpsTend's state for Prometheus and anything that reads its text format
(OpenMetrics-compatible exposition, version 0.0.4).

What is counted comes from the replicated state, so every controller answers the same
for the fleet; `opstend_node_*` describe the node that answers. Names, not secrets:
machine, application and service names appear as labels.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from opstend import __version__
from opstend.workloads.backups import good_record

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _number(value: float) -> str:
    """Exactly: timestamps need all their digits."""
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def _label(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Exposition:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def family(
        self, name: str, kind: str, help_text: str, samples: Iterable[tuple[dict[str, Any], float]]
    ) -> None:
        self.lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
        for labels, value in samples:
            shown = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
            number = _number(value)
            self.lines.append(f"{name}{{{shown}}} {number}" if shown else f"{name} {number}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _seconds(value: Any) -> float | None:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def render(rt: Any) -> str:
    f = rt.fleet()
    store = rt.store
    out = Exposition()
    raft = rt.raft
    node = rt.config.node
    out.family("opstend_info", "gauge", "OpsTend version running on the node that answers.",
               [({"version": __version__, "node": node.name}, 1)])  # fmt: skip
    out.family("opstend_node_is_leader", "gauge", "1 if the answering node leads the cluster.",
               [({"node": node.name}, 1 if raft.leader_id == node.id else 0)])  # fmt: skip
    out.family("opstend_cluster_has_quorum", "gauge", "1 if changes can be agreed on.",
               [({}, 1 if raft.has_quorum else 0)])  # fmt: skip
    out.family("opstend_cluster_term", "gauge", "Raft term; it rises with every election.",
               [({}, raft.term)])  # fmt: skip
    out.family(
        "opstend_cluster_voters", "gauge", "Controllers that vote.", [({}, len(raft.voters))]
    )

    nodes = f.nodes()
    out.family("opstend_node_up", "gauge", "1 if an OpsTend node is healthy.",
               [({"node": n.name, "site": n.site, "voter": str(n.voter).lower()},
                 1 if n.state == "healthy" else 0) for n in nodes])  # fmt: skip

    hosts = f.hosts()
    out.family("opstend_host_healthy", "gauge", "1 if a managed machine is healthy.",
               [({"host": h.name, "site": h.site, "platform": h.platform},
                 1 if h.health == "ok" else 0) for h in hosts])  # fmt: skip
    out.family("opstend_host_cpu_ratio", "gauge", "CPU load of a machine (0 to 1).",
               [({"host": h.name}, h.usage.cpu_pct / 100) for h in hosts if h.usage.cpu_pct is not None])  # fmt: skip
    out.family("opstend_host_memory_used_bytes", "gauge", "Memory in use.",
               [({"host": h.name}, h.usage.memory_mb * 1048576) for h in hosts if h.usage.memory_mb is not None])  # fmt: skip
    out.family("opstend_host_memory_bytes", "gauge", "Memory of a machine.",
               [({"host": h.name}, h.capacity.memory_mb * 1048576) for h in hosts if h.capacity.memory_mb])  # fmt: skip

    names = {h.id: h.name for h in hosts}
    waiting: Counter[tuple[str, bool]] = Counter()
    for u in f.updates():
        waiting[(names.get(u.target, u.target), bool(u.security))] += 1
    out.family("opstend_updates_waiting", "gauge", "Updates waiting, per machine.",
               [({"host": h, "security": str(s).lower()}, n) for (h, s), n in sorted(waiting.items())])  # fmt: skip

    findings = Counter(str(x.severity) for x in f.findings())
    out.family("opstend_findings", "gauge", "Open security findings by severity.",
               [({"severity": s}, findings.get(s, 0)) for s in ("critical", "high", "medium", "low")])  # fmt: skip

    services = f.services()
    out.family("opstend_service_healthy", "gauge", "1 if a service passes its checks.",
               [({"service": s.name}, 1 if s.health == "ok" else 0) for s in services])  # fmt: skip

    workloads = [w for w in store.list("workload") if w.get("state") != "removed"]
    out.family("opstend_application_running", "gauge", "1 if an application runs.",
               [({"application": w.get("name", w["id"]), "state": w.get("state", "")},
                 1 if w.get("state") == "running" else 0) for w in workloads])  # fmt: skip
    latest: dict[str, float] = {}
    for b in store.list("backup"):
        when = _seconds(b.get("created_at"))
        if good_record(b) and when is not None:
            latest[b["workload_id"]] = max(latest.get(b["workload_id"], 0), when)
    labels = {w["id"]: w.get("name", w["id"]) for w in workloads}
    out.family("opstend_application_last_backup_timestamp_seconds", "gauge",
               "When the newest complete backup of an application was made.",
               [({"application": labels[k]}, v) for k, v in sorted(latest.items()) if k in labels])  # fmt: skip

    jobs = Counter(str(j.state) for j in rt.engine.list())
    out.family(
        "opstend_jobs",
        "gauge",
        "Jobs by state.",
        [({"state": s}, n) for s, n in sorted(jobs.items())],
    )
    return out.text()
