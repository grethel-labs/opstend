//! G-8: no line of a committed file is left over from a merge.

use crate::finding::Finding;
use crate::tree::Input;

/// The two markers that mean nothing else. A line of `=` alone is also a heading.
const MARKERS: [&str; 2] = ["<<<<<<< ", ">>>>>>> "];

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = Vec::new();
    for (file, text) in input.head.iter() {
        let lines = text.lines().enumerate();
        let marked = lines.filter(|(_, line)| MARKERS.iter().any(|m| line.starts_with(m)));
        found.extend(marked.map(|(index, _)| {
            Finding::new("G-8", file, index + 1, "a conflict marker of a merge")
        }));
    }
    found
}
