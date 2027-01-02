//! Identifiers. Each kind of object has its own type, so two of them cannot be swapped.

use serde::{Deserialize, Serialize};

use crate::kind::ErrorKind;

/// The longest identifier, in bytes.
pub const ID_MAX: usize = 64;

/// A text that is not a valid identifier.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("not a valid {what} identifier")]
pub struct InvalidId {
    what: &'static str,
}

impl InvalidId {
    /// The error kind of this error.
    #[must_use]
    pub fn kind(&self) -> ErrorKind {
        ErrorKind::Invalid
    }
}

fn is_id(text: &str) -> bool {
    let head = text
        .bytes()
        .next()
        .is_some_and(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
    head && text.len() <= ID_MAX
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

macro_rules! id_type {
    ($(#[$doc:meta])* $name:ident, $what:literal) => {
        $(#[$doc])*
        ///
        /// 1 to 64 bytes of `a-z`, `0-9` and `-`, not starting with `-`.
        #[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
        #[serde(try_from = "String", into = "String")]
        pub struct $name(String);

        impl $name {
            /// The identifier as text.
            #[must_use]
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl TryFrom<String> for $name {
            type Error = InvalidId;

            fn try_from(text: String) -> Result<Self, InvalidId> {
                if is_id(&text) { Ok(Self(text)) } else { Err(InvalidId { what: $what }) }
            }
        }

        impl From<$name> for String {
            fn from(id: $name) -> Self {
                id.0
            }
        }

        impl std::fmt::Display for $name {
            fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str(&self.0)
            }
        }
    };
}

id_type!(
    /// Identifies a node.
    NodeId,
    "node"
);
id_type!(
    /// Identifies an order.
    OrderId,
    "order"
);
id_type!(
    /// Identifies an application.
    ApplicationId,
    "application"
);
id_type!(
    /// Identifies an instance.
    InstanceId,
    "instance"
);

#[cfg(test)]
mod tests {
    use super::{ID_MAX, NodeId};

    fn parse(text: &str) -> bool {
        NodeId::try_from(text.to_owned()).is_ok()
    }

    #[test]
    fn an_identifier_of_letters_digits_and_dashes_is_accepted() {
        assert!(parse("node-1"));
        assert!(parse(&"a".repeat(ID_MAX)));
    }

    #[test]
    fn other_texts_are_refused() {
        for text in [
            "",
            "-a",
            "A",
            "a b",
            "a_b",
            "\u{e4}",
            &"a".repeat(ID_MAX + 1),
        ] {
            assert!(!parse(text), "{text:?}");
        }
    }

    #[test]
    fn reading_json_checks_the_identifier() {
        assert!(serde_json::from_str::<NodeId>("\"Bad Name\"").is_err());
    }
}
