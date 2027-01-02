//! What went wrong, as our programs tell it to each other. Over HTTP it becomes a [`crate::problem::Problem`].

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::error::Malformed;
use crate::kind::ErrorKind;
use crate::object_kind::Target;
use crate::opaque::OpaqueFields;
pub use crate::problem::{MESSAGES_MAX, Params, Who};
use crate::time::Seconds;
use crate::wire::opt;
use crate::word::{TextId, Word};

/// What went wrong, what was undone and what comes next.
///
/// Receipts and the answers of an agent carry it. During an update the other side may be newer, so unknown
/// fields are kept and not refused (C-3): a refused receipt would leave its step open.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Failure {
    /// What programs read.
    pub kind: ErrorKind,
    /// The finer kind, such as `changed_since_plan`.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub sub: Option<Word>,
    /// The text for people.
    pub text_id: TextId,
    /// The values of its placeholders.
    pub params: Params,
    /// What was undone. Empty if nothing had been changed.
    pub undone: List<Undone, MESSAGES_MAX>,
    /// What can be done now, the best way out first.
    pub next: List<Next, MESSAGES_MAX>,
    /// After how long a repetition can succeed.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub retry_after_s: Option<Seconds>,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

impl Failure {
    /// A failure that changed nothing and names no way out yet.
    #[must_use]
    pub fn new(kind: ErrorKind, text_id: TextId) -> Self {
        Self {
            kind,
            sub: None,
            text_id,
            params: Params::default(),
            undone: List::default(),
            next: List::default(),
            retry_after_s: None,
            unknown: OpaqueFields::default(),
        }
    }
}

/// Something that was taken back, or that stayed changed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Undone {
    /// Which text.
    pub text_id: TextId,
    /// The values of its placeholders.
    pub params: Params,
    /// `false` names something that stayed changed.
    pub complete: bool,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// One way out.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Next {
    /// Who can take it.
    pub who: Who,
    /// Which text.
    pub text_id: TextId,
    /// The values of its placeholders.
    pub params: Params,
    /// The operation that helps.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub operation: Option<Word>,
    /// What the operation is for.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub target: Option<Target>,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// A check said no. It has no text, because the caller knows what was checked.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error, Serialize, Deserialize)]
#[error("refused: {kind:?} {}", sub.as_ref().map_or("", Word::as_str))]
#[serde(deny_unknown_fields)]
pub struct Refused {
    /// What programs read.
    pub kind: ErrorKind,
    /// The finer kind.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub sub: Option<Word>,
}

impl Refused {
    /// A signature does not fit what it stands under.
    #[must_use]
    pub fn signature() -> Self {
        Self {
            kind: ErrorKind::Rejected,
            sub: Some(crate::word!("signature")),
        }
    }
}

impl From<Malformed> for Refused {
    fn from(malformed: Malformed) -> Self {
        Self {
            kind: malformed.kind(),
            sub: None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Failure;
    use crate::kind::ErrorKind;
    use crate::wire::tests::{comes_back, refuses};

    #[test]
    fn a_failure_always_names_what_was_undone_and_what_comes_next() {
        let text = r#"{"kind":"gone","text_id":"image.gone","params":{},"undone":[],"next":[]}"#;
        let read: Failure = comes_back(text);
        assert_eq!(read, Failure::new(ErrorKind::Gone, read.text_id.clone()));
        refuses::<Failure>(r#"{"kind":"gone","text_id":"image.gone","params":{},"undone":[]}"#);
    }

    #[test]
    fn a_field_of_a_newer_version_is_kept_at_every_place() {
        let text = concat!(
            r#"{"kind":"failed","text_id":"a.b","params":{},"#,
            r#""undone":[{"text_id":"a.c","params":{},"complete":true,"later":1}],"#,
            r#""next":[{"who":"system","text_id":"a.d","params":{},"later":[2]}],"later":{"x":3}}"#
        );
        let read: Failure = comes_back(text);
        assert!(!read.unknown.is_empty());
    }

    #[test]
    fn a_way_out_names_the_operation_and_its_target() {
        comes_back::<Failure>(
            r#"{"kind":"conflict","sub":"stale_epoch","text_id":"a.b","params":{"epoch":"3"},"undone":[{"text_id":"a.c","params":{},"complete":false}],"next":[{"who":"person","text_id":"a.d","params":{},"operation":"start","target":{"kind":"Application","uid":"a0a0a0a0-0000-4000-8000-000000000005"}}],"retry_after_s":5}"#,
        );
    }
}
