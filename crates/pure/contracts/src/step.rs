//! One step of an order, as an area plans it and a person approves it (`flow.md` 2.1).

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::effect::Effect;
use crate::id::NodeId;
use crate::ledger::EntryType;
use crate::node_order::Bound;
use crate::operation::Operation;
use crate::time::Seconds;
use crate::wire::{empty, opt, value};
use crate::word::Word;

/// The name under which the result of a step is kept for later ones.
pub type FactName = Word;

/// Where a step happens. Several nodes are several steps.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum StepTarget {
    /// In the store of the control plane.
    #[serde(with = "empty")]
    Kernel,
    /// On this node.
    #[serde(with = "value")]
    Node(NodeId),
}

/// What a step means for the way back.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepKind {
    /// It can be taken back.
    Reversible,
    /// With its intent the order cannot go back any more. A flow has at most one.
    Turning,
    /// It comes after the turning point.
    ForwardOnly,
}

/// What to do if nobody knows whether a step happened.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Repeat {
    /// Do it again.
    Safe,
    /// Look first.
    ReadFirst,
    /// Stop and ask.
    Never,
}

/// What a node will demand before it does a step.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ProofNeed {
    /// A ledger entry of this type.
    #[serde(with = "value")]
    Entry(EntryType),
    /// A once-proof.
    #[serde(with = "empty")]
    Once,
}

/// One step.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Step {
    /// Its name, unique in the flow.
    pub name: Word,
    /// Where it happens.
    pub target: StepTarget,
    /// What it does.
    pub does: Operation,
    /// What it means for the way back.
    pub kind: StepKind,
    /// What to do if nobody knows whether it happened.
    pub repeat: Repeat,
    /// The operation that looks whether it happened.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub observe: Option<Operation>,
    /// It touches something people use.
    pub in_use: bool,
    /// How long one attempt may run.
    pub limit_s: Seconds,
    /// How long errors that may pass are waited out.
    pub patience_s: Seconds,
    /// The limits of values known only at run time.
    pub bounds: List<Bound>,
    /// The results of earlier steps it needs.
    pub needs: List<FactName>,
    /// What the node will demand.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub proof: Option<ProofNeed>,
    /// What it does to the world.
    pub effects: List<Effect>,
}

/// A step of the way back.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BackStep {
    /// What is done.
    pub step: Step,
    /// It runs only if the intent of this forward step was stored.
    pub if_intended: Word,
}
