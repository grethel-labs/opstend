//! An object whose fields this code does not read: the `spec` of a change, the content of a ledger entry, or the
//! fields of a newer version.

use std::collections::BTreeMap;

use serde::de::DeserializeOwned;
use serde::{Deserialize, Deserializer, Serialize};

use crate::canonical::{self, Key, Value};
use crate::error::Malformed;

/// A canonical JSON object of at most 64 KB. Pure code passes it on and never reads it. The one exception is the content
/// of a ledger entry, which every node judges itself: [`EntryBody::content_as`](crate::ledger::EntryBody::content_as).
///
/// ```compile_fail,E0599
/// use opstend_contracts::opaque::OpaqueFields;
/// let fields = OpaqueFields::default();
/// let value = fields.get("name");
/// ```
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct OpaqueFields(BTreeMap<Key, Value>);

impl OpaqueFields {
    /// The longest object, in bytes of its canonical form.
    pub const MAX: usize = 64 * 1024;

    /// The fields of a value of ours, which must be an object.
    pub fn of<T: Serialize + ?Sized>(value: &T) -> Result<Self, Malformed> {
        match canonical::to_value(value)? {
            Value::Object(fields) => Self::checked(fields),
            Value::Bool(_) | Value::Integer(_) | Value::Text(_) | Value::List(_) => {
                Err(Malformed::Form { what: "object" })
            }
        }
    }

    fn checked(fields: BTreeMap<Key, Value>) -> Result<Self, Malformed> {
        let fields = Self(fields);
        if canonical::to_text(&fields)?.len() > Self::MAX {
            return Err(Malformed::TooLong { max: Self::MAX });
        }
        Ok(fields)
    }

    /// Reads the fields as a type of ours.
    pub(crate) fn read<T: DeserializeOwned>(&self) -> Result<T, Malformed> {
        T::deserialize(Value::Object(self.0.clone()))
    }

    /// Whether there is no field.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

impl<'de> Deserialize<'de> for OpaqueFields {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let fields = match Value::deserialize(deserializer)? {
            Value::Object(fields) => Self::checked(fields),
            Value::Bool(_) | Value::Integer(_) | Value::Text(_) | Value::List(_) => {
                Err(Malformed::Form { what: "object" })
            }
        };
        fields.map_err(serde::de::Error::custom)
    }
}

#[cfg(test)]
mod tests {
    use super::OpaqueFields;
    use crate::wire::tests::{comes_back, refuses};

    #[test]
    fn an_object_comes_back_and_anything_else_is_refused() {
        comes_back::<OpaqueFields>(r#"{"a":{"b":[1,"x",true]}}"#);
        refuses::<OpaqueFields>("[]");
        refuses::<OpaqueFields>(r#"{"a":null}"#);
        refuses::<OpaqueFields>(r#"{"a":0.5}"#);
        refuses::<OpaqueFields>(r#"{"a":1,"a":1}"#);
        assert!(OpaqueFields::of("text").is_err());
    }

    #[test]
    fn an_object_of_more_than_64_kb_is_refused() {
        // `{"a":"` and `"}` are 8 bytes.
        let object = |length: usize| format!(r#"{{"a":"{}"}}"#, "x".repeat(length));
        comes_back::<OpaqueFields>(&object(OpaqueFields::MAX - 8));
        refuses::<OpaqueFields>(&object(OpaqueFields::MAX - 7));
    }
}
