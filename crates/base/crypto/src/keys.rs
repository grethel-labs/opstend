//! Public keys as the ledger stores them, and the check of signatures against them.

mod cose;

use std::collections::BTreeMap;

use aws_lc_rs::error::Unspecified;
use aws_lc_rs::signature::{ML_DSA_65, ParsedPublicKey};
use opstend_contracts::blob::Blob;
use opstend_contracts::digest::{Digest, KeyId};
use opstend_contracts::error::Malformed;
use opstend_contracts::failure::Refused;
use opstend_contracts::purpose::{self, Purpose};
use opstend_contracts::signed::{Alg, Method, Signature, Verifier};
use serde::Serialize;

use crate::error::CryptoError;
use crate::passkey::{Flaw, RelyingParty};

/// The public part as it stands in the ledger: for a passkey a COSE key, otherwise the bare key.
pub type Public = Blob<32, 2048>;

/// A key that somebody may sign with.
pub struct PublicKey {
    id: KeyId,
    method: Method,
    alg: Alg,
    key: ParsedPublicKey,
    /// Only a passkey has one.
    party: Option<RelyingParty>,
}

#[derive(Serialize)]
struct Identified<'a> {
    alg: Alg,
    public: &'a Public,
}

/// The identifier of a key.
pub(crate) fn key_id(alg: Alg, public: &Public) -> Result<KeyId, Malformed> {
    KeyId::try_from(purpose::digest(Purpose::Key, &Identified { alg, public })?)
}

impl PublicKey {
    /// The key of a passkey. `rp_id` is the full signing name for which it was made.
    pub fn passkey(alg: Alg, public: &Public, rp_id: &str) -> Result<Self, CryptoError> {
        Ok(Self {
            id: key_id(alg, public)?,
            method: Method::Passkey,
            alg,
            key: cose::parse(alg, public.as_bytes())?,
            party: Some(RelyingParty::new(rp_id)),
        })
    }

    /// The ML-DSA-65 key of a command line, a paper code or a node.
    pub fn own(method: Method, public: &Public) -> Result<Self, CryptoError> {
        if method == Method::Passkey {
            return Err(CryptoError::Form { what: "own key" });
        }
        Ok(Self {
            id: key_id(Alg::MlDsa65, public)?,
            method,
            alg: Alg::MlDsa65,
            key: ParsedPublicKey::new(&ML_DSA_65, public.as_bytes())?,
            party: None,
        })
    }

    #[must_use]
    pub fn id(&self) -> KeyId {
        self.id
    }

    /// Checks a signature over exactly this digest.
    fn check(&self, over: &Digest, signature: &Signature) -> Result<(), Flaw> {
        if signature.method != self.method || signature.alg != self.alg {
            return Err(Flaw::Kind);
        }
        let signed = match &self.party {
            Some(party) => party.signed_bytes(over, signature)?,
            None => over.as_bytes().to_vec(),
        };
        match self.key.verify_sig(&signed, signature.value.as_bytes()) {
            Ok(()) => Ok(()),
            Err(Unspecified) => Err(Flaw::Value),
        }
    }
}

/// The keys that are valid at one place of the ledger. Who builds it leaves out removed and suspended ones.
#[derive(Default)]
pub struct KeyRing {
    keys: BTreeMap<KeyId, PublicKey>,
}

impl KeyRing {
    /// The identifier of a key does not say its method, so the same key cannot be there twice: as the key of a
    /// node and of a command line, either could pass for the other.
    pub fn new(keys: impl IntoIterator<Item = PublicKey>) -> Result<Self, CryptoError> {
        let mut ring = Self::default();
        for key in keys {
            if ring.keys.insert(key.id, key).is_some() {
                return Err(CryptoError::Twice);
            }
        }
        Ok(ring)
    }

    /// The steps of `formats.md` 3.1, with the reason.
    fn check(&self, over: &Digest, signature: &Signature) -> Result<KeyId, Flaw> {
        let key = self.keys.get(&signature.signer).ok_or(Flaw::Signer)?;
        key.check(over, signature)?;
        Ok(key.id)
    }
}

impl Verifier for KeyRing {
    fn verify(
        &self,
        purpose: Purpose,
        digest: &Digest,
        signature: &Signature,
    ) -> Result<KeyId, Refused> {
        let over = signature.made_over(purpose, digest)?;
        match self.check(&over, signature) {
            Ok(id) => Ok(id),
            Err(_flaw) => Err(Refused::signature()),
        }
    }
}

#[cfg(test)]
mod tests;
