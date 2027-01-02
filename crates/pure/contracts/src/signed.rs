//! Signatures, and how signed things travel. The steps of a check stand in `formats.md` 3.

use std::marker::PhantomData;

use serde::{Deserialize, Deserializer, Serialize, Serializer};

use crate::blob::Blob;
use crate::bounded::List;
use crate::digest::{Digest, KeyId};
use crate::error::Malformed;
use crate::failure::Refused;
use crate::purpose::{self, Purpose};
use crate::wire::opt;

/// With what a person or a node signed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Method {
    /// A passkey in the browser.
    Passkey,
    /// A key that only the command line uses.
    CommandLine,
    /// The paper code.
    Code,
    /// The key of a node.
    Node,
}

/// The algorithm of a key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Alg {
    /// ECDSA with P-256.
    #[serde(rename = "ES256")]
    Es256,
    /// Ed25519.
    #[serde(rename = "EdDSA")]
    EdDsa,
    /// RSA with PKCS #1 v1.5.
    #[serde(rename = "RS256")]
    Rs256,
    /// ML-DSA-65 of FIPS 204.
    #[serde(rename = "ML-DSA-65")]
    MlDsa65,
}

/// The two halves of one touch that signed a ledger entry and a once-proof (`formats.md` 3.2).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Joint {
    /// The digest of the last new ledger entry.
    pub ledger: Digest,
    /// The digest of the once-proof.
    pub once: Digest,
}

impl Joint {
    /// The half for `purpose`. Only these two may be signed with one touch.
    fn half(&self, purpose: Purpose) -> Option<&Digest> {
        if purpose == Purpose::LedgerEntry {
            Some(&self.ledger)
        } else if purpose == Purpose::OnceProof {
            Some(&self.once)
        } else {
            None
        }
    }
}

/// One signature. Whether it is valid says only a [`Verifier`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Signature {
    /// The key.
    pub signer: KeyId,
    /// With what it was made.
    pub method: Method,
    /// The algorithm. It must be the one stored with the key.
    pub alg: Alg,
    /// The signature as made.
    pub value: Blob<1, 4096>,
    /// Passkey only: the exact bytes the browser returned.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub authenticator_data: Option<Blob<37, 1024>>,
    /// Passkey only: the exact bytes the browser returned.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub client_data_json: Option<Blob<1, 4096>>,
    /// Only if one touch signed a ledger entry and a once-proof.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub joint: Option<Joint>,
}

impl Signature {
    /// The digest over which this signature must have been made, if it stands under an object with `digest`.
    ///
    /// Every [`Verifier`] asks this first. Without `joint` it is the digest itself. With `joint` it is the
    /// digest of both halves, and only if the half for `purpose` is this very object. Refused is also a
    /// signature whose algorithm or parts do not belong to its method.
    pub fn made_over(&self, purpose: Purpose, digest: &Digest) -> Result<Digest, Refused> {
        if !self.fits_its_method() {
            return Err(Refused::signature());
        }
        let Some(joint) = &self.joint else {
            return Ok(*digest);
        };
        if joint.half(purpose) != Some(digest) {
            return Err(Refused::signature());
        }
        Ok(purpose::digest(Purpose::Joint, joint)?)
    }

    fn fits_its_method(&self) -> bool {
        let of_browser = self.authenticator_data.is_some() && self.client_data_json.is_some();
        let bare = self.authenticator_data.is_none() && self.client_data_json.is_none();
        match (self.method, self.alg) {
            (Method::Passkey, Alg::Es256 | Alg::EdDsa | Alg::Rs256) => of_browser,
            (Method::CommandLine | Method::Code | Method::Node, Alg::MlDsa65) => bare,
            (Method::Passkey, Alg::MlDsa65)
            | (
                Method::CommandLine | Method::Code | Method::Node,
                Alg::Es256 | Alg::EdDsa | Alg::Rs256,
            ) => false,
        }
    }
}

/// Checks signatures against the keys of the ledger. Only the crate `crypto` implements it.
pub trait Verifier: Send + Sync {
    /// The key that made `signature` over `digest` for `purpose`, or `rejected/signature`.
    ///
    /// It follows [`Signature::made_over`] and then the steps of `formats.md` 3.1.
    fn verify(
        &self,
        purpose: Purpose,
        digest: &Digest,
        signature: &Signature,
    ) -> Result<KeyId, Refused>;
}

/// A type that is signed: its name with a number, and what its signature is for.
pub trait Format {
    /// Such as `receipt/v1`.
    const FORMAT: &'static str;
    /// The purpose inside its digest.
    const PURPOSE: Purpose;
}

/// The field `format` of `T`. It has one value only, so another format is refused when it is read.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FormatOf<T>(PhantomData<fn() -> T>);

// Written by hand, because a derive would ask the same of `T`.
impl<T> Default for FormatOf<T> {
    fn default() -> Self {
        Self(PhantomData)
    }
}

impl<T: Format> Serialize for FormatOf<T> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(T::FORMAT)
    }
}

impl<'de, T: Format> Deserialize<'de> for FormatOf<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        if String::deserialize(deserializer)? == T::FORMAT {
            Ok(Self::default())
        } else {
            let what = Malformed::Form { what: T::FORMAT };
            Err(serde::de::Error::custom(what))
        }
    }
}

/// Something signed, with its signatures. That it is here does not mean that they are valid.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Signed<T> {
    /// What the signatures cover.
    pub signed: T,
    /// The signatures.
    pub signatures: List<Signature>,
}

impl<T: Format + Serialize> Signed<T> {
    /// The digest under the signatures.
    pub fn digest(&self) -> Result<Digest, Malformed> {
        purpose::digest(T::PURPOSE, &self.signed)
    }
}
