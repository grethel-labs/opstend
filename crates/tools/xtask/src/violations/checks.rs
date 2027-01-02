//! The violations of our own checks: one folder per case, named `<check>-<case>`. `common/<check>/` is part of
//! every case of that check. The tables of `layers` and `words` are the real ones of this repository.

use std::collections::BTreeSet;

use super::expect::{Findings, add, differences, marked};
use crate::finding::Finding;
use crate::pr::Pr;
use crate::repo::Repo;
use crate::tree::{Input, Tree};
use crate::{checks, contracts, layers, pr, public, rules, texts, words};

/// `base/` is the merge base, `changed` the changed paths; the rest is the checked tree.
fn input(case: &Tree, today: &str) -> Input {
    let mut input = Input {
        today: today.to_owned(),
        ..Input::default()
    };
    let mut base = Tree::default();
    for (path, text) in case.iter() {
        let path = path.strip_suffix(".in").unwrap_or(path);
        if let Some(old) = path.strip_prefix("base/") {
            base.insert(old, text);
        } else if path == "changed" {
            input.changed = text.lines().map(str::to_owned).collect();
        } else if !["expected", "names", "crates.toml"].contains(&path) {
            input.head.insert(path, text);
        }
    }
    let filled = base.iter().next().is_some();
    input.base = filled.then_some(base);
    input
}

fn findings(check: &str, case: &Tree, input: &Input) -> Result<Vec<Finding>, String> {
    let text = |name: &str| {
        input
            .head
            .get(name)
            .unwrap_or_default()
            .trim_end()
            .to_owned()
    };
    Ok(match check {
        "rules" => rules::check(input),
        "layers" => layers::check(input),
        "contracts" => contracts::check(input),
        "texts" => texts::check(input),
        "release" => checks::release(input),
        "words" => words::check(input),
        "public" => public::check(input, &public::names(case.get("names").unwrap_or_default())),
        "pr" => {
            let (title, body, numstat) = (text("title"), text("body"), text("numstat"));
            pr::check(&Pr {
                title,
                body,
                numstat,
                labels: text("labels"),
            })
        }
        other => return Err(format!("no check `{other}`")),
    })
}

/// The real table of the layers, with the crates of the case instead of the planned ones.
fn settings(repo: &Repo, check: &str, case: &Tree) -> Result<Tree, String> {
    let real = |path: &str| {
        repo.input
            .head
            .get(path)
            .ok_or_else(|| format!("{path} is missing"))
    };
    let mut tree = Tree::default();
    if check == "words" {
        tree.insert("enforcement/words.toml", real("enforcement/words.toml")?);
    }
    if check == "layers" {
        let table = real("enforcement/layers.toml")?;
        let (rules, _) = table
            .split_once("\n[crates.")
            .ok_or("no crates in layers.toml")?;
        let crates = case.get("crates.toml").unwrap_or_default();
        tree.insert("enforcement/layers.toml", format!("{rules}\n{crates}"));
    }
    Ok(tree)
}

fn overlay(onto: &mut Tree, from: &Tree, prefix: &str) {
    from.below(prefix)
        .for_each(|(p, t)| onto.insert(p.strip_prefix(prefix).unwrap_or(p), t));
}

pub(crate) fn run(repo: &Repo) -> Result<Vec<String>, String> {
    let all = super::load(repo, "checks")?;
    let cases: BTreeSet<&str> = all
        .iter()
        .filter_map(|(p, _)| p.split_once('/').map(|(c, _)| c))
        .collect();
    let mut problems = Vec::new();
    for name in cases.iter().filter(|c| **c != "common") {
        let check = name.split('-').next().unwrap_or(name);
        let mut case = Tree::default();
        overlay(&mut case, &all, &format!("common/{check}/"));
        overlay(&mut case, &all, &format!("{name}/"));
        let settings = settings(repo, check, &case)?;
        overlay(&mut case, &settings, "");
        let mut found = Findings::new();
        for finding in findings(check, &case, &input(&case, &repo.input.today))? {
            add(&mut found, &finding.file, finding.line, finding.rule);
        }
        let expected = marked(&case);
        if expected.is_empty() {
            problems.push(format!("{name}: nothing is marked"));
        }
        problems.extend(
            differences(&expected, &found, true)
                .iter()
                .map(|d| format!("{name}: {d}")),
        );
    }
    Ok(problems)
}
