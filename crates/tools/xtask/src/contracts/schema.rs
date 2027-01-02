//! The part of JSON Schema that contracts may use.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde::de::IgnoredAny;

use crate::tree::Tree;

#[derive(Default, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub(crate) struct Schema {
    #[serde(rename = "$schema")]
    pub(crate) dialect: Option<String>,
    pub(crate) title: Option<String>,
    pub(crate) description: Option<String>,
    #[serde(rename = "type")]
    pub(crate) kind: Option<String>,
    pub(crate) properties: BTreeMap<String, Schema>,
    pub(crate) required: BTreeSet<String>,
    pub(crate) additional_properties: Option<Additional>,
    pub(crate) property_names: Option<Box<Schema>>,
    pub(crate) items: Option<Box<Schema>>,
    pub(crate) one_of: Vec<Schema>,
    #[serde(rename = "$ref")]
    pub(crate) reference: Option<String>,
    #[serde(rename = "$defs")]
    pub(crate) defs: BTreeMap<String, Schema>,
    #[serde(rename = "enum")]
    pub(crate) choices: Option<Vec<String>>,
    #[serde(rename = "const")]
    pub(crate) constant: Option<String>,
    /// For values added after the first release of the major version: the capability that names each (C-5).
    #[serde(rename = "x-capability")]
    pub(crate) capabilities: BTreeMap<String, String>,
    pub(crate) pattern: Option<String>,
    pub(crate) format: Option<String>,
    pub(crate) max_length: Option<u64>,
    pub(crate) min_items: Option<u64>,
    pub(crate) max_items: Option<u64>,
    pub(crate) max_properties: Option<u64>,
    pub(crate) minimum: Option<i64>,
    pub(crate) maximum: Option<i64>,
    /// Keywords outside the profile.
    #[serde(flatten)]
    pub(crate) other: BTreeMap<String, IgnoredAny>,
}

#[derive(Deserialize)]
#[serde(untagged)]
pub(crate) enum Additional {
    Allowed(bool),
    Typed(Box<Schema>),
}

impl Schema {
    /// This schema and every one inside it, with a path such as `$.undone[]`.
    pub(crate) fn walk<'a>(&'a self, path: &str, out: &mut Vec<(String, &'a Self)>) {
        out.push((path.to_owned(), self));
        for (name, child) in &self.properties {
            child.walk(&format!("{path}.{name}"), out);
        }
        for (name, child) in &self.defs {
            child.walk(&format!("{path}.$defs.{name}"), out);
        }
        for (index, child) in self.one_of.iter().enumerate() {
            // A branch is named by its `kind`, so that a new one does not move the others.
            let name = child
                .branch()
                .map_or_else(|| index.to_string(), str::to_owned);
            child.walk(&format!("{path}.{name}"), out);
        }
        if let Some(items) = &self.items {
            items.walk(&format!("{path}[]"), out);
        }
        if let Some(Additional::Typed(values)) = &self.additional_properties {
            values.walk(&format!("{path}{{}}"), out);
        }
    }

    /// The `kind` of a branch of `oneOf`.
    fn branch(&self) -> Option<&str> {
        self.properties.get("kind")?.constant.as_deref()
    }

    /// The values of a choice: those of `enum`, or the `kind` of each branch of `oneOf`.
    pub(crate) fn values(&self) -> BTreeSet<&str> {
        let listed = self.choices.iter().flatten().map(String::as_str);
        listed
            .chain(self.one_of.iter().filter_map(Self::branch))
            .collect()
    }

    pub(crate) fn all(&self) -> Vec<(String, &Self)> {
        let mut out = Vec::new();
        self.walk("$", &mut out);
        out
    }
}

/// The schemas of a tree: `contracts/<name>/schema.json`, with their names.
pub(crate) fn schemas(tree: &Tree) -> Vec<(String, String, Result<Schema, String>)> {
    let files = tree.below("contracts/").filter_map(|(path, text)| {
        let name = path
            .strip_prefix("contracts/")?
            .strip_suffix("/schema.json")?;
        let parsed = serde_json::from_str(text).map_err(|e| e.to_string());
        Some((name.to_owned(), path.to_owned(), parsed))
    });
    files.collect()
}
