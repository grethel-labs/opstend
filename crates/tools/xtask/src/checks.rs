//! The checks of this crate, by name.

use std::collections::BTreeMap;

use serde::Deserialize;

use crate::finding::Finding;
use crate::repo::Repo;
use crate::shell::program::Program;
use crate::shell::{files, program};
use crate::tree::Input;
use crate::{contracts, layers, pr, public, rules, texts, words};

pub(crate) struct Report {
    pub(crate) ok: bool,
    /// Findings of a red check.
    pub(crate) detail: String,
    /// Said also when green.
    pub(crate) note: String,
}

impl Report {
    pub(crate) fn findings(found: &[Finding]) -> Self {
        let detail = found.iter().map(|f| format!("{f}\n")).collect();
        Self {
            ok: found.is_empty(),
            detail,
            note: String::new(),
        }
    }

    pub(crate) fn command(done: &program::Output) -> Self {
        Self {
            ok: done.ok,
            detail: if done.ok { String::new() } else { done.all() },
            note: String::new(),
        }
    }

    pub(crate) fn text(&self) -> String {
        format!("{}{}", self.detail, self.note)
    }
}

pub(crate) type Check = fn(&Repo) -> Result<Report, String>;

const CHECKS: [(&str, Check); 10] = [
    ("rules", |r| Ok(Report::findings(&rules::check(&r.input)))),
    ("layers", |r| Ok(Report::findings(&layers::check(&r.input)))),
    ("contracts", |r| {
        Ok(Report::findings(&contracts::check(&r.input)))
    }),
    ("texts", |r| Ok(Report::findings(&texts::check(&r.input)))),
    ("release", |r| Ok(Report::findings(&release(&r.input)))),
    ("words", |r| Ok(Report::findings(&words::check(&r.input)))),
    ("public", public_names),
    ("secrets", secrets),
    ("tools", tools),
    ("pr", pull_request),
];

/// What a release demands beyond a pull request.
pub(crate) fn release(input: &Input) -> Vec<Finding> {
    let mut found = texts::release(input);
    found.extend(contracts::release(input));
    found
}

pub(crate) fn find(name: &str) -> Option<Check> {
    CHECKS
        .iter()
        .find_map(|(known, check)| (*known == name).then_some(*check))
}

/// The names come from outside the repository and are never printed.
fn public_names(repo: &Repo) -> Result<Report, String> {
    let mut list = repo.config.forbidden_names.clone().unwrap_or_default();
    if let Some(path) = &repo.config.forbidden_names_file {
        if path.starts_with(&repo.root) {
            return Err("the list of forbidden names must lie outside the repository".to_owned());
        }
        list.push('\n');
        list.push_str(&files::read(path)?);
    }
    let names = public::names(&list);
    let mut report = Report::findings(&public::check(&repo.input, &names));
    if names.is_empty() {
        report.note = "no list of forbidden names configured; addresses only".to_owned();
    }
    Ok(report)
}

/// gitleaks over a copy of the files as they are, and over the commits since the merge base.
fn secrets(repo: &Repo) -> Result<Report, String> {
    let target = repo.target();
    let copy = target.join("xtask/secrets");
    files::remove(&target, &copy)?;
    for (path, text) in repo.input.head.iter() {
        files::write(&copy.join(path), text)?;
    }
    let scan = || -> Result<Program, String> {
        let flags = [
            "--no-banner",
            "--redact",
            "--verbose",
            "--ignore-gitleaks-allow",
        ];
        Ok(repo.program("gitleaks")?.args(flags))
    };
    let mut done = scan()?.args(["dir"]).args([copy]).run();
    if let (true, Some(base)) = (done.ok, &repo.base) {
        done = scan()?
            .args([
                "git".to_owned(),
                format!("--log-opts={base}..HEAD"),
                ".".to_owned(),
            ])
            .run();
    }
    Ok(Report::command(&done))
}

#[derive(Deserialize)]
struct Tools {
    tools: BTreeMap<String, Tool>,
}

#[derive(Deserialize)]
struct Tool {
    version: String,
    args: Vec<String>,
}

/// G-3: the tools of this machine have the pinned versions.
fn tools(repo: &Repo) -> Result<Report, String> {
    const LIST: &str = "enforcement/tools.toml";
    let list: Tools = toml::from_str(repo.input.head.get(LIST).unwrap_or_default())
        .map_err(|e| format!("{LIST}: {e}"))?;
    let mut found = Vec::new();
    for (name, tool) in list.tools {
        let said = repo.program(&name)?.args(&tool.args).run().all();
        let words = said.split(|c: char| c.is_whitespace() || c == '(');
        if !words
            .map(|w| w.trim_start_matches('v'))
            .any(|w| w == tool.version)
        {
            let text = format!("`{name}` is not version {}", tool.version);
            found.push(Finding::new("G-3", LIST, 0, text));
        }
    }
    Ok(Report::findings(&found))
}

fn pull_request(repo: &Repo) -> Result<Report, String> {
    let base = repo.base.as_deref().ok_or("pr needs --base")?;
    let pr = pr::Pr {
        title: repo.config.pr_title.clone().ok_or("PR_TITLE is not set")?,
        body: repo.config.pr_body.clone().unwrap_or_default(),
        labels: repo.config.pr_labels.clone().unwrap_or_default(),
        numstat: repo.git.numstat(base)?,
    };
    Ok(Report::findings(&pr::check(&pr)))
}
