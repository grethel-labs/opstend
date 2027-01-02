use super::{ended_by, no_proof};
use crate::failure::Refused;
use crate::history::{Compared, Epoch};
use crate::id::{FleetId, NodeId};
use crate::ledger::LedgerView;
use crate::object_kind::Target;
use crate::receipt::SignedReceipt;
use crate::signed::Verifier;

/// What must be true if nobody holds a run right.
pub struct Nobody<'a> {
    /// The fleet.
    pub fleet: FleetId,
    /// Whose run right.
    pub subject: Target,
    /// Every node that ever held it, with the last epoch it got. Empty for something new.
    pub earlier: &'a [(NodeId, Epoch)],
    /// The checked ledger.
    pub ledger: &'a dyn LedgerView,
}

/// Nobody holds the run right: every earlier holder has signed the end of its epoch.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NoHolder {
    subject: Target,
}

impl NoHolder {
    /// Looks for the end of every earlier holder. An end of a higher epoch of the same node counts as well.
    pub fn verify(
        ends: &[SignedReceipt],
        by: &dyn Verifier,
        expected: &Nobody<'_>,
    ) -> Result<Self, Refused> {
        for (node, epoch) in expected.earlier {
            let mut proven = false;
            for receipt in ends.iter().filter(|r| r.signed.node == *node) {
                let whose = (expected.fleet, *node, expected.subject);
                let end = ended_by(receipt, whose, by, expected.ledger)?;
                proven |= matches!(
                    end.epoch.compare(epoch),
                    Compared::Equal | Compared::Greater
                );
            }
            if !proven {
                return Err(no_proof());
            }
        }
        Ok(Self {
            subject: expected.subject,
        })
    }

    /// Whose run right is free.
    #[must_use]
    pub fn subject(&self) -> Target {
        self.subject
    }
}
