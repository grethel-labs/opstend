"""A data volume of a Proxmox container is reached as a folder while it is moved."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from opstend.proxmox import lxc_guest as g
from opstend.workloads import transfer


def fake(tmp_path, monkeypatch, running):
    calls = []
    conf = tmp_path / "9751.conf"
    conf.write_text("hostname: x\nmp0: local-lvm:vm-9751-disk-1,mp=/data,size=2G\n")
    (tmp_path / "lxc" / "9751" / "rootfs" / "data").mkdir(parents=True)
    ctx = SimpleNamespace(
        lxc_dir=tmp_path / "lxc",
        conf=lambda _vmid: conf,
        run=lambda argv, **_kw: calls.append(argv),
    )
    monkeypatch.setattr(
        g, "guest_of", lambda _c, unit: {"vmid": 9751, "volumes": [{"key": "mp0", "name": "data"}]}
    )
    monkeypatch.setattr(g, "status_of", lambda _c, _v: "running" if running else "stopped")
    return ctx, calls


def test_a_stopped_container_is_mounted_for_the_time_and_let_go(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=False)
    with g.volume_dir(ctx, "p5mq-broker", "data") as place:
        assert place == (tmp_path / "lxc" / "9751" / "rootfs" / "data").resolve()
        assert calls == [["pct", "mount", "9751"]]
    assert calls[-1] == ["pct", "unmount", "9751"]


def test_a_running_container_is_left_as_it_is(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=True)
    with g.volume_dir(ctx, "p5mq-broker", "data"):
        pass
    assert calls == []


def test_an_unknown_volume_is_refused(tmp_path, monkeypatch):
    ctx, _ = fake(tmp_path, monkeypatch, running=True)
    with pytest.raises(g.Refused, match="no data volume"), g.volume_dir(ctx, "p5mq-broker", "x"):
        pass


def test_the_volume_name_form_is_strict():
    ok = transfer.LXC_VOLUME.fullmatch("lxc:p5mq-broker/data")
    assert ok and ok[1] == "p5mq-broker" and ok[2] == "data"
    for bad in ("lxc:../x/data", "lxc:a/../b", "lxc:a/b/c", "lxc:/x", "lxc:a b/x"):
        assert transfer.LXC_VOLUME.fullmatch(bad) is None
