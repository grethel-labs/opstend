use serde::{Deserialize, Serialize};

use super::{ended_by, mismatch, no_proof, signed_by, stale_epoch};
use crate::digest::KeyId;
use crate::failure::Refused;
use crate::history::{Compared, Epoch, History, Term};
use crate::id::{FleetId, NodeId};
use crate::kind::ErrorKind;
use crate::ledger::{EntryType, LedgerView};
use crate::number::Number;
use crate::object_kind::Target;
use crate::purpose::Purpose;
use crate::receipt::SignedReceipt;
use crate::signed::{Format, FormatOf, Signed, Verifier};
use crate::time::{Seconds, Time};
use crate::wire::value;

/// How long a lease lasts after its last renewal, and what is added for clocks that differ (`agent.md` 4.5).
const LEASE: Seconds = Seconds::new(8 * 60);
const MARGIN: Seconds = Seconds::new(2 * 60);

/// What the leader knows about a lease. It signs this only for an instance that really has one: any other goes on
/// running without renewals.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LeaseRecord {
    /// `lease/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// Whose run right.
    pub subject: Target,
    /// The epoch the lease belongs to.
    pub epoch: Epoch,
    /// The node that held it.
    pub node: NodeId,
    /// When the last renewal was asked for.
    pub last_request: Time,
    /// From when on this leader has waited. A new one starts at its election, because it does not know what the one
    /// before renewed.
    pub waited_from: Time,
    /// How long the instance may take to stop.
    pub stop_grace_s: Seconds,
    /// The term of the leader that signs.
    pub term: Term,
}

impl Format for LeaseRecord {
    const FORMAT: &'static str = "lease/v1";
    const PURPOSE: Purpose = Purpose::Lease;
}

/// What can prove that an instance does not run any more. This is stored and sent, never the proof.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum StopEvidence {
    /// The node that held the epoch says that it ended.
    #[serde(with = "value")]
    Receipt(Box<SignedReceipt>),
    /// The lease is over.
    #[serde(with = "value")]
    Lease(Box<Signed<LeaseRecord>>),
    /// A person declared the node dead.
    Declared {
        /// The number of the ledger entry that closes the node.
        closes: Number,
    },
}

/// The leader whose grants by a majority were checked.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Leader {
    /// Its term.
    pub term: Term,
    /// Its key.
    pub key: KeyId,
}

/// What the evidence must be about.
pub struct Expected<'a> {
    /// The fleet.
    pub fleet: FleetId,
    /// Whose run right.
    pub subject: Target,
    /// The epoch that must have ended.
    pub epoch: &'a Epoch,
    /// The node that got this epoch.
    pub holder: NodeId,
    /// The present history.
    pub history: &'a History,
    /// The present time.
    pub now: Time,
    /// The present leader. Without one no lease proves anything.
    pub leader: Option<&'a Leader>,
    /// The checked ledger.
    pub ledger: &'a dyn LedgerView,
}

/// By what it is proven.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum How {
    /// The node stopped it and said so.
    Exited,
    /// Its lease ended.
    LeaseExpired,
    /// A person declared the node dead.
    DeclaredDead,
}

/// The holder of an epoch does not run any more, and can start again only with a higher one.
///
/// ```compile_fail,E0451
/// use opstend_contracts::proof::{How, StopProof};
/// fn forged(other: StopProof) -> StopProof {
///     StopProof { how: How::Exited, ..other }
/// }
/// ```
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopProof {
    subject: Target,
    epoch: Epoch,
    how: How,
    at: Time,
}

impl StopProof {
    /// The only way to a proof. What does not clearly say that exactly this epoch ended is refused.
    pub fn verify(
        evidence: &StopEvidence,
        by: &dyn Verifier,
        expected: &Expected<'_>,
    ) -> Result<Self, Refused> {
        let (how, at) = match evidence {
            StopEvidence::Receipt(receipt) => (How::Exited, exited(receipt, by, expected)?),
            StopEvidence::Lease(record) => {
                (How::LeaseExpired, lease_expired(record, by, expected)?)
            }
            StopEvidence::Declared { closes } => {
                declared_dead(*closes, expected)?;
                (How::DeclaredDead, expected.now)
            }
        };
        Ok(Self {
            subject: expected.subject,
            epoch: expected.epoch.clone(),
            how,
            at,
        })
    }

    /// Whose run right.
    #[must_use]
    pub fn subject(&self) -> Target {
        self.subject
    }

    /// The epoch that is spent.
    #[must_use]
    pub fn epoch(&self) -> &Epoch {
        &self.epoch
    }

    /// By what it is proven. For storage that several nodes share, not every way is enough.
    #[must_use]
    pub fn how(&self) -> How {
        self.how
    }

    /// When it ended, or from when on it is certain.
    #[must_use]
    pub fn at(&self) -> Time {
        self.at
    }
}

fn same_epoch(epoch: &Epoch, expected: &Epoch) -> Result<(), Refused> {
    if epoch.compare(expected) == Compared::Equal {
        Ok(())
    } else {
        Err(stale_epoch())
    }
}

fn exited(
    receipt: &SignedReceipt,
    by: &dyn Verifier,
    expected: &Expected<'_>,
) -> Result<Time, Refused> {
    let whose = (expected.fleet, expected.holder, expected.subject);
    let end = ended_by(receipt, whose, by, expected.ledger)?;
    same_epoch(&end.epoch, expected.epoch)?;
    Ok(receipt.signed.ended_at)
}

fn lease_expired(
    record: &Signed<LeaseRecord>,
    by: &dyn Verifier,
    expected: &Expected<'_>,
) -> Result<Time, Refused> {
    let leader = expected.leader.ok_or_else(no_proof)?;
    signed_by(record, leader.key, by)?;
    let said = &record.signed;
    let whose = (said.fleet, said.node, said.subject);
    if whose != (expected.fleet, expected.holder, expected.subject) {
        return Err(mismatch());
    }
    same_epoch(&said.epoch, expected.epoch)?;
    // An epoch of an older history: nobody knows whether its node has heard of the present one.
    let present = said.epoch.history.compare(expected.history) == Compared::Equal;
    if !present || said.term.compare(&leader.term) != Compared::Equal {
        return Err(no_proof());
    }
    let over = said.last_request.max(said.waited_from);
    let over = over.after(LEASE).after(said.stop_grace_s).after(MARGIN);
    if expected.now < over {
        return Err(Refused {
            kind: ErrorKind::Busy,
            sub: None,
        });
    }
    Ok(over)
}

fn declared_dead(closes: Number, expected: &Expected<'_>) -> Result<(), Refused> {
    let entry = expected.ledger.entry(closes).ok_or_else(no_proof)?;
    if entry.signed.entry_type != EntryType::Close || !entry.is_understood() {
        return Err(no_proof());
    }
    let subject = entry.body.as_ref().and_then(|body| body.subject);
    if subject != Some(expected.holder.into()) {
        return Err(mismatch());
    }
    // An orderly leave does not say that the node is off.
    if !expected.ledger.declares_dead(closes) {
        return Err(no_proof());
    }
    // A `close` about a node may also end something else than the node itself.
    if expected.ledger.node_key(expected.holder).is_some() {
        return Err(no_proof());
    }
    Ok(())
}
