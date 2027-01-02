//! The settings of the tools: what must stay set.

use std::collections::BTreeMap;

use super::alone::manifest_settings;
use crate::finding::Finding;
use crate::tree::{Input, Tree};

/// Every entry of the root `clippy.toml` stands in the one of the pure crates.
fn clippy_files(tree: &Tree) -> Vec<Finding> {
    const PURE: &str = "crates/pure/clippy.toml";
    let read = |path| toml::from_str::<toml::Table>(tree.get(path).unwrap_or_default());
    let (Ok(root), Ok(pure)) = (read("clippy.toml"), read(PURE)) else {
        return vec![Finding::new(
            "R-7",
            PURE,
            0,
            "both clippy.toml files must parse",
        )];
    };
    if root.is_empty() {
        let text = "clippy.toml is missing or empty";
        return vec![Finding::new("R-7", "clippy.toml", 0, text)];
    }
    let missing = root
        .iter()
        .filter(|(key, value)| match (value.as_array(), pure.get(*key)) {
            (Some(entries), Some(toml::Value::Array(have))) => {
                entries.iter().any(|e| !have.contains(e))
            }
            (Some(_) | None, other) => other != Some(*value),
        });
    missing
        .map(|(key, _)| Finding::new("R-7", PURE, 0, format!("lacks entries of `{key}`")))
        .collect()
}

#[derive(serde::Deserialize)]
struct Nextest {
    profile: BTreeMap<String, Profile>,
}

#[derive(serde::Deserialize)]
struct Profile {
    retries: Option<u32>,
}

/// T-5 no second try, R-14 overflow checks in releases.
fn fixed_values(tree: &Tree) -> Vec<Finding> {
    const NEXTEST: &str = ".config/nextest.toml";
    let mut found = Vec::new();
    let retries = match toml::from_str::<Nextest>(tree.get(NEXTEST).unwrap_or_default()) {
        Ok(nextest) => {
            let default = nextest.profile.get("default").and_then(|p| p.retries);
            let all = nextest.profile.values();
            default == Some(0) && all.into_iter().all(|p| p.retries.is_none_or(|r| r == 0))
        }
        Err(_unreadable) => false,
    };
    if !retries {
        let text = "retries = 0 in every profile";
        found.push(Finding::new("T-5", NEXTEST, 0, text));
    }
    let profile = match manifest_settings(tree) {
        Ok((_, profile)) => profile,
        Err(error) => {
            found.push(Finding::new("R-14", "Cargo.toml", 0, error.to_string()));
            return found;
        }
    };
    let checked = profile
        .as_ref()
        .and_then(|p| p.get("release")?.get("overflow-checks")?.as_bool());
    if checked != Some(true) {
        found.push(Finding::new(
            "R-14",
            "Cargo.toml",
            0,
            "release builds check overflow",
        ));
    }
    found
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = clippy_files(&input.head);
    found.extend(fixed_values(&input.head));
    let bypass = input.head.get(".gitleaksignore").map(|_| {
        Finding::new(
            "G-4",
            ".gitleaksignore",
            0,
            "scanner alerts are repaired, not ignored",
        )
    });
    found.extend(bypass);
    found
}
