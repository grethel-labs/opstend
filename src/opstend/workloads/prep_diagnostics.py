"""What an operator can do when the host cannot prepare isolated containers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opstend import i18n
from opstend.i18n import tr
from opstend.workloads.hostprep import PackageFailure

if TYPE_CHECKING:
    from opstend.core.jobs import Job

JOB_MESSAGE = "Container preparation on {host} failed. {problem}"


def message(status: int, host: str) -> str:
    if status == PackageFailure.REPOSITORY_ACCESS:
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
    elif status == PackageFailure.NO_MANAGER:
        problem = tr(
            "The host has no supported package manager. Install Podman and aardvark-dns on "
            "the host or choose another host, then retry setup."
        )
    else:
        problem = tr(
            "Run sudo opstend prepare-containers on the host to see the failure, fix it, "
            "then retry setup."
        )
    return tr(JOB_MESSAGE, host=host, problem=problem)


def job_problem(job: Job | None) -> str:
    """The host problem from a failed setup job, with its translation metadata."""
    if job is None:
        return ""
    for step in job.steps:
        meta = step.i18n.get("error")
        if step.error and meta and meta.get("t") == JOB_MESSAGE:
            return i18n.stored(step.error, meta)
    return ""
