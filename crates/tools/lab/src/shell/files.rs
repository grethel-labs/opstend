//! Files below the state folder of the lab (R-26).

use std::fs::File;
use std::path::Path;

use crate::error::{Outcome, io};

/// Only one lab run per state folder at a time. The lock ends with the returned file.
#[expect(
    clippy::disallowed_methods,
    reason = "a lock file has no content that could be half written"
)]
pub(crate) fn lock(folder: &Path) -> Outcome<File> {
    std::fs::create_dir_all(folder).map_err(io(folder))?;
    let path = folder.join("lock");
    let file = File::options()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(io(&path))?;
    file.lock().map_err(io(&path))?;
    Ok(file)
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
