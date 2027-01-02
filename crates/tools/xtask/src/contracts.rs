//! `xtask contracts`: the schemas, their examples and their compatibility with the merge base.

mod breaking;
mod examples;
mod profile;
pub(crate) mod schema;

use crate::finding::Finding;
use crate::tree::Input;

pub(crate) fn check(input: &Input) -> Vec<Finding> {
    let mut found = profile::check(input);
    found.extend(examples::check(input));
    found.extend(breaking::check(input));
    found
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
        assert_eq!(rules, ["C-4", "C-7"]);
    }

    #[test]
    fn a_removed_contract_breaks_the_merge_base() {
        let mut input = of(&[]);
        input.base = Some(of(&[("contracts/x/v1/schema.json", SCHEMA)]).head);
        let rules: Vec<&str> = check(&input).into_iter().map(|f| f.rule).collect();
        assert_eq!(rules, ["C-5"]);
    }
}
