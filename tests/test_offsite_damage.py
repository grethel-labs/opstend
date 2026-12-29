"""Which copies outside the fleet a damage touches (#1128), with real restic."""

import json
import os
import shutil
from pathlib import Path

import pytest

from opstend.workloads import offsite
from test_backup_thinning import repository
from test_offsite_verify import application, repo  # noqa: F401

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")


def copy(restic, tmp_path, app: str) -> tuple[str, set[Path]]:
    """One snapshot of `app`: its id and the packs it added."""
    folder = tmp_path / app
    folder.mkdir(exist_ok=True)
    (folder / "file").write_bytes(os.urandom(1_000_000))
    before = set((tmp_path / "repo" / "data").rglob("*"))
    done = restic(
        "backup", "--json", "--host", offsite.HOST_TAG, "--tag", f"app={app}", str(folder)
    )
    last = json.loads(done.stdout.strip().splitlines()[-1])
    added = {p for p in set((tmp_path / "repo" / "data").rglob("*")) - before if p.is_file()}
    return offsite._full_id(restic, last["snapshot_id"]), added


def test_a_lost_pack_names_the_copies_it_belonged_to(tmp_path):
    restic = repository(tmp_path)
    whole, _ = copy(restic, tmp_path, "notes")
    lost, packs = copy(restic, tmp_path, "photos")
    max(packs, key=lambda p: p.stat().st_size).unlink()

    why = offsite.unsound(restic)

    assert why["kind"] == "damaged" and why["affected"] == [lost] and whole not in why["affected"]


def test_where_the_damage_cannot_be_placed_the_extent_is_not_known(tmp_path):
    restic = repository(tmp_path)
    copy(restic, tmp_path, "notes")
    for index in (tmp_path / "repo" / "index").iterdir():
        index.chmod(0o600)
        index.write_bytes(b"not an index")

    why = offsite.unsound(restic)

    assert why["kind"] == "damaged" and why["affected"] is None


def test_with_a_folder_listing_lost_the_extent_is_not_known(tmp_path):
    """restic then finds only some of the snapshots: naming those would call the others
    untouched."""
    restic = repository(tmp_path)
    copy(restic, tmp_path, "notes")
    _, packs = copy(restic, tmp_path, "photos")
    min(packs, key=lambda p: p.stat().st_size).unlink()  # the trees of the second

    why = offsite.unsound(restic)

    assert why["kind"] == "damaged" and why["affected"] is None


def test_a_sound_repository_names_nothing(tmp_path):
    restic = repository(tmp_path)
    copy(restic, tmp_path, "notes")
    assert offsite.unsound(restic) is None


def test_a_copy_says_its_tree_and_one_written_anew_does_not_pass(repo, tmp_path):  # noqa: F811
    done = application(repo)
    asked = {"what": "app", "workload": "notes", "backup": "0123456789ab",
             "snapshot": done["snapshot"], "expect": {"tree": "0" * 64}}  # fmt: skip

    assert len(done["tree"]) == 64
    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.verify(repo, asked, tmp_path / "other")
    assert refused.value.kind == "lacking"

    (tmp_path / "same").mkdir()
    asked["expect"] = {"tree": done["tree"]}
    assert offsite.verify(repo, asked, tmp_path / "same")["snapshot"]


def test_a_check_before_reading_back_says_which_copies_are_touched(repo, tmp_path):  # noqa: F811
    done = application(repo)
    data = (tmp_path / "repo" / "data").rglob("*")
    min((p for p in data if p.is_file()), key=lambda p: p.stat().st_size).unlink()  # file data

    with pytest.raises(offsite.OffsiteError) as refused:
        offsite.verify(repo, {"what": "app", "workload": "notes", "backup": "0123456789ab",
                                "snapshot": done["snapshot"]}, tmp_path)  # fmt: skip

    assert refused.value.kind == "corrupt"
    assert refused.value.damage == {"affected": [done["snapshot"]]}
