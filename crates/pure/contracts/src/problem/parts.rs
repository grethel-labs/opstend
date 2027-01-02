//! The entries of the lists of a failure.

use serde::{Deserialize, Serialize};

use super::{OPERATION_MAX, POINTER_MAX, Params, TARGET_MAX, present};
use crate::bounded::Chars;
use crate::kind::ErrorKind;
use crate::unknown::NoUnknown;
use crate::word::TextId;

/// Something that was taken back, or that stayed changed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[cfg_attr(test, schemars(deny_unknown_fields, rename = "Undone"))]
pub struct Undone<X = NoUnknown> {
    /// Which text.
    #[cfg_attr(test, schemars(with = "String", length(max = TextId::MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "std::collections::BTreeMap<String, String>"))]
    pub params: Params,
    /// `false` names something that stayed changed.
    pub complete: bool,
    /// Fields of a newer version.
    #[serde(flatten)]
    #[cfg_attr(test, schemars(skip))]
    pub unknown: X,
}

/// Who can take a way out.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[serde(rename_all = "snake_case")]
pub enum Who {
    /// The person who asked.
    Person,
    /// An administrator.
    Administrator,
    /// A program of the caller.
    Program,
    /// OpsTend itself.
    System,
    /// There is nothing to do, and the text says why.
    Nobody,
}

/// One way out.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[cfg_attr(test, schemars(deny_unknown_fields, rename = "Next"))]
pub struct Next<X = NoUnknown> {
    /// Who can take it.
    pub who: Who,
    /// Which text.
    #[cfg_attr(test, schemars(with = "String", length(max = TextId::MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "std::collections::BTreeMap<String, String>"))]
    pub params: Params,
    /// The operation that helps.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = OPERATION_MAX)))]
    pub operation: Option<Chars<OPERATION_MAX>>,
    /// What the operation is for.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = TARGET_MAX)))]
    pub target: Option<Chars<TARGET_MAX>>,
    /// Fields of a newer version.
    #[serde(flatten)]
    #[cfg_attr(test, schemars(skip))]
    pub unknown: X,
}

/// What is wrong with one input.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[cfg_attr(test, schemars(deny_unknown_fields, rename = "FieldError"))]
pub struct FieldError<X = NoUnknown> {
    /// JSON pointer to the input.
    #[cfg_attr(test, schemars(with = "String", length(max = POINTER_MAX)))]
    pub pointer: Chars<POINTER_MAX>,
    /// What programs read.
    pub kind: ErrorKind,
    /// The text for people.
    #[cfg_attr(test, schemars(with = "String", length(max = TextId::MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "std::collections::BTreeMap<String, String>"))]
    pub params: Params,
    /// Fields of a newer version.
    #[serde(flatten)]
    #[cfg_attr(test, schemars(skip))]
    pub unknown: X,
}
