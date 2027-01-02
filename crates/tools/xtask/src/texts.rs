//! X-3: a pull request brings English and German (`xtask texts`), a release all five languages
//! (`xtask release`). Same placeholders and no unused id in both.

use std::collections::{BTreeMap, BTreeSet};

use crate::finding::Finding;
use crate::source::{Language, lines};
use crate::tree::Input;

/// English first: the others are compared with it.
const LANGUAGES: [&str; 5] = ["en", "de", "es", "fr", "it"];
const EACH_PULL_REQUEST: [&str; 2] = ["en", "de"];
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

fn language(file: &str, texts: &Texts, english: &Texts, complete: bool) -> Vec<Finding> {
    let mut found = Vec::new();
    for (id, reference) in english {
        match texts.get(id) {
            None if !complete => {}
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

fn folder(input: &Input, folder: &str, used: &BTreeSet<String>, required: &[&str]) -> Vec<Finding> {
    let mut found = Vec::new();
    let mut english = Texts::new();
    for code in LANGUAGES {
        let file = format!("{folder}/{code}.json");
        let parsed = input.head.get(&file).map(serde_json::from_str::<Texts>);
        let complete = required.contains(&code);
        match parsed {
            Some(Ok(texts)) if code == "en" => english = texts,
            Some(Ok(texts)) => found.extend(language(&file, &texts, &english, complete)),
            Some(Err(error)) => found.push(Finding::new("X-3", &file, 0, error.to_string())),
            None if complete => {
                found.push(Finding::new("X-3", &file, 0, "the language is missing"));
            }
            None => {}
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

fn all(input: &Input, required: &[&str]) -> Vec<Finding> {
    let folders: BTreeSet<&str> = input
        .head
        .with_suffix(&[".json"])
        .filter_map(|(path, _)| path.rsplit_once('/').map(|(folder, _)| folder))
        .filter(|folder| folder.ends_with("/texts"))
        .collect();
    let used = used_strings(input);
    folders
        .into_iter()
        .flat_map(|f| folder(input, f, &used, required))
        .collect()
}

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    all(input, &EACH_PULL_REQUEST)
}

pub(crate) fn release(input: &Input) -> Vec<Finding> {
    all(input, &LANGUAGES)
}

#[cfg(test)]
mod tests {
    use super::{check, release};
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

    #[test]
    fn a_pull_request_brings_english_and_german_and_a_release_all_five() {
        let files = [
            ("web/src/a.ts", "t(\"a\")"),
            ("web/src/texts/en.json", "{\"a\": \"x\"}"),
            ("web/src/texts/de.json", "{\"a\": \"y\"}"),
        ];
        assert_eq!(check(&of(&files)), []);
        assert_eq!(release(&of(&files)).len(), 3);
        assert_eq!(check(&of(files.split_at(2).0)).len(), 1);
    }
}
