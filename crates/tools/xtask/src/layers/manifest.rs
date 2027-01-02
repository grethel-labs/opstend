//! The members of the workspace and what their manifests depend on.

use crate::finding::Finding;
use crate::tree::Tree;

pub(super) struct Member {
    /// Of the manifest.
    pub(super) path: String,
    /// The package name.
    pub(super) name: String,
    /// `pure`, `base`, ... or `extensions`; empty outside the known places.
    pub(super) folder: String,
    /// The name of the folder of the crate.
    pub(super) short: String,
    pub(super) manifest: toml::Table,
    /// Package names, without those of the tests.
    pub(super) dependencies: Vec<String>,
}

/// `crates/<folder>/<name>` or `extensions/<name>`.
fn place(member: &str) -> (String, String) {
    let parts: Vec<&str> = member.split('/').collect();
    match parts.as_slice() {
        ["crates", folder, name] => ((*folder).to_owned(), (*name).to_owned()),
        ["extensions", name] => ("extensions".to_owned(), (*name).to_owned()),
        _ => (String::new(), member.to_owned()),
    }
}

fn dependencies(manifest: &toml::Table, workspace: &toml::Table) -> Vec<String> {
    let targets = manifest.get("target").and_then(toml::Value::as_table);
    let tables = std::iter::once(manifest).chain(
        targets
            .into_iter()
            .flat_map(|t| t.values().filter_map(toml::Value::as_table)),
    );
    let sections = tables.flat_map(|t| ["dependencies", "build-dependencies"].map(|s| t.get(s)));
    let entries = sections
        .flatten()
        .filter_map(toml::Value::as_table)
        .flatten();
    let renamed = |key: &str, value: &toml::Value| {
        let inherited = value.get("workspace").and_then(|_| workspace.get(key));
        let package = inherited
            .unwrap_or(value)
            .get("package")
            .and_then(toml::Value::as_str);
        package.unwrap_or(key).to_owned()
    };
    entries.map(|(key, value)| renamed(key, value)).collect()
}

pub(super) fn members(tree: &Tree) -> Result<Vec<Member>, Finding> {
    let read = |path: &str| {
        let text = tree
            .get(path)
            .ok_or_else(|| Finding::new("R-6", path, 0, "missing"))?;
        toml::from_str::<toml::Table>(text).map_err(|e| Finding::new("R-6", path, 0, e.to_string()))
    };
    let root = read("Cargo.toml")?;
    let workspace = root
        .get("workspace")
        .and_then(toml::Value::as_table)
        .cloned()
        .unwrap_or_default();
    let shared = workspace
        .get("dependencies")
        .and_then(toml::Value::as_table)
        .cloned()
        .unwrap_or_default();
    let listed = workspace.get("members").and_then(toml::Value::as_array);
    let folders = listed.into_iter().flatten().filter_map(toml::Value::as_str);
    folders
        .map(|member| {
            let path = format!("{member}/Cargo.toml");
            let manifest = read(&path)?;
            let name = manifest
                .get("package")
                .and_then(|p| p.get("name")?.as_str());
            let name = name
                .ok_or_else(|| Finding::new("R-6", &path, 0, "no package name"))?
                .to_owned();
            let (folder, short) = place(member);
            let dependencies = dependencies(&manifest, &shared);
            Ok(Member {
                path,
                name,
                folder,
                short,
                manifest,
                dependencies,
            })
        })
        .collect()
}
