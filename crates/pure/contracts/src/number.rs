//! Numbers with a meaning. None is larger than what canonical JSON writes exactly.

use serde::{Deserialize, Serialize};

use crate::error::Malformed;

/// The largest number in signed data: 2^53 - 1.
pub const NUMBER_MAX: u64 = (1 << 53) - 1;

macro_rules! number {
    ($(#[$doc:meta])* $name:ident, $what:literal) => {
        $(#[$doc])*
        #[derive(
            Debug, Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize,
        )]
        #[serde(try_from = "u64", into = "u64")]
        pub struct $name(u64);

        impl $name {
            /// The number.
            #[must_use]
            pub const fn get(self) -> u64 {
                self.0
            }
        }

        impl TryFrom<u64> for $name {
            type Error = Malformed;

            fn try_from(number: u64) -> Result<Self, Malformed> {
                if number <= NUMBER_MAX {
                    Ok(Self(number))
                } else {
                    Err(Malformed::Form { what: $what })
                }
            }
        }

        impl From<u32> for $name {
            fn from(number: u32) -> Self {
                Self(u64::from(number))
            }
        }

        impl From<$name> for u64 {
            fn from(number: $name) -> Self {
                number.0
            }
        }
    };
}

number!(
    /// A size. A field of this type ends in `_bytes` in JSON.
    Bytes,
    "size"
);
number!(
    /// How often an object changed. A change names the revision it was made for.
    Revision,
    "revision"
);
number!(
    /// A place in the order of all store commands.
    Position,
    "position"
);
number!(
    /// Any other count: the number of a ledger entry, of an epoch, or the `seq` of a step.
    Number,
    "number"
);

impl Number {
    /// The next number, or an error after the last one.
    pub fn next(self) -> Result<Self, Malformed> {
        Self::try_from(self.0.saturating_add(1))
    }
}

#[cfg(test)]
mod tests {
    use super::{Bytes, NUMBER_MAX, Number};

    #[test]
    fn a_number_that_json_cannot_keep_is_refused() {
        assert!(Bytes::try_from(NUMBER_MAX).is_ok());
        assert!(Bytes::try_from(NUMBER_MAX + 1).is_err());
        assert!(serde_json::from_str::<Bytes>("9007199254740992").is_err());
        assert!(serde_json::from_str::<Bytes>("-1").is_err());
        assert!(serde_json::from_str::<Bytes>("1.0").is_err());
    }

    #[test]
    fn counting_ends_instead_of_starting_again() {
        assert_eq!(Number::from(1).next(), Ok(Number::from(2)));
        assert!(Number::try_from(NUMBER_MAX).unwrap().next().is_err());
    }
}
