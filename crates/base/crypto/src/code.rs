//! The paper code of `formats.md` 7: what opens everything when all servers are gone.

#[cfg(test)]
mod tests;

use std::iter;

use aws_lc_rs::hkdf::{HKDF_SHA256, Salt};
use bech32::primitives::decode::CheckedHrpstring;
use bech32::primitives::gf32::Fe32;
use bech32::{Bech32m, ByteIterExt, Fe32IterExt, Hrp};
use opstend_contracts::secret::Secret;
use opstend_contracts::signed::Method;
use zeroize::Zeroizing;

use crate::error::CryptoError;
use crate::signing::{Seed, SigningKey};

const PREFIX: Hrp = Hrp::parse_unchecked("opstend");
/// The prefix, its `1`, 59 letters and 15 spaces.
const TEXT_LENGTH: usize = 82;

/// What a text holds: its first letter after the `1`.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Part {
    Whole,
    First,
    Second,
}

impl Part {
    fn letter(self) -> Fe32 {
        match self {
            Self::Whole => Fe32::Q,
            Self::First => Fe32::P,
            Self::Second => Fe32::Z,
        }
    }
}

/// The capitals that are printed after `OPSTEND1`; the last six are the checksum.
fn letters(part: Part, seed: &Seed) -> impl Iterator<Item = char> {
    let data = seed.expose().iter().copied().bytes_to_fes();
    iter::once(part.letter())
        .chain(data)
        .with_checksum::<Bech32m>(&PREFIX)
        .chars()
        .skip(PREFIX.len() + 1)
        .map(|letter| letter.to_ascii_uppercase())
}

fn write(part: Part, seed: &Seed) -> Secret {
    // With its full length from the start no copy is left behind when it grows.
    let mut text = String::with_capacity(TEXT_LENGTH);
    text.push_str("OPSTEND1");
    for (place, letter) in letters(part, seed).enumerate() {
        if place % 4 == 0 {
            text.push(' ');
        }
        text.push(letter);
    }
    Secret::new(text)
}

fn read(text: &str) -> Result<(Part, Seed), CryptoError> {
    const NO_CODE: CryptoError = CryptoError::Form { what: "paper code" };
    let mut typed = Zeroizing::new(String::with_capacity(text.len()));
    let letters = text.chars().filter(|c| !c.is_whitespace() && *c != '-');
    typed.extend(letters.map(|letter| letter.to_ascii_lowercase()));
    if !typed.starts_with("opstend1") {
        return Err(NO_CODE);
    }
    // The reason of the library names letters of the code, so it goes no further.
    let mut read = CheckedHrpstring::new::<Bech32m>(&typed).map_err(|_reason| CryptoError::Typo)?;
    let first = read.remove_witness_version();
    let part = [Part::Whole, Part::First, Part::Second]
        .into_iter()
        .find(|part| Some(part.letter()) == first)
        .ok_or(NO_CODE)?;
    let bytes: Zeroizing<Vec<u8>> = Zeroizing::new(read.byte_iter().collect());
    // Bits that are left over are zero, so each code has one text only.
    if read.validate_segwit_padding().is_err() {
        return Err(NO_CODE);
    }
    let seed = <&[u8; 32]>::try_from(bytes.as_slice()).map_err(|_length| NO_CODE)?;
    Ok((part, Seed::new(*seed)))
}

/// The secret on the sheet of paper. Who has it has everything.
pub struct PaperCode(Seed);

impl PaperCode {
    /// A new one.
    pub fn random() -> Result<Self, CryptoError> {
        Ok(Self(Seed::random()?))
    }

    /// Reads what somebody typed. Spaces, hyphens and case do not matter; a typing error is refused, never corrected.
    pub fn read(text: &str) -> Result<Self, CryptoError> {
        match read(text)? {
            (Part::Whole, seed) => Ok(Self(seed)),
            (Part::First | Part::Second, _) => Err(CryptoError::Form { what: "whole code" }),
        }
    }

    /// The text to print.
    #[must_use]
    pub fn text(&self) -> Secret {
        write(Part::Whole, &self.0)
    }

    /// The checksum. A page may ask for it to see that the sheet exists; it tells 30 of 256 bits.
    #[must_use]
    pub fn last_six(&self) -> String {
        letters(Part::Whole, &self.0).skip(53).collect()
    }

    /// Two new halves for two places. One alone tells nothing about the code.
    pub fn halves(&self) -> Result<[Half; 2], CryptoError> {
        let first = Seed::random()?;
        let second = self.0.xor(&first);
        Ok([(Part::First, first), (Part::Second, second)].map(|(part, seed)| Half { part, seed }))
    }

    /// The code of two halves, in any order. Halves of different codes give a code that opens nothing.
    pub fn join(one: &Half, other: &Half) -> Result<Self, CryptoError> {
        if one.part == other.part {
            return Err(CryptoError::Form {
                what: "pair of a first and a second half",
            });
        }
        Ok(Self(one.seed.xor(&other.seed)))
    }

    /// The key with which the code signs.
    pub fn sign_key(&self) -> Result<SigningKey, CryptoError> {
        SigningKey::from_seed(Method::Code, &self.derive("opstend:code-sign:v1")?)
    }

    /// HKDF (RFC 5869).
    fn derive(&self, info: &str) -> Result<Seed, CryptoError> {
        let key = Salt::new(HKDF_SHA256, b"opstend:code:v1").extract(self.0.expose());
        let fill = |seed: &mut [u8; 32]| key.expand(&[info.as_bytes()], HKDF_SHA256)?.fill(seed);
        Seed::filled("derive a key", fill)
    }
}

/// One of two sheets.
pub struct Half {
    part: Part,
    seed: Seed,
}

impl Half {
    /// Reads what somebody typed, like [`PaperCode::read`].
    pub fn read(text: &str) -> Result<Self, CryptoError> {
        match read(text)? {
            (Part::Whole, _) => Err(CryptoError::Form { what: "half" }),
            (part @ (Part::First | Part::Second), seed) => Ok(Self { part, seed }),
        }
    }

    /// The text to print.
    #[must_use]
    pub fn text(&self) -> Secret {
        write(self.part, &self.seed)
    }
}
