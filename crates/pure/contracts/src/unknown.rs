//! Fields of an object that this version does not know (C-3).
//!
//! A type that a newer version may have written is generic over what it does with such fields: the strict form
//! refuses them with [`NoUnknown`], the reading form keeps them in [`UnknownFields`] and writes them back.

use std::collections::BTreeMap;
use std::fmt;

use serde::de::{Error, IgnoredAny, MapAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};

/// A value of a newer version. Pure code passes it on and never reads it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
enum Any {
    Null(()),
    Bool(bool),
    Unsigned(u64),
    Signed(i64),
    Float(f64),
    Text(String),
    List(Vec<Any>),
    Object(BTreeMap<String, Any>),
}

/// The unknown fields of an object, kept as they came.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct UnknownFields(BTreeMap<String, Any>);

impl UnknownFields {
    /// Whether there was no unknown field.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

/// No unknown field: reading one is an error.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct NoUnknown {}

struct NoFields;

impl<'de> Visitor<'de> for NoFields {
    type Value = NoUnknown;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("an object without unknown fields")
    }

    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<NoUnknown, A::Error> {
        match map.next_entry::<String, IgnoredAny>()? {
            Some((name, _)) => Err(A::Error::custom(format_args!("unknown field `{name}`"))),
            None => Ok(NoUnknown {}),
        }
    }
}

impl<'de> Deserialize<'de> for NoUnknown {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_map(NoFields)
    }
}
