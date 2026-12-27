"""What an operator can do when the host cannot prepare isolated containers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opstend import i18n
from opstend.i18n import tr, trn
from opstend.workloads.hostprep import LOCK_WAIT_S, PackageFailure

if TYPE_CHECKING:
    from opstend.core.jobs import Job

JOB_MESSAGE = "Container preparation on {host} failed. {problem}"
PROXMOX_PROBLEM = (
    "Proxmox's enterprise repository refused APT: this Proxmox VE has no subscription. "
    "OpsTend offers a job that switches the host to Proxmox's no-subscription "
    "repository; after you approve it, setup is tried again."
)


def is_known(status: int) -> bool:
    """Whether an exit status is one of `PackageFailure`."""
    return status in {int(failure) for failure in PackageFailure}


def message(status: int, host: str) -> str:
    if status == PackageFailure.PROXMOX_SUBSCRIPTION:
        problem = tr(PROXMOX_PROBLEM)
    elif status == PackageFailure.REPOSITORY_ACCESS:
        problem = tr(
            "APT could not refresh the package index because a configured repository refused access. "
            "Check the repository credentials or subscription on the host, then retry setup."
        )
    elif status == PackageFailure.REPOSITORY_REFRESH:
        problem = tr(
            "APT could not refresh the package index. Check the configured repositories, "
            "their signing keys and the host's network access, then retry setup."
        )
    elif status == PackageFailure.INSTALL:
        problem = tr(
            "The host could not install Podman or its container DNS dependency. Check the "
            "host's package manager and configured repositories, then retry setup."
        )
    elif status == PackageFailure.FIREWALL:
        problem = tr(
            "The host lacks nft, which OpsTend needs for the firewall around applications, "
            "and could not install it (package nftables). Install nftables with the host's "
            "package manager, then try again."
        )
    elif status == PackageFailure.NO_MANAGER:
        problem = tr(
            "The host has no supported package manager. Install Podman and aardvark-dns on "
            "the host or choose another host, then retry setup."
        )
    elif status == PackageFailure.BUSY:
        problem = trn(
            "Another program was still installing software there after {count} minute. Try "
            "again when it is done. If nothing is installing, a lock was left behind; the "
            "package manager on that computer says which.",
            "Another program was still installing software there after {count} minutes. Try "
            "again when it is done. If nothing is installing, a lock was left behind; the "
            "package manager on that computer says which.",
            count=LOCK_WAIT_S // 60,
        )
    elif status == PackageFailure.SOCKETS_REFUSED:
        problem = tr(
            "AppArmor on this host refuses network sockets for containers, under every "
            "profile OpsTend can give them, so nothing was started. The host's kernel log "
            "(journalctl -k) shows the refusals. Update the host's kernel and try again, or "
            "choose another host."
        )
    else:
        problem = tr(
            "Run sudo opstend prepare-containers on the host to see the failure, fix it, "
            "then retry setup."
        )
    return tr(JOB_MESSAGE, host=host, problem=problem)


def refused_by_proxmox(job: Job) -> str:
    """The host whose Proxmox enterprise repository refused this job, or ""."""
    for step in job.steps:
        meta = step.i18n.get("error") or {}
        problem = (meta.get("p") or {}).get("problem")
        inner = problem.get("__i18n__") if isinstance(problem, dict) else None
        template = inner.get("t") if isinstance(inner, dict) else None
        if step.error and meta.get("t") == JOB_MESSAGE and template == PROXMOX_PROBLEM:
            return str(step.params.get("host") or "")
    return ""


def job_problem(job: Job | None) -> str:
    """The host problem from a failed setup job, with its translation metadata."""
    if job is None:
        return ""
    for step in job.steps:
        meta = step.i18n.get("error")
        if step.error and meta and meta.get("t") == JOB_MESSAGE:
            return i18n.stored(step.error, meta)
    return ""
