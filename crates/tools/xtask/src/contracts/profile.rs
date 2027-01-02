//! C-2 the small profile, C-4 names and units.

use super::schema::{Additional, Schema, schemas};
use crate::finding::Finding;
use crate::tree::Input;

const DIALECT: &str = "https://json-schema.org/draft/2020-12/schema";
/// Words of a name that mean a duration or a size.
const MEASURES: [&str; 11] = [
    "timeout", "duration", "grace", "interval", "delay", "age", "ttl", "size", "period", "wait",
    "lifetime",
];
const UNITS: [&str; 5] = ["ms", "s", "bytes", "seconds", "days"];

fn open_object(node: &Schema) -> Option<&'static str> {
    let object = node.kind.as_deref() == Some("object") || !node.properties.is_empty();
    match (&node.additional_properties, object) {
        (_, false) | (Some(Additional::Allowed(false)), true) => None,
        (Some(Additional::Typed(_)), true) if node.properties.is_empty() => {
            let bounded = node.max_properties.is_some()
                && node
                    .property_names
                    .as_ref()
                    .is_some_and(|n| n.max_length.is_some() && n.pattern.is_some());
            (!bounded)
                .then_some("a map has maxProperties, and propertyNames with maxLength and pattern")
        }
        (Some(Additional::Typed(_) | Additional::Allowed(true)) | None, true) => {
            Some("an object is closed: additionalProperties false")
        }
    }
}

fn unbounded(node: &Schema) -> Option<&'static str> {
    let fixed = node.choices.is_some() || node.constant.is_some();
    match node.kind.as_deref() {
        Some("string") if !fixed && node.max_length.is_none() => Some("a string has a maxLength"),
        Some("string") if node.format.is_some() && node.pattern.is_none() => {
            Some("format is an annotation; add a pattern")
        }
        Some("array") if node.max_items.is_none() || node.items.is_none() => {
            Some("a list has items and maxItems")
        }
        None if !fixed
            && node.reference.is_none()
            && node.one_of.is_empty()
            && node.properties.is_empty() =>
        {
            Some("no type")
        }
        Some(_) | None => None,
    }
}

fn other_rules(node: &Schema) -> Vec<&'static str> {
    let mut found = Vec::new();
    if !node.other.is_empty() {
        found.push("a keyword outside the profile");
    }
    if node
        .reference
        .as_ref()
        .is_some_and(|r| !r.starts_with("#/"))
    {
        found.push("no reference outside the file");
    }
    let tagged = |branch: &Schema| {
        branch
            .properties
            .get("kind")
            .is_some_and(|k| k.constant.is_some())
    };
    if !node.one_of.iter().all(tagged) {
        found.push("a choice has the field `kind`");
    }
    let values = node.values();
    if !node
        .capabilities
        .keys()
        .all(|v| values.contains(v.as_str()))
    {
        found.push("x-capability names a value that is not a choice");
    }
    if node.properties.values().any(|p| p.description.is_none()) {
        found.push("every field has a description");
    }
    found
}

fn snake(name: &str) -> bool {
    name.starts_with(|c: char| c.is_ascii_lowercase())
        && name
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn name_rules(name: &str, field: &Schema) -> Option<&'static str> {
    if !snake(name) {
        return Some("a field is snake_case");
    }
    let words: Vec<&str> = name.split('_').collect();
    let number = matches!(field.kind.as_deref(), Some("integer" | "number"));
    let measured = words.iter().any(|w| MEASURES.contains(w));
    if number && measured && !words.last().is_some_and(|u| UNITS.contains(u)) {
        return Some("a duration or size names its unit");
    }
    (name.ends_with("_at") && field.pattern.is_none())
        .then_some("a time is RFC 3339 in UTC, with a pattern")
}

fn one(path: &str, schema: &Schema) -> Vec<Finding> {
    let mut found = Vec::new();
    if schema.dialect.as_deref() != Some(DIALECT)
        || schema.title.is_none()
        || schema.description.is_none()
    {
        found.push(Finding::new(
            "C-2",
            path,
            0,
            "`$`: $schema 2020-12, title and description",
        ));
    }
    for (at, node) in schema.all() {
        let problems = open_object(node)
            .into_iter()
            .chain(unbounded(node))
            .chain(other_rules(node));
        found.extend(problems.map(|p| Finding::new("C-2", path, 0, format!("`{at}`: {p}"))));
        let names = node
            .properties
            .iter()
            .filter_map(|(name, field)| Some((name, name_rules(name, field)?)));
        found.extend(
            names.map(|(name, p)| Finding::new("C-4", path, 0, format!("`{at}.{name}`: {p}"))),
        );
    }
    found
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = Vec::new();
    for (_, path, schema) in schemas(&input.head) {
        match schema {
            Ok(schema) => found.extend(one(&path, &schema)),
            Err(error) => found.push(Finding::new("C-2", &path, 0, error)),
        }
    }
    found
}
