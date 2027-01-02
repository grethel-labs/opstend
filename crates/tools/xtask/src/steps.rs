//! `xtask fast`: lanes run side by side, the steps of a lane one after the other.

use std::collections::BTreeSet;

use crate::Args;
use crate::affected::{self, Part};
use crate::checks::{self, Report};
use crate::repo::Repo;
use crate::shell::clock::Stopwatch;
use crate::shell::out;
use crate::shell::program::Program;

#[derive(Clone, Copy)]
enum Action {
    /// `cargo` with these arguments.
    Cargo(&'static str),
    /// A program of `web/node_modules/.bin`, run in `web/`.
    Web(&'static str, &'static str),
    /// A check of this crate.
    Own(&'static str),
    /// The tests may not change the working tree (T-6).
    Tests(&'static str),
}

struct Step {
    name: &'static str,
    action: Action,
}

const fn step(name: &'static str, action: Action) -> Step {
    Step { name, action }
}

const LANES: [(Part, &[Step]); 8] = [
    (
        Part::Rust,
        &[step("fmt", Action::Cargo("fmt --all --check"))],
    ),
    (
        Part::Rust,
        &[
            step(
                "clippy",
                Action::Cargo("clippy --workspace --all-targets --locked -- -D warnings"),
            ),
            step("test", Action::Tests("nextest run --workspace --locked")),
            step("doctest", Action::Cargo("test --doc --workspace --locked")),
        ],
    ),
    (
        Part::Rust,
        &[step("deny", Action::Cargo("deny --locked check"))],
    ),
    (
        Part::Web,
        &[step("web-types", Action::Web("tsc", "-p tsconfig.json"))],
    ),
    (
        Part::Web,
        &[step("web-lint", Action::Web("oxlint", "--deny-warnings"))],
    ),
    (
        Part::Web,
        &[
            step("web-test", Action::Web("vitest", "run")),
            step("web-build", Action::Web("vite", "build")),
        ],
    ),
    (
        Part::Repo,
        &[
            step("rules", Action::Own("rules")),
            step("layers", Action::Own("layers")),
            step("contracts", Action::Own("contracts")),
            step("texts", Action::Own("texts")),
            step("words", Action::Own("words")),
            step("public", Action::Own("public")),
            step("tools", Action::Own("tools")),
        ],
    ),
    (Part::Repo, &[step("secrets", Action::Own("secrets"))]),
];

fn web_program(repo: &Repo, name: &str) -> Result<Program, String> {
    let web = repo.root.join("web");
    let bin = [web.join("node_modules/.bin")];
    Program::find(&bin, name, &web).map_err(|e| format!("{e}; run `npm ci --prefix web`"))
}

fn act(repo: &Repo, action: Action) -> Result<Report, String> {
    let cargo = |args: &str| -> Result<Report, String> {
        let program = repo.program("cargo")?.env("CARGO_BUILD_WARNINGS", "deny");
        Ok(Report::command(&program.args(args.split(' ')).run()))
    };
    match action {
        Action::Cargo(args) => cargo(args),
        Action::Web(name, args) => Ok(Report::command(
            &web_program(repo, name)?.args(args.split(' ')).run(),
        )),
        Action::Own(name) => checks::find(name).ok_or_else(|| format!("no check `{name}`"))?(repo),
        Action::Tests(args) => {
            let before = repo.git.status()?;
            let mut report = cargo(args)?;
            if report.ok && repo.git.status()? != before {
                report.ok = false;
                report.detail = format!(
                    "the tests changed the working tree:\n{}",
                    repo.git.status()?
                );
            }
            Ok(report)
        }
    }
}

/// Runs the steps of a lane, prints one line each and returns what failed.
fn lane(repo: &Repo, steps: &[Step]) -> Vec<(&'static str, String)> {
    let mut failed = Vec::new();
    for step in steps {
        let clock = Stopwatch::start();
        let report = act(repo, step.action).unwrap_or_else(|error| Report {
            ok: false,
            detail: error,
            note: String::new(),
        });
        let mark = if report.ok { "ok  " } else { "FAIL" };
        let seconds = clock.elapsed().as_secs_f32();
        let note = if report.note.is_empty() {
            String::new()
        } else {
            format!("  ({})", report.note)
        };
        out::line(&format!("{mark} {:<10} {seconds:>6.1}s{note}", step.name));
        if !report.ok {
            failed.push((step.name, report.detail));
        }
    }
    failed
}

fn wanted(repo: &Repo, args: &Args) -> BTreeSet<Part> {
    match (args.part, &args.changed) {
        (Some(part), _) => BTreeSet::from([part]),
        (None, Some(_)) => affected::parts(&repo.input.changed),
        (None, None) => BTreeSet::from([Part::Rust, Part::Web, Part::Repo]),
    }
}

pub(crate) fn fast(repo: &Repo, args: &Args) -> Result<bool, String> {
    let total = Stopwatch::start();
    let parts = wanted(repo, args);
    let failed: Vec<(&str, String)> = std::thread::scope(|scope| {
        let lanes = LANES.iter().filter(|(part, _)| parts.contains(part));
        let running: Vec<_> = lanes
            .map(|(_, steps)| scope.spawn(|| lane(repo, steps)))
            .collect();
        let joined = running.into_iter().map(|handle| {
            handle
                .join()
                .unwrap_or_else(|_| vec![("fast", "a step panicked".to_owned())])
        });
        joined.flatten().collect()
    });
    for (name, detail) in &failed {
        out::line(&format!("\n--- {name} ---\n{detail}"));
    }
    let base = repo
        .base
        .as_deref()
        .map_or("no merge base: nothing compared".to_owned(), |b| {
            format!("compared with {b}")
        });
    out::line(&format!(
        "{} failed, {:.1}s, {base}",
        failed.len(),
        total.elapsed().as_secs_f32()
    ));
    Ok(failed.is_empty())
}
