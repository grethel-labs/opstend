//! How far an order is. The flow engine turns it into the next action (`flow.md` 2).

use serde::{Deserialize, Serialize};

use crate::bounded::{List, Map};
use crate::failure::Failure;
use crate::history::Term;
use crate::number::Number;
use crate::order::{Button, WaitFor};
use crate::proof::StopEvidence;
use crate::receipt::{Direction, StepAnswer, StepFacts, StepKey};
use crate::step::{BackStep, FactName, Step};
use crate::time::Time;
use crate::wire::{empty, opt, value};
use crate::word::Word;

/// A call that was stored before it was sent.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Intent {
    /// Which attempt of which step.
    pub key: StepKey,
    /// Its number in the order.
    pub seq: Number,
    /// The term of the leader that stored it.
    pub term: Term,
    /// When.
    pub at: Time,
    /// The answer. Missing as long as nobody knows what became of it.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub answer: Option<StepAnswer>,
}

/// Why an order does not go on at the moment.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Paused {
    /// It waits.
    Waiting {
        /// For what.
        on: WaitFor,
        /// Until when.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        until: Option<Time>,
    },
    /// It cannot go on safely by itself.
    Halted {
        /// Why.
        reason: Box<Failure>,
        /// What a person can do.
        buttons: List<Button>,
        /// When it tries again by itself.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        tries_again: Option<Time>,
    },
}

/// What a person asks of a running or halted order.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Request {
    /// Stop and take everything back, if that is still possible.
    #[serde(with = "empty")]
    Cancel,
    /// Go on.
    #[serde(with = "empty")]
    Resume,
    /// Take everything back.
    #[serde(with = "empty")]
    GoBack,
    /// A node is off or lost.
    #[serde(with = "value")]
    ServerGone(StopEvidence),
    /// End it as it is.
    #[serde(with = "empty")]
    AcceptAsIs,
}

/// The stored state of a flow.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OrderRun {
    /// The flow.
    pub flow: Word,
    /// Its version. It stays in the code until no order uses it.
    pub version: u16,
    /// The steps.
    pub steps: List<Step>,
    /// The way back.
    pub back: List<BackStep>,
    /// Which way it goes.
    pub direction: Direction,
    /// The present step in this direction.
    pub cursor: u16,
    /// The attempt within the step.
    pub attempt: u32,
    /// Rises with every new key and never falls, also when the direction changes.
    pub seq: Number,
    /// What was stored before it was sent.
    pub intents: List<Intent>,
    /// The results that later steps need.
    pub facts: Map<FactName, StepFacts>,
    /// The intent of the turning point was stored, so it cannot go back any more.
    pub turned: bool,
    /// Cleaning up on silent nodes that nothing else waits for.
    pub owed: List<StepKey>,
    /// Why it does not go on.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub paused: Option<Paused>,
    /// A person asked to stop.
    pub cancel: bool,
}
