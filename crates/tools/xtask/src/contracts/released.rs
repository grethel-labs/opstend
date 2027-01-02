//! From when on a contract is fixed. `CHANGES.md` of every version holds one of two lines: `Not released.` until the
//! first release that ships it, `Released.` from then on, for ever.

use std::collections::BTreeSet;

use crate::finding::Finding;
use crate::tree::{Input, Tree};

const OPEN: &str = "Not released.";
const FIXED: &str = "Released.";

/// `contracts/<name>/<major>/` of every version in the tree.
fn versions(tree: &Tree) -> BTreeSet<&str> {
    let is_major = |part: &str| {
        part.strip_prefix('v')
            .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
    };
    let folders = tree.below("contracts/").filter_map(|(path, _)| {
        let mut ends = path.match_indices('/').map(|(at, _)| at);
        let (name, major) = (ends.nth(1)?, ends.next()?);
        is_major(path.get(name + 1..major)?)
            .then(|| path.get(..=major))
            .flatten()
    });
    folders.collect()
}

/// The one line of the version, if it has exactly one.
fn mark(tree: &Tree, folder: &str) -> Option<&'static str> {
    let text = tree.get(&format!("{folder}CHANGES.md"))?;
    let has = |mark: &str| text.lines().any(|line| line == mark);
    match (has(OPEN), has(FIXED)) {
        (true, false) => Some(OPEN),
        (false, true) => Some(FIXED),
        (true, true) | (false, false) => None,
    }
}

/// Whether the file belongs to a version that was not released in this tree. Ask it of the merge base only: a
/// change cannot free itself.
pub(super) fn is_open(base: &Tree, path: &str) -> bool {
    versions(base)
        .into_iter()
        .any(|folder| path.starts_with(folder) && mark(base, folder) == Some(OPEN))
}

fn finding(folder: &str, problem: &str) -> Finding {
    Finding::new("C-5", &format!("{folder}CHANGES.md"), 0, problem)
}

/// Each version has its line, and `Released.` stays.
pub(super) fn check(input: &Input) -> Vec<Finding> {
    let was_fixed = |folder| {
        let base = input.base.as_ref();
        base.is_some_and(|base| mark(base, folder) == Some(FIXED))
    };
    let judged = versions(&input.head).into_iter().filter_map(|folder| {
        let now = mark(&input.head, folder);
        if now.is_none() {
            Some(finding(
                folder,
                "needs the line `Not released.` or `Released.`",
            ))
        } else if now == Some(OPEN) && was_fixed(folder) {
            Some(finding(folder, "a released version stays released"))
        } else {
            None
        }
    });
    judged.collect()
}

/// A release ships no version that may still change.
pub(super) fn release(input: &Input) -> Vec<Finding> {
    versions(&input.head)
        .into_iter()
        .filter(|folder| mark(&input.head, folder) != Some(FIXED))
        .map(|folder| finding(folder, "a release needs the line `Released.`"))
        .collect()
}
