//! Real files in a folder of their own, and a writer killed at every step.

use std::collections::BTreeSet;
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::{Path, PathBuf};
use std::sync::{Arc, mpsc};
use std::time::Duration;

use opstend_contracts::kind::ErrorKind;

use opstend_testkit::fs::{CrashFs, FsError, Reached, every_crash};

use super::steps::{Disk, write_whole};
use super::{Access, FOLDER, FileName, Folder, LOCK, steps};
use crate::clock::SystemClock;
use crate::error::SysError;
use crate::ids::SystemIds;
use crate::process::{Ended, Executable, Program, Programs};

fn name(text: &str) -> FileName {
    FileName::try_from(text).unwrap()
}

struct Place {
    path: PathBuf,
    folder: Folder,
    _temporary: tempfile::TempDir,
}

fn place() -> Place {
    let temporary = tempfile::tempdir().unwrap();
    let path = temporary.path().canonicalize().unwrap();
    Place {
        folder: Folder::open(&path).unwrap(),
        path,
        _temporary: temporary,
    }
}

fn names(path: &Path) -> Vec<String> {
    let entries = std::fs::read_dir(path).unwrap();
    let mut names: Vec<String> = entries
        .map(|e| e.unwrap().file_name().into_string().unwrap())
        .collect();
    names.retain(|name| name != LOCK);
    names.sort();
    names
}

#[test]
fn a_written_file_has_the_new_content_and_the_rights_asked_for() {
    let place = place();
    for (access, mode, content) in [
        (Access::Public, 0o644, "one"),
        (Access::Private, 0o600, "second"),
    ] {
        let bytes = content.as_bytes();
        place.folder.write(&name("a"), access, bytes).unwrap();
        assert_eq!(place.folder.read(&name("a"), 6).unwrap(), bytes);
        let found = std::fs::metadata(place.path.join("a")).unwrap();
        assert_eq!(found.permissions().mode() & 0o7777, mode);
    }
    assert_eq!(names(&place.path), ["a"]);
}

#[test]
fn a_file_over_the_maximum_is_refused_and_not_cut() {
    let place = place();
    let folder = &place.folder;
    folder.write(&name("a"), Access::Private, b"1234").unwrap();
    let error = folder.read(&name("a"), 3).unwrap_err();
    assert!(matches!(error, SysError::FileTooLarge { max: 3, .. }));
}

#[test]
fn no_link_is_followed_anywhere() {
    let (place, other) = (place(), place());
    other
        .folder
        .write(&name("a"), Access::Private, b"foreign")
        .unwrap();
    symlink(&other.path, place.path.join("folder")).unwrap();
    symlink(other.path.join("a"), place.path.join("file")).unwrap();

    for path in ["folder", "folder/", "folder/."] {
        assert!(Folder::open(&place.path.join(path)).is_err(), "{path}");
    }
    let folder = name("folder");
    assert!(place.folder.folder(&folder).is_err());
    assert!(place.folder.make_folder(&folder, Access::Private).is_err());
    assert!(place.folder.read(&name("file"), 100).is_err());
    // Writing replaces the link and not what it points to.
    place
        .folder
        .write(&name("file"), Access::Private, b"own")
        .unwrap();
    assert_eq!(other.folder.read(&name("a"), 100).unwrap(), b"foreign");
    assert_eq!(place.folder.read(&name("file"), 100).unwrap(), b"own");
}

#[test]
fn a_path_is_absolute_and_goes_only_down() {
    for path in ["", "tmp", "./tmp", "/tmp/.."] {
        assert!(Folder::open(Path::new(path)).is_err(), "{path:?}");
    }
}

#[test]
fn a_pipe_is_no_file_and_nobody_waits_for_its_writer() {
    let place = place();
    let folder = &place.folder;
    let mode = rustix::fs::Mode::from_raw_mode(0o600);
    rustix::fs::mknodat(&folder.at, "pipe", rustix::fs::FileType::Fifo, mode, 0).unwrap();
    assert!(folder.read(&name("pipe"), 100).is_err());
}

#[test]
fn what_is_not_there_is_not_found_but_removing_it_succeeds() {
    let place = place();
    let folder = &place.folder;
    let error = folder.read(&name("a"), 1).unwrap_err();
    assert_eq!(error.kind(), ErrorKind::NotFound);
    folder.remove(&name("a")).unwrap();
}

#[test]
fn a_folder_gets_the_rights_asked_for_also_if_it_is_there() {
    let place = place();
    for (access, mode) in [(Access::Private, 0o700), (Access::Public, 0o755)] {
        let made = place.folder.make_folder(&name("a"), access).unwrap();
        assert_eq!(made.path(), place.path.join("a"));
        let found = std::fs::metadata(made.path()).unwrap();
        assert_eq!(found.permissions().mode() & 0o7777, mode);
    }
}

#[test]
fn a_folder_of_somebody_else_is_not_taken_over() {
    // Belongs to root, and not even root can change its rights.
    let folder = Folder::open(Path::new("/proc")).unwrap();
    let error = folder.make_folder(&name("sys"), Access::Private);
    assert!(matches!(error.unwrap_err(), SysError::NotOurs { .. }));
}

#[test]
fn a_write_that_fails_leaves_nothing_behind() {
    let place = place();
    let made = place.folder.make_folder(&name("a"), Access::Private);
    made.unwrap();
    let error = place.folder.write(&name("a"), Access::Private, b"x");
    let SysError::File { action, source, .. } = error.unwrap_err() else {
        panic!("another error");
    };
    assert_eq!(
        (action, source.kind()),
        ("write", std::io::ErrorKind::IsADirectory)
    );
    assert_eq!(names(&place.path), ["a"]);
}

/// Everybody who may read a folder can lock it.
#[test]
fn a_lock_on_the_folder_itself_holds_up_nobody() {
    let place = place();
    let foreign = rustix::fs::open(&place.path, FOLDER, rustix::fs::Mode::empty()).unwrap();
    rustix::fs::flock(&foreign, rustix::fs::FlockOperation::LockExclusive).unwrap();
    let (said, heard) = mpsc::sync_channel(1);
    std::thread::scope(|scope| {
        scope.spawn(|| {
            let written = place.folder.write(&name("a"), Access::Public, b"x");
            said.send(written.is_ok()).unwrap();
        });
        let heard = heard.recv_timeout(Duration::from_secs(5));
        drop(foreign);
        assert!(heard.unwrap());
    });
    let lock = std::fs::metadata(place.path.join(LOCK)).unwrap();
    assert_eq!(lock.permissions().mode() & 0o7777, 0o600);
}

#[test]
fn a_link_or_a_pipe_in_the_place_of_the_lock_is_an_error() {
    let (place, other) = (place(), place());
    symlink(other.path.join("made"), place.path.join(LOCK)).unwrap();
    let folder = &place.folder;
    assert!(folder.write(&name("a"), Access::Private, b"x").is_err());
    assert!(names(&other.path).is_empty());

    let mode = rustix::fs::Mode::from_raw_mode(0o600);
    let at = &other.folder.at;
    rustix::fs::mknodat(at, LOCK, rustix::fs::FileType::Fifo, mode, 0).unwrap();
    assert!(
        other
            .folder
            .write(&name("a"), Access::Private, b"x")
            .is_err()
    );
}

#[test]
fn a_second_writer_waits_for_the_first() {
    let place = place();
    let lock = place.folder.lock().unwrap();
    let (said, heard) = mpsc::sync_channel(1);
    std::thread::scope(|scope| {
        scope.spawn(|| {
            place
                .folder
                .write(&name("a"), Access::Private, b"x")
                .unwrap();
            said.send(()).unwrap();
        });
        assert!(heard.recv_timeout(Duration::from_millis(100)).is_err());
        drop(lock);
        heard.recv_timeout(Duration::from_secs(5)).unwrap();
    });
}

/// Writes in the folder named by the standard input, and kills itself at a step.
#[test]
#[ignore = "the test below starts it as a process of its own"]
fn victim() {
    let input = std::io::read_to_string(std::io::stdin()).unwrap();
    let (folder, number) = input.split_once('\n').unwrap();
    let folder = Folder::open(Path::new(folder)).unwrap();
    steps::kill_at(number.parse().unwrap());
    folder.write(&name("a"), Access::Private, b"new").unwrap();
}

/// How the writer ended that was told to kill itself at this step.
async fn write_and_kill_at(number: u32, folder: &Path) -> Ended {
    let clock = Arc::new(SystemClock::start());
    let programs = Programs::new(clock.clone(), Arc::new(SystemIds::new(clock)));
    let own = std::env::current_exe().unwrap().into_os_string();
    let own = Executable::any(own.into_string().unwrap().leak());
    let args = ["files::tests::victim", "--exact", "--ignored"];
    let program = args.into_iter().fold(Program::new(own), Program::arg);
    let input = format!("{}\n{number}", folder.display());
    let finished = programs.run(program.input(input)).await.unwrap();
    if finished.ended == Ended::Code(0) {
        let text = String::from_utf8_lossy(&finished.out).into_owned();
        assert!(text.contains("1 passed"), "{text}");
    }
    finished.ended
}

#[tokio::test]
async fn a_writer_killed_anywhere_leaves_the_old_file_or_the_new_one() {
    let mut seen = Vec::new();
    loop {
        let place = place();
        place
            .folder
            .write(&name("a"), Access::Public, b"old")
            .unwrap();
        let number = u32::try_from(seen.len()).unwrap();
        let ended = write_and_kill_at(number, &place.path).await;
        let content = place.folder.read(&name("a"), 100).unwrap();
        seen.push(String::from_utf8(content).unwrap());
        // The next writer goes on where this one ended, and nothing is left over.
        place
            .folder
            .write(&name("a"), Access::Private, b"next")
            .unwrap();
        assert_eq!(names(&place.path), ["a"]);
        if ended != Ended::Signal(9) {
            assert_eq!(ended, Ended::Code(0));
            break;
        }
    }
    assert_eq!(seen, ["old", "old", "old", "old", "new", "new"]);
}

/// The same steps on a file system in memory that forgets what was not synced.
impl Disk for CrashFs {
    type File = String;
    type Error = FsError;

    fn clear(&mut self, new: &str) -> Result<(), FsError> {
        match CrashFs::remove(self, new) {
            Err(FsError::NotFound(_)) => Ok(()),
            other => other,
        }
    }

    fn create(&mut self, new: &str) -> Result<String, FsError> {
        CrashFs::create(self, new)?;
        Ok(new.to_owned())
    }

    fn fill(&mut self, file: &mut String, bytes: &[u8]) -> Result<(), FsError> {
        self.append(file, bytes)
    }

    fn sync_file(&mut self, file: &String) -> Result<(), FsError> {
        self.sync(file)
    }

    fn replace(&mut self, new: &str, name: &str) -> Result<(), FsError> {
        self.rename(new, name)
    }

    fn sync_names(&mut self) -> Result<(), FsError> {
        self.sync_folder("")
    }
}

#[test]
fn a_power_cut_anywhere_leaves_the_old_file_or_the_new_one() {
    let mut before = CrashFs::new();
    write_whole(&mut before, &name("a"), b"old").unwrap();
    // Left by an earlier writer.
    before.create(&name("a").while_writing()).unwrap();
    let mut seen = BTreeSet::new();
    let work = |fs: &mut CrashFs| write_whole(fs, &name("a"), b"new content");
    every_crash(&before, work, |left, reached, _| {
        let content = left.read("a").map(<[u8]>::to_vec);
        seen.insert((reached == Reached::Done, content));
    })
    .unwrap();
    let some = |bytes: &[u8]| Some(bytes.to_vec());
    let expected = [
        (false, some(b"new content")),
        (false, some(b"old")),
        (true, some(b"new content")),
    ];
    assert_eq!(seen, BTreeSet::from(expected));
}
