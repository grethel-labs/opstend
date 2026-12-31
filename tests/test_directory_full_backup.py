"""The Directory's backups leave the fleet (#1327): backup records without an application,
and the full state of the Directory's data volume."""

from opstend import directory_backup
from opstend.workloads import backups
from opstend.workloads.backups import Backup, BackupKind
from test_directory_backup import rt  # noqa: F401  (the fixture)


def a_record(ident, workload, state="complete"):
    return Backup(
        id=ident,
        workload_id=workload,
        name="Directory",
        kind=BackupKind.SCHEDULED,
        state=state,
        host_id="linux:ipa01",
        stored_on="linux:keep",
        node_id="node-keep",
        workload={"id": workload, "name": "Directory", "services": []},
    )


async def test_backup_records_without_an_application_are_left_alone(rt):  # noqa: F811
    """What a controller of an earlier version does with the records: nothing."""
    from opstend.disaster import copies

    made = [
        a_record("aaaaaaaaaaaa", "directory-realm"),
        a_record("bbbbbbbbbbbb", "directory-realm-full"),
    ]
    for record in made:
        await rt.write(
            {"op": "put", "kind": backups.KIND, "id": record.id,
             "data": record.model_dump(mode="json")}
        )  # fmt: skip
    await rt._recover_backups()
    await rt._survey_backups()
    await rt._look_for_data()
    await rt.dispatch()
    copies.overview(rt)
    directory_backup.records(rt)
    assert sorted(d["id"] for d in rt.store.list(backups.KIND)) == [r.id for r in made]
    assert {d["state"] for d in rt.store.list(backups.KIND)} == {"complete"}
