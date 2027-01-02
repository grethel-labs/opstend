//! `xtask rules`: what no compiler or linter of ours checks.

mod alone;
mod docs;
mod exceptions;
mod markers;
mod rust;
mod settings;
mod web;

use crate::finding::Finding;
use crate::tree::Input;

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let mut found = exceptions::check(input);
    found.extend(rust::check(input));
    found.extend(web::check(input));
    found.extend(docs::check(input));
    found.extend(settings::check(input));
    found.extend(alone::check(input));
    found.extend(markers::check(input));
    found
}

#[cfg(test)]
mod tests {
    use super::{alone, docs, exceptions, settings, web};
    use crate::tree::of;

    #[test]
    fn an_exception_is_counted_against_the_list() {
        let code = "#[expect(clippy::unwrap_used, reason = \"x\")]\nfn a() {}\n";
        assert_eq!(exceptions::check(&of(&[("a.rs", code)])).len(), 1);
        let list = "[[place]]\nrule = \"R-10\"\nfile = \"a.rs\"\nexception = \"clippy::unwrap_used\"\n\
            count = 1\nreason = \"x\"\n";
        let input = of(&[("a.rs", code), ("enforcement/exceptions.toml", list)]);
        assert_eq!(exceptions::check(&input), []);
    }

    #[test]
    fn a_call_of_expect_is_not_an_exception() {
        assert_eq!(
            exceptions::check(&of(&[("a.rs", "fn a() { b.expect(\"c\"); }")])),
            []
        );
    }

    #[test]
    fn an_anchor_is_not_a_colour_and_a_link_to_a_folder_is_alive() {
        assert_eq!(
            web::check(&of(&[("web/src/a.ts", "const a = \"#added\";")])),
            []
        );
        let files = [("a.md", "[d](docs/)"), ("docs/b.md", "")];
        assert_eq!(docs::check(&of(&files)), []);
    }

    #[test]
    fn the_gate_may_change_with_its_violations_but_product_code_may_not() {
        let found = |code: &str| {
            let mut input = of(&[]);
            input.base = Some(of(&[("enforcement/exceptions.toml", "")]).head);
            input.changed = vec!["enforcement/words.toml".to_owned(), code.to_owned()];
            alone::check(&input)
                .iter()
                .filter(|f| f.rule == "P-5")
                .count()
        };
        assert_eq!(found("crates/tools/xtask/src/main.rs"), 0);
        assert_eq!(found("crates/pure/contracts/src/id.rs"), 1);
    }

    #[test]
    fn missing_settings_are_reported() {
        assert_eq!(settings::check(&of(&[])).len(), 3);
    }
}
