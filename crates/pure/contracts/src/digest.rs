//! Digests, and the identifier of a key.

use std::fmt;

use crate::error::Malformed;
use crate::hex;
use crate::wire::as_text;

/// A digest as text: `sha384:` and 96 lower-case hex digits, or for images `sha256:` and 64.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Digest(Value);

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
enum Value {
    Sha256([u8; 32]),
    Sha384([u8; 48]),
}

const WHAT: Malformed = Malformed::Form { what: "digest" };

impl Digest {
    /// A digest of our own data.
    #[must_use]
    pub fn sha384(bytes: [u8; 48]) -> Self {
        Self(Value::Sha384(bytes))
    }

    /// The digest of an image.
    #[must_use]
    pub fn sha256(bytes: [u8; 32]) -> Self {
        Self(Value::Sha256(bytes))
    }

    /// The bytes without the name of the algorithm. This is what a signature is made over.
    #[must_use]
    pub fn as_bytes(&self) -> &[u8] {
        match &self.0 {
            Value::Sha256(bytes) => bytes,
            Value::Sha384(bytes) => bytes,
        }
    }

    /// Whether this is a SHA-384, as everything signed demands.
    #[must_use]
    pub fn is_sha384(&self) -> bool {
        match self.0 {
            Value::Sha384(_) => true,
            Value::Sha256(_) => false,
        }
    }
}

impl TryFrom<&str> for Digest {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        let value = match text.split_once(':') {
            Some(("sha384", digits)) => hex::decode(digits).map(Value::Sha384),
            Some(("sha256", digits)) => hex::decode(digits).map(Value::Sha256),
            _ => None,
        };
        value.map(Self).ok_or(WHAT)
    }
}

impl fmt::Display for Digest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(if self.is_sha384() {
            "sha384:"
        } else {
            "sha256:"
        })?;
        self.as_bytes()
            .iter()
            .try_for_each(|b| write!(f, "{b:02x}"))
    }
}

as_text!([] Digest);

/// The identifier of a key: the digest of its algorithm and public part, for the purpose `key`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct KeyId(Digest);

impl KeyId {
    /// The digest.
    #[must_use]
    pub fn digest(&self) -> &Digest {
        &self.0
    }
}

impl TryFrom<Digest> for KeyId {
    type Error = Malformed;

    fn try_from(digest: Digest) -> Result<Self, Malformed> {
        if digest.is_sha384() {
            Ok(Self(digest))
        } else {
            Err(Malformed::Form { what: "key id" })
        }
    }
}

impl TryFrom<&str> for KeyId {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        Self::try_from(Digest::try_from(text)?)
    }
}

impl fmt::Display for KeyId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

as_text!([] KeyId);

#[cfg(test)]
mod tests {
    use super::{Digest, KeyId};

    #[test]
    fn both_algorithms_come_back_as_they_were_written() {
        let own = format!("sha384:{}", "0f".repeat(48));
        let image = format!("sha256:{}", "a0".repeat(32));
        for text in [own, image] {
            assert_eq!(Digest::try_from(text.as_str()).unwrap().to_string(), text);
        }
    }

    #[test]
    fn a_digest_of_another_length_or_form_is_refused() {
        for text in [
            String::new(),
            "0f".repeat(48),
            format!("sha384:{}", "0f".repeat(47)),
            format!("sha384:{}", "0f".repeat(49)),
            format!("sha384:{}0", "0f".repeat(48)),
            format!("sha384:{}", "0F".repeat(48)),
            format!("sha384:{}", "0f".repeat(32)),
            format!("sha256:{}", "0f".repeat(48)),
            format!("sha512:{}", "0f".repeat(64)),
        ] {
            assert!(Digest::try_from(text.as_str()).is_err(), "{text:?}");
        }
    }

    #[test]
    fn a_key_is_never_named_by_the_digest_of_an_image() {
        assert!(KeyId::try_from(Digest::sha384([1; 48])).is_ok());
        assert!(KeyId::try_from(Digest::sha256([1; 32])).is_err());
    }
}
