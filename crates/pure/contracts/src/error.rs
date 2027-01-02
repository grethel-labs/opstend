//! The one error of this crate: a value that cannot be built.

use crate::kind::ErrorKind;

/// A value that does not have the form of its type.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, thiserror::Error)]
pub enum Malformed {
    /// The characters or the order of the parts are wrong.
    #[error("not a valid {what}")]
    Form {
        /// What it should have been.
        what: &'static str,
    },
    /// Longer than the type allows. It is refused, never shortened.
    #[error("longer than the maximum of {max}")]
    TooLong {
        /// The maximum, in the unit of the type.
        max: usize,
    },
}

impl Malformed {
    /// The error kind of this error.
    #[must_use]
    pub fn kind(self) -> ErrorKind {
        match self {
            Self::Form { .. } | Self::TooLong { .. } => ErrorKind::Invalid,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Malformed;
    use crate::kind::ErrorKind;

    #[test]
    fn every_malformed_value_is_invalid() {
        let all = [
            Malformed::Form { what: "name" },
            Malformed::TooLong { max: 1 },
        ];
        assert!(all.iter().all(|e| e.kind() == ErrorKind::Invalid));
    }
}
