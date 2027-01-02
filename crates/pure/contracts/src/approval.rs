//! What a person signs to confirm orders (`formats.md` 5). Nothing unknown is accepted here.

use serde::{Deserialize, Serialize};

use crate::blob::Blob;
use crate::bounded::List;
use crate::digest::Digest;
use crate::history::History;
use crate::id::{FleetId, NodeId, Uuid};
use crate::ledger::LedgerEntry;
use crate::purpose::Purpose;
use crate::signed::{Format, FormatOf, Signed};
use crate::sorted::{SortKey, Sorted};
use crate::wire::{opt, value};

/// One order and the plan that was shown.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OrderRef {
    /// The identifier of the order, or the `Idempotency-Key` with which it is submitted.
    pub request: Uuid,
    /// The digest of its plan.
    pub plan: Digest,
}

impl SortKey for OrderRef {
    type Key = Uuid;

    fn sort_key(&self) -> Uuid {
        self.request
    }
}

/// An approval of one or several orders. Each stands there once, so one approval starts nothing twice.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OrderList {
    /// `approval/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// The orders.
    pub orders: Sorted<OrderRef>,
}

impl Format for OrderList {
    const FORMAT: &'static str = "approval/v1";
    const PURPOSE: Purpose = Purpose::Approval;
}

/// One operation that one node may do once.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Grant {
    /// The node that gave the value.
    pub node: NodeId,
    /// The order it belongs to.
    pub request: Uuid,
    /// The digest of the operation with its whole input.
    pub content: Digest,
    /// The random bytes this node gave for this content.
    pub value: Blob<32, 32>,
}

impl SortKey for Grant {
    type Key = (Uuid, Uuid, Digest);

    fn sort_key(&self) -> Self::Key {
        (self.node.uuid(), self.request, self.content)
    }
}

/// Permits operations that cannot be taken back, each once. It is an approval of its orders as well.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OnceProof {
    /// `once-proof/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// The history in which it was signed.
    pub history: History,
    /// The orders with their plans.
    pub orders: Sorted<OrderRef>,
    /// The operations.
    pub grants: Sorted<Grant>,
}

impl Format for OnceProof {
    const FORMAT: &'static str = "once-proof/v1";
    const PURPOSE: Purpose = Purpose::OnceProof;
}

/// What a person adds to a click when the plan demands more.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Proof {
    /// A signed approval.
    #[serde(with = "value")]
    Approval(Signed<OrderList>),
    /// A once-proof.
    #[serde(with = "value")]
    Once(Signed<OnceProof>),
    /// New ledger entries. The last one holds the signature.
    #[serde(with = "value")]
    Ledger(List<LedgerEntry>),
    /// Both, signed with one touch.
    Both {
        /// The entries.
        entries: List<LedgerEntry>,
        /// The once-proof.
        once: Signed<OnceProof>,
    },
}

/// A person confirms a plan.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Confirm {
    /// The plan that was shown. If it changed meanwhile, the page asks again.
    pub plan_digest: Digest,
    /// Missing means a click.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub proof: Option<Proof>,
}
