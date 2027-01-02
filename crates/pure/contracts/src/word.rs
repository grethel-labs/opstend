//! Names: those a person chooses, those the program fixes, and those of texts.

use crate::wire::checked_text;

fn lower_or_digit(byte: u8) -> bool {
    byte.is_ascii_lowercase() || byte.is_ascii_digit()
}

fn starts_with_letter(text: &str) -> bool {
    text.starts_with(|c: char| c.is_ascii_lowercase())
}

checked_text!(
    /// The name of an object, chosen by a person.
    ///
    /// 1 to 63 of `a-z`, `0-9` and `-`, starting with a letter.
    Name,
    "name",
    63,
    |text| starts_with_letter(text) && text.bytes().all(|b| lower_or_digit(b) || b == b'-')
);

/// Whether `text` has only `a-z`, `0-9`, `_` and `.`. The same check runs for literals when they are compiled.
const fn is_word(text: &str, max: usize) -> bool {
    let mut rest = text.as_bytes();
    if rest.is_empty() || rest.len() > max {
        return false;
    }
    while let [byte, tail @ ..] = rest {
        if !matches!(byte, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.') {
            return false;
        }
        rest = tail;
    }
    true
}

/// Whether `text` is words joined by dots.
const fn is_text_id(text: &str) -> bool {
    let mut rest = text.as_bytes();
    let mut after_dot = true;
    while let [byte, tail @ ..] = rest {
        let dot = *byte == b'.';
        if dot && after_dot {
            return false;
        }
        after_dot = dot;
        rest = tail;
    }
    !after_dot && is_word(text, TextId::MAX)
}

checked_text!(
    /// A name the program fixes: an operation, a step, a field, a sub-kind.
    ///
    /// 1 to 63 of `a-z`, `0-9`, `_` and `.`. Code writes one with [`word!`](crate::word!).
    Word,
    "word",
    63,
    is_short_word
);

checked_text!(
    /// The id of a text for people, such as `order.conflict`. The sentence stands in the texts of the area.
    ///
    /// Words of `a-z`, `0-9` and `_`, joined by dots; at most 96 bytes. Code writes one with
    /// [`text_id!`](crate::text_id!).
    TextId,
    "text id",
    96,
    is_text_id
);

macro_rules! fixed {
    ($fixed:ident, $name:ident, $valid:expr, $what:literal) => {
        #[doc = concat!("A literal that was checked when it was compiled: the source of a [`", stringify!($name), "`].")]
        #[derive(Debug, Clone, Copy)]
        pub struct $fixed(&'static str);

        impl $fixed {
            /// Used in a `const` only, as the macro does, so that a wrong literal does not compile.
            #[must_use]
            pub const fn new(text: &'static str) -> Self {
                assert!($valid(text), $what);
                Self(text)
            }
        }

        impl From<$fixed> for $name {
            fn from(fixed: $fixed) -> Self {
                Self(fixed.0.to_owned())
            }
        }
    };
}

const fn is_short_word(text: &str) -> bool {
    is_word(text, Word::MAX)
}

fixed!(FixedWord, Word, is_short_word, "not a valid word");
fixed!(FixedTextId, TextId, is_text_id, "not a valid text id");

/// The [`Word`](crate::word::Word) of a literal. A wrong literal does not compile.
///
/// ```
/// assert_eq!(opstend_contracts::word!("instance.stop").as_str(), "instance.stop");
/// ```
///
/// ```compile_fail,E0080
/// let word = opstend_contracts::word!("Instance stop");
/// ```
#[macro_export]
macro_rules! word {
    ($text:literal) => {
        $crate::word::Word::from(const { $crate::word::FixedWord::new($text) })
    };
}

/// The [`TextId`](crate::word::TextId) of a literal. A wrong literal does not compile.
///
/// ```compile_fail,E0080
/// let id = opstend_contracts::text_id!("order..conflict");
/// ```
#[macro_export]
macro_rules! text_id {
    ($text:literal) => {
        $crate::word::TextId::from(const { $crate::word::FixedTextId::new($text) })
    };
}

checked_text!(
    /// The key with which a client makes a request repeatable (`Idempotency-Key`).
    ///
    /// 1 to 256 visible ASCII characters, so that it fits into a header.
    ClientKey,
    "client key",
    256,
    |text| text.bytes().all(|b| b.is_ascii_graphic())
);

/// The name of a result that later steps need.
pub type FactName = Word;

#[cfg(test)]
mod tests {
    use super::{ClientKey, Name, TextId, Word};

    #[test]
    fn a_name_starts_with_a_letter_and_has_at_most_63_bytes() {
        assert!(Name::try_from("web-1").is_ok());
        assert!(Name::try_from("a".repeat(63)).is_ok());
        for text in ["", "1web", "-web", "Web", "we b", "we_b", "we.b", "w\u{e4}"] {
            assert!(Name::try_from(text).is_err(), "{text:?}");
        }
        assert!(Name::try_from("a".repeat(64)).is_err());
    }

    #[test]
    fn a_word_has_dots_and_underscores_but_no_dash() {
        assert!(Word::try_from("instance.stop_proof").is_ok());
        for text in ["", "a-b", "A", "a b", &"a".repeat(64)] {
            assert!(Word::try_from(text).is_err(), "{text:?}");
        }
    }

    #[test]
    fn a_text_id_has_no_empty_part() {
        assert!(TextId::try_from("order.conflict").is_ok());
        for text in ["", ".a", "a.", "a..b", "a-b", &"a".repeat(97)] {
            assert!(TextId::try_from(text).is_err(), "{text:?}");
        }
    }

    #[test]
    fn a_client_key_fits_into_a_header() {
        assert!(ClientKey::try_from("5e5e-Retry:1").is_ok());
        for text in ["", "a b", "a\n", "\u{e4}", &"a".repeat(257)] {
            assert!(ClientKey::try_from(text).is_err(), "{text:?}");
        }
    }

    #[test]
    fn reading_json_checks_the_value() {
        assert!(serde_json::from_str::<Name>("\"web\"").is_ok());
        assert!(serde_json::from_str::<Name>("\"Bad Name\"").is_err());
    }
}
