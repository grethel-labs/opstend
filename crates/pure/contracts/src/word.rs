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

checked_text!(
    /// A name the program fixes: an operation, a step, a field, a sub-kind.
    ///
    /// 1 to 63 of `a-z`, `0-9`, `_` and `.`.
    Word,
    "word",
    63,
    |text| text
        .bytes()
        .all(|b| lower_or_digit(b) || b == b'_' || b == b'.')
);

checked_text!(
    /// The id of a text for people, such as `order.conflict`. The sentence stands in the texts of the area.
    ///
    /// Words of `a-z`, `0-9` and `_`, joined by dots; at most 96 bytes.
    TextId,
    "text id",
    96,
    |text| text
        .split('.')
        .all(|word| !word.is_empty() && word.bytes().all(|b| lower_or_digit(b) || b == b'_'))
);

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
