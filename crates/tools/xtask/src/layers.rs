//! `xtask layers`: the folder of a crate is its layer (R-6, R-7), crates inherit the lints (R-1), and some
//! external crates belong to one place (R-25, S-1). The tables are `enforcement/layers.toml`.

mod manifest;

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use self::manifest::{Member, members};
use crate::finding::Finding;
use crate::tree::{Input, Tree};

const TABLE: &str = "enforcement/layers.toml";
const CRYPTO: &str = "opstend-crypto";

/// Patterns are `folder/name` or `folder/*`.
#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Table {
    /// What a pure crate may depend on, beside other crates of this repository.
    pure_may_use: Vec<String>,
    /// For each folder, the crates of this repository that its crates may depend on.
    folders: BTreeMap<String, Vec<String>>,
    /// External crates that only the listed crates may depend on.
    external: BTreeMap<String, Vec<String>>,
    crates: BTreeMap<String, Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    folder: String,
    /// A narrower list than the folder's, by name. `contracts` is always allowed.
    may: Option<Vec<String>>,
    /// Patterns this crate may depend on beside those of its folder.
    #[serde(default)]
    also: Vec<String>,
    /// Not written yet.
    #[serde(default)]
    planned: bool,
}

fn matches(patterns: &[String], folder: &str, name: &str) -> bool {
    patterns
        .iter()
        .filter_map(|p| p.split_once('/'))
        .any(|(f, n)| f == folder && (n == "*" || n == name))
}

impl Table {
    /// Why `from` may not depend on the crate `to` of this repository.
    fn forbidden(&self, from: &Member, to: &str, entry: &Entry) -> Option<String> {
        let also = self.crates.get(&from.short).map(|e| e.also.as_slice());
        let folder_allows = self
            .folders
            .get(&from.folder)
            .into_iter()
            .map(Vec::as_slice)
            .chain(also)
            .any(|p| matches(p, &entry.folder, to));
        if !folder_allows {
            return Some(format!(
                "`{}` may not depend on `{}/{to}`",
                from.folder, entry.folder
            ));
        }
        let narrow = self.crates.get(&from.short).and_then(|e| e.may.as_ref());
        let listed = narrow.is_none_or(|may| to == "contracts" || may.iter().any(|m| m == to));
        (!listed).then(|| format!("the table does not let `{}` depend on `{to}`", from.short))
    }

    fn dependencies(&self, member: &Member) -> Vec<Finding> {
        let mut found = Vec::new();
        let mut add = |rule, text: String| found.push(Finding::new(rule, &member.path, 0, text));
        for name in &member.dependencies {
            let own = name
                .strip_prefix("opstend-")
                .and_then(|s| Some((s, self.crates.get(s)?)));
            if let Some((short, entry)) = own {
                if let Some(reason) = self.forbidden(member, short, entry) {
                    add("R-6", reason);
                }
                continue;
            }
            if member.folder == "pure" && !self.pure_may_use.contains(name) {
                add("R-7", format!("a pure crate may not depend on `{name}`"));
            }
            let users = self.external.get(name);
            if users.is_some_and(|u| !matches(u, &member.folder, &member.short)) {
                let rule = if name.starts_with("aws-lc") {
                    "R-25"
                } else {
                    "R-6"
                };
                let only = users.map(|u| u.join(", ")).unwrap_or_default();
                add(rule, format!("only {only} may depend on `{name}`"));
            }
        }
        found
    }

    /// The table and the crates that exist say the same.
    fn equals(&self, members: &[Member]) -> Vec<Finding> {
        let mut found = Vec::new();
        for (short, entry) in &self.crates {
            let exists = members.iter().any(|m| &m.short == short);
            let text = match (entry.planned, exists) {
                (true, true) => format!("`{short}` exists, remove `planned`"),
                (false, false) => {
                    format!("`{short}` is not a member; mark it `planned` or remove it")
                }
                (true, false) | (false, true) => continue,
            };
            found.push(Finding::new("R-6", TABLE, 0, text));
        }
        found
    }
}

/// A root part never reaches TLS or a network client, also not through another crate.
fn root_reaches_http(member: &Member, members: &[Member]) -> Option<Finding> {
    if member.folder != "agent" || !member.short.starts_with("root-") {
        return None;
    }
    let mut seen = BTreeSet::new();
    let mut open: Vec<&str> = member.dependencies.iter().map(String::as_str).collect();
    while let Some(name) = open.pop() {
        if seen.insert(name) {
            let next = members
                .iter()
                .find(|m| m.name == name)
                .into_iter()
                .flat_map(|m| &m.dependencies);
            open.extend(next.map(String::as_str));
        }
    }
    let banned = ["opstend-http", "rustls", "axum"]
        .into_iter()
        .find(|b| seen.contains(b));
    banned.map(|b| Finding::new("R-6", &member.path, 0, format!("a root part reaches `{b}`")))
}

/// The crate inherits the workspace lints. `crypto` has its own copy, which differs in `unsafe_code` alone.
fn lints(root: &Tree, member: &Member) -> Option<Finding> {
    let own = member.manifest.get("lints");
    if member.name != CRYPTO {
        let inherited = own.and_then(|l| l.get("workspace")?.as_bool()) == Some(true);
        let text = "say `[lints] workspace = true`";
        return (!inherited).then(|| Finding::new("R-1", &member.path, 0, text));
    }
    let manifest: toml::Table = match toml::from_str(root.get("Cargo.toml").unwrap_or_default()) {
        Ok(manifest) => manifest,
        Err(error) => return Some(Finding::new("R-1", "Cargo.toml", 0, error.to_string())),
    };
    let shared = manifest.get("workspace").and_then(|w| w.get("lints"));
    let mut expected = shared.and_then(toml::Value::as_table).cloned();
    let mut actual = own.and_then(toml::Value::as_table).cloned();
    for table in [&mut expected, &mut actual].into_iter().flatten() {
        if let Some(rust) = table.get_mut("rust").and_then(toml::Value::as_table_mut) {
            rust.remove("unsafe_code");
        }
    }
    let text = "the lints of crypto are a full copy of the workspace lints";
    (actual != expected).then(|| Finding::new("R-1", &member.path, 0, text))
}

/// D-2: the shared types and the ports lie in the pure crates, which are documented.
fn documented(tree: &Tree, member: &Member) -> Option<Finding> {
    let path = member.path.replace("Cargo.toml", "src/lib.rs");
    let says = tree
        .get(&path)
        .is_some_and(|t| t.lines().any(|l| l.trim() == "#![deny(missing_docs)]"));
    (member.folder == "pure" && !says)
        .then(|| Finding::new("D-2", &path, 0, "say `#![deny(missing_docs)]`"))
}

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let table: Table = match toml::from_str(input.head.get(TABLE).unwrap_or_default()) {
        Ok(table) => table,
        Err(error) => return vec![Finding::new("R-6", TABLE, 0, error.to_string())],
    };
    let members = match members(&input.head) {
        Ok(members) => members,
        Err(finding) => return vec![finding],
    };
    let mut found = table.equals(&members);
    for member in &members {
        found.extend(lints(&input.head, member));
        let entry = table
            .crates
            .get(&member.short)
            .filter(|e| e.folder == member.folder);
        if entry.is_none() || member.name != format!("opstend-{}", member.short) {
            let text = format!(
                "`{}` in `{}` is not in the table",
                member.name, member.folder
            );
            found.push(Finding::new("R-6", &member.path, 0, text));
            continue;
        }
        found.extend(table.dependencies(member));
        found.extend(root_reaches_http(member, &members));
        found.extend(documented(&input.head, member));
    }
    found
}

#[cfg(test)]
mod tests {
    use super::check;
    use crate::tree::of;

    const TABLE: &str = "pure_may_use = []\nexternal = {}\n[folders]\nbase = [\"base/*\"]\n\
        [crates.files]\nfolder = \"base\"\n[crates.api]\nfolder = \"edge\"\nplanned = true\n";

    fn found(dependency: &str) -> Vec<String> {
        let root = "[workspace]\nmembers = [\"crates/base/files\"]\n";
        let manifest = format!(
            "[package]\nname = \"opstend-files\"\n[lints]\nworkspace = true\n[dependencies]\n{dependency}"
        );
        let files = [
            ("Cargo.toml", root),
            ("enforcement/layers.toml", TABLE),
            ("crates/base/files/Cargo.toml", manifest.as_str()),
        ];
        check(&of(&files)).into_iter().map(|f| f.text).collect()
    }

    #[test]
    fn a_dependency_up_the_layers_is_reported_also_when_renamed() {
        assert_eq!(found(""), Vec::<String>::new());
        let text = "`base` may not depend on `edge/api`";
        assert_eq!(found("opstend-api = \"1\"\n"), [text]);
        assert_eq!(
            found("web = { package = \"opstend-api\", version = \"1\" }\n"),
            [text]
        );
    }

    #[test]
    fn test_dependencies_do_not_count() {
        assert_eq!(
            found("[dev-dependencies]\nopstend-api = \"1\"\n"),
            Vec::<String>::new()
        );
    }
}
