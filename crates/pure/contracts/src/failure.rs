//! The one shape of an error over HTTP (RFC 9457, `contracts/errors/v2/schema.json`).

use std::collections::BTreeMap;

use serde::{Deserialize, Deserializer, Serialize};

use crate::bounded::{List, Text};
use crate::id::OrderId;
use crate::kind::ErrorKind;

/// The longest URI reference.
pub const URI_MAX: usize = 200;
/// The longest title.
pub const TITLE_MAX: usize = 200;
/// The longest detail.
pub const DETAIL_MAX: usize = 2000;
/// The longest text id.
pub const TEXT_ID_MAX: usize = 96;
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

/// A value that does not have the form of the schema.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum Malformed {
    /// A text id is words of `a-z`, `0-9` and `_`, joined by dots.
    #[error("not a text id")]
    TextId,
    /// Too many parameters, or a name or value that is not allowed.
    #[error("not a set of text parameters")]
    Params,
    /// An HTTP error status is 400 to 599.
    #[error("not an HTTP error status")]
    Status,
}

impl Malformed {
    /// The error kind of this error.
    #[must_use]
    pub fn kind(self) -> ErrorKind {
        match self {
            Self::TextId | Self::Params | Self::Status => ErrorKind::Invalid,
        }
    }
}

fn is_word(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// The id of a text for people.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct TextId(String);

impl TextId {
    /// The id as text.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<String> for TextId {
    type Error = Malformed;

    fn try_from(text: String) -> Result<Self, Malformed> {
        let ok = text.len() <= TEXT_ID_MAX && text.split('.').all(is_word);
        if ok {
            Ok(Self(text))
        } else {
            Err(Malformed::TextId)
        }
    }
}

impl From<TextId> for String {
    fn from(id: TextId) -> Self {
        id.0
    }
}

/// The named values of a text.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "BTreeMap<String, String>",
    into = "BTreeMap<String, String>"
)]
pub struct Params(BTreeMap<String, String>);

impl TryFrom<BTreeMap<String, String>> for Params {
    type Error = Malformed;

    fn try_from(map: BTreeMap<String, String>) -> Result<Self, Malformed> {
        let name_ok = |name: &String| {
            name.len() <= PARAM_NAME_MAX
                && is_word(name)
                && name.starts_with(|c: char| c.is_ascii_lowercase())
        };
        let ok = map.len() <= PARAMS_MAX
            && map
                .iter()
                .all(|(name, value)| name_ok(name) && value.chars().count() <= PARAM_VALUE_MAX);
        if ok {
            Ok(Self(map))
        } else {
            Err(Malformed::Params)
        }
    }
}

impl From<Params> for BTreeMap<String, String> {
    fn from(params: Params) -> Self {
        params.0
    }
}

/// An HTTP error status.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "u16", into = "u16")]
pub struct HttpStatus(u16);

impl TryFrom<u16> for HttpStatus {
    type Error = Malformed;

    fn try_from(status: u16) -> Result<Self, Malformed> {
        if (400..=599).contains(&status) {
            Ok(Self(status))
        } else {
            Err(Malformed::Status)
        }
    }
}

impl From<HttpStatus> for u16 {
    fn from(status: HttpStatus) -> Self {
        status.0
    }
}

/// A text with its parameters, shown to each reader in their own language.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[serde(deny_unknown_fields)]
pub struct Message {
    /// Which text.
    #[cfg_attr(test, schemars(with = "String", length(max = TEXT_ID_MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "BTreeMap<String, String>"))]
    pub params: Params,
}

/// What is wrong with one input.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[serde(deny_unknown_fields)]
pub struct FieldError {
    /// JSON pointer to the input.
    #[cfg_attr(test, schemars(with = "String", length(max = POINTER_MAX)))]
    pub pointer: Text<POINTER_MAX>,
    /// What programs read.
    pub kind: ErrorKind,
    /// The text for people.
    #[cfg_attr(test, schemars(with = "String", length(max = TEXT_ID_MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "BTreeMap<String, String>"))]
    pub params: Params,
}

/// Reads an optional member that may be left out but may not be `null`.
fn present<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(deserializer).map(Some)
}

/// What went wrong, what was undone and what comes next.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
#[serde(deny_unknown_fields)]
pub struct Failure {
    /// URI reference of the problem type.
    #[serde(rename = "type")]
    #[cfg_attr(test, schemars(with = "String", length(max = URI_MAX)))]
    pub type_uri: Text<URI_MAX>,
    /// Short English summary of the problem type.
    #[cfg_attr(test, schemars(with = "String", length(max = TITLE_MAX)))]
    pub title: Text<TITLE_MAX>,
    /// HTTP status of the answer.
    #[cfg_attr(test, schemars(with = "u16", range(min = 400, max = 599)))]
    pub status: HttpStatus,
    /// English explanation of this occurrence. Programs never read it.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = DETAIL_MAX)))]
    pub detail: Option<Text<DETAIL_MAX>>,
    /// URI reference of this occurrence.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = URI_MAX)))]
    pub instance: Option<Text<URI_MAX>>,
    /// What programs read.
    pub kind: ErrorKind,
    /// The text for people.
    #[cfg_attr(test, schemars(with = "String", length(max = TEXT_ID_MAX)))]
    pub text_id: TextId,
    /// The values of its placeholders.
    #[cfg_attr(test, schemars(with = "BTreeMap<String, String>"))]
    pub params: Params,
    /// What was undone.
    #[cfg_attr(test, schemars(with = "Vec<Message>", length(max = MESSAGES_MAX)))]
    pub undone: List<Message, MESSAGES_MAX>,
    /// What comes next.
    #[cfg_attr(test, schemars(with = "Vec<Message>", length(max = MESSAGES_MAX)))]
    pub next: List<Message, MESSAGES_MAX>,
    /// The finer kind, such as `changed_since_plan`.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = SUB_MAX)))]
    pub sub: Option<Text<SUB_MAX>>,
    /// The order it belongs to.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "String", length(max = crate::id::ID_MAX)))]
    pub order: Option<OrderId>,
    /// Seconds after which a repetition can succeed.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "u32"))]
    pub retry_after: Option<u32>,
    /// The wrong inputs.
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    #[cfg_attr(test, schemars(with = "Vec<FieldError>", length(max = FIELDS_MAX)))]
    pub fields: Option<List<FieldError, FIELDS_MAX>>,
}

#[cfg(test)]
mod schema_tests;
