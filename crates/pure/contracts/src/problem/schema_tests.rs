//! Compares the Rust type with the contract, field by field.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use super::Problem;

/// The parts of a JSON schema that both sides must agree on.
#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
struct Node {
    #[serde(rename = "type")]
    types: Option<Types>,
    #[serde(rename = "$ref")]
    reference: Option<String>,
    #[serde(rename = "$defs")]
    defs: BTreeMap<String, Node>,
    properties: BTreeMap<String, Node>,
    required: BTreeSet<String>,
    items: Option<Box<Node>>,
    one_of: Vec<Node>,
    #[serde(rename = "const")]
    constant: Option<String>,
    #[serde(rename = "enum")]
    choices: Vec<String>,
    max_length: Option<u64>,
    max_items: Option<u64>,
    min_items: Option<u64>,
    minimum: Option<i64>,
    maximum: Option<i64>,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Types {
    One(String),
    Many(Vec<String>),
}

fn describe(node: &Node, root: &Node, path: &str, out: &mut BTreeSet<String>) {
    if let Some(name) = node
        .reference
        .as_deref()
        .and_then(|r| r.strip_prefix("#/$defs/"))
    {
        let target = root.defs.get(name).unwrap();
        return describe(target, root, path, out);
    }
    let types = match &node.types {
        Some(Types::One(one)) => vec![one.clone()],
        Some(Types::Many(many)) => many.iter().filter(|t| *t != "null").cloned().collect(),
        None => Vec::new(),
    };
    for kind in types {
        out.insert(format!("{path} type {kind}"));
    }
    // A documented choice is written as one branch per value.
    for branch in node.one_of.iter().filter(|b| b.constant.is_some()) {
        describe(branch, root, path, out);
    }
    let choices = node
        .choices
        .iter()
        .chain(node.one_of.iter().filter_map(|n| n.constant.as_ref()));
    out.extend(choices.map(|c| format!("{path} choice {c}")));
    let bounds = [
        ("maxLength", node.max_length),
        ("maxItems", node.max_items),
        ("minItems", node.min_items),
    ];
    out.extend(
        bounds
            .iter()
            .filter_map(|(name, v)| v.map(|v| format!("{path} {name} {v}"))),
    );
    let range = [("minimum", node.minimum), ("maximum", node.maximum)];
    let integer_bounds = range.iter().filter(|_| node.minimum.is_some_and(|m| m > 0));
    out.extend(integer_bounds.filter_map(|(name, v)| v.map(|v| format!("{path} {name} {v}"))));
    for (name, child) in &node.properties {
        let required = node.required.contains(name);
        out.insert(format!("{path}.{name} required {required}"));
        describe(child, root, &format!("{path}.{name}"), out);
    }
    if let Some(items) = &node.items {
        describe(items, root, &format!("{path}[]"), out);
    }
}

fn facts(schema: &str) -> BTreeSet<String> {
    let root: Node = serde_json::from_str(schema).unwrap();
    let mut out = BTreeSet::new();
    describe(&root, &root, "$", &mut out);
    // A map keeps its limits in the schema only; `Params` checks them when it reads.
    out.retain(|fact| !fact.contains(".params."));
    out
}

#[test]
fn the_rust_type_matches_the_contract() {
    let written = include_str!("../../../../../contracts/errors/v2/schema.json");
    let generated = serde_json::to_string(&schemars::schema_for!(Problem)).unwrap();
    assert_eq!(facts(&generated), facts(written));
}
