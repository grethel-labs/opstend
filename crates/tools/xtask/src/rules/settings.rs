//! The settings of the tools: what must stay set, and P-5, they change alone.

use std::collections::BTreeMap;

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

/// The tables of the root manifest that are settings of the tools.
fn manifest_settings(tree: &Tree) -> (Option<toml::Value>, Option<toml::Value>) {
    let manifest: Option<toml::Table> = tree.get("Cargo.toml").and_then(|t| toml::from_str(t).ok());
    let lints = manifest
        .as_ref()
        .and_then(|m| m.get("workspace")?.get("lints").cloned());
    (lints, manifest.and_then(|m| m.get("profile").cloned()))
}

fn alone(input: &Input) -> Vec<Finding> {
    // Without settings in the base there is nothing to change yet.
    let Some(base) = input
        .base
        .as_ref()
        .filter(|b| b.get("enforcement/exceptions.toml").is_some())
    else {
        return Vec::new();
    };
    // The gate itself lies in crates/tools/ and changes together with its violations.
    let product = |p: &&String| {
        let gate = p.starts_with("crates/tools/") || p.ends_with("clippy.toml");
        !gate && PRODUCT_FOLDERS.iter().any(|f| p.starts_with(f))
    };
    let Some(first) = input.changed.iter().find(product) else {
        return Vec::new();
    };
    let setting = |p: &&String| {
        SETTING_FILES.contains(&p.as_str()) || SETTING_FOLDERS.iter().any(|f| p.starts_with(f))
    };
    let mut settings: Vec<&str> = input
        .changed
        .iter()
        .filter(setting)
        .map(String::as_str)
        .collect();
    if manifest_settings(base) != manifest_settings(&input.head) {
        settings.push("Cargo.toml");
    }
    settings
        .iter()
        .map(|file| {
            Finding::new(
                "P-5",
                file,
                0,
                format!("changes together with product code ({first})"),
            )
        })
        .collect()
}

/// Every entry of the root `clippy.toml` stands in the one of the pure crates.
fn clippy_files(tree: &Tree) -> Vec<Finding> {
    const PURE: &str = "crates/pure/clippy.toml";
    let read = |path| {
        tree.get(path)
            .and_then(|t| toml::from_str::<toml::Table>(t).ok())
    };
    let (Some(root), Some(pure)) = (read("clippy.toml"), read(PURE)) else {
        return vec![Finding::new(
            "R-7",
            PURE,
            0,
            "both clippy.toml files must exist and parse",
        )];
    };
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
    let nextest: Option<Nextest> = tree.get(NEXTEST).and_then(|t| toml::from_str(t).ok());
    let default = nextest
        .as_ref()
        .and_then(|n| n.profile.get("default")?.retries);
    let all_zero = nextest
        .iter()
        .flat_map(|n| n.profile.values())
        .all(|p| p.retries.unwrap_or(0) == 0);
    if default != Some(0) || !all_zero {
        found.push(Finding::new(
            "T-5",
            NEXTEST,
            0,
            "retries = 0 in every profile",
        ));
    }
    let (_, profile) = manifest_settings(tree);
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
    let mut found = alone(input);
    found.extend(clippy_files(&input.head));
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
