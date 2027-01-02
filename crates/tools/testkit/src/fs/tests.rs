use std::collections::BTreeSet;

use super::{CrashFs, FsError, Reached, every_crash};

fn with_old() -> CrashFs {
    let mut fs = CrashFs::new();
    fs.create("d/state").unwrap();
    fs.append("d/state", b"old").unwrap();
    fs.sync("d/state").unwrap();
    fs.sync_folder("d").unwrap();
    fs
}

/// What a reader finds after each possible power cut, after the replacement of `old` by `new`.
fn found_after(
    work: impl Fn(&mut CrashFs) -> Result<(), FsError>,
) -> BTreeSet<(bool, Option<Vec<u8>>)> {
    let mut seen = BTreeSet::new();
    every_crash(&with_old(), work, |left, reached, _| {
        let content = left.read("d/state").map(<[u8]>::to_vec);
        seen.insert((reached == Reached::Done, content));
    })
    .unwrap();
    seen
}

#[derive(Clone, Copy, PartialEq)]
enum Skipped {
    Nothing,
    FileSync,
    FolderSync,
}

fn write_new(fs: &mut CrashFs, skipped: Skipped) -> Result<(), FsError> {
    fs.create("d/state.tmp")?;
    fs.append("d/state.tmp", b"new-content")?;
    if skipped != Skipped::FileSync {
        fs.sync("d/state.tmp")?;
    }
    fs.rename("d/state.tmp", "d/state")?;
    if skipped != Skipped::FolderSync {
        fs.sync_folder("d")?;
    }
    Ok(())
}

fn some(bytes: &[u8]) -> Option<Vec<u8>> {
    Some(bytes.to_vec())
}

#[test]
fn an_atomic_write_leaves_the_old_or_the_new_content() {
    let seen = found_after(|fs| write_new(fs, Skipped::Nothing));
    let expected = BTreeSet::from([
        (false, some(b"old")),
        (false, some(b"new-content")),
        (true, some(b"new-content")),
    ]);
    assert_eq!(seen, expected);
}

#[test]
fn a_rename_without_a_synced_file_can_leave_half_a_file() {
    let seen = found_after(|fs| write_new(fs, Skipped::FileSync));
    assert!(
        seen.contains(&(true, some(b""))) || seen.contains(&(false, some(b""))),
        "{seen:?}"
    );
    assert!(seen.iter().any(|(_, c)| *c == some(b"new-c")), "{seen:?}");
}

#[test]
fn a_rename_without_a_synced_folder_can_be_undone_after_the_program_ended() {
    let seen = found_after(|fs| write_new(fs, Skipped::FolderSync));
    assert!(seen.contains(&(true, some(b"old"))), "{seen:?}");
}

#[test]
fn writing_over_the_old_file_can_lose_both() {
    let seen = found_after(|fs| {
        fs.create("d/state")?;
        fs.append("d/state", b"new-content")?;
        fs.sync("d/state")?;
        fs.sync_folder("d")
    });
    assert!(seen.contains(&(false, some(b""))), "{seen:?}");
}

#[test]
fn nothing_works_after_the_cut_and_no_change_happens() {
    let mut fs = with_old();
    fs.cut_at(fs.changes());
    assert_eq!(fs.create("d/other"), Err(FsError::Off));
    assert_eq!(fs.remove("d/state"), Err(FsError::Off));
    assert_eq!(fs.names().collect::<Vec<_>>(), ["d/state"]);
}

#[test]
fn a_removed_name_comes_back_without_a_folder_sync() {
    let mut fs = with_old();
    fs.remove("d/state").unwrap();
    let back = fs
        .survivors()
        .iter()
        .any(|left| left.read("d/state") == Some(b"old"));
    assert!(back);
    fs.sync_folder("d").unwrap();
    assert!(
        fs.survivors()
            .iter()
            .all(|left| left.read("d/state").is_none())
    );
}

#[test]
fn a_writer_that_swallows_the_failed_folder_sync_is_caught() {
    let seen = found_after(|fs| {
        write_new(fs, Skipped::FolderSync)?;
        match fs.sync_folder("d") {
            Ok(()) | Err(FsError::Off) => Ok(()),
            Err(other) => Err(other),
        }
    });
    assert!(seen.contains(&(true, some(b"old"))), "{seen:?}");
}

#[test]
fn of_two_unsynced_files_the_second_can_survive_alone() {
    let mut fs = CrashFs::new();
    for name in ["d/journal", "d/data"] {
        fs.create(name).unwrap();
    }
    fs.sync_folder("d").unwrap();
    fs.append("d/journal", b"entry").unwrap();
    fs.append("d/data", b"value").unwrap();
    let seen = contents(&fs, ["d/journal", "d/data"]);
    assert!(seen.contains(&[some(b""), some(b"value")]), "{seen:?}");
    assert!(seen.contains(&[some(b"entry"), some(b"")]), "{seen:?}");
}

#[test]
fn a_rename_leaves_the_old_name_or_the_new_one_never_neither() {
    for folder_synced_first in ["a", "b"] {
        let mut fs = CrashFs::new();
        fs.create("a/x").unwrap();
        fs.sync_folder("a").unwrap();
        fs.rename("a/x", "b/x").unwrap();
        let neither = |fs: &CrashFs| {
            fs.survivors()
                .iter()
                .any(|left| left.names().next().is_none())
        };
        assert!(!neither(&fs));
        fs.sync_folder(folder_synced_first).unwrap();
        assert!(!neither(&fs), "{folder_synced_first}");
    }
}

#[test]
fn all_new_names_but_one_can_survive() {
    let mut fs = CrashFs::new();
    for name in ["d/a", "d/b", "d/c"] {
        fs.create(name).unwrap();
    }
    let all_but_b = fs
        .survivors()
        .iter()
        .any(|left| left.names().collect::<Vec<_>>() == ["d/a", "d/c"]);
    assert!(all_but_b);
}

fn contents(fs: &CrashFs, names: [&str; 2]) -> BTreeSet<[Option<Vec<u8>>; 2]> {
    let read = |left: &CrashFs, name| left.read(name).map(<[u8]>::to_vec);
    fs.survivors()
        .iter()
        .map(|left| names.map(|name| read(left, name)))
        .collect()
}
