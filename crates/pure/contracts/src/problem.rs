//! The one shape of an error over HTTP (RFC 9457, `contracts/errors/v2/schema.json`).

mod parts;
mod values;

use serde::{Deserialize, Deserializer, Serialize};

use crate::bounded::{Chars, List, NonEmpty};
use crate::kind::ErrorKind;
use crate::unknown::{NoUnknown, UnknownFields};
use crate::word::TextId;

pub use self::parts::{FieldError, Next, Undone, Who};
pub use self::values::{HttpStatus, Params};

/// The longest URI reference.
pub const URI_MAX: usize = 200;
/// The longest title.
pub const TITLE_MAX: usize = 200;
/// The longest detail.
pub const DETAIL_MAX: usize = 2000;
/// The longest identifier of an order.
pub const ORDER_MAX: usize = 64;
/// The most parameters of one text.
pub const PARAMS_MAX: usize = 16;
/// The longest parameter name.
pub const PARAM_NAME_MAX: usize = 32;
/// The longest parameter value.
pub const PARAM_VALUE_MAX: usize = 500;
/// The most entries of `undone` and `next`.
pub const MESSAGES_MAX: usize = 32;
/// The longest sub-kind.
pub const SUB_MAX: usize = 64;
/// The most input errors.
pub const FIELDS_MAX: usize = 64;
/// The longest JSON pointer to an input.
pub const POINTER_MAX: usize = 200;
/// The longest name of an operation.
pub const OPERATION_MAX: usize = 96;
/// The longest name of the object an operation is for.
pub const TARGET_MAX: usize = 200;

/// Reads an optional member that may be left out but may not be `null`.
fn present<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(deserializer).map(Some)
}

/// What went wrong, what was undone and what comes next.
///
/// This is the strict form, which the sender and the examples use. [`ReadProblem`] reads an answer of a newer
/// version and keeps what it does not know.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[cfg_attr(test, schemars(deny_unknown_fields, rename = "Failure"))]
#[serde(bound(
    serialize = "X: Serialize + Clone",
    deserialize = "X: Deserialize<'de>"
))]
pub struct Problem<X = NoUnknown> {
    /// URI reference of the problem type.
    #[serde(rename = "type")]
    #[cfg_attr(test, schemars(with = "String", length(max = URI_MAX)))]
    pub type_uri: Chars<URI_MAX>,
    /// Short summary of the problem type.
    #[cfg_attr(test, schemars(with = "String", length(max = TITLE_MAX)))]
    pub title: Chars<TITLE_MAX>,
    /// HTTP status of the answer.
    #[cfg_attr(test, schemars(with = "u16", range(min = 400, max = 599)))]
    pub status: HttpStatus,
    /// Explanation of this occurrence. Programs never read it.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = DETAIL_MAX)))]
    pub detail: Option<Chars<DETAIL_MAX>>,
    /// URI reference of this occurrence.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = URI_MAX)))]
    pub instance: Option<Chars<URI_MAX>>,
    /// What programs read.
    pub kind: ErrorKind,
    /// The text for people.
    #[cfg_attr(test, schemars(with = "String", length(max = TextId::MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "std::collections::BTreeMap<String, String>"))]
    pub params: Params,
    /// What was undone. Empty if nothing had been changed.
    #[cfg_attr(test, schemars(with = "Vec<Undone>", length(max = MESSAGES_MAX)))]
    pub undone: List<Undone<X>, MESSAGES_MAX>,
    /// What can be done now, the best way out first. If there is nothing to do, one entry says why.
    #[cfg_attr(test, schemars(with = "Vec<Next>", length(min = 1, max = MESSAGES_MAX)))]
    pub next: NonEmpty<Next<X>, MESSAGES_MAX>,
    /// The finer kind, such as `changed_since_plan`.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = SUB_MAX)))]
    pub sub: Option<Chars<SUB_MAX>>,
    /// The order it belongs to.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = ORDER_MAX)))]
    pub order: Option<Chars<ORDER_MAX>>,
    /// Seconds after which a repetition can succeed.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "u32"))]
    pub retry_after_s: Option<u32>,
    /// The wrong inputs.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "Vec<FieldError>", length(max = FIELDS_MAX)))]
    pub fields: Option<List<FieldError<X>, FIELDS_MAX>>,
    /// Fields of a newer version.
    #[serde(flatten)]
    #[cfg_attr(test, schemars(skip))]
    pub unknown: X,
}

/// An answer as a client reads it.
pub type ReadProblem = Problem<UnknownFields>;

#[cfg(test)]
mod schema_tests;
#[cfg(test)]
mod tests;
