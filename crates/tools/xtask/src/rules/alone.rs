//! P-5: a rule changes alone. Settings are compared by content, and beside product code only the additions
//! that follow the code are accepted.

mod additions;

use std::collections::BTreeSet;

use self::additions::{Change, judge};
use crate::finding::Finding;
use crate::tree::{Input, Tree};

const SETTING_FOLDERS: [&str; 3] = ["enforcement/", ".github/", ".cargo/"];
const SETTING_FILES: [&str; 12] = [
    "clippy.toml",
    "crates/pure/clippy.toml",
    "deny.toml",
    "rustfmt.toml",
    "rust-toolchain.toml",
    ".config/nextest.toml",
    "web/.oxlintrc.json",
    "web/tsconfig.json",
    "web/tsconfig.node.json",
    "web/vitest.config.ts",
    ".gitleaks.toml",
    "docs/architecture/enforcement.md",
];
const PRODUCT_FOLDERS: [&str; 3] = ["crates/", "web/src/", "contracts/"];

fn setting(path: &str) -> bool {
    SETTING_FILES.contains(&path) || SETTING_FOLDERS.iter().any(|f| path.starts_with(f))
}

/// The gate itself lies in `crates/tools/` and changes together with its violations.
fn product(path: &str) -> bool {
    !setting(path)
        && !path.starts_with("crates/tools/")
        && PRODUCT_FOLDERS.iter().any(|f| path.starts_with(f))
}

type Tables = (Option<toml::Value>, Option<toml::Value>);

/// The tables of the root manifest that are settings of the tools.
pub(super) fn manifest_settings(tree: &Tree) -> Result<Tables, toml::de::Error> {
    let manifest: toml::Table = toml::from_str(tree.get("Cargo.toml").unwrap_or_default())?;
    let lints = manifest.get("workspace").and_then(|w| w.get("lints"));
    Ok((lints.cloned(), manifest.get("profile").cloned()))
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    // Without settings in the base there is nothing to change yet.
    let Some(base) = input
        .base
        .as_ref()
        .filter(|b| b.get("enforcement/exceptions.toml").is_some())
    else {
        return Vec::new();
    };
    let products: Vec<&str> = input
        .changed
        .iter()
        .map(String::as_str)
        .filter(|p| product(p))
        .collect();
    let Some(first) = products.first() else {
        return Vec::new();
    };
    let mut rules: Vec<&str> = Vec::new();
    let mut unreadable = Vec::new();
    let mut follows = BTreeSet::new();
    let mut added = false;
    for path in input
        .changed
        .iter()
        .map(String::as_str)
        .filter(|p| setting(p))
    {
        match judge(base, input, path) {
            Change::Free => {}
            Change::Rule => rules.push(path),
            Change::Unreadable(error) => unreadable.push(Finding::new("P-5", path, 0, error)),
            Change::Addition(files) => {
                added = true;
                follows.extend(files);
            }
        }
    }
    // An unreadable manifest counts as changed.
    let same = matches!(
        (manifest_settings(base), manifest_settings(&input.head)),
        (Ok(before), Ok(after)) if before == after
    );
    if !same {
        rules.push("Cargo.toml");
    }
    let mut found: Vec<Finding> = rules
        .iter()
        .map(|file| {
            let text = format!("changes together with product code ({first})");
            Finding::new("P-5", file, 0, text)
        })
        .collect();
    found.extend(unreadable);
    if added && found.is_empty() {
        let foreign = products.iter().filter(|p| !follows.contains(**p));
        found.extend(foreign.map(|file| {
            let text = "does not belong to the crate or place for which a setting changes here";
            Finding::new("P-5", file, 0, text)
        }));
    }
    found
}

#[cfg(test)]
mod tests;
