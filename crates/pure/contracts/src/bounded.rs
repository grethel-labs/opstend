//! Texts, lists and maps with a maximum, so that nothing from outside is without limit.

use std::collections::BTreeMap;
use std::fmt;

use serde::{Deserialize, Serialize};

use crate::error::Malformed;

macro_rules! bounded_text {
    ($(#[$doc:meta])* $name:ident $(= $default:literal)?, $length:expr) => {
        $(#[$doc])*
        #[derive(Debug, Clone, Default, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
        #[serde(try_from = "String", into = "String")]
        pub struct $name<const MAX: usize $(= $default)?>(String);

        impl<const MAX: usize> $name<MAX> {
            /// The text.
            #[must_use]
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl<const MAX: usize> TryFrom<String> for $name<MAX> {
            type Error = Malformed;

            fn try_from(text: String) -> Result<Self, Malformed> {
                let length: fn(&str) -> usize = $length;
                if length(&text) > MAX {
                    return Err(Malformed::TooLong { max: MAX });
                }
                Ok(Self(text))
            }
        }

        impl<const MAX: usize> TryFrom<&str> for $name<MAX> {
            type Error = Malformed;

            fn try_from(text: &str) -> Result<Self, Malformed> {
                Self::try_from(text.to_owned())
            }
        }

        impl<const MAX: usize> From<$name<MAX>> for String {
            fn from(text: $name<MAX>) -> Self {
                text.0
            }
        }
    };
}

bounded_text!(
    /// A text of at most `MAX` bytes, 4 KB if nothing else is said.
    Text = 4096,
    str::len
);
bounded_text!(
    /// A text of at most `MAX` characters, as the `maxLength` of a JSON schema counts them.
    Chars,
    |text| text.chars().count()
);
bounded_text!(
    /// Text from a foreign system. It is shown and logged, never read as a command, a template or an
    /// instruction (P7).
    ForeignText = 4096,
    str::len
);

/// A text of at most 256 bytes.
pub type Short = Text<256>;

impl<const MAX: usize> fmt::Display for Text<MAX> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// A list of at most `MAX` entries, 256 if nothing else is said.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(
    try_from = "Vec<T>",
    into = "Vec<T>",
    bound(
        serialize = "T: Serialize + Clone",
        deserialize = "T: Deserialize<'de>"
    )
)]
pub struct List<T, const MAX: usize = 256>(Vec<T>);

impl<T, const MAX: usize> List<T, MAX> {
    /// The entries.
    #[must_use]
    pub fn as_slice(&self) -> &[T] {
        &self.0
    }

    /// The entries, one after the other.
    pub fn iter(&self) -> std::slice::Iter<'_, T> {
        self.0.iter()
    }

    /// Adds an entry, or refuses it if the list is full.
    pub fn push(&mut self, entry: T) -> Result<(), Malformed> {
        if self.0.len() >= MAX {
            return Err(Malformed::TooLong { max: MAX });
        }
        self.0.push(entry);
        Ok(())
    }
}

// Written by hand, because a derive would ask the same of `T`.
impl<T, const MAX: usize> Default for List<T, MAX> {
    fn default() -> Self {
        Self(Vec::new())
    }
}

impl<T, const MAX: usize> TryFrom<Vec<T>> for List<T, MAX> {
    type Error = Malformed;

    fn try_from(entries: Vec<T>) -> Result<Self, Malformed> {
        if entries.len() > MAX {
            return Err(Malformed::TooLong { max: MAX });
        }
        Ok(Self(entries))
    }
}

impl<T, const MAX: usize> From<List<T, MAX>> for Vec<T> {
    fn from(list: List<T, MAX>) -> Self {
        list.0
    }
}

impl<'a, T, const MAX: usize> IntoIterator for &'a List<T, MAX> {
    type Item = &'a T;
    type IntoIter = std::slice::Iter<'a, T>;

    fn into_iter(self) -> Self::IntoIter {
        self.iter()
    }
}

/// A list of one to `MAX` entries. The first one is given when it is built, so an empty one does not compile.
///
/// ```compile_fail,E0061
/// use opstend_contracts::bounded::NonEmpty;
/// let none: NonEmpty<u8> = NonEmpty::new();
/// ```
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "List<T, MAX>",
    into = "List<T, MAX>",
    bound(
        serialize = "T: Serialize + Clone",
        deserialize = "T: Deserialize<'de>"
    )
)]
pub struct NonEmpty<T, const MAX: usize = 256> {
    first: T,
    rest: Vec<T>,
}

impl<T, const MAX: usize> NonEmpty<T, MAX> {
    /// A list with this one entry.
    pub fn new(first: T) -> Self {
        Self {
            first,
            rest: Vec::new(),
        }
    }

    /// The first entry, which is always there.
    pub fn first(&self) -> &T {
        &self.first
    }

    /// The entries, one after the other.
    pub fn iter(&self) -> impl Iterator<Item = &T> {
        std::iter::once(&self.first).chain(&self.rest)
    }

    /// Adds an entry, or refuses it if the list is full.
    pub fn push(&mut self, entry: T) -> Result<(), Malformed> {
        if self.rest.len() + 1 >= MAX {
            return Err(Malformed::TooLong { max: MAX });
        }
        self.rest.push(entry);
        Ok(())
    }
}

impl<T, const MAX: usize> TryFrom<List<T, MAX>> for NonEmpty<T, MAX> {
    type Error = Malformed;

    fn try_from(list: List<T, MAX>) -> Result<Self, Malformed> {
        let mut entries = list.0.into_iter();
        let first = entries.next().ok_or(Malformed::Form {
            what: "list with at least one entry",
        })?;
        Ok(Self {
            first,
            rest: entries.collect(),
        })
    }
}

impl<T, const MAX: usize> From<NonEmpty<T, MAX>> for List<T, MAX> {
    fn from(list: NonEmpty<T, MAX>) -> Self {
        let mut entries = list.rest;
        entries.insert(0, list.first);
        Self(entries)
    }
}

/// Values under at most `MAX` names, 256 if nothing else is said.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "BTreeMap<K, V>",
    into = "BTreeMap<K, V>",
    bound(
        serialize = "K: Serialize + Ord + Clone, V: Serialize + Clone",
        deserialize = "K: Deserialize<'de> + Ord, V: Deserialize<'de>"
    )
)]
pub struct Map<K, V, const MAX: usize = 256>(BTreeMap<K, V>);

impl<K, V, const MAX: usize> Map<K, V, MAX> {
    /// The names and their values.
    #[must_use]
    pub fn as_map(&self) -> &BTreeMap<K, V> {
        &self.0
    }
}

impl<K, V, const MAX: usize> Default for Map<K, V, MAX> {
    fn default() -> Self {
        Self(BTreeMap::new())
    }
}

impl<K, V, const MAX: usize> TryFrom<BTreeMap<K, V>> for Map<K, V, MAX> {
    type Error = Malformed;

    fn try_from(map: BTreeMap<K, V>) -> Result<Self, Malformed> {
        if map.len() > MAX {
            return Err(Malformed::TooLong { max: MAX });
        }
        Ok(Self(map))
    }
}

impl<K, V, const MAX: usize> From<Map<K, V, MAX>> for BTreeMap<K, V> {
    fn from(map: Map<K, V, MAX>) -> Self {
        map.0
    }
}

#[cfg(test)]
mod tests {
    use super::{Chars, List, Map, NonEmpty, Text};

    #[test]
    fn a_text_counts_bytes_and_chars_counts_characters() {
        assert!(Text::<2>::try_from("\u{e4}").is_ok());
        assert!(Text::<2>::try_from("\u{e4}a").is_err());
        assert!(Chars::<2>::try_from("\u{e4}\u{e4}").is_ok());
        assert!(Chars::<2>::try_from("abc").is_err());
    }

    #[test]
    fn a_list_over_its_maximum_is_refused() {
        let mut list = List::<u8, 2>::try_from(vec![1]).unwrap();
        assert!(list.push(2).is_ok());
        assert!(list.push(3).is_err());
        assert_eq!(list.as_slice(), [1, 2]);
        assert!(List::<u8, 1>::try_from(vec![1, 2]).is_err());
    }

    #[test]
    fn a_list_that_needs_an_entry_is_never_empty_and_keeps_its_order() {
        let read = |text| serde_json::from_str::<NonEmpty<u8, 2>>(text);
        assert!(read("[]").is_err());
        assert!(read("[1,2,3]").is_err());
        let mut list = NonEmpty::<u8, 2>::new(1);
        assert!(list.push(2).is_ok());
        assert!(list.push(3).is_err());
        assert_eq!(serde_json::to_string(&list).unwrap(), "[1,2]");
        assert_eq!(read("[1,2]").unwrap(), list);
    }

    #[test]
    fn a_map_over_its_maximum_is_refused() {
        let read = |text| serde_json::from_str::<Map<String, u8, 1>>(text).is_ok();
        assert!(read(r#"{"a":1}"#));
        assert!(!read(r#"{"a":1,"b":2}"#));
    }

    #[test]
    fn without_a_number_the_maximum_of_the_contracts_holds() {
        let list: Result<List<u8>, _> = vec![0; 257].try_into();
        assert!(list.is_err());
        let text: Result<Text, _> = "a".repeat(4097).try_into();
        assert!(text.is_err());
    }
}
