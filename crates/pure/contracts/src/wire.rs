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
