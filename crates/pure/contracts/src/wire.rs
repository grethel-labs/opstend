//! What the types need to be written as one JSON text.

/// Gives a type with `Display` and `TryFrom<&str>` its form as one JSON text. Generic parameters stand in
/// brackets before it.
macro_rules! as_text {
    ([$($generics:tt)*] $name:ty) => {
        impl<$($generics)*> TryFrom<String> for $name {
            type Error = crate::error::Malformed;

            fn try_from(text: String) -> Result<Self, Self::Error> {
                Self::try_from(text.as_str())
            }
        }

        impl<$($generics)*> serde::Serialize for $name {
            fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                serializer.collect_str(self)
            }
        }

        impl<'de, $($generics)*> serde::Deserialize<'de> for $name {
            fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                let text = <String as serde::Deserialize>::deserialize(deserializer)?;
                Self::try_from(text).map_err(serde::de::Error::custom)
            }
        }
    };
}

pub(crate) use as_text;

/// A checked text with a fixed alphabet.
macro_rules! checked_text {
    ($(#[$doc:meta])* $name:ident, $what:literal, $max:expr, $valid:expr) => {
        $(#[$doc])*
        #[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
        pub struct $name(String);

        impl $name {
            /// The longest value, in bytes.
            pub const MAX: usize = $max;

            /// The value as text.
            #[must_use]
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl TryFrom<&str> for $name {
            type Error = crate::error::Malformed;

            fn try_from(text: &str) -> Result<Self, Self::Error> {
                if text.len() > Self::MAX {
                    return Err(crate::error::Malformed::TooLong { max: Self::MAX });
                }
                let valid: fn(&str) -> bool = $valid;
                if text.is_empty() || !valid(text) {
                    return Err(crate::error::Malformed::Form { what: $what });
                }
                Ok(Self(text.to_owned()))
            }
        }

        impl std::fmt::Display for $name {
            fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str(&self.0)
            }
        }

        crate::wire::as_text!([] $name);
    };
}

pub(crate) use checked_text;

/// A variant with one unnamed value: `{"kind": "...", "value": ...}`. For `#[serde(with = "value")]`.
pub(crate) mod value {
    use serde::{Deserialize, Deserializer, Serialize, Serializer};

    #[derive(Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct One<T> {
        value: T,
    }

    pub(crate) fn serialize<T: Serialize, S: Serializer>(
        value: &T,
        serializer: S,
    ) -> Result<S::Ok, S::Error> {
        One { value }.serialize(serializer)
    }

    pub(crate) fn deserialize<'de, T: Deserialize<'de>, D: Deserializer<'de>>(
        deserializer: D,
    ) -> Result<T, D::Error> {
        One::deserialize(deserializer).map(|one| one.value)
    }
}

/// A variant without fields in a choice that has others: `{"kind": "..."}`. For `#[serde(with = "empty")]`.
/// Without it serde would accept unknown fields beside it.
pub(crate) mod empty {
    use serde::{Deserialize, Deserializer, Serialize, Serializer};

    #[derive(Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Nothing {}

    pub(crate) fn serialize<S: Serializer>(serializer: S) -> Result<S::Ok, S::Error> {
        Nothing {}.serialize(serializer)
    }

    pub(crate) fn deserialize<'de, D: Deserializer<'de>>(deserializer: D) -> Result<(), D::Error> {
        Nothing::deserialize(deserializer).map(|Nothing {}| ())
    }
}

/// A member that may be missing but not `null`. For `#[serde(default, with = "opt", skip_serializing_if =
/// "Option::is_none")]`.
pub(crate) mod opt {
    use serde::{Deserialize, Deserializer, Serialize, Serializer};

    pub(crate) fn serialize<T: Serialize, S: Serializer>(
        value: &Option<T>,
        serializer: S,
    ) -> Result<S::Ok, S::Error> {
        value.serialize(serializer)
    }

    pub(crate) fn deserialize<'de, T: Deserialize<'de>, D: Deserializer<'de>>(
        deserializer: D,
    ) -> Result<Option<T>, D::Error> {
        T::deserialize(deserializer).map(Some)
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use serde::Serialize;
    use serde::de::DeserializeOwned;

    /// Reads the text and expects the same text back.
    #[track_caller]
    pub(crate) fn comes_back<T: DeserializeOwned + Serialize>(text: &str) -> T {
        let read: T = serde_json::from_str(text).unwrap();
        let same = serde_json::to_string(&read).unwrap() == text;
        assert!(same, "{} came back changed", std::any::type_name::<T>());
        read
    }

    /// The JSON of a value with something else at one place, such as `/steps/0/name`. The place may be new.
    pub(crate) fn changed<T: Serialize>(value: &T, place: &str, new: impl Serialize) -> String {
        let mut json = serde_json::to_value(value).unwrap();
        let (around, last) = place.rsplit_once('/').unwrap();
        let around = json.pointer_mut(around).expect(place);
        match last.parse::<usize>() {
            Ok(index) => around[index] = serde_json::to_value(new).unwrap(),
            Err(_name) => around[last] = serde_json::to_value(new).unwrap(),
        }
        json.to_string()
    }

    /// The JSON of a value with an unknown field at one place.
    pub(crate) fn with_unknown<T: Serialize>(value: &T, place: &str) -> String {
        let mut json = serde_json::to_value(value).unwrap();
        json.pointer_mut(place).expect(place)["later"] = 1.into();
        json.to_string()
    }

    /// The JSON of a value without one of its fields.
    pub(crate) fn without<T: Serialize>(value: &T, field: &str) -> String {
        let mut json = serde_json::to_value(value).unwrap();
        json.as_object_mut().unwrap().remove(field).expect(field);
        json.to_string()
    }

    /// A failure names the line of the test and not the text: what is read may hold something secret.
    #[track_caller]
    pub(crate) fn refuses<T: DeserializeOwned>(text: &str) {
        let refused = serde_json::from_str::<T>(text).is_err();
        assert!(refused, "{} was read", std::any::type_name::<T>());
    }
}
