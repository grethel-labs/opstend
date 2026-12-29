"""`opstend storage-facts`: how a host's disks are divided. Read only; it always answers."""

import json
import time

from opstend import host_storage

G = 10**9


def lsblk(*disks):
    return json.dumps({"blockdevices": list(disks)})


def dev(name, type_="disk", size=0, fstype=None, label=None, number="8:0", children=None):
    out = {"name": name, "type": type_, "size": size, "fstype": fstype, "label": label}
    return out | {"maj:min": number} | ({"children": children} if children else {})


def report(kind, rows):
    return json.dumps({"report": [{kind: rows}]})


def stat_f(size, free, available, block=4096):
    return f"{block} {size // block} {free // block} {available // block}\n"


class Host:
    """The programs of a host, answering as recorded; None: did not answer in time."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, argv, seconds):
        self.asked.append(argv)
        key = " ".join(argv)
        for part, answer in self.answers.items():
            if part in key:
                return answer
        return ""


def mountinfo(*mounts):
    return "".join(
        f"{n} 1 {number} / {point} rw - {kind} {source} rw\n"
        for n, (number, point, kind, source) in enumerate(mounts, 30)
    )


def lvm_host(**more):
    """One disk: a root partition and a volume group with a thin pool and two volumes."""
    lvm = dev("sda3", "part", 90 * G, "LVM2_member", number="8:3")
    lvm["children"] = [
        dev("pve-vm--101--disk--0", "lvm", 50 * G, "ext4", number="252:3"),
    ]
    root = dev("sda2", "part", 10 * G, "ext4", number="8:2")
    return Host(
        {
            "lsblk": lsblk(dev("sda", size=100 * G, children=[root, lvm])),
            "pvs": report("pv", [{"pv_name": "/dev/sda3", "vg_name": "pve"}]),
            "vgs": report("vg", [{"vg_name": "pve", "vg_size": 90 * G, "vg_free": 10 * G}]),
            "lvs": report(
                "lv",
                [
                    {"lv_name": "data", "vg_name": "pve", "lv_size": 80 * G, "lv_attr": "twi-aotz--",
                     "pool_lv": "", "data_percent": "25.00", "metadata_percent": "3.50",
                     "lv_dm_path": "/dev/mapper/pve-data"},
                    {"lv_name": "vm-101-disk-0", "vg_name": "pve", "lv_size": 50 * G,
                     "lv_attr": "Vwi-aotz--", "pool_lv": "data", "data_percent": "40.00",
                     "metadata_percent": "", "lv_dm_path": "/dev/mapper/pve-vm--101--disk--0"},
                    {"lv_name": "vm-102-disk-0", "vg_name": "pve", "lv_size": 60 * G,
                     "lv_attr": "Vwi---tz--", "pool_lv": "data", "data_percent": "",
                     "metadata_percent": "", "lv_dm_path": "/dev/mapper/pve-vm--102--disk--0"},
                ],
            ),
            "stat -f": stat_f(10 * G, 2 * G, 1 * G),
            "find /etc/pve": (
                "/etc/pve/qemu-server/101.conf:name: media\n"
                "/etc/pve/qemu-server/101.conf:scsi0: local-lvm:vm-101-disk-0,size=50G\n"
                "/etc/pve/qemu-server/101.conf:[before-update]\n"
                "/etc/pve/qemu-server/101.conf:scsi1: local-lvm:vm-102-disk-0,size=60G\n"
            ),
        }
        | more
    )  # fmt: skip


def look(host, mounts=None, pve=True):
    if mounts is None:
        mounts = mountinfo(("8:2", "/", "ext4", "/dev/sda2"))
    return host_storage.collect(host, mounts=mounts, pve=pve)


def by_name(found):
    return {n["name"]: n for n in found["nodes"]}


def test_the_layers_of_an_lvm_disk_are_one_tree():
    found = look(lvm_host())
    nodes = by_name(found)
    assert found["format"] == 1 and found["unknown"] == []
    assert nodes["sda"]["kind"] == "disk" and nodes["sda2"]["on"] == [nodes["sda"]["id"]]
    assert nodes["pve"]["kind"] == "group" and nodes["pve"]["on"] == [nodes["sda3"]["id"]]
    assert (nodes["pve"]["size"], nodes["pve"]["assigned"]) == (90 * G, 80 * G)
    pool = nodes["data"]
    assert pool["kind"] == "pool" and pool["on"] == [nodes["pve"]["id"]]
    assert (pool["used"], pool["assigned"], pool["metadata_percent"]) == (20 * G, 110 * G, 3.5)
    volume = nodes["vm-101-disk-0"]
    assert volume["on"] == [pool["id"]] and volume["used"] == 20 * G
    assert volume["guest"] == {"id": "101", "name": "media"}
    assert nodes["vm-102-disk-0"]["used"] is None, "not active: not known, never 0"
    assert nodes["vm-102-disk-0"]["guest"] is None, "a snapshot's disk is not the guest's now"


def test_a_filesystem_says_what_is_written_and_what_lives_on_it():
    nodes = by_name(look(lvm_host()))
    root = nodes["/"]
    assert root["kind"] == "filesystem" and root["on"] == [nodes["sda2"]["id"]]
    assert root["size"] >= 9 * G and root["used"] == root["size"] - 2 * G // 4096 * 4096
    assert set(root["holds"]) == {"system", "apps", "backups", "opstend"}
    inside = [n for n in look(lvm_host())["nodes"] if n["on"] == [nodes["vm-101-disk-0"]["id"]]]
    assert [(n["kind"], n["used"]) for n in inside] == [("filesystem", None)], "not mounted"


def test_lvm_is_asked_without_locks_and_without_changing_anything():
    host = lvm_host()
    look(host)
    for program in ("pvs", "vgs", "lvs"):
        argv = next(a for a in host.asked if a[0] == program)
        assert "--nolocking" in argv and "--readonly" not in argv


def test_what_does_not_answer_is_not_known_and_the_rest_is_said():
    found = look(lvm_host(lvs=None))
    assert [u["source"] for u in found["unknown"]] == ["lvm"]
    assert by_name(found)["sda"]["size"] == 100 * G


def test_a_filesystem_that_does_not_answer_has_no_numbers():
    root = by_name(look(lvm_host(**{"stat -f": None})))["/"]
    assert root["used"] is None and root["size"] is None


def test_network_filesystems_are_named_and_never_touched():
    host = lvm_host()
    found = look(host, mountinfo(("0:50", "/mnt/nas", "nfs4", "192.0.2.7:/export")))
    share = by_name(found)["/mnt/nas"]
    assert (share["kind"], share["size"], share["used"]) == ("network", None, None)
    assert not any("/mnt/nas" in word for argv in host.asked for word in argv)
    assert "192.0.2.7" not in json.dumps(found)


def test_zfs_shows_the_shared_free_room_once():
    part = dev("sdb1", "part", 100 * G, "zfs_member", label="tank", number="8:17")
    host = Host(
        {
            "lsblk": lsblk(dev("sdb", size=100 * G, number="8:16", children=[part])),
            "zpool list": f"tank\t{99 * G}\t{30 * G}\t{69 * G}\tONLINE\n",
            "zfs list": (
                f"tank\t{30 * G}\t{66 * G}\t/tank\tfilesystem\t-\n"
                f"tank/media\t{20 * G}\t{66 * G}\t/tank/media\tfilesystem\t-\n"
                f"tank/vm-103-disk-0\t{9 * G}\t{70 * G}\t-\tvolume\t{8 * G}\n"
            ),
        }
    )
    nodes = by_name(look(host, mounts="", pve=False))
    pool = nodes["tank"]
    assert pool["kind"] == "pool" and pool["on"] == [nodes["sdb1"]["id"]]
    assert (pool["size"], pool["used"], pool["free"]) == (99 * G, 30 * G, 69 * G)
    media = nodes["tank/media"]
    assert media["on"] == [pool["id"]] and media["used"] == 20 * G
    assert media["size"] is None and media["shared_free"], "the free room is the pool's"
    assert nodes["tank/vm-103-disk-0"]["kind"] == "volume"


def test_a_suspended_pool_is_not_asked_for_its_datasets():
    host = Host({"lsblk": lsblk(), "zpool list": f"tank\t{G}\t0\t{G}\tSUSPENDED\n"})
    found = look(host, mounts="", pve=False)
    assert not any(a[:2] == ["zfs", "list"] for a in host.asked)
    assert by_name(found)["tank"]["health"] == "SUSPENDED"
    assert [u["source"] for u in found["unknown"]] == ["zfs"]


def test_names_are_foreign_text_and_the_answer_is_bounded():
    bad = "x" * 500 + "\x1b[31m\n"
    disks = [dev(f"{bad}{n}", size=G, number=f"8:{n}") for n in range(600)]
    found = look(Host({"lsblk": lsblk(*disks)}), mounts="", pve=False)
    assert len(found["nodes"]) == host_storage.MAX_NODES and found["truncated"]
    assert all(len(n["name"]) <= host_storage.MAX_NAME for n in found["nodes"])
    assert all(n["name"].isprintable() for n in found["nodes"])


def test_a_program_that_hangs_is_left_behind():
    started = time.monotonic()
    assert host_storage.probe(["sleep", "30"], 0.3) is None
    assert time.monotonic() - started < 3
    assert host_storage.probe(["true"], 5) == ""
    assert host_storage.probe(["opstend-no-such-program"], 5) == "", "not installed: nothing"
    assert host_storage.probe(["false"], 5) is None, "failed: not known"


def btrfs_host():
    """As recorded on a Debian 13 machine: one btrfs on a disk with a subvolume mounted
    a second time, one over two disks. btrfs gives its mounts numbers of its own (0:53),
    which `lsblk` does not know."""

    def disk(name, number, uuid=None, **more):
        return dev(name, size=G, fstype="btrfs" if uuid else None, number=number, **more) | {
            "uuid": uuid
        }

    host = Host(
        {
            "lsblk": lsblk(
                disk("sdb", "8:16", "5f1a03d2"),
                disk("sdc", "8:32", "36dbe2b8"),
                disk("sdd", "8:48", "36dbe2b8"),
            ),
            "stat -f": stat_f(G, G // 2, G // 2),
        }
    )
    mounts = (
        "66 29 0:53 / /mnt/one rw,relatime shared:229 - btrfs /dev/sdb rw,subvol=/\n"
        "147 29 0:53 /media /var/lib/opstend rw,relatime shared:235 - btrfs /dev/sdb rw\n"
        "227 29 0:56 / /mnt/two rw,relatime shared:241 - btrfs /dev/sdc rw,subvol=/\n"
    )
    return host, mounts


def test_btrfs_lies_on_its_disks_although_its_mounts_have_numbers_of_their_own():
    host, mounts = btrfs_host()
    nodes = look(host, mounts, pve=False)["nodes"]
    ids = {n["name"]: n["id"] for n in nodes if n["kind"] == "disk"}
    files = {n["name"]: n for n in nodes if n["kind"] == "filesystem"}
    assert sorted(files) == ["/mnt/one", "/mnt/two"], "a subvolume is not a second filesystem"
    assert files["/mnt/one"]["on"] == [ids["sdb"]]
    assert "opstend" in files["/mnt/one"]["holds"], "what lives on a subvolume counts"
    assert files["/mnt/two"]["on"] == sorted([ids["sdc"], ids["sdd"]])


def test_an_unmounted_filesystem_over_two_disks_is_one_block():
    host, _mounts = btrfs_host()
    nodes = look(host, "", pve=False)["nodes"]
    files = [n for n in nodes if n["kind"] == "filesystem"]
    assert sorted(len(n["on"]) for n in files) == [1, 2]


def test_a_clone_with_the_same_uuid_is_a_filesystem_of_its_own():
    """Only btrfs joins devices: a cloned disk or a snapshot of ext4 or xfs keeps the UUID."""
    host = Host(
        {
            "lsblk": lsblk(
                dev("sdb", size=G, fstype="ext4", number="8:16") | {"uuid": "c0ffee"},
                dev("sdc", size=G, fstype="ext4", number="8:32") | {"uuid": "c0ffee"},
            ),
            "stat -f": stat_f(G, G // 2, G // 2),
        }
    )
    mounts = "66 29 8:16 / /mnt/one rw,relatime shared:229 - ext4 /dev/sdb rw\n"
    nodes = look(host, mounts, pve=False)["nodes"]
    ids = {n["name"]: n["id"] for n in nodes if n["kind"] == "disk"}
    files = [n for n in nodes if n["kind"] == "filesystem"]
    assert [n["on"] for n in files] == [[ids["sdb"]], [ids["sdc"]]]
