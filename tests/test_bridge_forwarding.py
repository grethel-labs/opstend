"""The bridge of an application's network forwards as the network says (#1108)."""

import json
import logging

import pytest

from opstend.workloads.forwarding import Forwarding


class Host:
    def __init__(self, root):
        self.networks, self.conf = root / "networks", root / "conf"
        self.networks.mkdir()
        self.conf.mkdir()
        (root / "ip_forward").write_text("1\n")
        self.switch, self.now = root / "ip_forward", 1000.0
        self.forwarding = Forwarding(
            self.networks, self.conf, clock=lambda: self.now, firewall=lambda: "table inet x {}"
        )

    def network(self, name, bridge, *, internal=False, value="0", ours=True, ident=None):
        labels = {"opstend.workload": "notes"} if ours else {}
        doc = {"name": name, "id": ident or name * 4, "network_interface": bridge,
               "labels": labels}  # fmt: skip
        if internal is not None:
            doc["internal"] = internal
        (self.networks / f"{name}.json").write_text(json.dumps(doc))
        if value is not None:
            (self.conf / bridge).mkdir(exist_ok=True)
            (self.conf / bridge / "forwarding").write_text(f"{value}\n")

    def value(self, bridge):
        return (self.conf / bridge / "forwarding").read_text().strip()


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


@pytest.mark.parametrize(("internal", "found", "wanted"), [(False, "0", "1"), (True, "1", "0")])
def test_a_bridge_is_set_as_its_network_says_after_noting_what_was_there(
    host, caplog, internal, found, wanted
):
    host.network("way", "podman7", internal=internal, value=found)
    host.forwarding.check()
    assert host.value("podman7") == wanted
    said = caplog.text
    assert "way" in said and "podman7" in said
    assert f"forwarding={found}" in said and "table inet x" in said
    assert '"network_interface": "podman7"' in said


def test_what_is_right_is_left_alone_and_nothing_is_said(host, caplog):
    host.network("way", "podman7", value="1")
    host.network("in", "podman6", internal=True, value="0")
    host.network("gone", "podman9", value=None)  # no bridge yet
    host.forwarding.check()
    assert not caplog.text


@pytest.mark.parametrize("case", ["not ours", "no internal", "no forwarding at all", "twice",
                                  "odd name"])  # fmt: skip
def test_nothing_is_written_where_it_is_not_clear(host, caplog, case):
    bridge = "podman7"
    host.network("way", bridge, internal=None if case == "no internal" else False,
                 ours=case != "not ours")  # fmt: skip
    if case == "no forwarding at all":
        host.switch.write_text("0\n")
    if case == "twice":
        host.network("other", bridge, ours=False)
    if case == "odd name":
        doc = json.loads((host.networks / "way.json").read_text())
        doc["network_interface"] = "../all"
        (host.networks / "way.json").write_text(json.dumps(doc))
    host.forwarding.check()
    host.forwarding.check()
    assert host.value(bridge) == "0"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == (0 if case == "not ours" else 1), "said once, not every round"


def test_after_three_corrections_in_an_hour_it_only_says_so(host, caplog):
    host.network("way", "podman7")
    for _ in range(3):
        host.forwarding.check()
        assert host.value("podman7") == "1"
        host.network("way", "podman7")  # something sets it back
        host.now += 60
    caplog.clear()
    host.forwarding.check()
    host.forwarding.check()
    assert host.value("podman7") == "0"
    assert len(caplog.records) == 1
    host.now += 3600
    host.forwarding.check()
    assert host.value("podman7") == "1"


def test_a_network_made_anew_counts_for_itself(host):
    host.network("way", "podman7")
    for _ in range(3):
        host.forwarding.check()
        host.network("way", "podman7")
    host.network("way", "podman7", ident="another")
    host.forwarding.check()
    assert host.value("podman7") == "1"


def test_an_unreadable_file_stops_nothing_else(host):
    (host.networks / "broken.json").write_text("{")
    host.network("way", "podman7")
    host.forwarding.check()
    assert host.value("podman7") == "1"
