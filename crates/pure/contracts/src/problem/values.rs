//! The checked values of a failure.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use super::{PARAM_NAME_MAX, PARAM_VALUE_MAX, PARAMS_MAX};
use crate::error::Malformed;

fn is_word(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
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
            Err(Malformed::Form {
                what: "set of text parameters",
            })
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
            Err(Malformed::Form {
                what: "HTTP error status",
            })
        }
    }
}

impl From<HttpStatus> for u16 {
    fn from(status: HttpStatus) -> Self {
        status.0
    }
}
