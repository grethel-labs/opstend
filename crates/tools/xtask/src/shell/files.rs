//! Reading and writing files (R-26). Only throwaway copies below the target folder are written or removed.

use std::path::{Path, PathBuf};

use crate::tree::Tree;

/// Reads the listed files below `root`. Files that are not text are left out, deleted ones too.
pub(crate) fn load(root: &Path, paths: &[String]) -> Result<Tree, String> {
    let mut tree = Tree::default();
    for path in paths {
        match std::fs::read(root.join(path)) {
            Ok(bytes) => match String::from_utf8(bytes) {
                Ok(text) => tree.insert(path.clone(), text),
                Err(_not_text) => {}
            },
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(format!("{path}: {error}")),
        }
    }
    Ok(tree)
}

pub(crate) fn read(path: &Path) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))
}

/// All files below `folder`, as paths relative to it.
pub(crate) fn walk(folder: &Path) -> Result<Vec<String>, String> {
    let mut found = Vec::new();
    let mut open: Vec<PathBuf> = vec![folder.to_owned()];
    while let Some(current) = open.pop() {
        let entries =
            std::fs::read_dir(&current).map_err(|e| format!("{}: {e}", current.display()))?;
        for entry in entries {
            let path = entry.map_err(|e| e.to_string())?.path();
            if path.is_dir() {
                open.push(path);
            } else {
                let relative = path.strip_prefix(folder).map_err(|e| e.to_string())?;
                found.push(relative.to_string_lossy().into_owned());
            }
        }
    }
    found.sort();
    Ok(found)
}

/// Writes a file of a throwaway copy, with its folders.
#[expect(
    clippy::disallowed_methods,
    reason = "throwaway copies below the target folder need no atomic writer"
)]
pub(crate) fn write(path: &Path, text: &str) -> Result<(), String> {
    let folder = path
        .parent()
        .ok_or_else(|| format!("{}: no folder", path.display()))?;
    std::fs::create_dir_all(folder).map_err(|e| format!("{}: {e}", folder.display()))?;
    std::fs::write(path, text).map_err(|e| format!("{}: {e}", path.display()))
}

/// Removes a throwaway folder, which must lie below `owner`.
#[expect(
    clippy::disallowed_methods,
    reason = "removes only what this task runner created"
)]
pub(crate) fn remove(owner: &Path, folder: &Path) -> Result<(), String> {
    if !folder.starts_with(owner) || folder == owner {
        return Err(format!("{}: not a throwaway folder", folder.display()));
    }
    match std::fs::remove_dir_all(folder) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("{}: {error}", folder.display())),
    }
}
