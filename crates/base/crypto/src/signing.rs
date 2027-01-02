//! Signing with our own keys: command line, paper code and node. Always ML-DSA-65 (FIPS 204).

use aws_lc_rs::error::Unspecified;
use aws_lc_rs::rand;
use aws_lc_rs::signature::{KeyPair, ML_DSA_65_SIGNING, PqdsaKeyPair};
use opstend_contracts::digest::KeyId;
use opstend_contracts::purpose::{self, Purpose};
use opstend_contracts::signed::{Alg, Joint, Method, Signature};
use serde::Serialize;
use zeroize::ZeroizeOnDrop;

use crate::error::CryptoError;
use crate::keys::{Public, PublicKey};

/// The 32 random bytes from which a key is computed. Who has them has the key. They are wiped when it is dropped.
#[derive(ZeroizeOnDrop)]
pub struct Seed([u8; 32]);

impl Seed {
    #[must_use]
    pub fn new(bytes: [u8; 32]) -> Self {
        Self(bytes)
    }

    /// A new one.
    pub fn random() -> Result<Self, CryptoError> {
        Self::filled("get random bytes", |bytes| rand::fill(bytes))
    }

    /// Writes the bytes where they stay, so that no copy is left behind.
    pub(crate) fn filled(
        action: &'static str,
        fill: impl FnOnce(&mut [u8; 32]) -> Result<(), Unspecified>,
    ) -> Result<Self, CryptoError> {
        let mut seed = Self([0; 32]);
        fill(&mut seed.0).map_err(|source| CryptoError::Failed { action, source })?;
        Ok(seed)
    }

    pub(crate) fn xor(&self, other: &Self) -> Self {
        let mut seed = Self(self.0);
        for (byte, other) in seed.0.iter_mut().zip(&other.0) {
            *byte ^= other;
        }
        seed
    }

    /// The bytes themselves. Call this only where they are stored sealed.
    #[must_use]
    pub fn expose(&self) -> &[u8; 32] {
        &self.0
    }
}

/// A key of our own that signs.
pub struct SigningKey {
    pair: PqdsaKeyPair,
    method: Method,
    public: Public,
    id: KeyId,
}

impl SigningKey {
    /// The key of this seed. `method` says whose it is; a passkey signs in the browser and never here.
    pub fn from_seed(method: Method, seed: &Seed) -> Result<Self, CryptoError> {
        let pair = PqdsaKeyPair::from_seed(&ML_DSA_65_SIGNING, &seed.0)?;
        let public = Public::try_from(pair.public_key().as_ref().to_vec())?;
        // Refuses a passkey too.
        let id = PublicKey::own(method, &public)?.id();
        Ok(Self {
            pair,
            method,
            public,
            id,
        })
    }

    #[must_use]
    pub fn id(&self) -> KeyId {
        self.id
    }

    /// The public part as it stands in the ledger.
    #[must_use]
    pub fn public(&self) -> &Public {
        &self.public
    }

    /// Signs an object for a purpose. A bare digest cannot be signed, so nobody gets a signature for something
    /// he does not show.
    pub fn sign<T: Serialize + ?Sized>(
        &self,
        purpose: Purpose,
        object: &T,
    ) -> Result<Signature, CryptoError> {
        let digest = purpose::digest(purpose, object)?;
        let mut value = vec![0; ML_DSA_65_SIGNING.signature_len()];
        let signed = self.pair.sign(digest.as_bytes(), &mut value);
        signed.map_err(|source| CryptoError::Failed {
            action: "sign",
            source,
        })?;
        Ok(Signature {
            signer: self.id,
            method: self.method,
            alg: Alg::MlDsa65,
            value: value.try_into()?,
            authenticator_data: None,
            client_data_json: None,
            joint: None,
        })
    }

    /// Signs a ledger entry and a once-proof at the same time. The signature stands under both.
    pub fn sign_joint(&self, joint: Joint) -> Result<Signature, CryptoError> {
        let mut signature = self.sign(Purpose::Joint, &joint)?;
        signature.joint = Some(joint);
        Ok(signature)
    }
}
