//! rustfmt, nextest, cargo-deny and gitleaks over their violations.

use std::path::Path;

use serde::Deserialize;

use super::expect::{Findings, add, differences, marked};
use crate::repo::Repo;
use crate::shell::files;
use crate::shell::program::Program;
use crate::tree::Tree;

/// A copy of the violations of `name`, without `.in`, plus settings of this repository.
fn assemble(
    repo: &Repo,
    name: &str,
    settings: &[&str],
) -> Result<(Tree, std::path::PathBuf), String> {
    let sources = super::load(repo, name)?;
    let folder = super::workspace(repo, name)?;
    for (path, text) in sources.iter() {
        files::write(&folder.join(path.strip_suffix(".in").unwrap_or(path)), text)?;
    }
    for path in settings {
        let text = repo
            .input
            .head
            .get(path)
            .ok_or_else(|| format!("{path} is missing"))?;
        files::write(&folder.join(path), text)?;
    }
    Ok((sources, folder))
}

fn program(repo: &Repo, name: &str, folder: &Path) -> Result<Program, String> {
    Program::find(&repo.config.path, name, folder)
}

pub(crate) fn rustfmt(repo: &Repo) -> Result<Vec<String>, String> {
    let (sources, folder) = assemble(repo, "rustfmt", &["rustfmt.toml", "rust-toolchain.toml"])?;
    let mut found = Findings::new();
    for (path, _) in sources.iter().filter(|(p, _)| p.ends_with(".rs")) {
        let check = program(repo, "rustfmt", &folder)?.args(["--check", "--color", "never", path]);
        let said = check.run().stdout;
        let diffs = said.lines().filter_map(|l| l.strip_prefix("Diff in "));
        for place in diffs {
            let line = place.trim_end_matches(':').rsplit(':').next();
            match line.unwrap_or_default().parse() {
                Ok(line) => add(&mut found, path, line, "rustfmt"),
                Err(error) => return Err(format!("{error}: {place}")),
            }
        }
    }
    Ok(differences(&marked(&sources), &found, false))
}

/// The line of `fn name` in the test file.
fn line_of(sources: &Tree, name: &str) -> usize {
    let text = sources.get("src/lib.rs").unwrap_or_default();
    let needle = format!("fn {name}(");
    text.lines()
        .position(|l| l.contains(&needle))
        .map_or(0, |i| i + 1)
}

pub(crate) fn nextest(repo: &Repo) -> Result<Vec<String>, String> {
    let settings = [".config/nextest.toml", "rust-toolchain.toml"];
    let (sources, folder) = assemble(repo, "nextest", &settings)?;
    let cargo = program(repo, "cargo", &folder)?.env(
        "CARGO_TARGET_DIR",
        repo.target().join("xtask/violations-target"),
    );
    let done = cargo.args("nextest run --color never".split(' ')).run();
    let mut found = Findings::new();
    // Status lines read `STATUS [ time] (n/m) binary tests::name`.
    for line in done.stderr.lines().map(str::trim) {
        let Some(status) = ["TIMEOUT", "LEAK-FAIL", "FAIL"]
            .iter()
            .find(|s| line.starts_with(*s))
        else {
            continue;
        };
        if let Some((_, name)) = line.rsplit_once("::") {
            add(&mut found, "src/lib.rs", line_of(&sources, name), status);
        }
    }
    let mut problems = differences(&marked(&sources), &found, false);
    if !problems.is_empty() {
        problems.push(done.stderr);
    }
    Ok(problems)
}

#[derive(Deserialize)]
struct DenyLine {
    fields: DenyFields,
}

#[derive(Deserialize)]
struct DenyFields {
    code: Option<String>,
    severity: Option<String>,
    #[serde(default)]
    graphs: Vec<Graph>,
}

#[derive(Deserialize)]
struct Graph {
    #[serde(rename = "Krate")]
    krate: Krate,
}

#[derive(Deserialize)]
struct Krate {
    name: String,
}

/// A git repository on disk, for the violation of the allowed sources.
fn git_source(repo: &Repo) -> Result<String, String> {
    let folder = super::workspace(repo, "git-source")?;
    let manifest = "[package]\nname = \"from-git\"\nversion = \"1.0.0\"\nedition = \"2024\"\n";
    files::write(
        &folder.join("Cargo.toml"),
        &format!("{manifest}license = \"MIT\"\n"),
    )?;
    files::write(&folder.join("src/lib.rs"), "")?;
    let git = program(repo, "git", &folder)?
        .args([
            "-c",
            "user.name=violation",
            "-c",
            "user.email=violation@example.org",
        ])
        .args([
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
        ]);
    for args in [
        &["init", "-q"][..],
        &["add", "."],
        &["commit", "-qm", "violation"],
    ] {
        let done = git.clone().args(args).run();
        if !done.ok {
            return Err(done.all());
        }
    }
    Ok(format!("file://{}", folder.display()))
}

/// `expected` lines read `crate:0 code`.
pub(crate) fn deny(repo: &Repo) -> Result<Vec<String>, String> {
    let (sources, folder) = assemble(repo, "deny", &["deny.toml", "rust-toolchain.toml"])?;
    let url = git_source(repo)?;
    for (path, text) in sources.iter().filter(|(_, t)| t.contains("{{GIT_REPO}}")) {
        let path = path.strip_suffix(".in").unwrap_or(path);
        files::write(&folder.join(path), &text.replace("{{GIT_REPO}}", &url))?;
    }
    let cargo = program(repo, "cargo", &folder)?;
    let locked = cargo.clone().args(["generate-lockfile"]).run();
    if !locked.ok {
        return Err(locked.all());
    }
    let done = cargo.args("deny --format json check".split(' ')).run();
    let mut found = Findings::new();
    for text in done.stderr.lines().filter(|l| l.starts_with('{')) {
        let line: DenyLine = serde_json::from_str(text).map_err(|e| format!("{e}: {text}"))?;
        let DenyFields {
            code,
            severity,
            graphs,
        } = line.fields;
        if severity.as_deref() == Some("error") {
            let name = graphs.first().map_or("", |g| g.krate.name.as_str());
            add(&mut found, name, 0, code.as_deref().unwrap_or("?"));
        }
    }
    let mut problems = differences(&marked(&sources), &found, false);
    if found.is_empty() {
        problems.push(done.all());
    }
    Ok(problems)
}

#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
struct Leak {
    file: String,
    start_line: usize,
}

pub(crate) fn secrets(repo: &Repo) -> Result<Vec<String>, String> {
    let sources = super::load(repo, "secrets")?;
    let folder = super::workspace(repo, "secrets")?;
    // Put together here, so that no scanner finds a token in this repository.
    let token = ["ghp", "_", "Zk9qR2vX7mN4pL8sT3wY6bC1dF5gH0jKaE2u"].concat();
    for (path, text) in sources.iter().filter(|(p, _)| p.ends_with(".in")) {
        let path = path.strip_suffix(".in").unwrap_or(path);
        files::write(
            &folder.join("scan").join(path),
            &text.replace("{{TOKEN}}", &token),
        )?;
    }
    let report = folder.join("report.json");
    let scan = program(repo, "gitleaks", &folder.join("scan"))?
        .args([
            "dir",
            ".",
            "--no-banner",
            "--ignore-gitleaks-allow",
            "--report-format",
            "json",
        ])
        .args(["--report-path".into(), report.clone().into_os_string()]);
    scan.run();
    let leaks: Vec<Leak> =
        serde_json::from_str(&files::read(&report)?).map_err(|e| e.to_string())?;
    let mut found = Findings::new();
    for leak in leaks {
        add(&mut found, &leak.file, leak.start_line, "G-6");
    }
    Ok(differences(&marked(&sources), &found, false))
}
