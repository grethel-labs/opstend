//! Canonical JSON (RFC 8785) with the smaller set of values of `formats.md` 1: the bytes of everything signed.
//!
//! Integers up to 2^53 - 1, no fraction, no `null`, no name twice, names sorted by UTF-16 units. Text is kept as
//! it is, never normalised.

mod read;
mod typed;
mod write;

use std::cmp::Ordering;
use std::collections::BTreeMap;

use serde::{Serialize, Serializer};

use crate::error::Malformed;
use crate::number::NUMBER_MAX;

pub(crate) const WHAT: Malformed = Malformed::Form {
    what: "value of canonical JSON",
};

/// A name in an object. It sorts by UTF-16 units, as RFC 8785 demands, and not by its bytes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Key(String);

impl Ord for Key {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.encode_utf16().cmp(other.0.encode_utf16())
    }
}

impl PartialOrd for Key {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Serialize for Key {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.0)
    }
}

/// Any value that signed data may hold.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(untagged)]
pub(crate) enum Value {
    Bool(bool),
    Integer(i64),
    Text(String),
    List(Vec<Value>),
    Object(BTreeMap<Key, Value>),
}

impl Value {
    /// An integer that JSON keeps exactly.
    fn signed(number: i64) -> Option<Self> {
        (number.unsigned_abs() <= NUMBER_MAX).then_some(Self::Integer(number))
    }

    fn unsigned(number: u64) -> Option<Self> {
        (number <= NUMBER_MAX).then_some(Self::Integer(number.cast_signed()))
    }
}

/// Writes `value` in canonical form.
///
/// Refused is what signed data never holds: a fraction, `null`, a number above 2^53 - 1, a name twice.
pub fn to_text<T: Serialize + ?Sized>(value: &T) -> Result<String, Malformed> {
    let mut text = String::new();
    write::value(&to_value(value)?, &mut text);
    Ok(text)
}

/// Turns `value` into the one form of its object.
pub(crate) fn to_value<T: Serialize + ?Sized>(value: &T) -> Result<Value, Malformed> {
    value.serialize(write::ToValue)
}

#[cfg(test)]
mod tests;
