//! `xtask contracts`: the schemas, their examples and their compatibility with the merge base.

mod breaking;
mod examples;
mod profile;
mod released;
pub(crate) mod schema;

use crate::finding::Finding;
use crate::tree::Input;

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let mut found = profile::check(input);
    found.extend(examples::check(input));
    found.extend(breaking::check(input));
    found.extend(released::check(input));
    found
}

pub(crate) fn release(input: &Input) -> Vec<Finding> {
    released::release(input)
}

#[cfg(test)]
mod tests {
    use super::check;
    use crate::tree::of;

    const SCHEMA: &str = r#"{"$schema":"https://json-schema.org/draft/2020-12/schema","title":"T",
        "description":"d","type":"object","additionalProperties":false,
        "properties":{"size":{"description":"d","type":"integer"}}}"#;

    #[test]
    fn a_contract_is_checked_for_its_profile_and_its_examples() {
        let input = of(&[("contracts/x/v1/schema.json", SCHEMA)]);
        let rules: Vec<&str> = check(&input).into_iter().map(|f| f.rule).collect();
        assert_eq!(rules, ["C-4", "C-7", "C-5"]);
    }

    /// What the gate says to a contract that loses a field and an example, with these lines in `CHANGES.md`.
    fn shrunk(before: &str, after: &str) -> Vec<&'static str> {
        let changes = "contracts/x/v1/CHANGES.md";
        let good = "contracts/x/v1/good/a.json";
        let base = [
            ("contracts/x/v1/schema.json", SCHEMA),
            (good, r#"{"size":1}"#),
            (changes, before),
        ];
        let mut input = of(&[(changes, after)]);
        input.base = Some(of(&base).head);
        check(&input).into_iter().map(|f| f.rule).collect()
    }

    #[test]
    fn only_the_merge_base_frees_a_version() {
        let (open, fixed) = ("# x\n\nNot released.\n", "# x\n\nReleased.\n");
        assert!(shrunk(open, open).is_empty());
        assert!(shrunk(open, fixed).is_empty());
        assert_eq!(shrunk(fixed, fixed), ["C-7", "C-5"]);
        assert_eq!(shrunk("# x\n", open), ["C-7", "C-5"]);
        assert_eq!(shrunk(fixed, open), ["C-7", "C-5", "C-5"]);
        assert_eq!(shrunk(open, "# x\n"), ["C-5"]);
    }

    #[test]
    fn a_release_ships_only_released_versions() {
        let rules = |text| super::release(&of(&[("contracts/x/v1/CHANGES.md", text)])).len();
        assert_eq!(rules("Released.\n"), 0);
        assert_eq!(rules("Not released.\n"), 1);
        assert_eq!(rules("# x\n"), 1);
    }

    #[test]
    fn a_removed_contract_breaks_the_merge_base() {
        let mut input = of(&[]);
        input.base = Some(of(&[("contracts/x/v1/schema.json", SCHEMA)]).head);
        let rules: Vec<&str> = check(&input).into_iter().map(|f| f.rule).collect();
        assert_eq!(rules, ["C-5"]);
    }
}
