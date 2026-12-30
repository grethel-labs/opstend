"""The bridge of an application's network forwards as the network says (#1108).

netavark sets `net.ipv4.conf.<bridge>.forwarding` when it makes a network: off for an
internal one, on for the others. A bridge was once seen with it off although its network
leads outside: the application ran and looked healthy, and nothing got out. Why is not
known. The agent reads netavark's files and /proc in its round, no command is run, and
sets the value right. What it found is logged before.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.workloads import isolation

log = logging.getLogger(__name__)

NETWORKS = Path("/etc/containers/networks")
CONF = Path("/proc/sys/net/ipv4/conf")
# Something else that keeps setting it back is not fought: after these, it is only said.
CORRECTIONS, WITHIN_S = 3, 3600


def _firewall() -> str:
    done = subprocess.run(
        ["nft", "list", "table", "inet", isolation.TABLE],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done.stdout or done.stderr


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _network(path: Path) -> tuple[dict[str, Any], str] | None:
    """A network as netavark keeps it, and the text it was read from."""
    text = _read(path)
    try:
        doc = json.loads(text or "")
    except ValueError:
        return None
    return (doc, text or "") if isinstance(doc, dict) else None


def off(networks: Path = NETWORKS, conf: Path = CONF) -> list[str]:
    """The networks of applications that lead outside and whose bridge does not forward."""
    found = []
    for path in sorted(networks.glob("*.json")):
        if not (network := _network(path)):
            continue
        doc = network[0]
        labels, bridge = doc.get("labels"), str(doc.get("network_interface") or "")
        if not isinstance(labels, dict) or isolation.LABEL not in labels:
            continue
        if doc.get("internal") is False and isolation.INTERFACE.fullmatch(bridge):
            if _read(conf / bridge / "forwarding") == "0":
                found.append(path.stem)
    return found


class Forwarding:
    def __init__(
        self,
        networks: Path = NETWORKS,
        conf: Path = CONF,
        clock: Callable[[], float] = time.monotonic,
        firewall: Callable[[], str] = _firewall,
    ) -> None:
        self.networks, self.conf = networks, conf
        self.clock, self.firewall = clock, firewall
        self.corrected: dict[str, list[float]] = {}  # when, by network id
        self.said: dict[str, str] = {}  # why a network is left as it is, by its name

    def check(self) -> None:
        found = {p: n for p in sorted(self.networks.glob("*.json")) if (n := _network(p))}
        bridges = Counter(str(doc.get("network_interface") or "") for doc, _ in found.values())
        for path, (doc, text) in found.items():
            labels = doc.get("labels")
            if isinstance(labels, dict) and isolation.LABEL in labels:
                self._check_one(path, doc, text, bridges)

    def _check_one(self, path: Path, doc: dict[str, Any], text: str, bridges: Counter[str]) -> None:
        name, bridge = path.stem, str(doc.get("network_interface") or "")
        if not isolation.INTERFACE.fullmatch(bridge) or bridge in (".", ".."):
            return self._leave(name, "it names no usable bridge")
        target = self.conf / bridge / "forwarding"
        value = _read(target)
        if value is None:  # the bridge is not there: nothing uses the network
            return None
        internal, ident = doc.get("internal"), doc.get("id")
        if not isinstance(internal, bool) or not ident:
            return self._leave(name, "it does not say whether it is internal")
        wanted = "0" if internal else "1"
        if value == wanted:
            self.said.pop(name, None)
            return None
        found = f"bridge {bridge} has forwarding={value}, internal={internal}"
        if bridges[bridge] > 1:
            return self._leave(name, f"{found}, but two networks name that bridge")
        if wanted == "1" and _read(self.conf.parent / "ip_forward") == "0":
            return self._leave(name, f"{found}, but this computer forwards nothing (ip_forward=0)")
        now = self.clock()
        times = [t for t in self.corrected.get(str(ident), []) if now - t < WITHIN_S]
        if len(times) >= CORRECTIONS:
            return self._leave(
                name, f"{found}: set {len(times)} times within an hour and changed back again"
            )
        log.warning(
            "network %s: %s; setting it to %s. ip_forward=%s\nnetwork file: %s\nfirewall:\n%s",
            name, found, wanted, _read(self.conf.parent / "ip_forward"), text, self._table(),
        )  # fmt: skip
        again = _network(path)
        if not again or (again[0].get("id"), again[0].get("network_interface")) != (ident, bridge):
            return None  # made anew meanwhile: the next round looks at what is there then
        target.write_text(f"{wanted}\n")
        self.corrected[str(ident)] = [*times, now]
        self.said.pop(name, None)
        return None

    def _table(self) -> str:
        try:
            return self.firewall()
        except (OSError, subprocess.SubprocessError) as exc:
            return f"not readable: {exc}"

    def _leave(self, name: str, why: str) -> None:
        """Said once for each reason, not at every round."""
        if self.said.get(name) != why:
            self.said[name] = why
            log.warning("network %s is left as it is: %s", name, why)
