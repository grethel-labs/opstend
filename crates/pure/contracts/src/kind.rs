//! The error kinds that programs read.

use serde::{Deserialize, Serialize};

/// What went wrong, as programs see it. Text for people is chosen by a text id, never by this.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[serde(rename_all = "snake_case")]
pub enum ErrorKind {
    /// The request is not well formed.
    Invalid,
    /// This system cannot do it.
    Unsupported,
    /// The caller may not do it.
    Denied,
    /// A person has to approve first.
    NeedsApproval,
    /// The object does not exist.
    NotFound,
    /// The object changed meanwhile.
    Conflict,
    /// A limit is full, try later.
    Busy,
    /// The other side cannot be reached.
    Unavailable,
    /// The other side refused.
    Rejected,
    /// It ended and does not come back.
    Gone,
    /// The other side is too old for this.
    TooOld,
    /// A deadline passed.
    Timeout,
    /// Somebody stopped it.
    Aborted,
    /// It failed for another reason.
    Failed,
}

impl ErrorKind {
    /// Every kind, in the order of the declaration.
    pub const ALL: [Self; 14] = [
        Self::Invalid,
        Self::Unsupported,
        Self::Denied,
        Self::NeedsApproval,
        Self::NotFound,
        Self::Conflict,
        Self::Busy,
        Self::Unavailable,
        Self::Rejected,
        Self::Gone,
        Self::TooOld,
        Self::Timeout,
        Self::Aborted,
        Self::Failed,
    ];
}

#[cfg(test)]
mod tests {
    use super::ErrorKind;
    use std::collections::BTreeSet;

    #[test]
    fn all_lists_fourteen_different_kinds() {
        let kinds: BTreeSet<ErrorKind> = ErrorKind::ALL.into_iter().collect();
        assert_eq!(kinds.len(), 14);
    }

    #[test]
    fn a_kind_is_written_in_snake_case() {
        let written = serde_json::to_string(&ErrorKind::NeedsApproval).unwrap();
        assert_eq!(written, "\"needs_approval\"");
    }
}
