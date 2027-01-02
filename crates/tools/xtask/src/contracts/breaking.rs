//! C-5: within a major version a contract only grows by optional fields.

use std::collections::BTreeMap;

use super::schema::{Schema, schemas};
use crate::finding::Finding;
use crate::tree::Input;

fn shrunk(old: Option<u64>, new: Option<u64>) -> bool {
    old.zip(new).is_some_and(|(o, n)| n < o)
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
    if old.choices != new.choices {
        found.push("the values of the choice changed".to_owned());
    }
    let limits = [
        (old.max_length, new.max_length),
        (old.max_items, new.max_items),
        (old.max_properties, new.max_properties),
    ];
    if limits.into_iter().any(|(o, n)| shrunk(o, n)) {
        found.push("a maximum got smaller".to_owned());
    }
    found
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let Some(base) = &input.base else {
        return Vec::new();
    };
    let new: BTreeMap<String, Schema> = schemas(&input.head)
        .into_iter()
        .filter_map(|(_, path, s)| Some((path, s.ok()?)))
        .collect();
    let mut found = Vec::new();
    for (_, path, old) in schemas(base) {
        let (Ok(old), Some(now)) = (old, new.get(&path)) else {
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
