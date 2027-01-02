//! COSE keys (RFC 9052), only the three forms that a passkey may have.
//!
//! An authenticator has to write them in the canonical form of CTAP2, so each has one beginning only and
//! nothing needs to be interpreted.

use aws_lc_rs::rsa::PublicKeyComponents;
use aws_lc_rs::signature::{
    ECDSA_P256_SHA256_ASN1, ED25519, ParsedPublicKey, RSA_PKCS1_2048_8192_SHA256,
};
use opstend_contracts::signed::Alg;

use crate::error::CryptoError;

pub(super) fn parse(alg: Alg, cose: &[u8]) -> Result<ParsedPublicKey, CryptoError> {
    match alg {
        Alg::Es256 => p256(cose),
        Alg::EdDsa => ed25519(cose),
        Alg::Rs256 => rsa(cose),
        Alg::MlDsa65 => None,
    }
    .ok_or(CryptoError::Form { what: "COSE key" })?
}

type Parsed = Option<Result<ParsedPublicKey, CryptoError>>;

/// `{1: 2, 3: -7, -1: 1, -2: x, -3: y}`
fn p256(cose: &[u8]) -> Parsed {
    let rest = cose.strip_prefix(b"\xa5\x01\x02\x03\x26\x20\x01\x21\x58\x20")?;
    let (x, rest) = rest.split_first_chunk::<32>()?;
    let y: &[u8; 32] = rest.strip_prefix(b"\x22\x58\x20")?.as_array()?;
    let point = [&[4], x.as_slice(), y].concat();
    Some(ParsedPublicKey::new(&ECDSA_P256_SHA256_ASN1, point).map_err(CryptoError::from))
}

/// `{1: 1, 3: -8, -1: 6, -2: x}`
fn ed25519(cose: &[u8]) -> Parsed {
    let rest = cose.strip_prefix(b"\xa4\x01\x01\x03\x27\x20\x06\x21\x58\x20")?;
    let key: &[u8; 32] = rest.as_array()?;
    Some(ParsedPublicKey::new(&ED25519, key).map_err(CryptoError::from))
}

/// `{1: 3, 3: -257, -1: n, -2: 65537}`
fn rsa(cose: &[u8]) -> Parsed {
    let rest = cose.strip_prefix(b"\xa4\x01\x03\x03\x39\x01\x00\x20\x59")?;
    let (length, rest) = rest.split_first_chunk::<2>()?;
    let (n, rest) = rest.split_at_checked(u16::from_be_bytes(*length).into())?;
    let e = rest.strip_prefix(b"\x21\x43")?;
    // The library looks at the length only when it checks a signature.
    let long = n.len() > 256 || (n.len() == 256 && n.first()? & 0x80 != 0);
    (long && e == [1, 0, 1]).then_some(())?;
    let key = PublicKeyComponents { n, e };
    Some(
        key.to_parsed_public_key(&RSA_PKCS1_2048_8192_SHA256)
            .map_err(CryptoError::from),
    )
}
