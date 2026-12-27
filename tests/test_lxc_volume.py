"""A data volume of a Proxmox container is reached as a folder while it is moved."""

from __future__ import annotations

import contextlib
import io
import os
from types import SimpleNamespace

import pytest

from opstend.proxmox import lxc_guest as g
from opstend.workloads import transfer


def fake(tmp_path, monkeypatch, running):
    calls = []
    conf = tmp_path / "9751.conf"
    conf.write_text("hostname: x\nmp0: local-lvm:vm-9751-disk-1,mp=/data,size=2G\n")
    (tmp_path / "lxc" / "9751" / "rootfs" / "data").mkdir(parents=True)

    def run(argv, **_kw):
        calls.append(argv)
        if argv[:2] == ["pct", "unmount"]:
            conf.write_text(conf.read_text().replace("lock: mounted\n", ""))

    ctx = SimpleNamespace(
        lxc_dir=tmp_path / "lxc",
        conf=lambda _vmid: conf,
        run=run,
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


def test_an_owner_outside_the_containers_range_is_named_with_the_way_to_mend_it(tmp_path):
    (tmp_path / "f").write_text("x")
    mine = transfer.parse_idmap([f"0:{os.getuid() + 100000}:65536"])
    out = io.BytesIO()
    with pytest.raises(ValueError, match="belongs to user") as why:
        transfer.export(str(tmp_path), out, mine, strict=True)
    assert str(os.getuid()) in str(why.value) and "chown " in str(why.value)


def test_the_receiver_hears_what_stopped_the_source(tmp_path):
    out = io.BytesIO()
    transfer.send_error(out, "volume lxc:a/data: stop the container first")
    (tmp_path / "into").mkdir()
    out.seek(0)
    with pytest.raises(ValueError, match="stop the container first"):
        transfer.receive(str(tmp_path / "into"), out, [])


def test_an_export_that_fails_tells_the_receiver(tmp_path, monkeypatch, capsysbinary):
    monkeypatch.setattr(transfer, "_options", lambda _s: {})

    @contextlib.contextmanager
    def broken(name, **_kw):
        raise ValueError("there is no data volume data")
        yield

    monkeypatch.setattr(transfer, "volume_folder", broken)
    assert transfer.cli_export("lxc:a-db/data") == 1
    stream = io.BytesIO(capsysbinary.readouterr().out)
    with pytest.raises(ValueError, match="no data volume"):
        transfer.receive(str(tmp_path), stream, [])


def test_what_was_sent_is_remembered_by_the_applications_name(tmp_path, monkeypatch):
    """So that deleting the application removes it too (`backup_store.purge`)."""
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    (tmp_path / "f").write_text("x")
    monkeypatch.setattr(
        transfer, "_options", lambda _s: {"keep_as": "a" * 16, "sent_as": "opstend-a-data"}
    )
    monkeypatch.setattr(
        transfer, "volume_folder", lambda _n, **_k: contextlib.nullcontext(str(tmp_path))
    )
    own = transfer.parse_idmap([f"0:{os.getuid()}:65536"])
    monkeypatch.setattr(transfer, "parse_idmap", lambda _e: own)
    assert transfer.cli_export("lxc:a-db/data") == 0
    assert transfer.sent_manifest("opstend-a-data", "a" * 16)


def test_an_owner_found_halfway_reaches_the_receiver(tmp_path, monkeypatch, capsysbinary):
    source = tmp_path / "source"
    (source / "lost+found").mkdir(parents=True)
    (source / "f").write_text("x")
    monkeypatch.setattr(
        transfer, "_options", lambda _s: {"idmap": [f"0:{os.getuid() + 100000}:65536"]}
    )
    monkeypatch.setattr(
        transfer, "volume_folder", lambda _n, **_k: contextlib.nullcontext(str(source))
    )
    assert transfer.cli_export("lxc:a-db/data") == 1
    (tmp_path / "into").mkdir()
    with pytest.raises(ValueError, match="does not know"):
        transfer.receive(str(tmp_path / "into"), io.BytesIO(capsysbinary.readouterr().out), [])


@pytest.mark.parametrize("name", ["a b; touch x", "a\nrm -rf y", "a`id`b"])
def test_the_command_that_mends_an_owner_never_carries_the_files_name(tmp_path, name):
    """The application chooses its file names; the command is one a person runs as root."""
    root = tmp_path / "9751" / "rootfs" / "my data"
    root.mkdir(parents=True)
    (root / name).write_text("x")
    theirs = transfer.parse_idmap([f"0:{os.getuid() + 100000}:65536"])
    with pytest.raises(ValueError, match="belongs to user") as why:
        transfer.export(str(root), io.BytesIO(), theirs, strict=True)
    said = str(why.value)
    assert "\n" not in said
    commands = said.split("`")[1::2]
    assert "pct mount 9751" in commands and "pct unmount 9751" in commands
    assert not any("touch" in c or "rm -rf" in c for c in commands)
    assert not any(c == "id" for c in commands)
    assert f"'{root}'" in " ".join(commands)


def two_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("one", "two", "three"):
        (source / name).write_bytes(name.encode() * 5000)
    into = tmp_path / "into"
    into.mkdir()
    (into / "kept").write_text("stays")
    return source, into


@pytest.mark.parametrize("when", ["between files", "within a file"])
def test_a_copy_that_breaks_off_midway_is_never_taken_as_whole(
    tmp_path, monkeypatch, capsysbinary, when
):
    source, into = two_files(tmp_path)
    own = transfer.parse_idmap([f"0:{os.getuid()}:65536"])
    monkeypatch.setattr(transfer, "parse_idmap", lambda _e: own)
    monkeypatch.setattr(transfer, "_options", lambda _s: {})
    monkeypatch.setattr(
        transfer, "volume_folder", lambda _n, **_k: contextlib.nullcontext(str(source))
    )
    read, signature, seen = transfer._Exact.read, transfer._signature, []

    files: list[object] = []

    def broken_read(self, size=-1):
        if self not in files:
            files.append(self)
        elif files.index(self) == 2:
            raise OSError("the disk broke")
        return read(self, min(size, 4096))

    def broken_signature(info):
        seen.append(info)
        if len(seen) == 4:  # the folder and two files are sent
            raise OSError("the disk broke")
        return signature(info)

    if when == "within a file":
        monkeypatch.setattr(transfer._Exact, "read", broken_read)
    else:
        monkeypatch.setattr(transfer, "_signature", broken_signature)
    assert transfer.cli_export("lxc:a-db/data") == 1
    with pytest.raises(Exception) as why:
        transfer.receive(str(into), io.BytesIO(capsysbinary.readouterr().out), own, chown=False)
    assert (into / "kept").read_text() == "stays"
    if when == "between files":
        assert "the disk broke" in str(why.value)


def test_a_mount_that_cannot_be_let_go_is_said_to_stay(tmp_path, monkeypatch):
    ctx, calls = fake(tmp_path, monkeypatch, running=False)
    conf = ctx.conf(9751)
    conf.write_text("lock: mounted\n" + conf.read_text())
    ctx.run = lambda argv, **_kw: calls.append(argv)  # unmounting changes nothing
    monkeypatch.setattr(g, "all_meta", lambda _c: [{"vmid": 9751}])
    assert g.release_mounts(ctx) == []
    with pytest.raises(g.Refused, match="stays"), g.volume_dir(ctx, "p5mq-broker", "data"):
        pass
    assert ["pct", "mount", "9751"] not in calls
