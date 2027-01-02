//! `xtask words` (G-2): names in the contracts use the shared vocabulary.

use std::collections::BTreeMap;

use serde::Deserialize;

use crate::contracts::schema::{Schema, schemas};
use crate::finding::Finding;
use crate::tree::Input;

const LIST: &str = "enforcement/words.toml";

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Words {
    /// A word that is not used, and the word to use.
    banned: BTreeMap<String, String>,
}

/// The words of a name in snake_case or CamelCase, in lower case.
fn words(name: &str) -> Vec<String> {
    let mut out = vec![String::new()];
    for c in name.chars() {
        let boundary = !c.is_alphanumeric() || c.is_uppercase();
        if boundary && out.last().is_some_and(|w| !w.is_empty()) {
            out.push(String::new());
        }
        if let Some(word) = out.last_mut().filter(|_| c.is_alphanumeric()) {
            word.extend(c.to_lowercase());
        }
    }
    out
}

fn names<'a>(name: &'a str, schema: &'a Schema) -> Vec<&'a str> {
    let mut found = vec![name];
    for (_, node) in schema.all() {
        found.extend(node.title.as_deref());
        found.extend(
            node.properties
                .keys()
                .chain(node.defs.keys())
                .map(String::as_str),
        );
    }
    found
}

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let list: Words = match toml::from_str(input.head.get(LIST).unwrap_or_default()) {
        Ok(list) => list,
        Err(error) => return vec![Finding::new("G-2", LIST, 0, error.to_string())],
    };
    let mut found = Vec::new();
    for (folder, path, schema) in schemas(&input.head) {
        let schema = match schema {
            Ok(schema) => schema,
            Err(error) => {
                found.push(Finding::new("G-2", &path, 0, error));
                continue;
            }
        };
        for name in names(&folder, &schema) {
            let bad = words(name).into_iter().filter_map(|w| {
                let singular = w.strip_suffix('s').unwrap_or(&w);
                let instead = list.banned.get(&w).or_else(|| list.banned.get(singular))?;
                Some(format!("`{name}`: say `{instead}`, not `{w}`"))
            });
            found.extend(bad.map(|text| Finding::new("G-2", &path, 0, text)));
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::words;

    #[test]
    fn names_are_split_into_their_words() {
        assert_eq!(words("job_id"), ["job", "id"]);
        assert_eq!(words("BackupJob"), ["backup", "job"]);
    }
}
