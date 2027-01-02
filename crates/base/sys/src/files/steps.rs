//! The steps of an atomic write, and the places between them where a test ends the process.

use super::FileName;

/// What the steps need. Beside the real folder there is one in memory that loses power.
pub(super) trait Disk {
    type File;
    type Error;

    /// Removes what an interrupted writer left. Nothing there is a success.
    fn clear(&mut self, new: &str) -> Result<(), Self::Error>;
    fn create(&mut self, new: &str) -> Result<Self::File, Self::Error>;
    fn fill(&mut self, file: &mut Self::File, bytes: &[u8]) -> Result<(), Self::Error>;
    /// Puts the content and the rights on the disk.
    fn sync_file(&mut self, file: &Self::File) -> Result<(), Self::Error>;
    fn replace(&mut self, new: &str, name: &str) -> Result<(), Self::Error>;
    /// Puts the names in the folder on the disk.
    fn sync_names(&mut self) -> Result<(), Self::Error>;
}

/// Writes a whole file in the place of the old one. Only one writer may be here at a time.
pub(super) fn write_whole<D: Disk>(
    disk: &mut D,
    name: &FileName,
    bytes: &[u8],
) -> Result<(), D::Error> {
    let new = name.while_writing();
    disk.clear(&new)?;
    step();
    let mut file = disk.create(&new)?;
    step();
    disk.fill(&mut file, bytes)?;
    step();
    disk.sync_file(&file)?;
    step();
    disk.replace(&new, name.as_str())?;
    step();
    disk.sync_names()
}

/// Here the process may be killed, and nothing may be half done.
#[cfg(not(test))]
pub(super) const fn step() {}

#[cfg(test)]
pub(super) use self::killing::{kill_at, step};

#[cfg(test)]
mod killing {
    use std::sync::atomic::{AtomicU32, Ordering};

    use rustix::process::{Signal, getpid, kill_process};

    static LEFT: AtomicU32 = AtomicU32::new(u32::MAX);

    /// Kills this process at the step with this number, counted from zero.
    pub(in crate::files) fn kill_at(number: u32) {
        LEFT.store(number, Ordering::Relaxed);
    }

    pub(in crate::files) fn step() {
        if LEFT.fetch_sub(1, Ordering::Relaxed) == 0 {
            kill_process(getpid(), Signal::KILL).unwrap();
        }
    }
}
