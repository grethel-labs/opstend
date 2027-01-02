//! G-4: every exception is written at its place and listed in `enforcement/exceptions.toml`.

use std::collections::BTreeMap;

use serde::Deserialize;

use crate::finding::Finding;
use crate::source::{Language, Line, lines};
use crate::tree::{Input, Tree};

pub(crate) const LIST: &str = "enforcement/exceptions.toml";

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct List {
    place: Vec<Entry>,
    debt: Vec<Entry>,
    deny: Vec<DenyEntry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    rule: String,
    file: String,
    exception: String,
    count: usize,
    reason: String,
    issue: Option<u32>,
}

/// A skipped crate or an ignored advisory of `deny.toml`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DenyEntry {
    id: String,
    reason: String,
    until: String,
}

type Key = (String, String);

fn by_key(entries: &[Entry]) -> BTreeMap<Key, &Entry> {
    entries
        .iter()
        .map(|e| ((e.file.clone(), e.exception.clone()), e))
        .collect()
}

fn parse(tree: &Tree) -> Result<Option<List>, String> {
    tree.get(LIST)
        .map(|text| toml::from_str(text).map_err(|e| e.to_string()))
        .transpose()
}

/// The contents of `#[...]` and `#![...]` with the line where each starts.
fn attributes(source: &[Line]) -> Vec<(usize, bool, String)> {
    let code: String = source.iter().map(|l| format!("{}\n", l.code)).collect();
    let mut found = Vec::new();
    for (start, _) in code.match_indices('#') {
        let Some(rest) = code.get(start + 1..) else {
            continue;
        };
        let inner = rest.starts_with('!');
        let Some(body) = rest.trim_start_matches('!').strip_prefix('[') else {
            continue;
        };
        let line = code
            .get(..start)
            .map_or(0, |before| before.matches('\n').count())
            + 1;
        found.push((line, inner, until_closing(body)));
    }
    found
}

fn until_closing(body: &str) -> String {
    let mut depth = 1_i32;
    body.chars()
        .take_while(|c| {
            depth += i32::from(*c == '[') - i32::from(*c == ']');
            depth > 0
        })
        .collect()
}

/// The lints named by `verb(...)` inside an attribute.
fn lints(attribute: &str, verb: &str) -> Vec<String> {
    let call = format!("{verb}(");
    let starts = attribute.match_indices(&call).filter(|(at, _)| {
        let before = attribute.get(..*at).and_then(|b| b.chars().last());
        before.is_none_or(|c| c == '(' || c == ',' || c.is_whitespace())
    });
    starts
        .filter_map(|(at, _)| attribute.get(at + call.len()..))
        .flat_map(|args| args.split(')').next().unwrap_or("").split(','))
        .map(str::trim)
        .filter(|lint| !lint.is_empty() && !lint.starts_with("reason"))
        .map(str::to_owned)
        .collect()
}

#[derive(Default)]
struct Used {
    counts: BTreeMap<Key, usize>,
    findings: Vec<Finding>,
}

impl Used {
    fn count(&mut self, file: &str, exception: String) {
        *self.counts.entry((file.to_owned(), exception)).or_default() += 1;
    }

    fn rust(&mut self, file: &str, text: &str) {
        for (line, inner, attribute) in attributes(&lines(text, Language::Rust)) {
            let allowed = lints(&attribute, "allow");
            if !allowed.is_empty() {
                let what = if inner { "#![allow]" } else { "#[allow]" };
                self.findings.push(Finding::new(
                    "G-4",
                    file,
                    line,
                    format!("{what} is not permitted"),
                ));
            }
            for lint in lints(&attribute, "expect") {
                self.count(file, lint);
            }
        }
    }

    fn web(&mut self, file: &str, text: &str) {
        for (index, line) in lines(text, Language::TypeScript).iter().enumerate() {
            let comment = line.comment.trim();
            if comment.starts_with("@ts-expect-error") {
                self.count(file, "@ts-expect-error".to_owned());
            }
            let Some(rest) = ["oxlint-disable", "eslint-disable"]
                .iter()
                .find_map(|p| comment.strip_prefix(p))
            else {
                continue;
            };
            let (head, reason) = rest.split_once(" -- ").unwrap_or((rest, ""));
            let rules: Vec<&str> = head
                .split([' ', ','])
                .skip(1)
                .filter(|r| !r.is_empty())
                .collect();
            if rules.is_empty() || reason.trim().is_empty() {
                let text = "a disabled rule is named and has a reason after ` -- `";
                self.findings
                    .push(Finding::new("G-4", file, index + 1, text));
            }
            for rule in rules {
                self.count(file, rule.to_owned());
            }
        }
    }
}

fn used(tree: &Tree) -> Used {
    let mut used = Used::default();
    for (file, text) in tree.with_suffix(&[".rs"]) {
        used.rust(file, text);
    }
    for (file, text) in tree.with_suffix(&[".ts", ".tsx"]) {
        used.web(file, text);
    }
    used
}

fn compare(list: &List, counts: &BTreeMap<Key, usize>) -> Vec<Finding> {
    let mut found = Vec::new();
    let (places, debts) = (by_key(&list.place), by_key(&list.debt));
    for (key, count) in counts {
        let ok = match (places.get(key), debts.get(key)) {
            (Some(place), _) => *count <= place.count,
            (None, Some(debt)) => *count == debt.count,
            (None, None) => false,
        };
        if !ok {
            let text = format!(
                "`{}` is used {count} times and the list does not say so",
                key.1
            );
            found.push(Finding::new("G-4", &key.0, 0, text));
        }
    }
    for entry in list.place.iter().chain(&list.debt) {
        if !counts.contains_key(&(entry.file.clone(), entry.exception.clone())) {
            let text = format!(
                "{}: `{}` is not used, remove the entry",
                entry.file, entry.exception
            );
            found.push(Finding::new("G-4", LIST, 0, text));
        }
        if entry.reason.trim().is_empty() || entry.rule.is_empty() {
            found.push(Finding::new(
                "G-4",
                LIST,
                0,
                format!("{}: rule and reason", entry.file),
            ));
        }
    }
    for entry in list.debt.iter().filter(|e| e.issue.is_none()) {
        found.push(Finding::new(
            "G-4",
            LIST,
            0,
            format!("{}: debt needs an issue", entry.file),
        ));
    }
    found
}

/// Debt may only shrink. A new place comes in a change of its own.
fn against_base(list: &List, base: &List, changed: &[String]) -> Vec<Finding> {
    let mut found = Vec::new();
    let old_debt = by_key(&base.debt);
    for (key, entry) in by_key(&list.debt) {
        if entry.count > old_debt.get(&key).map_or(0, |e| e.count) {
            found.push(Finding::new(
                "G-4",
                LIST,
                0,
                format!("{}: debt may only get shorter", key.0),
            ));
        }
    }
    let old_places = by_key(&base.place);
    let grew = by_key(&list.place)
        .iter()
        .any(|(key, entry)| entry.count > old_places.get(key).map_or(0, |e| e.count));
    if grew && changed.iter().any(|path| !path.starts_with("enforcement/")) {
        found.push(Finding::new(
            "G-4",
            LIST,
            0,
            "a new place comes in a pull request of its own",
        ));
    }
    found
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Deny {
    advisories: DenyAdvisories,
    bans: DenyBans,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct DenyAdvisories {
    ignore: Vec<Skipped>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct DenyBans {
    skip: Vec<Skipped>,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Skipped {
    Text(String),
    Advisory {
        id: String,
    },
    Crate {
        #[serde(rename = "crate")]
        name: String,
    },
}

/// Skips of cargo-deny stand in the same list, with an end date.
fn deny_skips(tree: &Tree, list: &List, today: &str) -> Vec<Finding> {
    let config: Deny = match tree.get("deny.toml").map(toml::from_str).transpose() {
        Ok(config) => config.unwrap_or_default(),
        Err(error) => return vec![Finding::new("G-4", "deny.toml", 0, error.to_string())],
    };
    let mut found = Vec::new();
    for skipped in config.advisories.ignore.iter().chain(&config.bans.skip) {
        let (Skipped::Text(id) | Skipped::Advisory { id } | Skipped::Crate { name: id }) = skipped;
        let entry = list
            .deny
            .iter()
            .find(|e| &e.id == id && !e.reason.is_empty());
        if entry.is_none_or(|e| e.until.as_str() < today) {
            let text = format!("`{id}` needs an entry with reason and an end date in the future");
            found.push(Finding::new("G-4", "deny.toml", 0, text));
        }
    }
    found
}

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let mut used = used(&input.head);
    let list = match parse(&input.head) {
        Ok(list) => list.unwrap_or_default(),
        Err(error) => return vec![Finding::new("G-4", LIST, 0, error)],
    };
    used.findings.extend(compare(&list, &used.counts));
    used.findings
        .extend(deny_skips(&input.head, &list, &input.today));
    match input.base.as_ref().map(parse) {
        Some(Ok(Some(base))) => used
            .findings
            .extend(against_base(&list, &base, &input.changed)),
        Some(Err(error)) => used.findings.push(Finding::new("G-4", LIST, 0, error)),
        Some(Ok(None)) | None => {}
    }
    used.findings
}
