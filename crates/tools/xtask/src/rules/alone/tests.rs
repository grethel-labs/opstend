//! What P-5 lets travel beside product code, and what it does not.

use super::check;
use crate::tree::{Input, of};

const EXCEPTIONS: &str = "enforcement/exceptions.toml";
const LAYERS: &str = "enforcement/layers.toml";
const PROOFS: &str = "docs/architecture/enforcement.md";
const PRODUCT: &str = "crates/base/a/src/lib.rs";

const PLANNED: &str = "[crates.a]\nfolder = \"base\"\nplanned = true\n";

/// The files P-5 reports for a change from `before` to `after`.
fn refused(before: &[(&str, &str)], after: &[(&str, &str)]) -> Vec<String> {
    let mut base = of(&[(EXCEPTIONS, "")]).head;
    before
        .iter()
        .for_each(|(path, text)| base.insert(*path, *text));
    let mut input: Input = of(before);
    after
        .iter()
        .for_each(|(path, text)| input.head.insert(*path, *text));
    input.base = Some(base);
    input.changed = after.iter().map(|(path, _)| (*path).to_owned()).collect();
    check(&input).into_iter().map(|f| f.file).collect()
}

fn place(file: &str, count: u32) -> String {
    format!(
        "[[place]]\nrule = \"R-22\"\nfile = \"{file}\"\nexception = \"x\"\ncount = {count}\n\
         reason = \"y\"\n"
    )
}

#[test]
fn the_end_of_planned_travels_with_its_crate_only() {
    let before = [(LAYERS, PLANNED)];
    let after = (LAYERS, "[crates.a]\nfolder = \"base\"\n");
    assert!(refused(&before, &[after, (PRODUCT, "")]).is_empty());
    let other = "crates/base/b/src/lib.rs";
    assert_eq!(
        refused(&before, &[after, (PRODUCT, ""), (other, "")]),
        [other]
    );
    assert_eq!(refused(&before, &[after, (other, "")]), [LAYERS]);
}

#[test]
fn a_changed_row_comes_alone() {
    let before = [(LAYERS, PLANNED)];
    for after in [
        "[crates.a]\nfolder = \"edge\"\nplanned = true\n",
        "[crates.a]\nfolder = \"edge\"\n",
    ] {
        assert_eq!(
            refused(&before, &[(LAYERS, after), (PRODUCT, "")]),
            [LAYERS]
        );
    }
}

#[test]
fn a_removed_row_travels_with_the_deletion_of_its_crate() {
    let row = "[crates.a]\nfolder = \"base\"\n";
    let found = |left: &[&str], changed: &[&str]| {
        let mut input = of(&[(LAYERS, "[crates]\n")]);
        left.iter().for_each(|path| input.head.insert(*path, ""));
        let mut base = of(&[(EXCEPTIONS, ""), (LAYERS, row), (PRODUCT, "")]).head;
        left.iter().for_each(|path| base.insert(*path, ""));
        input.base = Some(base);
        input.changed = changed.iter().map(|p| (*p).to_owned()).collect();
        let files = check(&input).into_iter().map(|f| f.file);
        files.collect::<Vec<_>>()
    };
    let other = "crates/base/b/src/lib.rs";
    assert!(found(&[], &[LAYERS, PRODUCT]).is_empty());
    assert_eq!(found(&[other], &[LAYERS, PRODUCT, other]), [other]);
    // Without the deletion the row may not go beside product code.
    assert_eq!(found(&[PRODUCT, other], &[LAYERS, other]), [LAYERS]);
}

#[test]
fn a_new_place_travels_with_its_file_and_the_line_that_includes_it() {
    let file = "crates/base/a/src/clock.rs";
    let list = place(file, 1);
    let before = [(PRODUCT, "mod b;\n")];
    let included = (PRODUCT, "mod b;\nmod clock;\n");
    let after = [(EXCEPTIONS, list.as_str()), (file, ""), included];
    assert!(refused(&before, &after).is_empty());
    let more = (PRODUCT, "mod b;\nmod clock;\nfn more() {}\n");
    assert_eq!(
        refused(&before, &[(EXCEPTIONS, list.as_str()), (file, ""), more]),
        [PRODUCT]
    );
    let grown = place(file, 2);
    let other = "crates/base/a/src/other.rs";
    let found = refused(
        &[(EXCEPTIONS, list.as_str())],
        &[(EXCEPTIONS, grown.as_str()), (file, ""), (other, "")],
    );
    assert_eq!(found, [other]);
}

#[test]
fn removed_and_lowered_exceptions_travel_with_the_repair() {
    let two = place("crates/base/a/src/lib.rs", 2);
    let one = place("crates/base/a/src/lib.rs", 1);
    for after in [one.as_str(), ""] {
        let found = refused(
            &[(EXCEPTIONS, two.as_str())],
            &[(EXCEPTIONS, after), (PRODUCT, "")],
        );
        assert!(found.is_empty(), "{found:?}");
    }
}

#[test]
fn the_proof_column_and_the_lock_file_of_the_violations_travel() {
    let before = [(PROOFS, "text\n| R-1 | tool | to build |\n")];
    let proven = (PROOFS, "text\n| R-1 | tool | shown |\n");
    let lock = ("enforcement/violations/rust/Cargo.lock", "");
    assert!(refused(&before, &[proven, lock, (PRODUCT, "")]).is_empty());
    let changed = (PROOFS, "text\n| R-1 | another tool | shown |\n");
    assert_eq!(refused(&before, &[changed, (PRODUCT, "")]), [PROOFS]);
}

#[test]
fn a_dependency_is_no_setting_but_a_lint_is() {
    let manifest = "[workspace.lints.rust]\nunsafe_code = \"forbid\"\n";
    let before = [("Cargo.toml", manifest)];
    let added = format!("{manifest}[workspace.dependencies]\nserde = \"1\"\n");
    assert!(refused(&before, &[("Cargo.toml", &added), (PRODUCT, "")]).is_empty());
    let weaker = "[workspace.lints.rust]\nunsafe_code = \"allow\"\n";
    let found = refused(&before, &[("Cargo.toml", weaker), (PRODUCT, "")]);
    assert_eq!(found, ["Cargo.toml"]);
}
