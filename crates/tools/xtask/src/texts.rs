//! `xtask texts` (X-3): five languages, the same ids and placeholders, no unused id.

use std::collections::{BTreeMap, BTreeSet};

use crate::finding::Finding;
use crate::source::{Language, lines};
use crate::tree::Input;

const LANGUAGES: [&str; 5] = ["en", "de", "es", "fr", "it"];
const PLURALS: [&str; 6] = [".zero", ".one", ".two", ".few", ".many", ".other"];

type Texts = BTreeMap<String, String>;

fn placeholders(text: &str) -> BTreeSet<&str> {
    text.split('{')
        .skip(1)
        .filter_map(|rest| rest.split_once('}'))
        .map(|(name, _)| name)
        .collect()
}

/// The strings of all source files, where a text id must show up.
fn used_strings(input: &Input) -> BTreeSet<String> {
    let mut used = BTreeSet::new();
    let sources = [
        (".ts", Language::TypeScript),
        (".tsx", Language::TypeScript),
        (".rs", Language::Rust),
    ];
    for (suffix, language) in sources {
        let files = input.head.with_suffix(std::slice::from_ref(&suffix));
        let strings = files
            .flat_map(|(_, text)| lines(text, language))
            .map(|l| l.strings);
        used.extend(strings.flat_map(|s| s.split(' ').map(str::to_owned).collect::<Vec<_>>()));
    }
    used
}

fn language(file: &str, texts: &Texts, english: &Texts) -> Vec<Finding> {
    let mut found = Vec::new();
    for (id, reference) in english {
        match texts.get(id) {
            None => found.push(Finding::new("X-3", file, 0, format!("`{id}` is missing"))),
            Some(text) if placeholders(text) != placeholders(reference) => {
                found.push(Finding::new(
                    "X-3",
                    file,
                    0,
                    format!("`{id}`: other placeholders"),
                ));
            }
            Some(_) => {}
        }
    }
    let extra = texts.keys().filter(|id| !english.contains_key(*id));
    found.extend(extra.map(|id| Finding::new("X-3", file, 0, format!("`{id}` is not in English"))));
    found
}

fn folder(input: &Input, folder: &str, used: &BTreeSet<String>) -> Vec<Finding> {
    let mut found = Vec::new();
    let mut english = Texts::new();
    for code in LANGUAGES {
        let file = format!("{folder}/{code}.json");
        let parsed = input.head.get(&file).map(serde_json::from_str::<Texts>);
        match parsed {
            Some(Ok(texts)) if code == "en" => english = texts,
            Some(Ok(texts)) => found.extend(language(&file, &texts, &english)),
            Some(Err(error)) => found.push(Finding::new("X-3", &file, 0, error.to_string())),
            None => found.push(Finding::new("X-3", &file, 0, "the language is missing")),
        }
    }
    let unused = english.keys().filter(|id| {
        let base = PLURALS
            .iter()
            .find_map(|p| id.strip_suffix(p))
            .unwrap_or(id);
        !used.contains(*id) && !used.contains(base)
    });
    let file = format!("{folder}/en.json");
    found.extend(unused.map(|id| Finding::new("X-3", &file, 0, format!("`{id}` is not used"))));
    found
}

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let folders: BTreeSet<&str> = input
        .head
        .with_suffix(&[".json"])
        .filter_map(|(path, _)| path.rsplit_once('/').map(|(folder, _)| folder))
        .filter(|folder| folder.ends_with("/texts"))
        .collect();
    let used = used_strings(input);
    folders
        .into_iter()
        .flat_map(|f| folder(input, f, &used))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::check;
    use crate::tree::of;

    #[test]
    fn a_plural_form_counts_as_used_through_its_id() {
        let text = "{\"nodes.one\": \"{count} node\"}";
        let mut files = vec![("web/src/a.ts".to_owned(), "plural(\"nodes\", 1)")];
        files.extend(
            ["en", "de", "es", "fr", "it"].map(|l| (format!("web/src/texts/{l}.json"), text)),
        );
        let files: Vec<(&str, &str)> = files.iter().map(|(p, t)| (p.as_str(), *t)).collect();
        assert_eq!(check(&of(&files)), []);
    }
}
