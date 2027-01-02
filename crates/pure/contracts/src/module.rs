//! What an area says about itself and answers to the kernel (`contracts.md` 3).

use serde::{Deserialize, Serialize};

use crate::bounded::{List, NonEmpty};
use crate::change::Change;
use crate::condition::Condition;
use crate::effect::{Risk, WayBack};
use crate::fact::FactQuery;
use crate::failure::Failure;
use crate::object_kind::{KindName, Target};
use crate::observation::{Can, UnknownReason};
use crate::step::Repeat;
use crate::time::Time;
use crate::wire::{empty, opt, value};
use crate::word::{TextId, Word};

/// One operation that an area offers.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OperationDescription {
    /// Its name.
    pub name: Word,
    /// On which kind.
    pub on: KindName,
    /// The schema of its input.
    pub input_schema: Word,
    /// The role a person needs.
    pub role: Word,
    /// The lowest risk it has. The effects of its plan can only raise it.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub risk: Option<Risk>,
    /// The effects it can have.
    pub effects: List<Word>,
    /// What to do if nobody knows whether it happened.
    pub repeat: Repeat,
    /// What undoing gives back.
    pub way_back: WayBack,
    /// What is measured before it counts as done, and from where.
    pub measured: TextId,
    /// The page where people find it.
    pub page: Word,
}

/// What an area has and can.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AreaDescription {
    /// Its name.
    pub area: Word,
    /// The kinds it owns. Only it writes their `status`.
    pub kinds: List<KindName>,
    /// What can be done.
    pub operations: List<OperationDescription>,
    /// The facts it can answer.
    pub facts: List<Word>,
}

/// How much is behind an answer that something can be done.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    /// The program knows how.
    Supported,
    /// The person may.
    Allowed,
    /// Everything it needs is there now.
    Ready,
    /// It was seen working.
    Observed,
}

/// Whether an operation can be done on a target, and how certain that is.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Judgement {
    /// Whether.
    pub can: Can,
    /// What was looked at.
    pub stage: Stage,
}

/// Why there is no plan.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum PlanError {
    /// These facts are needed as well. An area may ask at most three times.
    #[serde(with = "value")]
    NeedMore(NonEmpty<FactQuery>),
    /// It cannot be done.
    #[serde(with = "value")]
    Failure(Box<Failure>),
}

/// What an area wants to do about the difference between `spec` and `status`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Reconciled {
    /// Nothing.
    #[serde(with = "empty")]
    Done,
    /// Look again at this time.
    #[serde(with = "value")]
    Later(Time),
    /// Order this change.
    #[serde(with = "value")]
    Propose(Box<Change>),
    /// It cannot go on, and this says why.
    #[serde(with = "value")]
    Blocked(Box<Condition>),
}

/// Whether something may stand still for a while.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum GoDown {
    /// It may.
    #[serde(with = "empty")]
    Yes,
    /// It may not.
    No {
        /// Why not.
        reason: TextId,
    },
    /// It may when this is done.
    #[serde(with = "value")]
    WaitsFor(Target),
    /// Nobody can tell. That is no permission.
    Unknown {
        /// Why not.
        reason: UnknownReason,
    },
}
