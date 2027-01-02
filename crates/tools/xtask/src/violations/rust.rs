//! Clippy over the violating crates, with the real lint settings of this repository.

use std::path::{Path, PathBuf};

use serde::Deserialize;

use super::expect::{Findings, add, differences, marked};
use crate::repo::Repo;
use crate::shell::files;
use crate::shell::program::{Output, Program};
use crate::tree::Tree;

#[derive(Deserialize)]
struct Line {
    message: Option<Diagnostic>,
}

#[derive(Deserialize)]
struct Diagnostic {
    message: String,
    code: Option<Code>,
    spans: Vec<Span>,
}

#[derive(Deserialize)]
struct Code {
    code: String,
}

#[derive(Deserialize)]
struct Span {
    file_name: String,
    line_start: usize,
    is_primary: bool,
}

/// The findings of `cargo --message-format=json`.
fn compiler(stdout: &str, found: &mut Findings) {
    let messages = stdout
        .lines()
        .filter_map(|l| serde_json::from_str::<Line>(l).ok()?.message);
    for diagnostic in messages {
        let Some(code) = diagnostic.code.map(|c| c.code) else {
            continue;
        };
        let code = code.strip_prefix("clippy::").unwrap_or(&code);
        for span in diagnostic.spans.iter().filter(|s| s.is_primary) {
            add(found, &span.file_name, span.line_start, code);
        }
    }
    let unnamed = stdout
        .lines()
        .filter_map(|l| serde_json::from_str::<Line>(l).ok()?.message);
    for diagnostic in unnamed.filter(|d| d.code.is_none() && !d.spans.is_empty()) {
        for span in diagnostic.spans.iter().filter(|s| s.is_primary) {
            add(
                found,
                &span.file_name,
                span.line_start,
                diagnostic.message.split(' ').next().unwrap_or(""),
            );
        }
    }
}

/// Cargo's own lints are text: `error: ...` with a note that names the lint.
fn cargo_lints(stderr: &str, found: &mut Findings) {
    let mut file = String::new();
    let mut line = 0;
    let mut open = false;
    for text in stderr.lines() {
        if text.starts_with("error") || text.starts_with("warning") {
            (file, line, open) = (String::new(), 0, true);
        }
        if let Some((_, place)) = text.split_once("--> ") {
            let mut parts = place.split(':');
            file = parts.next().unwrap_or_default().to_owned();
            line = parts.next().and_then(|n| n.parse().ok()).unwrap_or(0);
        }
        let named = text
            .split_once("`cargo::")
            .and_then(|(_, rest)| rest.split('`').next());
        if let Some(lint) = named.filter(|_| open) {
            add(found, &file, line, lint);
            open = false;
        }
    }
}

/// The real workspace manifest with the violating crates as its members. A lint of Cargo stops the build before
/// the compiler runs, so the two are tested apart: the compiler pass leaves out `[lints.cargo]`.
fn manifest(repo: &Repo, sources: &Tree, pass: Pass) -> Result<String, String> {
    let parse = |text: Option<&str>| -> Result<toml::Table, String> {
        toml::from_str(text.ok_or("manifest is missing")?).map_err(|e| e.to_string())
    };
    let mut root = parse(repo.input.head.get("Cargo.toml"))?;
    let extra = parse(sources.get("workspace-deps.toml"))?;
    let workspace = root
        .get_mut("workspace")
        .and_then(toml::Value::as_table_mut)
        .ok_or("no workspace")?;
    let members = toml::Value::Array(vec![toml::Value::from("crates/*/*".to_owned())]);
    workspace.insert("members".to_owned(), members);
    if pass == Pass::Compiler {
        let lints = workspace
            .get_mut("lints")
            .and_then(|l| l.get_mut("cargo")?.as_table_mut());
        let lints = lints.ok_or("no lints of cargo")?;
        lints
            .iter_mut()
            .for_each(|(_, level)| *level = "allow".to_owned().into());
    }
    let dependencies = workspace
        .get_mut("dependencies")
        .and_then(toml::Value::as_table_mut);
    let dependencies = dependencies.ok_or("no dependencies")?;
    if pass == Pass::Cargo {
        dependencies.clear();
    }
    dependencies.extend(extra);
    toml::to_string(&root).map_err(|e| e.to_string())
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Pass {
    Compiler,
    Cargo,
}

fn assemble(repo: &Repo, sources: &Tree, name: &str, pass: Pass) -> Result<PathBuf, String> {
    let folder = super::workspace(repo, name)?;
    let cases = sources
        .iter()
        .filter(|(p, _)| !["workspace-deps.toml", "expected"].contains(p));
    for (path, text) in cases {
        files::write(&folder.join(path.strip_suffix(".in").unwrap_or(path)), text)?;
    }
    // The settings under test are the ones of this repository, and the crate that holds the secret type.
    let copied = |p: &str| {
        [
            "clippy.toml",
            "crates/pure/clippy.toml",
            "rust-toolchain.toml",
            ".cargo/config.toml",
        ]
        .contains(&p)
            || pass == Pass::Compiler
                && (p.starts_with("crates/pure/contracts/") || p.starts_with("contracts/"))
    };
    for (path, text) in repo.input.head.iter().filter(|(p, _)| copied(p)) {
        files::write(&folder.join(path), text)?;
    }
    files::write(&folder.join("Cargo.toml"), &manifest(repo, sources, pass)?)?;
    Ok(folder)
}

fn clippy(repo: &Repo, folder: &Path, locked: &[&str]) -> Result<Output, String> {
    let cargo = Program::find(&repo.config.path, "cargo", folder)?
        .env("CARGO_BUILD_WARNINGS", "deny")
        .env(
            "CARGO_TARGET_DIR",
            repo.target().join("xtask/violations-target"),
        );
    let args = "clippy --workspace --all-targets --keep-going --color never --message-format=json";
    Ok(cargo.args(args.split(' ')).args(locked).run())
}

fn pass(repo: &Repo, name: &str, which: Pass) -> Result<Vec<String>, String> {
    let sources = super::load(repo, name)?;
    let folder = assemble(repo, &sources, name, which)?;
    // The compiled crates are pinned by a committed lock file.
    let locked: &[&str] = if which == Pass::Compiler {
        &["--locked"]
    } else {
        &[]
    };
    let done = clippy(repo, &folder, locked)?;
    let mut found = Findings::new();
    compiler(&done.stdout, &mut found);
    cargo_lints(&done.stderr, &mut found);
    // A lint of Cargo points into a generated manifest: only the file counts.
    if which == Pass::Cargo {
        found = found
            .into_iter()
            .map(|((file, _, code), n)| ((file, 0, code), n))
            .collect();
    }
    let mut problems = differences(&marked(&sources), &found, false);
    if found.is_empty() || !problems.is_empty() && which == Pass::Cargo {
        problems.push(format!("clippy reported nothing: {}", done.stderr));
    }
    Ok(problems)
}

pub(crate) fn run(repo: &Repo) -> Result<Vec<String>, String> {
    let mut problems = pass(repo, "rust", Pass::Compiler)?;
    for name in ["cargo-manifest", "cargo-unused", "cargo-workspace"] {
        problems.extend(pass(repo, name, Pass::Cargo)?);
    }
    Ok(problems)
}
