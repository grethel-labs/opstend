//! Three changes that the rules allow, played against the checks of the gate on this repository (REP-11):
//! a new crate, a new exception, a new value in a contract and a deleted crate. Each is green, and red with one foreign file.

use crate::finding::Finding;
use crate::repo::Repo;
use crate::shell::env;
use crate::tree::Input;
use crate::{contracts, layers, public, root, rules, texts, words};

/// This repository as it is, compared with itself.
fn unchanged() -> Input {
    let repo = Repo::open(root(), env::read(), Some("HEAD")).unwrap();
    let mut input = repo.input;
    input.base = Some(input.head.clone());
    input.changed = Vec::new();
    input
}

fn write(input: &mut Input, path: &str, text: &str) {
    input.head.insert(path, text);
    input.changed.push(path.to_owned());
}

/// Replaces `from`, which must be there, by `to`.
fn edit(input: &mut Input, path: &str, from: &str, to: &str) {
    let text = input.head.get(path).unwrap();
    assert!(text.contains(from), "{path} lacks {from}");
    let text = text.replacen(from, to, 1);
    write(input, path, &text);
}

fn gate(input: &Input) -> Vec<Finding> {
    let mut found = rules::check(input);
    found.extend(layers::check(input));
    found.extend(contracts::check(input));
    found.extend(texts::check(input));
    found.extend(words::check(input));
    found.extend(public::check(input, &[]));
    found
}

fn reported(input: &Input) -> Vec<(&'static str, String)> {
    gate(input).into_iter().map(|f| (f.rule, f.file)).collect()
}

#[test]
fn a_new_crate_with_its_row_passes() {
    let mut input = unchanged();
    let manifest = "[package]\nname = \"opstend-ordinary-case\"\n[lints]\nworkspace = true\n";
    write(&mut input, "crates/pure/ordinary-case/Cargo.toml", manifest);
    let code = "//! A new crate.\n\n#![deny(missing_docs)]\n";
    write(&mut input, "crates/pure/ordinary-case/src/lib.rs", code);
    let member = "members = [\"crates/pure/ordinary-case\", ";
    edit(&mut input, "Cargo.toml", "members = [", member);
    let table = input.head.get("enforcement/layers.toml").unwrap();
    let table = format!("{table}\n[crates.ordinary-case]\nfolder = \"pure\"\nmay = []\n");
    write(&mut input, "enforcement/layers.toml", &table);
    assert_eq!(reported(&input), []);
    let foreign = "crates/pure/contracts/src/id.rs";
    input.changed.push(foreign.to_owned());
    assert_eq!(reported(&input), [("P-5", foreign.to_owned())]);
}

#[test]
fn a_deleted_crate_with_its_row_passes() {
    let mut input = unchanged();
    let manifest = "[package]\nname = \"opstend-ordinary-case\"\n[lints]\nworkspace = true\n";
    let files = [
        ("crates/pure/ordinary-case/Cargo.toml", manifest),
        (
            "crates/pure/ordinary-case/src/lib.rs",
            "#![deny(missing_docs)]\n",
        ),
    ];
    let root = input.head.get("Cargo.toml").unwrap().to_owned();
    let table = input
        .head
        .get("enforcement/layers.toml")
        .unwrap()
        .to_owned();
    // The crate exists before the change.
    let mut before = input.head.clone();
    files
        .iter()
        .for_each(|(path, text)| before.insert(*path, *text));
    let member = "members = [\"crates/pure/ordinary-case\", ";
    before.insert("Cargo.toml", root.replacen("members = [", member, 1));
    let row = "\n[crates.ordinary-case]\nfolder = \"pure\"\nmay = []\n";
    before.insert("enforcement/layers.toml", format!("{table}{row}"));
    input.base = Some(before);
    let touched = files
        .iter()
        .map(|(path, _)| *path)
        .chain(["Cargo.toml", "enforcement/layers.toml"]);
    input.changed = touched.map(str::to_owned).collect();
    assert_eq!(reported(&input), []);
    let foreign = "crates/pure/contracts/src/id.rs";
    input.changed.push(foreign.to_owned());
    assert_eq!(reported(&input), [("P-5", foreign.to_owned())]);
}

#[test]
fn a_new_exception_with_its_file_passes() {
    let mut input = unchanged();
    let file = "crates/pure/contracts/src/ordinary_case.rs";
    let code = "#[expect(clippy::exit, reason = \"ordinary case\")]\nfn stop() {}\n";
    write(&mut input, file, code);
    let lib = "crates/pure/contracts/src/lib.rs";
    edit(
        &mut input,
        lib,
        "pub mod secret;\n",
        "pub mod secret;\nmod ordinary_case;\n",
    );
    let list = "enforcement/exceptions.toml";
    let entry = format!(
        "{}\n[[place]]\nrule = \"R-10\"\nfile = \"{file}\"\nexception = \"clippy::exit\"\n\
         count = 1\nreason = \"ordinary case\"\n",
        input.head.get(list).unwrap()
    );
    write(&mut input, list, &entry);
    assert_eq!(reported(&input), []);
    let foreign = "crates/pure/contracts/src/id.rs";
    input.changed.push(foreign.to_owned());
    assert_eq!(reported(&input), [("P-5", foreign.to_owned())]);
}

/// The schema with the capability of `ordinary_case` at the choice of `who`, which may name others already.
fn named(schema: &str) -> String {
    let (head, tail) = schema.split_once("\"Who can take it.\"").unwrap();
    let (node, rest) = tail.split_once('}').unwrap();
    let entry = "\"ordinary_case\": \"ordinary_cases\"";
    let tail = if node.contains("\"x-capability\"") {
        tail.replacen('{', &format!("{{{entry}, "), 1)
    } else {
        let member = format!("\"x-capability\": {{{entry}}}, \"enum\"");
        format!("{}}}{rest}", node.replacen("\"enum\"", &member, 1))
    };
    format!("{head}\"Who can take it.\"{tail}")
}

#[test]
fn a_new_value_of_a_contract_passes_with_its_capability() {
    let mut input = unchanged();
    let schema = "contracts/errors/v2/schema.json";
    // As it is once the contract is released.
    let changes = "contracts/errors/v2/CHANGES.md";
    input.head.insert(changes, "Released.\n");
    input.base = Some(input.head.clone());
    let code = "crates/pure/contracts/src/problem/parts.rs";
    edit(
        &mut input,
        schema,
        "\"system\"",
        "\"system\", \"ordinary_case\"",
    );
    // The Rust type grows in the same change; the checks read it as part of the program, not as a file.
    input.changed.push(code.to_owned());
    assert_eq!(reported(&input), [("C-5", schema.to_owned())]);
    let from = input.head.get(schema).unwrap().to_owned();
    write(&mut input, schema, &named(&from));
    assert_eq!(reported(&input), []);
    input.changed.push("clippy.toml".to_owned());
    assert_eq!(reported(&input), [("P-5", "clippy.toml".to_owned())]);
}
