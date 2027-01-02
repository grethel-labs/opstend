//! What a browser returns, and whether it is the answer to our question (`formats.md` 3.1, steps 2 and 3).

use aws_lc_rs::digest::{SHA256, digest};
use opstend_contracts::blob::Blob;
use opstend_contracts::digest::Digest;
use opstend_contracts::signed::Signature;
use serde::de::IgnoredAny;
use serde::{Deserialize, Deserializer};

/// The step at which a signature was refused. Outside it is always `rejected/signature`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Flaw {
    /// Nobody knows the key, or it is not valid here.
    Signer,
    /// The ledger says another method or algorithm for this key.
    Kind,
    /// Something is missing or cannot be read.
    Parts,
    Type,
    Challenge,
    Origin,
    /// The page was inside another one.
    Embedded,
    RpId,
    NotPresent,
    NotVerified,
    BackupFlags,
    Value,
}

// The flags of the authenticator data.
const PRESENT: u8 = 0x01;
const VERIFIED: u8 = 0x04;
const MAY_BE_BACKED_UP: u8 = 0x08;
const BACKED_UP: u8 = 0x10;

/// The full signing name for which a passkey was made.
pub(crate) struct RelyingParty {
    origin: String,
    hash: aws_lc_rs::digest::Digest,
}

/// Names that we do not know are ignored, as the standard demands.
#[derive(Deserialize)]
struct ClientData {
    #[serde(rename = "type")]
    of_type: String,
    challenge: String,
    origin: String,
    #[serde(rename = "crossOrigin", default)]
    cross_origin: bool,
    #[serde(rename = "topOrigin", default, deserialize_with = "present")]
    top_origin: bool,
}

/// Also `null` is something.
fn present<'de, D: Deserializer<'de>>(deserializer: D) -> Result<bool, D::Error> {
    IgnoredAny::deserialize(deserializer).map(|_| true)
}

impl RelyingParty {
    pub(crate) fn new(rp_id: &str) -> Self {
        let hash = digest(&SHA256, rp_id.as_bytes());
        Self {
            origin: format!("https://{rp_id}"),
            hash,
        }
    }

    /// The bytes under the signature, if the browser answered exactly this question.
    pub(crate) fn signed_bytes(
        &self,
        challenge: &Digest,
        signature: &Signature,
    ) -> Result<Vec<u8>, Flaw> {
        let client = signature.client_data_json.as_ref().ok_or(Flaw::Parts)?;
        let data = signature.authenticator_data.as_ref().ok_or(Flaw::Parts)?;
        self.client_data(client.as_bytes(), challenge)?;
        self.authenticator_data(data.as_bytes())?;
        let client = digest(&SHA256, client.as_bytes());
        Ok([data.as_bytes(), client.as_ref()].concat())
    }

    fn client_data(&self, json: &[u8], challenge: &Digest) -> Result<(), Flaw> {
        // The standard demands to skip this mark at the beginning.
        let json = json.strip_prefix(b"\xef\xbb\xbf").unwrap_or(json);
        let client: ClientData = match serde_json::from_slice(json) {
            Ok(client) => client,
            Err(_source) => return Err(Flaw::Parts),
        };
        let expected = match Blob::<48, 48>::try_from(challenge.as_bytes().to_vec()) {
            Ok(bytes) => bytes.to_string(),
            Err(_source) => return Err(Flaw::Challenge),
        };
        if client.of_type != "webauthn.get" {
            Err(Flaw::Type)
        } else if client.challenge != expected {
            Err(Flaw::Challenge)
        } else if client.origin != self.origin {
            Err(Flaw::Origin)
        } else if client.cross_origin || client.top_origin {
            Err(Flaw::Embedded)
        } else {
            Ok(())
        }
    }

    fn authenticator_data(&self, data: &[u8]) -> Result<(), Flaw> {
        let (party, rest) = data.split_at_checked(32).ok_or(Flaw::Parts)?;
        let flags = rest.first().ok_or(Flaw::Parts)?;
        let set = |flag: u8| flags & flag != 0;
        if party != self.hash.as_ref() {
            Err(Flaw::RpId)
        } else if !set(PRESENT) {
            Err(Flaw::NotPresent)
        } else if !set(VERIFIED) {
            Err(Flaw::NotVerified)
        } else if set(BACKED_UP) && !set(MAY_BE_BACKED_UP) {
            Err(Flaw::BackupFlags)
        } else {
            Ok(())
        }
    }
}
