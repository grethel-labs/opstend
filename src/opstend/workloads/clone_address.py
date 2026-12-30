"""Where an application's clones are fetched from over SSH, told to the application.

The application shows its users an address to clone from. Where OpsTend publishes its SSH
port on another one, or the application's own guess is wrong ("localhost"), it has to be
told. That is two ordinary settings of the adapter, filled by OpsTend for a new
installation. They are followed to another host only while they still hold what OpsTend
wrote; what a person entered stays. An application installed before has them empty and
keeps what its own configuration says.
"""

from __future__ import annotations

from dataclasses import dataclass

from opstend.deploy.spec import EnvVar
from opstend.workloads.backends import traits_of
from opstend.workloads.models import Environment, Workload
from opstend.workloads.redefine import stored


@dataclass(frozen=True)
class Announce:
    service: str
    port: int  # as the container knows it
    address_setting: str
    port_setting: str
    # The application's web port and a path that answers 404 only while its first setup
    # is open (read from the application itself). Until then it does not serve SSH.
    setup_port: int
    setup_path: str
    # Where the application's own SSH server keeps its public host key.
    host_key: str


# By adapter, not a key of the adapter file: a node of an earlier version reads the
# definition of an application strictly (#1068).
ANNOUNCE = {
    "gitea": Announce(
        "server",
        22,
        "ssh_domain",
        "ssh_port",
        3000,
        "/api/v1/version",
        "/data/gitea/ssh/gitea.rsa.pub",
    )
}


def told(w: Workload, host_address: str) -> dict[str, str] | None:
    """Setting name -> what the application should say, with its ports as placed
    (`Workload.host_ports`). None where OpsTend does not know under which address SSH
    answers (a container with an address of its own that OpsTend did not choose), and for
    a sandbox."""
    known = ANNOUNCE.get(w.adapter or "")
    if known is None or w.environment == Environment.SANDBOX:
        return None
    if not traits_of(w.runtime).shares_host_ports and not w.address:
        return None
    address = w.bind(host_address)
    if address in ("", "0.0.0.0"):  # noqa: S104 - no address to name
        return None
    return {known.address_setting: address, known.port_setting: str(w.host_port(known.port))}


def offer(w: Workload, host_address: str) -> dict[str, str] | None:
    """For an application installed before OpsTend told it: the settings a person can
    have filled in (#1155), while both are still empty and it runs."""
    known = ANNOUNCE.get(w.adapter or "")
    if known is None or w.state != "running":
        return None
    if w.settings.get(known.address_setting) or w.settings.get(known.port_setting):
        return None
    adapter = stored(w)
    now = told(w, host_address)
    if now is None or adapter is None or not set(now) <= {s.name for s in adapter.settings}:
        return None
    return now


def stored_fields(w: Workload) -> dict[str, object]:
    """The parts of the application's record that `follow` writes."""
    return {
        "settings": dict(w.settings),
        "services": [s.model_dump(mode="json") for s in w.services],
    }


def follow(
    w: Workload, host_address: str, before: dict[str, str] | None = None, *, fresh: bool = False
) -> dict[str, tuple[str, str]]:
    """Write into `w` what it should say now. `fresh`: a new installation, whose empty
    settings are filled. Otherwise a setting follows only while it holds what `before`
    (`told`, where the application was) says. Returns name -> (old, new) of those that
    changed from a value the application had."""
    now = told(w, host_address)
    adapter = stored(w)
    if now is None or adapter is None:
        return {}
    env = {s.name: s.env for s in adapter.settings if s.name in now and s.env}
    changed: dict[str, tuple[str, str]] = {}
    for name, variable in env.items():
        current = str(w.settings.get(name) or "")
        filled = fresh and not current
        moved = before is not None and current == before.get(name) and current != now[name]
        if not (filled or moved):
            continue
        if moved:
            changed[name] = (current, now[name])
        w.settings[name] = now[name]
        service = next(s for s in w.services if s.name == ANNOUNCE[w.adapter or ""].service)
        service.env = [e for e in service.env if e.name != variable]
        service.env.append(EnvVar(name=variable, value=now[name]))
    return changed
