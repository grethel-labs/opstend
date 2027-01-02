//! What a changed setting is: free to travel, an addition that travels with the files it names, or a rule.

use std::collections::BTreeMap;

use crate::tree::{Input, Tree};

const LAYERS: &str = "enforcement/layers.toml";
const EXCEPTIONS: &str = "enforcement/exceptions.toml";
const PROOFS: &str = "docs/architecture/enforcement.md";
const VIOLATION_LOCKS: &str = "enforcement/violations/";

pub(super) enum Change {
    Free,
    /// Only these files of the product may change beside it.
    Addition(Vec<String>),
    Rule,
    /// A table that cannot be read cannot be judged.
    Unreadable(String),
}

type Both = Option<(toml::Table, toml::Table)>;

/// The file before and after, if it is there in both.
fn both(base: &Tree, input: &Input, path: &str) -> Result<Both, toml::de::Error> {
    let (Some(old), Some(new)) = (base.get(path), input.head.get(path)) else {
        return Ok(None);
    };
    Ok(Some((toml::from_str(old)?, toml::from_str(new)?)))
}

/// The changed files below one of the folders `folders`.
fn below(input: &Input, folders: &[String]) -> Vec<String> {
    input
        .changed
        .iter()
        .filter(|p| folders.iter().any(|f| p.starts_with(f.as_str())))
        .cloned()
        .collect()
}

/// `crates/<folder>/<name>/` of a row.
fn home(name: &str, row: &toml::Value) -> Option<String> {
    let folder = row.get("folder")?.as_str()?;
    Some(if folder == "extensions" {
        format!("extensions/{name}/")
    } else {
        format!("crates/{folder}/{name}/")
    })
}

/// Whether the row only lost its `planned`.
fn built(was: &toml::Value, row: &toml::Value) -> bool {
    was.as_table().is_some_and(|table| {
        let mut written = table.clone();
        written.remove("planned").is_some() && row.as_table() == Some(&written)
    })
}

/// A new row, or the end of `planned`, travels with the files of that crate; a removed row with the deletion
/// of that crate.
fn layers(mut old: toml::Table, mut new: toml::Table, input: &Input) -> Option<Change> {
    let rows = |t: &mut toml::Table| match t.remove("crates") {
        Some(toml::Value::Table(rows)) => Some(rows),
        _ => None,
    };
    let (before, after) = (rows(&mut old)?, rows(&mut new)?);
    if old != new {
        return None;
    }
    let mut homes = Vec::new();
    for (name, row) in &after {
        match before.get(name) {
            Some(was) if was == row => {}
            Some(was) if !built(was, row) => return None,
            Some(_) | None => homes.push(home(name, row)?),
        }
    }
    for (name, was) in before.iter().filter(|(name, _)| !after.contains_key(*name)) {
        let gone = home(name, was)?;
        if input.head.below(&gone).next().is_some() {
            return None;
        }
        homes.push(gone);
    }
    // Each row that changes has files of its crate in the change.
    let touched = |home: &String| input.changed.iter().any(|p| p.starts_with(home.as_str()));
    (!homes.is_empty() && homes.iter().all(touched)).then(|| Change::Addition(below(input, &homes)))
}

type Entries = BTreeMap<(String, String), toml::Table>;

fn entries(list: &toml::Table, kind: &str) -> Option<Entries> {
    let listed = list.get(kind).and_then(toml::Value::as_array);
    listed
        .into_iter()
        .flatten()
        .map(|value| {
            let entry = value.as_table()?.clone();
            let text = |name: &str| Some(entry.get(name)?.as_str()?.to_owned());
            Some(((text("file")?, text("exception")?), entry))
        })
        .collect()
}

/// The files of the places that are new or grew; `None` for any change that is not a place or a removal.
fn grown_places(old: &toml::Table, new: &toml::Table) -> Option<Vec<String>> {
    if old.get("deny") != new.get("deny") {
        return None;
    }
    let mut files = Vec::new();
    for kind in ["place", "debt"] {
        let before = entries(old, kind)?;
        for (key, entry) in entries(new, kind)? {
            let count = |e: &toml::Table| e.get("count").and_then(toml::Value::as_integer);
            let was = before.get(&key);
            let grew = was.is_none_or(|was| count(&entry) > count(was));
            if grew && kind == "debt" {
                return None;
            }
            if grew {
                files.push(key.0);
            } else if let Some(was) = was {
                let mut same = was.clone();
                same.insert("count".to_owned(), toml::Value::Integer(count(&entry)?));
                if same != entry {
                    return None;
                }
            }
        }
    }
    Some(files)
}

/// Whether the only change of `path` is lines that include the file `named`.
fn includes(base: &Tree, input: &Input, path: &str, named: &str) -> bool {
    let Some((folder, file)) = named.rsplit_once('/') else {
        return false;
    };
    let Some((stem, suffix)) = file.split_once('.') else {
        return false;
    };
    let parent = [
        format!("{folder}/lib.rs"),
        format!("{folder}/main.rs"),
        format!("{folder}.rs"),
    ];
    let include = |line: &str| {
        let line = line.trim();
        if suffix == "rs" {
            let word = line
                .strip_prefix("pub(crate) ")
                .or(line.strip_prefix("pub "));
            word.unwrap_or(line) == format!("mod {stem};")
        } else {
            line.starts_with("import ") && line.contains(&format!("/{stem}\""))
        }
    };
    if suffix == "rs" && !parent.contains(&path.to_owned()) {
        return false;
    }
    let (Some(old), Some(new)) = (base.get(path), input.head.get(path)) else {
        return false;
    };
    let mut left = old.lines().peekable();
    let only_includes = new
        .lines()
        .all(|line| left.next_if_eq(&line).is_some() || include(line));
    only_includes && left.next().is_none()
}

/// A new place travels with the file it names, the line that includes it and manifests.
fn places(old: &toml::Table, new: &toml::Table, base: &Tree, input: &Input) -> Option<Change> {
    let files = grown_places(old, new)?;
    if files.is_empty() {
        return Some(Change::Free);
    }
    let follows = input.changed.iter().filter(|path| {
        path.ends_with("/Cargo.toml")
            || files.contains(path)
            || files.iter().any(|named| includes(base, input, path, named))
    });
    Some(Change::Addition(follows.cloned().collect()))
}

/// Whether only the last column of the tables differs.
fn proofs(base: &Tree, input: &Input) -> Option<Change> {
    let stripped = |text: &str| -> Vec<String> {
        let line = |line: &str| match line.strip_prefix('|') {
            Some(row) => {
                let row = row.trim_end().trim_end_matches('|');
                row.rsplit_once('|')
                    .map_or(row, |(cells, _)| cells)
                    .to_owned()
            }
            None => line.to_owned(),
        };
        text.lines().map(line).collect()
    };
    let same = stripped(base.get(PROOFS)?) == stripped(input.head.get(PROOFS)?);
    same.then_some(Change::Free)
}

pub(super) fn judge(base: &Tree, input: &Input, path: &str) -> Change {
    let judged = match path {
        LAYERS | EXCEPTIONS => match both(base, input, path) {
            Ok(Some((old, new))) if path == LAYERS => layers(old, new, input),
            Ok(Some((old, new))) => places(&old, &new, base, input),
            Ok(None) => None,
            Err(error) => return Change::Unreadable(error.to_string()),
        },
        PROOFS => proofs(base, input),
        _ => (path.starts_with(VIOLATION_LOCKS) && path.ends_with("/Cargo.lock"))
            .then_some(Change::Free),
    };
    judged.unwrap_or(Change::Rule)
}
