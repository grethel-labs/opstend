//! The worked example of `formats.md` 11, and what people type wrongly.

use bech32::primitives::gf32::Fe32;
use opstend_contracts::digest::KeyId;
use opstend_contracts::purpose::Purpose;
use opstend_contracts::signed::{Method, Verifier};
use serde::Deserialize;

use super::{Half, PaperCode};
use crate::error::CryptoError;
use crate::keys::{KeyRing, Public, PublicKey};
use crate::signing::Seed;

#[derive(Deserialize)]
struct Examples {
    paper_code: Example,
}

#[derive(Deserialize)]
struct Example {
    text: String,
    half_1: String,
    half_2: String,
    last_six: String,
    secret_hex: String,
    sign_key_id: KeyId,
    sign_public: Public,
}

fn example() -> Example {
    let text = include_str!("../../../../../contracts/formats/v1/examples.json");
    serde_json::from_str::<Examples>(text).unwrap().paper_code
}

/// The secret of the example is the bytes 0 to 31.
fn code() -> PaperCode {
    PaperCode(Seed::new(std::array::from_fn(|i| u8::try_from(i).unwrap())))
}

fn hex(code: &PaperCode) -> String {
    let bytes = code.0.expose().iter();
    bytes.map(|byte| format!("{byte:02x}")).collect()
}

/// A text with its checksum, whatever its parts are.
fn written<C: bech32::Checksum>(prefix: &str, data: &[u8]) -> String {
    use bech32::primitives::iter::Fe32IterExt;
    let prefix = bech32::Hrp::parse(prefix).unwrap();
    let data = data.iter().map(|value| Fe32::try_from(*value).unwrap());
    data.with_checksum::<C>(&prefix).chars().collect()
}

fn is_form(read: Result<PaperCode, CryptoError>) -> bool {
    matches!(read, Err(CryptoError::Form { .. }))
}

#[test]
fn a_code_is_written_as_in_the_example() {
    let example = example();
    assert_eq!(hex(&code()), example.secret_hex);
    assert_eq!(code().text().expose(), example.text);
    assert_eq!(code().last_six(), example.last_six);
}

#[test]
fn a_code_is_read_without_regard_to_spaces_hyphens_and_case() {
    let Example {
        text, secret_hex, ..
    } = example();
    let typed = [
        text.clone(),
        text.to_lowercase(),
        text.replace(' ', "-"),
        text.replace(' ', ""),
        format!("\n{}\t", text.replace(' ', " - ")),
        text.replacen("OPST", "opst", 1),
    ];
    for typed in typed {
        assert_eq!(
            hex(&PaperCode::read(&typed).unwrap()),
            secret_hex,
            "{typed}"
        );
    }
}

/// `text` without spaces, with other letters at these places after the prefix.
fn mistyped(text: &str, places: &[(usize, u8)]) -> String {
    let mut letters: Vec<char> = text.chars().filter(|c| *c != ' ').collect();
    for (place, step) in places {
        let letter = letters.get_mut(8 + place).unwrap();
        let value = Fe32::from_char(*letter).unwrap().to_u8();
        *letter = Fe32::try_from((value + step) % 32).unwrap().to_char();
    }
    letters.into_iter().collect::<String>().to_lowercase()
}

#[test]
fn each_single_typing_error_is_found() {
    let text = example().text;
    for place in 0..59 {
        for step in 1..32 {
            let read = PaperCode::read(&mistyped(&text, &[(place, step)]));
            assert!(matches!(read, Err(CryptoError::Typo)), "{place} {step}");
        }
    }
}

#[test]
fn four_typing_errors_at_once_are_found() {
    let text = example().text;
    for first in 0..56 {
        for step in 1..32 {
            let places = [0, 7, 14, 21].map(|n| (first + usize::from(n / 7), (step + n) % 31 + 1));
            let read = PaperCode::read(&mistyped(&text, &places));
            assert!(matches!(read, Err(CryptoError::Typo)), "{places:?}");
        }
    }
}

#[test]
fn a_letter_that_no_code_has_is_a_typing_error() {
    for letter in ["b", "i", "o", "1", "é", "_"] {
        let read = PaperCode::read(&example().text.replacen('Y', letter, 1));
        assert!(matches!(read, Err(CryptoError::Typo)), "{letter}");
    }
}

#[test]
fn other_texts_are_no_code() {
    let data = |part: u8, count: usize| {
        let mut data = vec![0; count + 1];
        data[0] = part;
        data
    };
    let whole = written::<bech32::Bech32m>("opstend", &data(0, 52));
    assert!(PaperCode::read(&whole).is_ok());

    let another_prefix = written::<bech32::Bech32m>("opstand", &data(0, 52));
    let too_short = written::<bech32::Bech32m>("opstend", &data(0, 50));
    let one_more = written::<bech32::Bech32m>("opstend", &data(0, 53));
    let unknown_part = written::<bech32::Bech32m>("opstend", &data(3, 52));
    for text in [&another_prefix, &too_short, &one_more, &unknown_part, ""] {
        assert!(is_form(PaperCode::read(text)), "{text}");
    }

    let mut left_over = data(0, 52);
    left_over[52] = 1;
    let left_over = written::<bech32::Bech32m>("opstend", &left_over);
    assert!(is_form(PaperCode::read(&left_over)));

    let old_checksum = written::<bech32::Bech32>("opstend", &data(0, 52));
    let read = PaperCode::read(&old_checksum);
    assert!(matches!(read, Err(CryptoError::Typo)));
}

#[test]
fn the_halves_of_the_example_give_the_code() {
    let example = example();
    let first = Half::read(&example.half_1).unwrap();
    let second = Half::read(&example.half_2).unwrap();
    assert_eq!(first.text().expose(), example.half_1);
    assert_eq!(second.text().expose(), example.half_2);
    for joined in [
        PaperCode::join(&first, &second),
        PaperCode::join(&second, &first),
    ] {
        assert_eq!(hex(&joined.unwrap()), example.secret_hex);
    }
}

#[test]
fn the_same_half_twice_gives_no_code() {
    let first = Half::read(&example().half_1).unwrap();
    assert!(is_form(PaperCode::join(&first, &first)));
}

#[test]
fn a_half_is_never_taken_for_the_code() {
    let example = example();
    assert!(is_form(PaperCode::read(&example.half_1)));
    assert!(is_form(PaperCode::read(&example.half_2)));
    let half = Half::read(&example.text);
    assert!(matches!(half, Err(CryptoError::Form { .. })));
}

#[test]
fn a_code_is_split_differently_each_time() {
    let [first, second] = code().halves().unwrap();
    let [other, _] = code().halves().unwrap();
    assert_ne!(first.text().expose(), other.text().expose());
    assert_eq!(
        hex(&PaperCode::join(&first, &second).unwrap()),
        hex(&code())
    );
}

#[test]
fn each_new_code_is_another() {
    let (one, other) = (PaperCode::random().unwrap(), PaperCode::random().unwrap());
    assert_ne!(hex(&one), hex(&other));
}

#[test]
fn the_code_signs_with_the_key_of_the_example() {
    let example = example();
    let key = code().sign_key().unwrap();
    assert_eq!(key.id(), example.sign_key_id);
    assert_eq!(key.public(), &example.sign_public);

    let signature = key.sign(Purpose::LedgerEntry, "x").unwrap();
    let ring = KeyRing::new([PublicKey::own(Method::Code, key.public()).unwrap()]).unwrap();
    let digest = opstend_contracts::purpose::digest(Purpose::LedgerEntry, "x").unwrap();
    let signer = ring.verify(Purpose::LedgerEntry, &digest, &signature);
    assert_eq!(signer.unwrap(), example.sign_key_id);
}

#[test]
fn an_error_tells_nothing_of_the_code() {
    let typed = mistyped(&example().text, &[(20, 1)]);
    let error = PaperCode::read(&typed).err().unwrap();
    assert!(std::error::Error::source(&error).is_none());
    assert_eq!(error.to_string(), "the code has a typing error");
}
