"""Asking the system about the processes a test started."""

from pathlib import Path


def alive(pid: int) -> bool:
    """Whether a process still runs; one that ended and waits to be collected does not."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):  # gone, also between open and read
        return False
    return text.rsplit(")", 1)[1].split()[0] != "Z"
