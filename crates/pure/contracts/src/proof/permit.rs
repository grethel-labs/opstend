use super::{mismatch, no_proof, refused};
use crate::approval::OnceProof;
use crate::blob::Blob;
use crate::digest::Digest;
use crate::failure::Refused;
use crate::history::{Compared, History};
use crate::id::{FleetId, NodeId, Uuid};
use crate::kind::ErrorKind;
use crate::ledger::{EntryType, LedgerView};
use crate::number::Number;
use crate::object_kind::Target;
use crate::purpose::Purpose;
use crate::signed::{Method, Signed, Verifier};
use crate::time::Time;

/// What a ledger entry must permit.
pub struct Permitted<'a> {
    /// The type of the entry.
    pub entry_type: EntryType,
    /// What it is about; nothing for the whole fleet.
    pub subject: Option<Target>,
    /// The present time.
    pub now: Time,
    /// The checked ledger.
    pub ledger: &'a dyn LedgerView,
}

/// A person signed this state, and it still holds.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LedgerPermit {
    no: Number,
}

impl LedgerPermit {
    /// Checks that the entry is of this type and subject, and neither closed nor over. Whether its content covers
    /// what is asked is judged by the area that knows the content.
    pub fn verify(no: Number, expected: &Permitted<'_>) -> Result<Self, Refused> {
        let entry = expected.ledger.entry(no).ok_or_else(no_proof)?;
        let body = entry.body.as_ref().ok_or_else(no_proof)?;
        if entry.signed.entry_type != expected.entry_type || body.subject != expected.subject {
            return Err(mismatch());
        }
        // A field we do not know may narrow what was permitted.
        if !entry.is_understood() {
            return Err(no_proof());
        }
        let over = entry.signed.until.is_some_and(|end| expected.now >= end);
        if over || expected.ledger.is_closed(no) {
            return Err(Refused {
                kind: ErrorKind::Gone,
                sub: None,
            });
        }
        Ok(Self { no })
    }

    /// The number of the entry.
    #[must_use]
    pub fn no(&self) -> Number {
        self.no
    }
}

/// What a node asked a person to sign, as it remembers it.
pub struct Challenge<'a> {
    /// The fleet.
    pub fleet: FleetId,
    /// The present history.
    pub history: &'a History,
    /// This node.
    pub node: NodeId,
    /// The order.
    pub request: Uuid,
    /// The plan of the order.
    pub plan: Digest,
    /// The digest of the operation, computed by this node itself.
    pub content: Digest,
    /// The random bytes it gave for this content.
    pub value: &'a Blob<32, 32>,
    /// Until when they count.
    pub until: Time,
    /// The present time.
    pub now: Time,
}

/// A person permitted this operation in this order once. The node stores it durably and then forgets the value, so
/// the same proof gives no second one.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OncePermit {
    request: Uuid,
    content: Digest,
}

impl OncePermit {
    /// Finds the grant of this node in the proof and compares everything it remembers.
    pub fn verify(
        proof: &Signed<OnceProof>,
        by: &dyn Verifier,
        asked: &Challenge<'_>,
    ) -> Result<Self, Refused> {
        signed_by_person(proof, by)?;
        let said = &proof.signed;
        if said.fleet != asked.fleet || said.history.compare(asked.history) != Compared::Equal {
            return Err(mismatch());
        }
        let planned = |o: &&crate::approval::OrderRef| o.request == asked.request;
        let order = said.orders.as_slice().iter().find(planned);
        if order.is_none_or(|order| order.plan != asked.plan) {
            let sub = crate::word!("changed_since_plan");
            return Err(refused(ErrorKind::Conflict, sub));
        }
        let granted = said.grants.as_slice().iter().any(|grant| {
            (grant.node, grant.request, grant.content) == (asked.node, asked.request, asked.content)
                && grant.value == *asked.value
        });
        if !granted || asked.now > asked.until {
            return Err(no_proof());
        }
        Ok(Self {
            request: asked.request,
            content: asked.content,
        })
    }

    /// The order it belongs to.
    #[must_use]
    pub fn request(&self) -> Uuid {
        self.request
    }

    /// The digest of the operation it permits.
    #[must_use]
    pub fn content(&self) -> &Digest {
        &self.content
    }
}

/// Only a passkey or the key of the command line signs a once-proof (`security.md` 4.3): neither a node nor the
/// paper code.
fn signed_by_person(proof: &Signed<OnceProof>, by: &dyn Verifier) -> Result<(), Refused> {
    let digest = proof.digest()?;
    let person = |method| matches!(method, Method::Passkey | Method::CommandLine);
    let signature = proof.signatures.iter().find(|s| person(s.method));
    let signature = signature.ok_or_else(Refused::signature)?;
    by.verify(Purpose::OnceProof, &digest, signature)
        .map(|_signer| ())
}
