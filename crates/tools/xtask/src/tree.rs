//! The input of the checks: file contents by repository path.

use std::collections::BTreeMap;

/// Text files by their path, relative to the repository root, with `/`.
#[derive(Debug, Clone, Default)]
pub(crate) struct Tree(BTreeMap<String, String>);

impl Tree {
    pub(crate) fn insert(&mut self, path: impl Into<String>, text: impl Into<String>) {
        self.0.insert(path.into(), text.into());
    }

    pub(crate) fn get(&self, path: &str) -> Option<&str> {
        self.0.get(path).map(String::as_str)
    }

    pub(crate) fn iter(&self) -> impl Iterator<Item = (&str, &str)> {
        self.0
            .iter()
            .map(|(path, text)| (path.as_str(), text.as_str()))
    }

    /// The files whose path ends with one of `suffixes`.
    pub(crate) fn with_suffix<'a>(
        &'a self,
        suffixes: &'a [&str],
    ) -> impl Iterator<Item = (&'a str, &'a str)> {
        self.iter()
            .filter(move |(path, _)| suffixes.iter().any(|s| path.ends_with(s)))
    }

    /// The files below `prefix`, which ends with `/`.
    pub(crate) fn below<'a>(&'a self, prefix: &'a str) -> impl Iterator<Item = (&'a str, &'a str)> {
        self.iter()
            .filter(move |(path, _)| path.starts_with(prefix))
    }
}

/// Everything a check may look at. The same input gives the same findings.
#[derive(Debug, Clone, Default)]
pub(crate) struct Input {
    pub(crate) head: Tree,
    /// The merge base, if there is one to compare with.
    pub(crate) base: Option<Tree>,
    /// Paths that differ from the merge base.
    pub(crate) changed: Vec<String>,
    /// `YYYY-MM-DD`.
    pub(crate) today: String,
}

/// A tree for the tests of the checks.
#[cfg(test)]
pub(crate) fn of(files: &[(&str, &str)]) -> Input {
    let mut input = Input::default();
    files
        .iter()
        .for_each(|(path, text)| input.head.insert(*path, *text));
    input
}
