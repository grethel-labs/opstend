//! Proofs. Each has private fields and one public way to it, `verify`. Only the evidence is stored and sent; whoever
//! needs the proof checks it again.

mod no_holder;
mod owned;
mod permit;
mod stop;

use serde::Serialize;

use crate::digest::KeyId;
use crate::failure::Refused;
use crate::id::{FleetId, NodeId};
use crate::kind::ErrorKind;
use crate::ledger::LedgerView;
use crate::object_kind::Target;
use crate::receipt::{EpochEnd, SignedReceipt, StepFacts, StepResult};
use crate::signed::{Format, Signed, Verifier};
use crate::word::Word;

pub use self::no_holder::{NoHolder, Nobody};
pub use self::owned::OwnedBy;
pub use self::permit::{Challenge, LedgerPermit, OncePermit, Permitted};
pub use self::stop::{Expected, How, Leader, LeaseRecord, StopEvidence, StopProof};

fn refused(kind: ErrorKind, sub: Word) -> Refused {
    Refused {
        kind,
        sub: Some(sub),
    }
}

/// It is about something else than it should be.
fn mismatch() -> Refused {
    refused(ErrorKind::Conflict, crate::word!("identity_mismatch"))
}

fn stale_epoch() -> Refused {
    refused(ErrorKind::Conflict, crate::word!("stale_epoch"))
}

/// What was sent proves nothing of what it should.
fn no_proof() -> Refused {
    refused(ErrorKind::NeedsApproval, crate::word!("proof_missing"))
}

/// Whether `key` signed it.
fn signed_by<T: Format + Serialize>(
    signed: &Signed<T>,
    key: KeyId,
    by: &dyn Verifier,
) -> Result<(), Refused> {
    let digest = signed.digest()?;
    let signature = signed.signatures.iter().find(|s| s.signer == key);
    let signature = signature.ok_or_else(Refused::signature)?;
    if by.verify(T::PURPOSE, &digest, signature)? == key {
        Ok(())
    } else {
        Err(Refused::signature())
    }
}

/// The end of an epoch of `subject` that `node` itself signed.
fn ended_by<'a>(
    receipt: &'a SignedReceipt,
    (fleet, node, subject): (FleetId, NodeId, Target),
    by: &dyn Verifier,
    ledger: &dyn LedgerView,
) -> Result<&'a EpochEnd, Refused> {
    let said = &receipt.signed;
    if said.fleet != fleet || said.node != node {
        return Err(mismatch());
    }
    let key = ledger.node_key(node).ok_or_else(Refused::signature)?;
    signed_by(receipt, key, by)?;
    let StepResult::Ok(StepFacts::EpochEnded(end)) = &said.result else {
        return Err(no_proof());
    };
    if end.subject != subject {
        return Err(mismatch());
    }
    Ok(end)
}

#[cfg(test)]
mod tests;
