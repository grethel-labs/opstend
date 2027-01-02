//! Files below the state folder of the lab (R-26).

use std::fs::File;
use std::path::Path;

use crate::error::{LabError, Outcome, io};

/// Only one lab run per state folder at a time. The lock ends with the returned file.
pub(crate) fn lock(folder: &Path) -> Outcome<File> {
    std::fs::create_dir_all(folder).map_err(io(folder))?;
    let path = folder.join("lock");
    let file = append_to(&path)?;
    file.lock().map_err(io(&path))?;
    Ok(file)
}

/// A file that only grows: the lock and the reports of a machine.
#[expect(
    clippy::disallowed_methods,
    reason = "a file that only grows has no old content that could be half replaced"
)]
pub(crate) fn append_to(path: &Path) -> Outcome<File> {
    File::options()
        .create(true)
        .append(true)
        .open(path)
        .map_err(io(path))
}

/// Shortens a file that only grows, after its writer ended.
pub(crate) fn cut_to(path: &Path, length: usize) -> Outcome<()> {
    let length = u64::try_from(length)
        .map_err(|error| LabError::Config(format!("length of a file: {error}")))?;
    append_to(path)?.set_len(length).map_err(io(path))
}

/// Puts a finished download in place.
#[expect(
    clippy::disallowed_methods,
    reason = "the checked download is renamed in one step"
)]
pub(crate) fn put_in_place(from: &Path, to: &Path) -> Outcome<()> {
    std::fs::rename(from, to).map_err(io(from))
}

/// Removes one file of the state folder. A file that is not there is fine.
#[expect(
    clippy::disallowed_methods,
    reason = "removes only files the lab made in its state folder"
)]
pub(crate) fn remove(folder: &Path, name: &str) -> Outcome<()> {
    let path = folder.join(name);
    match std::fs::remove_file(&path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(io(&path)(error)),
    }
}

pub(crate) fn read(path: &Path) -> Outcome<String> {
    std::fs::read_to_string(path).map_err(io(path))
}
