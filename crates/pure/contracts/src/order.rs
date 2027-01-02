//! One record for the whole life of an order: wish, preview, approvals, run and result (`kernel.md` 2.3).

use serde::{Deserialize, Serialize};

use crate::actor::{Actor, Origin};
use crate::bounded::{List, Text};
use crate::change::Changes;
use crate::digest::Digest;
use crate::effect::Risk;
use crate::failure::{Failure, Next};
use crate::id::{NodeId, OrderId, Uid};
use crate::number::Number;
use crate::object_kind::{Finding, Person, Window};
use crate::order_run::OrderRun;
use crate::outcome::Outcome;
use crate::plan::Plan;
use crate::time::Time;
use crate::wire::{empty, opt, value};
use crate::word::Word;

/// What is wanted, by whom and why.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Wish {
    /// The changes.
    pub changes: Changes,
    /// The flow that brings them about.
    pub flow: Word,
    /// Its version.
    pub flow_version: u16,
    /// Who wants it.
    pub requested_by: Actor,
    /// From where it came.
    pub origin: Origin,
    /// Why, in words.
    pub reason: Text,
    /// The finding it answers.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub because_of: Option<Uid<Finding>>,
    /// Not before this time.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub not_before: Option<Time>,
    /// Only in this window.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub in_window: Option<Uid<Window>>,
    /// The day on which it is asked about together with others.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub bundle_day: Option<Time>,
    /// The order it belongs to.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub parent: Option<OrderId>,
}

/// How a person approved.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalKind {
    /// With a click in a session.
    Click,
    /// With a passkey.
    Passkey,
    /// With the key of the command line.
    CommandLine,
    /// Beforehand, by a rule.
    Rule,
}

/// One approval. It holds for one plan only.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Approval {
    /// By whom.
    pub by: Uid<Person>,
    /// How.
    pub how: ApprovalKind,
    /// The plan that was shown.
    pub plan_digest: Digest,
    /// When.
    pub at: Time,
    /// Since when it counts no more.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub void: Option<Time>,
}

/// What an order waits for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum WaitFor {
    /// A person's answer.
    #[serde(with = "empty")]
    Person,
    /// Its window.
    #[serde(with = "empty")]
    Window,
    /// Another order that holds a lock.
    #[serde(with = "value")]
    Lock(OrderId),
    /// A node that does not answer.
    #[serde(with = "value")]
    Node(NodeId),
    /// Free memory on a node.
    #[serde(with = "value")]
    Memory(NodeId),
    /// A time.
    #[serde(with = "value")]
    Date(Time),
}

/// What a person can do with a halted order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Button {
    /// Go on.
    #[serde(with = "empty")]
    Resume,
    /// Take everything back.
    #[serde(with = "empty")]
    GoBack,
    /// Say that this node is off or lost.
    #[serde(with = "value")]
    ServerGone(NodeId),
    /// End it as it is.
    #[serde(with = "empty")]
    AcceptAsIs,
}

/// Where an order stands.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum OrderState {
    /// It waits.
    #[serde(with = "value")]
    Waiting(WaitFor),
    /// It goes forward.
    #[serde(with = "empty")]
    Running,
    /// It goes back.
    #[serde(with = "empty")]
    Returning,
    /// It cannot go on safely by itself. It keeps its locks.
    Halted {
        /// Why.
        reason: Box<Failure>,
        /// What a person can do.
        buttons: List<Button>,
        /// When it tries again by itself.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        tries_again: Option<Time>,
    },
    /// It is over. How, stands in `outcome`.
    #[serde(with = "empty")]
    Ended,
}

/// An order.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Order {
    /// Its identifier.
    pub id: OrderId,
    /// The number people read.
    pub number: Number,
    /// What is wanted.
    pub wish: Wish,
    /// What it will do.
    pub preview: Plan,
    /// The digest a person approves.
    pub plan_digest: Digest,
    /// The risk that is in the digest.
    pub risk: Risk,
    /// Who approved it.
    pub approvals: List<Approval>,
    /// Where it stands.
    pub state: OrderState,
    /// How far it is. Missing until it starts.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub run: Option<OrderRun>,
    /// How it ended.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub outcome: Option<Outcome>,
    /// What a person still has to do.
    pub left_to_do: List<Next>,
    /// Until when it can be undone.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub undo_until: Option<Time>,
    /// The order that goes on where this one ended.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub successor: Option<OrderId>,
}

#[cfg(test)]
mod tests;
