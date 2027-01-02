//! Files of our own, written whole or not at all (R-26).
//!
//! Every path is walked folder by folder without following a link, so nobody can lead a root part elsewhere by
//! placing one. All functions block; async code calls them on the blocking pool.

mod name;
mod steps;

use std::fs::File;
use std::io::{Read, Write};
use std::os::fd::{AsFd, OwnedFd};
use std::path::{Component, Path, PathBuf};

use rustix::fs::{self, AtFlags, FileType, FlockOperation, Mode, OFlags};
use rustix::io::Errno;

pub use self::name::FileName;
use self::steps::step;
use crate::error::SysError;

const FOLDER: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);

/// Who may read a file or a folder. Only its owner writes it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Access {
    /// Only its owner.
    Private,
    /// Everybody.
    Public,
}

impl Access {
    fn file(self) -> Mode {
        match self {
            Self::Private => Mode::from_raw_mode(0o600),
            Self::Public => Mode::from_raw_mode(0o644),
        }
    }

    fn folder(self) -> Mode {
        match self {
            Self::Private => Mode::from_raw_mode(0o700),
            Self::Public => Mode::from_raw_mode(0o755),
        }
    }
}

/// An open folder. It stays the same one, also if somebody renames it or puts another one in its place.
#[derive(Debug)]
pub struct Folder {
    at: OwnedFd,
    path: PathBuf,
}

/// The error of a call that concerns `path`.
fn failed<E: Into<std::io::Error>>(
    action: &'static str,
    path: &Path,
) -> impl FnOnce(E) -> SysError {
    let path = path.to_owned();
    move |source| SysError::File {
        action,
        path,
        source: source.into(),
    }
}

impl Folder {
    /// Opens an absolute path. A link on the way is an error.
    pub fn open(path: &Path) -> Result<Self, SysError> {
        let wrong = || failed("open", path)(Errno::INVAL);
        let mut parts = path.components();
        if parts.next() != Some(Component::RootDir) {
            return Err(wrong());
        }
        // Folders on the way need not be readable.
        let way = FOLDER.union(OFlags::PATH);
        let mut at = fs::open("/", way, Mode::empty()).map_err(failed("open", path))?;
        for part in parts {
            let Component::Normal(name) = part else {
                return Err(wrong());
            };
            at = fs::openat(&at, name, way, Mode::empty()).map_err(failed("open", path))?;
        }
        let at = fs::openat(&at, ".", FOLDER, Mode::empty()).map_err(failed("open", path))?;
        let path = path.components().collect();
        Ok(Self { at, path })
    }

    #[must_use]
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Opens a folder in this one.
    pub fn folder(&self, name: &FileName) -> Result<Self, SysError> {
        let path = self.path.join(name.as_str());
        let at = fs::openat(&self.at, name.as_str(), FOLDER, Mode::empty());
        let at = at.map_err(failed("open", &path))?;
        Ok(Self { at, path })
    }

    /// Makes a folder, or opens the one that is there. Afterwards it has the rights asked for.
    pub fn make_folder(&self, name: &FileName, access: Access) -> Result<Self, SysError> {
        let path = self.path.join(name.as_str());
        match fs::mkdirat(&self.at, name.as_str(), Access::Private.folder()) {
            Ok(()) | Err(Errno::EXIST) => {}
            Err(error) => return Err(failed("make", &path)(error)),
        }
        let folder = self.folder(name)?;
        fs::fchmod(&folder.at, access.folder()).map_err(failed("make", &path))?;
        folder.sync()?;
        self.sync()?;
        Ok(folder)
    }

    /// Reads a whole file of at most `max` bytes.
    pub fn read(&self, name: &FileName, max: u32) -> Result<Vec<u8>, SysError> {
        let path = self.path.join(name.as_str());
        // Without NONBLOCK, opening a pipe would wait for its writer.
        let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
        let file = fs::openat(&self.at, name.as_str(), flags, Mode::empty());
        let file = file.map_err(failed("read", &path))?;
        let found = fs::fstat(&file).map_err(failed("read", &path))?;
        if FileType::from_raw_mode(found.st_mode) != FileType::RegularFile {
            return Err(failed("read", &path)(Errno::INVAL));
        }
        let mut bytes = Vec::new();
        let mut limited = File::from(file).take(u64::from(max) + 1);
        let size = limited.read_to_end(&mut bytes);
        let size = size.map_err(failed("read", &path))?;
        if u32::try_from(size).is_ok_and(|size| size <= max) {
            Ok(bytes)
        } else {
            Err(SysError::FileTooLarge { path, max })
        }
    }

    /// Writes a whole file in the place of the old one.
    ///
    /// Whoever reads it, also after a crash or a power cut, finds the old content or the new one. When this
    /// returns, the new one is on the disk.
    pub fn write(&self, name: &FileName, access: Access, bytes: &[u8]) -> Result<(), SysError> {
        let _lock = self.lock()?;
        let (path, new) = (self.path.join(name.as_str()), name.while_writing());
        // Left behind by a writer that was interrupted. Nobody else writes here while we hold the lock.
        self.unlink(&new)?;
        step();
        let flags =
            OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let file = fs::openat(&self.at, &new, flags, Access::Private.file());
        let mut file = File::from(file.map_err(failed("write", &path))?);
        step();
        file.write_all(bytes).map_err(failed("write", &path))?;
        step();
        // Set here, because the process may mask the rights given at the opening.
        fs::fchmod(&file, access.file()).map_err(failed("write", &path))?;
        file.sync_all().map_err(failed("write", &path))?;
        step();
        fs::renameat(&self.at, &new, &self.at, name.as_str()).map_err(failed("write", &path))?;
        step();
        self.sync()
    }

    /// Removes one file. One that is not there is a success.
    pub fn remove(&self, name: &FileName) -> Result<(), SysError> {
        self.unlink(name.as_str())?;
        self.sync()
    }

    fn unlink(&self, name: &str) -> Result<(), SysError> {
        match fs::unlinkat(&self.at, name, AtFlags::empty()) {
            Ok(()) | Err(Errno::NOENT) => Ok(()),
            Err(error) => Err(failed("remove", &self.path.join(name))(error)),
        }
    }

    /// Puts the names in this folder on the disk.
    fn sync(&self) -> Result<(), SysError> {
        fs::fsync(&self.at).map_err(failed("sync", &self.path))
    }

    /// Keeps other writers out of this folder, also those of other processes. Ends with the returned value, and
    /// with the process.
    fn lock(&self) -> Result<OwnedFd, SysError> {
        // An own opening: two locks over the same one would not exclude each other.
        let own = fs::openat(&self.at, ".", FOLDER, Mode::empty());
        let own = own.map_err(failed("lock", &self.path))?;
        loop {
            match fs::flock(own.as_fd(), FlockOperation::LockExclusive) {
                Ok(()) => return Ok(own),
                Err(Errno::INTR) => {}
                Err(error) => return Err(failed("lock", &self.path)(error)),
            }
        }
    }
}

#[cfg(test)]
mod tests;
