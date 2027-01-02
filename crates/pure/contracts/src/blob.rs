//! Bytes inside JSON: base64url without padding (RFC 4648, 5).

use std::fmt;

use crate::error::Malformed;
use crate::wire::as_text;

const WHAT: Malformed = Malformed::Form { what: "base64url" };

/// `MIN` to `MAX` bytes.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Blob<const MIN: usize, const MAX: usize>(Vec<u8>);

impl<const MIN: usize, const MAX: usize> Blob<MIN, MAX> {
    /// The bytes.
    #[must_use]
    pub fn as_bytes(&self) -> &[u8] {
        &self.0
    }
}

impl<const MIN: usize, const MAX: usize> TryFrom<Vec<u8>> for Blob<MIN, MAX> {
    type Error = Malformed;

    fn try_from(bytes: Vec<u8>) -> Result<Self, Malformed> {
        if bytes.len() > MAX {
            Err(Malformed::TooLong { max: MAX })
        } else if bytes.len() < MIN {
            Err(WHAT)
        } else {
            Ok(Self(bytes))
        }
    }
}

/// The letter of six bits.
fn letter(bits: u8) -> char {
    char::from(match bits {
        0..=25 => b'A' + bits,
        26..=51 => b'a' + (bits - 26),
        52..=61 => b'0' + (bits - 52),
        62 => b'-',
        _ => b'_',
    })
}

/// The six bits of a letter.
fn bits(letter: u8) -> Result<u8, Malformed> {
    match letter {
        b'A'..=b'Z' => Ok(letter - b'A'),
        b'a'..=b'z' => Ok(letter - b'a' + 26),
        b'0'..=b'9' => Ok(letter - b'0' + 52),
        b'-' => Ok(62),
        b'_' => Ok(63),
        _ => Err(WHAT),
    }
}

fn decode(text: &str) -> Result<Vec<u8>, Malformed> {
    let mut bytes = Vec::with_capacity(text.len());
    for group in text.as_bytes().chunks(4) {
        let group: Vec<u8> = group.iter().map(|l| bits(*l)).collect::<Result<_, _>>()?;
        // The bits that a shorter group leaves over are zero, so each value has one text only.
        match group.as_slice() {
            [a, b, c, d] => bytes.extend([a << 2 | b >> 4, b << 4 | c >> 2, c << 6 | d]),
            [a, b, c] if c & 0b11 == 0 => bytes.extend([a << 2 | b >> 4, b << 4 | c >> 2]),
            [a, b] if b & 0b1111 == 0 => bytes.push(a << 2 | b >> 4),
            _ => return Err(WHAT),
        }
    }
    Ok(bytes)
}

impl<const MIN: usize, const MAX: usize> TryFrom<&str> for Blob<MIN, MAX> {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        // Checked before decoding, so that a long text costs nothing.
        if text.len() > MAX.saturating_mul(4).div_ceil(3) {
            return Err(Malformed::TooLong { max: MAX });
        }
        Self::try_from(decode(text)?)
    }
}

impl<const MIN: usize, const MAX: usize> fmt::Display for Blob<MIN, MAX> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let text = self.0.chunks(3).flat_map(|part| {
            let byte = |at| part.get(at).copied().unwrap_or_default();
            let (a, b, c) = (byte(0), byte(1), byte(2));
            let all = [
                a >> 2,
                (a & 3) << 4 | b >> 4,
                (b & 15) << 2 | c >> 6,
                c & 63,
            ];
            all.into_iter().take(part.len() + 1).map(letter)
        });
        f.write_str(&text.collect::<String>())
    }
}

as_text!([const MIN: usize, const MAX: usize] Blob<MIN, MAX>);

#[cfg(test)]
mod tests {
    use super::Blob;

    type Any = Blob<0, 256>;

    /// The values of RFC 4648, 10, without padding.
    #[test]
    fn known_values_are_written_and_read() {
        for (bytes, text) in [
            ("", ""),
            ("f", "Zg"),
            ("fo", "Zm8"),
            ("foo", "Zm9v"),
            ("foob", "Zm9vYg"),
            ("fooba", "Zm9vYmE"),
            ("foobar", "Zm9vYmFy"),
        ] {
            let blob = Any::try_from(bytes.as_bytes().to_vec()).unwrap();
            assert_eq!(blob.to_string(), text);
            assert_eq!(Any::try_from(text), Ok(blob));
        }
    }

    #[test]
    fn every_byte_comes_back() {
        let blob = Any::try_from((0..=255).collect::<Vec<u8>>()).unwrap();
        assert!(blob.to_string().contains("-_"));
        assert_eq!(Any::try_from(blob.to_string()), Ok(blob));
    }

    #[test]
    fn padding_other_letters_and_left_over_bits_are_refused() {
        for text in ["Zg==", "Z", "Zh", "Zm9", "+/", "Zm 9v", "Zm9v\n"] {
            assert!(Any::try_from(text).is_err(), "{text:?}");
        }
    }

    #[test]
    fn the_length_is_checked() {
        type Four = Blob<4, 4>;
        assert!(Four::try_from(vec![0; 4]).is_ok());
        assert!(Four::try_from(vec![0; 3]).is_err());
        assert!(Four::try_from(vec![0; 5]).is_err());
        assert!(Four::try_from("AAAAAA").is_ok());
        assert!(Four::try_from("AAAA").is_err());
        assert!(Four::try_from("AAAAAAAA").is_err());
    }
}
