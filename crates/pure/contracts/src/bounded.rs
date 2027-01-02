//! Texts and lists with a maximum, so that no answer from outside is without limit.

use serde::{Deserialize, Serialize};

/// A value that is longer than its maximum.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("longer than the maximum of {max}")]
pub struct TooLong {
    max: usize,
}

impl TooLong {
    /// The error kind of this error.
    #[must_use]
    pub fn kind(&self) -> crate::kind::ErrorKind {
        crate::kind::ErrorKind::Invalid
    }
}

/// A text of at most `MAX` characters.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct Text<const MAX: usize>(String);

impl<const MAX: usize> Text<MAX> {
    /// The text.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl<const MAX: usize> TryFrom<String> for Text<MAX> {
    type Error = TooLong;

    fn try_from(text: String) -> Result<Self, TooLong> {
        if text.chars().count() > MAX {
            return Err(TooLong { max: MAX });
        }
        Ok(Self(text))
    }
}

impl<const MAX: usize> From<Text<MAX>> for String {
    fn from(text: Text<MAX>) -> Self {
        text.0
    }
}

/// A list of at most `MAX` entries.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "Vec<T>",
    into = "Vec<T>",
    bound(
        serialize = "T: Serialize + Clone",
        deserialize = "T: Deserialize<'de>"
    )
)]
pub struct List<T, const MAX: usize>(Vec<T>);

impl<T, const MAX: usize> List<T, MAX> {
    /// The entries.
    #[must_use]
    pub fn as_slice(&self) -> &[T] {
        &self.0
    }
}

impl<T, const MAX: usize> TryFrom<Vec<T>> for List<T, MAX> {
    type Error = TooLong;

    fn try_from(entries: Vec<T>) -> Result<Self, TooLong> {
        if entries.len() > MAX {
            return Err(TooLong { max: MAX });
        }
        Ok(Self(entries))
    }
}

impl<T, const MAX: usize> From<List<T, MAX>> for Vec<T> {
    fn from(list: List<T, MAX>) -> Self {
        list.0
    }
}

#[cfg(test)]
mod tests {
    use super::{List, Text};

    #[test]
    fn the_maximum_counts_characters() {
        assert!(Text::<2>::try_from("\u{e4}\u{e4}".to_owned()).is_ok());
        assert!(Text::<2>::try_from("abc".to_owned()).is_err());
    }

    #[test]
    fn a_list_over_its_maximum_is_refused() {
        assert!(List::<u8, 1>::try_from(vec![1]).is_ok());
        assert!(List::<u8, 1>::try_from(vec![1, 2]).is_err());
    }
}
