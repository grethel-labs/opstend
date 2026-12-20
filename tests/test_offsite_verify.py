"""Checking copies outside the fleet: read back, compared with what was recorded, marked
verified, kept by pruning; and restores that name their copy exactly. These run real
restic against a repository in a folder (the same code as for S3 and SFTP)."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from opstend.workloads import offsite, transfer

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="restic is not installed")

NAME = "opstend-state-20261202T013221Z.opr"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    monkeypatch.setattr(offsite, "CONFIG", str(tmp_path / "opstend.yaml"))
    (tmp_path / "opstend.yaml").write_text(f"data_dir: {tmp_path / 'data'}\n")
    (tmp_path / "data" / "recovery").mkdir(parents=True)
    restic = offsite.Restic(
        str(tmp_path / "repo"),
        {"RESTIC_PASSWORD": "pw", "RESTIC_CACHE_DIR": str(tmp_path / "cache")},
        [],
    )
    restic.open_or_create()
    restic.home = tmp_path
    return restic


def application(repo, backup="0123456789ab", files=("data/a", "data/b")):
    folder = Path(transfer.backup_directory("notes", backup))
    for name in files:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(f"content of {name} " * 100)
    record = {"id": backup, "workload_id": "notes"}
    done = offsite.push(repo, {"workload": "notes", "backup": backup, "record": record})
    return done


def state(repo, text=b"x"):
    from opstend.disaster import archive

    kit = archive.new_kit()[1]
    blob = archive.seal(
        archive.payload(
            {"meta": {}, "docs": {}},
            cluster="c",
            version="1",
            term=1,
            index=1,
            history=0,
            voters=[],
            ca_certificate=b"c",
            ca_key=b"k",
            data_key=b"d",
            more_keys=[],
        ),
        kit,
    )
    (repo.home / "data" / "recovery" / NAME).write_bytes(blob)
    return offsite.push_state(repo, {"name": NAME})


def ask(repo, **fields):
    return offsite.verify(repo, fields, repo.home / "scratch" / str(len(fields)))


def test_a_copy_is_read_back_compared_and_marked_verified(repo, tmp_path):
    done = application(repo)
    assert len(done["snapshot"]) == 64 and len(done["record_sha256"]) == 64
    (tmp_path / "v1").mkdir()
    got = offsite.verify(
        repo,
        {
            "what": "app",
            "snapshot": done["snapshot"],
            "workload": "notes",
            "backup": "0123456789ab",
            "expect": {"record_sha256": done["record_sha256"], "bytes": 100},
            "sample": 100,
        },
        tmp_path / "v1",
    )
    assert got["snapshot"] != done["snapshot"], "marking a snapshot renames it"
    assert any("files" in c for c in got["checked"]) and "record" in got["checked"]
    listed = repo.snapshots()
    assert [s["verified"] for s in listed] == [True]


def test_the_wrong_record_or_another_backup_is_refused(repo, tmp_path):
    done = application(repo)
    base = {
        "what": "app",
        "snapshot": done["snapshot"],
        "workload": "notes",
        "backup": "0123456789ab",
        "sample": 100,
    }
    for number, changed in enumerate(
        (
            {"expect": {"record_sha256": "0" * 64}},
            {"backup": "ba9876543210"},
            {"workload": "other"},
        )
    ):
        (tmp_path / f"v{number}").mkdir()
        with pytest.raises(offsite.OffsiteError) as caught:
            offsite.verify(repo, base | changed, tmp_path / f"v{number}")
        assert caught.value.kind in ("mismatch", "gone"), changed
    assert [s["verified"] for s in repo.snapshots()] == [False], "nothing passed"


def test_a_damaged_object_in_the_storage_is_found_and_nothing_is_marked(repo, tmp_path):
    done = application(repo)
    packs = [p for p in (repo.home / "repo" / "data").rglob("*") if p.is_file()]
    victim = max(packs, key=lambda p: p.stat().st_size)
    raw = bytearray(victim.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    victim.chmod(0o600)
    victim.write_bytes(bytes(raw))
    (tmp_path / "v").mkdir()
    with pytest.raises(offsite.OffsiteError) as caught:
        offsite.verify(
            repo,
            {
                "what": "app",
                "snapshot": done["snapshot"],
                "workload": "notes",
                "backup": "0123456789ab",
                "sample": 100,
            },
            tmp_path / "v",
        )
    assert caught.value.kind == "corrupt"
    assert [s["verified"] for s in repo.snapshots()] == [False]


def test_the_state_copy_is_held_against_its_recorded_checksum(repo, tmp_path):
    done = state(repo)
    assert len(done["sha256"]) == 64 and done["bytes"] > 0
    wrong = {"what": "state", "snapshot": done["snapshot"]}
    (tmp_path / "a").mkdir()
    with pytest.raises(offsite.OffsiteError) as caught:
        offsite.verify(repo, wrong | {"expect": {"name": NAME, "sha256": "1" * 64}}, tmp_path / "a")
    assert caught.value.kind == "mismatch"
    (tmp_path / "b").mkdir()
    got = offsite.verify(
        repo,
        wrong | {"expect": {"name": NAME, "sha256": done["sha256"], "bytes": done["bytes"]}},
        tmp_path / "b",
    )
    assert "checksum" in got["checked"] and "format" in got["checked"]
    listed = offsite.list_states(repo)["copies"]
    assert [c["verified"] for c in listed] == [True]
    assert listed[0]["snapshot"] == got["snapshot"]


def test_thinning_out_keeps_the_newest_verified_copy_and_only_one(repo, tmp_path):
    first = application(repo, "000000000001")
    (tmp_path / "v1").mkdir()
    one = offsite.verify(
        repo,
        {"what": "app", "snapshot": first["snapshot"], "workload": "notes",
         "backup": "000000000001", "sample": 100},
        tmp_path / "v1",
    )  # fmt: skip
    for number in range(2, 7):  # five newer ones, none verified
        application(repo, f"00000000000{number}", files=(f"data/n{number}",))
    offsite.forget(repo, {"workload": "notes", "keep": {"daily": 0, "weekly": 0, "monthly": 0}})
    kept = {s["backup"]: s["verified"] for s in repo.snapshots()}
    assert kept["000000000001"] is True, "the verified copy survives pruning"
    assert len(kept) == 3, "the verified one and the newest two"
    # A newer verified copy takes the mark over.
    newest = next(s for s in repo.snapshots() if s["backup"] == "000000000006")
    (tmp_path / "v2").mkdir()
    offsite.verify(
        repo,
        {"what": "app", "snapshot": newest["snapshot"], "workload": "notes",
         "backup": "000000000006", "sample": 100},
        tmp_path / "v2",
    )  # fmt: skip
    marked = [s["backup"] for s in repo.snapshots() if s["verified"]]
    assert marked == ["000000000006"], one


def test_a_copy_that_was_marked_is_found_again_by_what_it_was_made_of(repo, tmp_path):
    done = application(repo)
    (tmp_path / "v").mkdir()
    offsite.verify(
        repo,
        {"what": "app", "snapshot": done["snapshot"], "workload": "notes",
         "backup": "0123456789ab", "sample": 100},
        tmp_path / "v",
    )  # fmt: skip
    # The recorded name is the old one now; the application and backup still name it.
    (tmp_path / "w").mkdir()
    again = offsite.verify(
        repo,
        {"what": "app", "snapshot": done["snapshot"], "workload": "notes",
         "backup": "0123456789ab", "expect": {"record_sha256": done["record_sha256"]},
         "sample": 100},
        tmp_path / "w",
    )  # fmt: skip
    assert len(again["snapshot"]) == 64


def test_a_restore_names_its_copy_exactly_and_checks_what_was_recorded(repo, tmp_path):
    done = application(repo)
    prefix = done["snapshot"][:12]
    with pytest.raises(offsite.OffsiteError, match="not usable"):
        offsite.fetch(repo, {"snapshot": prefix})
    with pytest.raises(offsite.OffsiteError) as caught:
        offsite.fetch(repo, {"snapshot": done["snapshot"], "expect": {"workload": "other"}})
    assert caught.value.kind == "mismatch"
    with pytest.raises(offsite.OffsiteError) as caught:
        offsite.fetch(
            repo, {"snapshot": done["snapshot"], "as": "aaaaaaaaaaaa",
                   "expect": {"record_sha256": "0" * 64}},
        )  # fmt: skip
    assert caught.value.kind == "mismatch"
    assert not Path(transfer.backup_directory("notes", "aaaaaaaaaaaa")).exists(), "nothing left"
    got = offsite.fetch(
        repo, {"snapshot": done["snapshot"], "as": "aaaaaaaaaaaa",
               "expect": {"workload": "notes", "record_sha256": done["record_sha256"]}},
    )  # fmt: skip
    assert got["record"]["id"] == "0123456789ab"
    expected = hashlib.sha256(
        (Path(transfer.backup_directory("notes", "aaaaaaaaaaaa")) / offsite.RECORD).read_bytes()
    ).hexdigest()
    assert expected == done["record_sha256"]


def test_the_state_copy_is_restored_by_exact_name_and_checksum(repo, tmp_path):
    done = state(repo)
    with pytest.raises(offsite.OffsiteError, match="not usable"):
        offsite.fetch_state(repo, {"snapshot": done["snapshot"][:12]}, tmp_path / "s")
    (tmp_path / "s").mkdir()
    with pytest.raises(offsite.OffsiteError) as caught:
        offsite.fetch_state(
            repo, {"snapshot": done["snapshot"], "expect": {"sha256": "2" * 64}}, tmp_path / "s"
        )
    assert caught.value.kind == "mismatch"
    (tmp_path / "t").mkdir()
    got = offsite.fetch_state(
        repo,
        {"snapshot": done["snapshot"], "expect": {"sha256": done["sha256"], "name": NAME}},
        tmp_path / "t",
    )
    assert got["name"] == NAME and got["snapshot"] == done["snapshot"]


def test_the_state_forget_keeps_the_verified_copy(repo, tmp_path):
    done = state(repo)
    (tmp_path / "v").mkdir()
    offsite.verify(repo, {"what": "state", "snapshot": done["snapshot"],
                          "expect": {"name": NAME, "sha256": done["sha256"]}}, tmp_path / "v")  # fmt: skip
    raw = subprocess.run(  # the forget rule the agent uses, as restic would apply it
        ["restic", "--repo", repo.base[2], "snapshots", "--json"],  # noqa: S607
        env=repo.env, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert offsite.VERIFIED in json.loads(raw)[0]["tags"]


def test_unprotected_verification_keeps_snapshot_and_tags(repo, tmp_path):
    done = application(repo)
    before = repo.snapshots()
    folder = tmp_path / "unprotected"
    folder.mkdir()
    got = offsite.verify(
        repo,
        {
            "what": "app",
            "snapshot": done["snapshot"],
            "workload": "notes",
            "backup": "0123456789ab",
            "sample": 100,
            "protect": False,
        },
        folder,
    )
    assert got["snapshot"] == done["snapshot"]
    assert repo.snapshots() == before


def test_verification_and_retention_are_independent_per_repository(repo, tmp_path):
    other = offsite.Restic(
        str(tmp_path / "other-repo"),
        {"RESTIC_PASSWORD": "pw", "RESTIC_CACHE_DIR": str(tmp_path / "other-cache")},
        [],
    )
    other.open_or_create()
    first = application(repo)
    second = application(other)
    folder = tmp_path / "first-verification"
    folder.mkdir()
    checked = offsite.verify(
        repo,
        {
            "what": "app",
            "snapshot": first["snapshot"],
            "workload": "notes",
            "backup": "0123456789ab",
            "sample": 100,
        },
        folder,
    )
    assert repo.snapshots()[0]["snapshot"] == checked["snapshot"]
    assert repo.snapshots()[0]["verified"] is True
    assert other.snapshots()[0]["snapshot"] == second["snapshot"]
    assert other.snapshots()[0]["verified"] is False
    offsite.forget(repo, {"workload": "notes", "keep": {}})
    assert repo.snapshots()[0]["verified"] is True
    assert other.snapshots()[0]["snapshot"] == second["snapshot"]


def test_checking_an_older_copy_keeps_the_newer_verified_copy(repo, tmp_path):
    older = application(repo, "000000000001")
    newer = application(repo, "000000000002")
    for number, copy in enumerate((newer, older)):
        folder = tmp_path / f"check-{number}"
        folder.mkdir()
        offsite.verify(
            repo,
            {
                "what": "app",
                "snapshot": copy["snapshot"],
                "workload": "notes",
                "backup": f"{2 - number:012d}",
                "sample": 100,
            },
            folder,
        )
    snapshots = repo.snapshots()
    assert [item["backup"] for item in snapshots if item["verified"]] == ["000000000002"]
    assert (
        next(item for item in snapshots if item["backup"] == "000000000001")["snapshot"]
        == older["snapshot"]
    )
    offsite.forget(repo, {"workload": "notes", "keep": {}})
    assert next(item for item in repo.snapshots() if item["backup"] == "000000000002")["verified"]
