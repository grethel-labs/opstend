//! What a violation marks, and the comparison with what was found.
//!
//! `//~ CODE` or `#~ CODE` marks a finding on its line. A file `expected` lists `path:line CODE` for findings
//! that cannot be marked. `//= R-1` or `#= R-1` says which rule a violation proves.

use std::collections::{BTreeMap, BTreeSet};

use crate::repo::Repo;
use crate::shell::files;
use crate::tree::Tree;

/// Path, line and code of a finding, with how often it is expected.
pub(crate) type Findings = BTreeMap<(String, usize, String), usize>;

pub(crate) fn add(findings: &mut Findings, path: &str, line: usize, code: &str) {
    *findings
        .entry((path.to_owned(), line, code.to_owned()))
        .or_default() += 1;
}

fn after(line: &str, mark: char) -> Option<&str> {
    ["//", "#"].iter().find_map(|comment| {
        line.split_once(&format!("{comment}{mark} "))
            .map(|(_, r)| r)
    })
}

/// The marks of all files, and of the `expected` files among them.
pub(crate) fn marked(tree: &Tree) -> Findings {
    let mut findings = Findings::new();
    for (path, text) in tree.iter() {
        let listed = path.rsplit('/').next() == Some("expected");
        for (index, line) in text.lines().enumerate() {
            if listed {
                let entry = line.split_once(' ').and_then(|(place, code)| {
                    let (file, number) = place.rsplit_once(':')?;
                    Some((file, number, code.trim()))
                });
                if let Some((file, number, code)) = entry {
                    match number.parse() {
                        Ok(number) => add(&mut findings, file.trim(), number, code),
                        // Never found, so a mistyped mark turns the run red.
                        Err(error) => add(&mut findings, path, index + 1, &error.to_string()),
                    }
                }
            } else if let Some(codes) = after(line, '~') {
                let path = path.strip_suffix(".in").unwrap_or(path);
                codes
                    .split_whitespace()
                    .for_each(|code| add(&mut findings, path, index + 1, code));
            }
        }
    }
    findings
}

/// Missing and extra findings. With `counted`, a second report of the same code at a place is extra.
pub(crate) fn differences(expected: &Findings, found: &Findings, counted: bool) -> Vec<String> {
    let keys: BTreeSet<_> = expected.keys().chain(found.keys()).collect();
    let mut problems = Vec::new();
    for key in keys {
        let count = |f: &Findings| f.get(key).map_or(0, |n| if counted { *n } else { 1 });
        let (want, got) = (count(expected), count(found));
        if want != got {
            let what = if want > got { "NOT REPORTED" } else { "EXTRA" };
            problems.push(format!(
                "{what} {}:{} {} (marked {want}, found {got})",
                key.0, key.1, key.2
            ));
        }
    }
    problems
}

/// The ids of the rules whose proof in `enforcement.md` begins with `shown`.
fn shown_rules(table: &str) -> BTreeSet<String> {
    let rows = table.lines().filter(|l| l.starts_with('|'));
    rows.filter_map(|row| {
        let cells: Vec<&str> = row.trim_matches('|').split(" | ").map(str::trim).collect();
        let (id, proof) = (cells.first()?, cells.last()?);
        proof.starts_with("shown").then(|| id.trim().to_owned())
    })
    .collect()
}

/// Every rule marked `shown` has a violation here.
pub(crate) fn coverage(repo: &Repo) -> Result<Vec<String>, String> {
    let root = repo.root.join(super::FOLDER);
    let tree = files::load(&root, &files::walk(&root)?)?;
    let declared: BTreeSet<&str> = tree
        .iter()
        .flat_map(|(_, text)| text.lines().filter_map(|l| after(l, '=')))
        .flat_map(str::split_whitespace)
        .collect();
    let table = repo
        .input
        .head
        .get("docs/architecture/enforcement.md")
        .ok_or("no enforcement.md")?;
    let shown = shown_rules(table);
    if shown.is_empty() {
        return Err("no rule is marked shown".to_owned());
    }
    let missing = shown
        .iter()
        .filter(|rule| !declared.contains(rule.as_str()));
    Ok(missing
        .map(|rule| format!("{rule} is marked shown and has no violation"))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::{Findings, add, differences, marked, shown_rules};
    use crate::tree::Tree;

    #[test]
    fn a_missing_and_an_extra_finding_are_both_red() {
        let mut tree = Tree::default();
        tree.insert("a.rs", "one(); //~ first\n");
        let mut found = Findings::new();
        add(&mut found, "a.rs", 1, "second");
        assert_eq!(differences(&marked(&tree), &found, true).len(), 2);
    }

    #[test]
    fn a_second_report_counts_only_when_counted() {
        let mut expected = Findings::new();
        add(&mut expected, "a", 0, "x");
        let mut found = expected.clone();
        add(&mut found, "a", 0, "x");
        assert_eq!(differences(&expected, &found, true).len(), 1);
        assert_eq!(differences(&expected, &found, false).len(), 0);
    }

    #[test]
    fn only_rules_marked_shown_ask_for_a_violation() {
        let table =
            "| R-1 | t | fast | v | shown; part to build |\n| R-2 | t | fast | v | to build |";
        assert_eq!(shown_rules(table).into_iter().collect::<Vec<_>>(), ["R-1"]);
    }
}
