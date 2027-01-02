//! A file system in memory that loses power. What a program wrote is certain to survive only if it synced the
//! file, and for a new or renamed name also the folder. Everything else may be there, gone or half there.

mod crash;

pub use self::crash::{Reached, every_crash};

use std::collections::BTreeMap;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum FsError {
    /// The power is gone; nothing works any more.
    #[error("the power is off")]
    Off,
    #[error("no such file: {0}")]
    NotFound(String),
}

#[derive(Debug, Clone, Default)]
struct Content {
    written: Vec<u8>,
    synced: Vec<u8>,
}

#[derive(Debug, Clone, Default)]
pub struct CrashFs {
    contents: Vec<Content>,
    /// The names as the program sees them.
    names: BTreeMap<String, usize>,
    /// The names that are certain to survive.
    kept: BTreeMap<String, usize>,
    /// Renames that no folder sync made certain: both names change together or not at all.
    renames: Vec<[String; 2]>,
    changes: u64,
    cut_at: Option<u64>,
}

fn folder_of(path: &str) -> &str {
    path.rsplit_once('/').map_or("", |(folder, _)| folder)
}

impl CrashFs {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// The power fails instead of the change with this number, counted from 0.
    pub fn cut_at(&mut self, change: u64) {
        self.cut_at = Some(change);
    }

    /// How many changes were made.
    #[must_use]
    pub fn changes(&self) -> u64 {
        self.changes
    }

    fn change(&mut self) -> Result<(), FsError> {
        if self.cut_at.is_some_and(|cut| self.changes >= cut) {
            return Err(FsError::Off);
        }
        self.changes += 1;
        Ok(())
    }

    fn content(&mut self, path: &str) -> Result<&mut Content, FsError> {
        let missing = || FsError::NotFound(path.to_owned());
        let at = *self.names.get(path).ok_or_else(missing)?;
        self.contents.get_mut(at).ok_or_else(missing)
    }

    /// A new, empty file under this name.
    ///
    /// # Errors
    /// [`FsError::Off`] after the power failed.
    pub fn create(&mut self, path: &str) -> Result<(), FsError> {
        self.change()?;
        self.names.insert(path.to_owned(), self.contents.len());
        self.contents.push(Content::default());
        Ok(())
    }

    /// Adds bytes at the end of a file.
    ///
    /// # Errors
    /// [`FsError::Off`], [`FsError::NotFound`].
    pub fn append(&mut self, path: &str, bytes: &[u8]) -> Result<(), FsError> {
        self.change()?;
        self.content(path)?.written.extend_from_slice(bytes);
        Ok(())
    }

    /// Makes the content of a file certain. Its name needs [`CrashFs::sync_folder`].
    ///
    /// # Errors
    /// [`FsError::Off`], [`FsError::NotFound`].
    pub fn sync(&mut self, path: &str) -> Result<(), FsError> {
        self.change()?;
        let content = self.content(path)?;
        content.synced.clone_from(&content.written);
        Ok(())
    }

    /// Moves a file, over another one if the name is taken.
    ///
    /// # Errors
    /// [`FsError::Off`], [`FsError::NotFound`].
    pub fn rename(&mut self, from: &str, to: &str) -> Result<(), FsError> {
        self.change()?;
        let at = self
            .names
            .remove(from)
            .ok_or_else(|| FsError::NotFound(from.to_owned()))?;
        self.names.insert(to.to_owned(), at);
        self.renames.push([from.to_owned(), to.to_owned()]);
        Ok(())
    }

    /// Removes a name.
    ///
    /// # Errors
    /// [`FsError::Off`], [`FsError::NotFound`].
    pub fn remove(&mut self, path: &str) -> Result<(), FsError> {
        self.change()?;
        match self.names.remove(path) {
            Some(_) => Ok(()),
            None => Err(FsError::NotFound(path.to_owned())),
        }
    }

    /// Makes the names directly in `folder` certain; `""` is the top.
    ///
    /// # Errors
    /// [`FsError::Off`].
    pub fn sync_folder(&mut self, folder: &str) -> Result<(), FsError> {
        self.change()?;
        // A rename is one change: syncing one of its folders makes both names certain.
        for group in self.pending() {
            if group.iter().any(|path| folder_of(path) == folder) {
                self.commit(&group);
            }
        }
        Ok(())
    }

    /// The content of a file, or `None` if there is no such name.
    #[must_use]
    pub fn read(&self, path: &str) -> Option<&[u8]> {
        let content = self.names.get(path).and_then(|at| self.contents.get(*at));
        content.map(|c| c.written.as_slice())
    }

    /// All names.
    pub fn names(&self) -> impl Iterator<Item = &str> {
        self.names.keys().map(String::as_str)
    }
}

#[cfg(test)]
mod tests;
