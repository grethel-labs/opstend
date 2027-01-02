//! C-5: within a released major version a contract only grows, by optional fields and by values that name a
//! capability.

use std::collections::BTreeMap;

use super::released::is_open;
use super::schema::{Schema, schemas};
use crate::finding::Finding;
use crate::tree::Input;

fn shrunk(old: Option<u64>, new: Option<u64>) -> bool {
    old.zip(new).is_some_and(|(o, n)| n < o)
}

/// A value may come, never go. A new one names the capability the other side announces.
fn choices(old: &Schema, new: &Schema) -> Vec<String> {
    let (before, after) = (old.values(), new.values());
    let mut found: Vec<String> = before
        .difference(&after)
        .map(|value| format!("the value `{value}` is removed"))
        .collect();
    if before.is_empty() && !after.is_empty() {
        found.push("the field became a choice".to_owned());
    } else {
        let unnamed = after.difference(&before);
        found.extend(
            unnamed
                .filter(|v| new.capabilities.get(**v).is_none_or(String::is_empty))
                .map(|v| format!("the new value `{v}` names no capability in `x-capability`")),
        );
    }
    let lost = old.capabilities.iter();
    found.extend(
        lost.filter(|(value, name)| new.capabilities.get(*value) != Some(*name))
            .map(|(value, _)| format!("the capability of `{value}` changed")),
    );
    found
}

fn compare(old: &Schema, new: &Schema) -> Vec<String> {
    let mut found = Vec::new();
    for name in old
        .properties
        .keys()
        .filter(|n| !new.properties.contains_key(*n))
    {
        found.push(format!("field `{name}` is removed"));
    }
    for name in new.required.difference(&old.required) {
        found.push(format!("field `{name}` is newly required"));
    }
    if old.kind != new.kind || old.reference != new.reference {
        found.push("the type changed".to_owned());
    }
    if old.constant != new.constant {
        found.push("the fixed value changed".to_owned());
    }
    found.extend(choices(old, new));
    let limits = [
        (old.max_length, new.max_length),
        (old.max_items, new.max_items),
        (old.max_properties, new.max_properties),
    ];
    if limits.into_iter().any(|(o, n)| shrunk(o, n)) {
        found.push("a maximum got smaller".to_owned());
    }
    if new.min_items > old.min_items {
        found.push("a list needs more entries".to_owned());
    }
    found
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let Some(base) = &input.base else {
        return Vec::new();
    };
    let new: BTreeMap<String, Result<Schema, String>> = schemas(&input.head)
        .into_iter()
        .map(|(_, path, schema)| (path, schema))
        .collect();
    let mut found = Vec::new();
    let fixed = schemas(base)
        .into_iter()
        .filter(|(_, path, _)| !is_open(base, path));
    for (_, path, old) in fixed {
        let (Ok(old), Some(Ok(now))) = (old, new.get(&path)) else {
            found.push(Finding::new(
                "C-5",
                &path,
                0,
                "the contract is removed or unreadable",
            ));
            continue;
        };
        let now: BTreeMap<String, &Schema> = now.all().into_iter().collect();
        for (at, before) in old.all() {
            let changes = now
                .get(&at)
                .map(|after| compare(before, after))
                .unwrap_or_default();
            found.extend(
                changes
                    .into_iter()
                    .map(|c| Finding::new("C-5", &path, 0, format!("`{at}`: {c}"))),
            );
        }
    }
    found
}
