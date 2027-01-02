//! tsc and oxlint over their violations, with the real settings of `web/`.

use std::path::Path;

use serde::Deserialize;

use super::expect::{Findings, add, differences, marked};
use crate::repo::Repo;
use crate::shell::files;
use crate::shell::program::Program;

#[derive(Deserialize)]
struct Lint {
    diagnostics: Vec<Diagnostic>,
}

#[derive(Deserialize)]
struct Diagnostic {
    message: String,
    code: Option<String>,
    filename: String,
    #[serde(default)]
    labels: Vec<Label>,
}

#[derive(Deserialize)]
struct Label {
    span: Span,
}

#[derive(Deserialize)]
struct Span {
    line: usize,
}

/// `typescript-eslint(no-explicit-any)` is `no-explicit-any`.
fn rule(diagnostic: &Diagnostic) -> String {
    let code = diagnostic.code.as_deref().unwrap_or_default();
    match code.split_once('(') {
        Some((_, rest)) => rest.trim_end_matches(')').to_owned(),
        None if code.is_empty() && diagnostic.message.contains("Unused") => {
            "unused-disable".to_owned()
        }
        None => code.to_owned(),
    }
}

fn lint(said: &str) -> Result<Findings, String> {
    let parsed: Lint = serde_json::from_str(said).map_err(|e| format!("{e}: {said}"))?;
    let mut found = Findings::new();
    for diagnostic in &parsed.diagnostics {
        let line = diagnostic.labels.first().map_or(0, |l| l.span.line);
        add(&mut found, &diagnostic.filename, line, &rule(diagnostic));
    }
    Ok(found)
}

/// `src/a.ts(3,5): error TS2322: ...`
fn types(said: &str) -> Result<Findings, String> {
    let mut found = Findings::new();
    let errors = said.lines().filter_map(|l| {
        let (file, rest) = l.split_once('(')?;
        let (place, rest) = rest.split_once("): error ")?;
        Some((file, place.split(',').next()?, rest.split(':').next()?))
    });
    for (file, line, code) in errors {
        let line = line.parse().map_err(|e| format!("{e}: {said}"))?;
        add(&mut found, file, line, code);
    }
    Ok(found)
}

fn project(
    repo: &Repo,
    name: &str,
    settings: &str,
) -> Result<(Findings, std::path::PathBuf), String> {
    let sources = super::load(repo, &format!("web/{name}"))?;
    let folder = super::workspace(repo, &format!("web-{name}"))?;
    for (path, text) in sources.iter() {
        files::write(&folder.join(path), text)?;
    }
    for path in [settings, "package.json"] {
        let text = repo.input.head.get(&format!("web/{path}"));
        files::write(
            &folder.join(path),
            text.ok_or_else(|| format!("web/{path} is missing"))?,
        )?;
    }
    // The copy lies in the ignored target folder; the linter would skip it without its own repository root.
    files::write(&folder.join(".git/root"), "")?;
    let modules = repo.root.join("web/node_modules");
    std::os::unix::fs::symlink(&modules, folder.join("node_modules")).map_err(|e| e.to_string())?;
    Ok((marked(&sources), folder))
}

fn program(repo: &Repo, name: &str, folder: &Path) -> Result<Program, String> {
    let bin = [repo.root.join("web/node_modules/.bin")];
    Program::find(&bin, name, folder).map_err(|e| format!("{e}; run `npm ci --prefix web`"))
}

pub(crate) fn run(repo: &Repo) -> Result<Vec<String>, String> {
    let (expected, folder) = project(repo, "lint", ".oxlintrc.json")?;
    // The linter reads types through the TypeScript settings of the same folder.
    let tsconfig = repo
        .input
        .head
        .get("web/tsconfig.json")
        .ok_or("web/tsconfig.json is missing")?;
    files::write(&folder.join("tsconfig.json"), tsconfig)?;
    let said = program(repo, "oxlint", &folder)?
        .args(["--format", "json", "src"])
        .run()
        .stdout;
    let mut problems = differences(&expected, &lint(&said)?, false);
    let (expected, folder) = project(repo, "types", "tsconfig.json")?;
    let flags = ["-p", "tsconfig.json", "--pretty", "false"];
    let done = program(repo, "tsc", &folder)?.args(flags).run();
    problems.extend(differences(&expected, &types(&done.stdout)?, false));
    Ok(problems)
}
