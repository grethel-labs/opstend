//! C-7 good and bad examples against the Rust types, C-3 unknown fields, no example is lost.

use std::collections::BTreeMap;

use opstend_contracts::failure::Failure;
use serde::{Deserialize, Serialize};

use super::schema::schemas;
use crate::finding::Finding;
use crate::tree::{Input, Tree};

/// Any JSON value, to compare an example with what the type writes back.
#[derive(PartialEq, Deserialize)]
#[serde(untagged)]
enum Json {
    Null,
    Bool(bool),
    Number(serde_json::Number),
    Text(String),
    List(Vec<Json>),
    Object(BTreeMap<String, Json>),
}

/// Reads an example with the Rust type and writes it back.
type Echo = fn(&str) -> Result<String, serde_json::Error>;

fn echo<T: for<'de> Deserialize<'de> + Serialize>(text: &str) -> Result<String, serde_json::Error> {
    serde_json::to_string(&serde_json::from_str::<T>(text)?)
}

/// The Rust type of each contract.
const TYPES: [(&str, Echo); 1] = [("errors/v2", echo::<Failure>)];

fn same(left: &str, right: &str) -> bool {
    let parse = |t| serde_json::from_str::<Json>(t).ok();
    parse(left).is_some_and(|l| Some(l) == parse(right))
}

fn examples<'a>(tree: &'a Tree, folder: &'a str) -> Vec<(&'a str, &'a str)> {
    tree.below(folder)
        .filter(|(path, _)| path.ends_with(".json"))
        .collect()
}

fn one(tree: &Tree, name: &str, schema: &str, read: Echo) -> Vec<Finding> {
    let mut found = Vec::new();
    let (good_folder, bad_folder) = (
        format!("contracts/{name}/good/"),
        format!("contracts/{name}/bad/"),
    );
    let (good, bad) = (examples(tree, &good_folder), examples(tree, &bad_folder));
    if good.is_empty() || bad.is_empty() {
        found.push(Finding::new(
            "C-7",
            schema,
            0,
            "needs good/ and bad/ examples",
        ));
    }
    if !bad
        .iter()
        .any(|(path, _)| path.contains("/bad/unknown_field"))
    {
        found.push(Finding::new(
            "C-3",
            schema,
            0,
            "needs a bad example named unknown_field*.json",
        ));
    }
    for (path, text) in good {
        match read(text) {
            Ok(written) if same(text, &written) => {}
            Ok(_) => found.push(Finding::new("C-7", path, 0, "comes back changed")),
            Err(error) => found.push(Finding::new("C-7", path, 0, format!("refused: {error}"))),
        }
    }
    let accepted = bad.into_iter().filter(|(_, text)| read(text).is_ok());
    found.extend(
        accepted.map(|(path, _)| Finding::new("C-7", path, 0, "a bad example is accepted")),
    );
    found
}

/// A merged example stays as it is.
fn lost(input: &Input) -> Vec<Finding> {
    let Some(base) = &input.base else {
        return Vec::new();
    };
    let old = base
        .below("contracts/")
        .filter(|(p, _)| p.contains("/good/") || p.contains("/bad/"));
    old.filter(|(path, text)| {
        !input
            .head
            .get(path)
            .is_some_and(|new| same(text, new) || new == *text)
    })
    .map(|(path, _)| Finding::new("C-7", path, 0, "a merged example was removed or changed"))
    .collect()
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = lost(input);
    for (name, path, _) in schemas(&input.head) {
        match TYPES.iter().find(|(known, _)| *known == name) {
            Some((_, read)) => found.extend(one(&input.head, &name, &path, *read)),
            None => found.push(Finding::new(
                "C-7",
                &path,
                0,
                "no Rust type is registered for this contract",
            )),
        }
    }
    found
}
