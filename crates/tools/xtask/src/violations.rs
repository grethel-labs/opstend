//! `xtask violations`: every check is proven by an intentional violation, compared exactly.

mod checks;
mod expect;
mod rust;
mod tools;
mod web;

use std::path::PathBuf;

use crate::repo::Repo;
use crate::shell::clock::Stopwatch;
use crate::shell::{files, out};
use crate::tree::Tree;

pub(crate) const FOLDER: &str = "enforcement/violations";

/// The violations of one folder.
pub(crate) fn load(repo: &Repo, folder: &str) -> Result<Tree, String> {
    let root = repo.root.join(FOLDER).join(folder);
    files::load(&root, &files::walk(&root)?)
}

/// An empty folder below the target folder.
pub(crate) fn workspace(repo: &Repo, name: &str) -> Result<PathBuf, String> {
    let target = repo.target();
    let folder = target.join("xtask/violations").join(name);
    files::remove(&target, &folder)?;
    Ok(folder)
}

/// Returns the differences between what is marked and what the tool said.
type Suite = fn(&Repo) -> Result<Vec<String>, String>;

const SUITES: [(&str, Suite); 8] = [
    ("coverage", expect::coverage),
    ("checks", checks::run),
    ("clippy", rust::run),
    ("rustfmt", tools::rustfmt),
    ("nextest", tools::nextest),
    ("deny", tools::deny),
    ("secrets", tools::secrets),
    ("web", web::run),
];

pub(crate) fn run(repo: &Repo) -> Result<bool, String> {
    let mut green = true;
    for (name, suite) in SUITES {
        let clock = Stopwatch::start();
        let problems = suite(repo).unwrap_or_else(|error| vec![error]);
        let mark = if problems.is_empty() { "ok  " } else { "FAIL" };
        out::line(&format!(
            "{mark} {name:<10} {:>6.1}s",
            clock.elapsed().as_secs_f32()
        ));
        for problem in &problems {
            out::line(&format!("     {problem}"));
        }
        green &= problems.is_empty();
    }
    Ok(green)
}
