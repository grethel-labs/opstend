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
        state=tmp_path / "state",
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


def test_an_unknown_volume_is_refused(tmp_path, monkeypatch):
    ctx, _ = fake(tmp_path, monkeypatch, running=False)
    with pytest.raises(g.Refused, match="no data volume"), g.volume_dir(ctx, "p5mq-broker", "x"):
        pass


def test_the_volume_name_form_is_strict():
    ok = transfer.LXC_VOLUME.fullmatch("lxc:p5mq-broker/data")
    assert ok and ok[1] == "p5mq-broker" and ok[2] == "data"
    for bad in ("lxc:../x/data", "lxc:a/../b", "lxc:a/b/c", "lxc:/x", "lxc:a b/x"):
        assert transfer.LXC_VOLUME.fullmatch(bad) is None


def test_a_running_container_is_not_read_its_volumes_are_not_on_the_host(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=True)
    with pytest.raises(g.Refused, match="stop"), g.volume_dir(ctx, "p5mq-broker", "data"):
        pass
    assert calls == []


def test_a_mount_that_an_ended_copy_left_is_let_go_first(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=False)
    conf = ctx.conf(9751)
    conf.write_text("lock: mounted\n" + conf.read_text())
    with g.volume_dir(ctx, "p5mq-broker", "data"):
        pass
    assert calls == [["pct", "unmount", "9751"], ["pct", "mount", "9751"],
                     ["pct", "unmount", "9751"]]  # fmt: skip


def test_the_agent_lets_go_of_mounts_left_behind(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=False)
    conf = ctx.conf(9751)
    conf.write_text("lock: mounted\n" + conf.read_text())
    monkeypatch.setattr(g, "all_meta", lambda _c: [{"vmid": 9751}])
    assert g.release_mounts(ctx) == [9751]
    assert calls == [["pct", "unmount", "9751"]]


def test_a_mount_in_use_is_not_let_go(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=False)
    monkeypatch.setattr(g, "all_meta", lambda _c: [{"vmid": 9751}])
    with g.volume_dir(ctx, "p5mq-broker", "data"):
        ctx.conf(9751).write_text("lock: mounted\nmp0: a,mp=/data\n")
        calls.clear()
        assert g.release_mounts(ctx) == []
        assert calls == []
