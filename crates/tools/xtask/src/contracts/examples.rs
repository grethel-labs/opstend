//! C-7 good and bad examples against the Rust types, no example is lost. C-3: wherever an object of a good
//! example gains a field, the strict type refuses it and the reading type keeps it.

use std::collections::BTreeMap;

use opstend_contracts::problem::{Problem, ReadProblem};
use serde::{Deserialize, Serialize};

use super::released::is_open;
use super::schema::schemas;
use crate::finding::Finding;
use crate::tree::{Input, Tree};

/// Any JSON value, to compare an example with what the type writes back.
#[derive(Clone, PartialEq, Deserialize, Serialize)]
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

/// The two types of a contract: the sender's and the one that reads a newer version.
struct Types {
    contract: &'static str,
    strict: Echo,
    reading: Echo,
}

const TYPES: [Types; 1] = [Types {
    contract: "errors/v2",
    strict: echo::<Problem>,
    reading: echo::<ReadProblem>,
}];

/// A map of free names, which takes any field.
const MAP: &str = "params";

/// Copies of `value`, each with one more field in one of its objects.
fn grown(value: &Json) -> Vec<Json> {
    match value {
        Json::Object(fields) => {
            let mut here = fields.clone();
            here.insert("added_later".to_owned(), Json::Bool(true));
            let mut copies = vec![Json::Object(here)];
            for (name, child) in fields.iter().filter(|(name, _)| *name != MAP) {
                copies.extend(grown(child).into_iter().map(|changed| {
                    let mut all = fields.clone();
                    all.insert(name.clone(), changed);
                    Json::Object(all)
                }));
            }
            copies
        }
        Json::List(entries) => entries
            .iter()
            .enumerate()
            .flat_map(|(at, child)| {
                grown(child).into_iter().map(move |changed| {
                    let mut all = entries.clone();
                    if let Some(entry) = all.get_mut(at) {
                        *entry = changed;
                    }
                    Json::List(all)
                })
            })
            .collect(),
        Json::Null | Json::Bool(_) | Json::Number(_) | Json::Text(_) => Vec::new(),
    }
}

/// What the two types do with a field of a newer version.
fn newer(path: &str, text: &str, types: &Types) -> Vec<Finding> {
    let copies = serde_json::from_str::<Json>(text).and_then(|example| {
        grown(&example)
            .iter()
            .map(serde_json::to_string)
            .collect::<Result<Vec<_>, _>>()
    });
    let copies = match copies {
        Ok(copies) => copies,
        Err(error) => return vec![Finding::new("C-3", path, 0, error.to_string())],
    };
    let mut found = Vec::new();
    if copies.iter().any(|copy| (types.strict)(copy).is_ok()) {
        let problem = "the strict type accepts an added field";
        found.push(Finding::new("C-3", path, 0, problem));
    }
    let kept = |copy: &String| matches!((types.reading)(copy), Ok(written) if same(copy, &written));
    if !copies.iter().all(kept) {
        let problem = "the reading type does not keep an added field";
        found.push(Finding::new("C-3", path, 0, problem));
    }
    found
}

fn same(left: &str, right: &str) -> bool {
    match (
        serde_json::from_str::<Json>(left),
        serde_json::from_str::<Json>(right),
    ) {
        (Ok(left), Ok(right)) => left == right,
        (Ok(_) | Err(..), Ok(_) | Err(..)) => false,
    }
}

fn examples<'a>(tree: &'a Tree, folder: &'a str) -> Vec<(&'a str, &'a str)> {
    tree.below(folder)
        .filter(|(path, _)| path.ends_with(".json"))
        .collect()
}

fn one(tree: &Tree, name: &str, schema: &str, types: &Types) -> Vec<Finding> {
    let read = types.strict;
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
            Ok(written) if same(text, &written) => found.extend(newer(path, text, types)),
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

/// A merged example of a released version stays as it is.
fn lost(input: &Input) -> Vec<Finding> {
    let Some(base) = &input.base else {
        return Vec::new();
    };
    let old = base
        .below("contracts/")
        .filter(|(p, _)| p.contains("/good/") || p.contains("/bad/"))
        .filter(|(p, _)| !is_open(base, p));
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
        match TYPES.iter().find(|types| types.contract == name) {
            Some(types) => found.extend(one(&input.head, &name, &path, types)),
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

#[cfg(test)]
mod tests {
    use opstend_contracts::problem::Problem;

    use super::{Types, echo, newer};

    #[test]
    fn a_reading_type_that_drops_or_refuses_a_field_is_reported() {
        let strict_twice = Types {
            contract: "x",
            strict: echo::<Problem>,
            reading: echo::<Problem>,
        };
        let text = include_str!("../../../../../contracts/errors/v2/good/complete.json");
        let rules: Vec<&str> = newer("a.json", text, &strict_twice)
            .into_iter()
            .map(|f| f.rule)
            .collect();
        assert_eq!(rules, ["C-3"]);
    }
}
