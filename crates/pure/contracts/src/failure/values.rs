//! The checked values of a failure.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use super::{PARAM_NAME_MAX, PARAM_VALUE_MAX, PARAMS_MAX, TEXT_ID_MAX};
use crate::kind::ErrorKind;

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
