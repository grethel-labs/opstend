//! What somebody wants to have different. An order holds 1 to 64 changes.

use serde::{Deserialize, Serialize};

use crate::bounded::{Chars, List, NonEmpty};
use crate::number::Revision;
use crate::object_kind::{KindName, Target};
use crate::opaque::OpaqueFields;
use crate::problem::POINTER_MAX;
use crate::wire::opt;
use crate::word::{Name, Word};

/// The changes of one order.
pub type Changes = NonEmpty<Change, 64>;

/// One change. The area turns it into its own strict type before it plans.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Change {
    /// A new object.
    Create {
        /// Of which kind.
        object_kind: KindName,
        /// Its name.
        name: Name,
        /// What is wanted of it.
        spec: OpaqueFields,
    },
    /// Another `spec`.
    Update {
        /// Of which object.
        target: Target,
        /// The revision that was seen.
        expected: Revision,
        /// The fields that get another value, merged as RFC 7396 says.
        patch: OpaqueFields,
        /// The fields that go away, as JSON pointers. RFC 7396 writes them as `null`, which a signed form refuses.
        remove: List<Chars<POINTER_MAX>>,
    },
    /// The end of an object.
    Delete {
        /// Which object.
        target: Target,
        /// The revision that was seen.
        expected: Revision,
        /// Its data stays.
        keep_data: bool,
    },
    /// An operation on an object.
    Invoke {
        /// Which object.
        target: Target,
        /// The revision that was seen, if it matters.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        expected: Option<Revision>,
        /// What to do.
        operation: Word,
        /// With which input.
        input: OpaqueFields,
    },
}

#[cfg(test)]
mod tests {
    use super::{Change, Changes};
    use crate::wire::tests::{comes_back, refuses, with_unknown};

    const APP: &str = r#"{"kind":"Application","uid":"0a0a0a0a-0000-4000-8000-000000000001"}"#;

    fn changes() -> [String; 4] {
        [
            r#"{"kind":"create","object_kind":"Application","name":"web","spec":{"run":"running"}}"#.to_owned(),
            format!(
                r#"{{"kind":"update","target":{APP},"expected":7,"patch":{{"a":1}},"remove":["/note"]}}"#
            ),
            format!(r#"{{"kind":"delete","target":{APP},"expected":7,"keep_data":true}}"#),
            format!(r#"{{"kind":"invoke","target":{APP},"operation":"restart","input":{{}}}}"#),
        ]
    }

    #[test]
    fn a_change_has_nothing_unknown_and_no_null() {
        for text in changes() {
            let change: Change = comes_back(&text);
            refuses::<Change>(&with_unknown(&change, ""));
        }
        let [_, update, ..] = changes();
        refuses::<Change>(&update.replace(r#"{"a":1}"#, r#"{"a":null}"#));
    }

    #[test]
    fn an_order_holds_1_to_64_changes() {
        let list = |count| format!("[{}]", vec![changes()[0].clone(); count].join(","));
        refuses::<Changes>(&list(0));
        comes_back::<Changes>(&list(64));
        refuses::<Changes>(&list(65));
    }
}
