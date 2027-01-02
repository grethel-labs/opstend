//! Which parts a change touches. When in doubt, all of them.

use std::collections::BTreeSet;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum Part {
    Rust,
    Web,
    /// The checks over the whole repository; they always run.
    Repo,
}

impl Part {
    pub(crate) fn parse(name: &str) -> Option<Self> {
        [
            ("rust", Self::Rust),
            ("web", Self::Web),
            ("repo", Self::Repo),
        ]
        .into_iter()
        .find_map(|(known, part)| (known == name).then_some(part))
    }
}

fn of(path: &str) -> &'static [Part] {
    let starts = |prefixes: &[&str]| prefixes.iter().any(|p| path.starts_with(p));
    if starts(&["crates/"]) {
        &[Part::Rust]
    } else if starts(&["web/"]) {
        &[Part::Web]
    } else if starts(&["docs/"]) || path.ends_with(".md") || path == "LICENSE" {
        &[]
    } else {
        // Contracts, settings, manifests and everything unknown.
        &[Part::Rust, Part::Web]
    }
}

pub(crate) fn parts(changed: &[String]) -> BTreeSet<Part> {
    let mut parts: BTreeSet<Part> = changed.iter().flat_map(|p| of(p)).copied().collect();
    parts.insert(Part::Repo);
    parts
}

#[cfg(test)]
mod tests {
    use super::{Part, parts};

    fn of(path: &str) -> Vec<Part> {
        parts(&[path.to_owned()]).into_iter().collect()
    }

    #[test]
    fn a_change_runs_its_part_and_the_repository_checks() {
        assert_eq!(
            of("crates/pure/contracts/src/id.rs"),
            [Part::Rust, Part::Repo]
        );
        assert_eq!(of("web/src/App.tsx"), [Part::Web, Part::Repo]);
        assert_eq!(of("docs/a.md"), [Part::Repo]);
    }

    #[test]
    fn contracts_and_unknown_files_run_everything() {
        for path in ["contracts/failure/schema.json", "Cargo.lock", "something"] {
            assert_eq!(of(path), [Part::Rust, Part::Web, Part::Repo]);
        }
    }
}
