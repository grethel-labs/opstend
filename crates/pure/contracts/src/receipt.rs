//! What a node did, signed with its key. A receipt is stored before it is sent, and it outlives an update.

use serde::{Deserialize, Serialize};

use crate::bounded::{List, Short};
use crate::digest::Digest;
use crate::failure::Failure;
use crate::history::Epoch;
use crate::id::{FleetId, NodeId, OrderId, Uid, Uuid};
use crate::instance::{CheckResult, Ended, InstanceState, PowerState};
use crate::number::Number;
use crate::object_kind::{Service, Target};
use crate::observation::Observation;
use crate::opaque::OpaqueFields;
use crate::purpose::Purpose;
use crate::signed::{Format, FormatOf, Signed};
use crate::time::Time;
use crate::wire::{empty, value};
use crate::word::Word;

/// The way an order goes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Direction {
    /// To the wish.
    Forward,
    /// To the state before.
    Back,
}

/// Names one attempt of one step. A repeated request with the same key acts once.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StepKey {
    /// The order.
    pub order: OrderId,
    /// The way it goes.
    pub direction: Direction,
    /// The step.
    pub step: Word,
    /// 0 for the first attempt.
    pub attempt: u32,
}

/// An epoch that a node has ended. It was in the journal of the node before the instance was stopped.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EpochEnd {
    /// Whose run right.
    pub subject: Target,
    /// Which epoch.
    pub epoch: Epoch,
    /// How it ended.
    pub ended: Ended,
    /// Whether it ever ran in this epoch.
    pub started_ever: bool,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// What later steps need from a step.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum StepFacts {
    /// Nothing.
    #[serde(with = "empty")]
    None,
    /// The state of an instance, read back after the change.
    #[serde(with = "value")]
    Instance(Observation<InstanceState>),
    /// An epoch ended on this node.
    #[serde(with = "value")]
    EpochEnded(EpochEnd),
    /// These images are there.
    #[serde(with = "value")]
    Images(List<Digest>),
    /// A check ran.
    #[serde(with = "value")]
    Check(CheckResult),
    /// The power of a machine, read back.
    #[serde(with = "value")]
    Powered(PowerState),
    /// This node carries the address of a service. Gateways believe only this.
    Carries {
        /// The service.
        service: Uid<Service>,
        /// Its address.
        address: Short,
        /// The epoch it carries it in.
        epoch: Epoch,
    },
}

/// How a step ended.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum StepResult {
    /// It did what it should.
    #[serde(with = "value")]
    Ok(StepFacts),
    /// It did not.
    #[serde(with = "value")]
    Failed(Failure),
}

/// What a node did for one key.
///
/// A receipt of a newer version may have more fields. They stay in [`unknown`](Self::unknown), because the signature
/// covers them, and never change a decision.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Receipt {
    /// `receipt/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// The node that signs.
    pub node: NodeId,
    /// What it was asked for.
    pub key: StepKey,
    /// The number of the request within the order.
    pub seq: Number,
    /// Whether anything may have been changed.
    pub begun: bool,
    /// How it ended.
    pub result: StepResult,
    /// The digest of the operation that was done, for the purpose `once-content`.
    pub content: Digest,
    /// When it began.
    pub started_at: Time,
    /// When it ended.
    pub ended_at: Time,
    /// The start of the node in which it ran.
    pub boot_id: Uuid,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

impl Format for Receipt {
    const FORMAT: &'static str = "receipt/v1";
    const PURPOSE: Purpose = Purpose::Receipt;
}

/// A receipt as it is stored and sent.
pub type SignedReceipt = Signed<Receipt>;

/// What became of a request.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Became {
    /// It ended, well or not.
    #[serde(with = "value")]
    Done(Box<SignedReceipt>),
    /// It still runs.
    #[serde(with = "empty")]
    Running,
    /// It never arrived, and it will be refused if it still does: the tombstone is on disk.
    #[serde(with = "empty")]
    NeverReceived,
    /// It began, there is no receipt, and it does not run any more.
    #[serde(with = "empty")]
    Unclear,
}

/// What the step `observe` saw.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Seen {
    /// The effect is there.
    #[serde(with = "value")]
    Already(StepFacts),
    /// The effect is not there.
    #[serde(with = "empty")]
    NotYet,
    /// Nobody can tell.
    #[serde(with = "empty")]
    Unknown,
}

/// The answer to one intent, for the flow engine.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum StepAnswer {
    /// What became of a request to a node.
    #[serde(with = "value")]
    Became(Became),
    /// What was seen.
    #[serde(with = "value")]
    Observed(Seen),
    /// A step of the kernel was stored.
    #[serde(with = "value")]
    Stored(StepFacts),
    /// It was refused before anything began.
    #[serde(with = "value")]
    Refused(Failure),
    /// The node does not answer.
    #[serde(with = "empty")]
    Silent,
}

#[cfg(test)]
mod tests {
    use super::{StepAnswer, StepFacts};
    use crate::wire::tests::{comes_back, refuses};

    #[test]
    fn facts_of_a_newer_version_are_kept_at_every_place() {
        comes_back::<StepFacts>(concat!(
            r#"{"kind":"instance","value":{"kind":"known","value":{"phase":"stopped","units":["#,
            r#"{"name":"web","running":false,"since":"2030-01-02T03:04:05Z","restarts":2,"#,
            r#""ended":{"by":"itself","how":"killed","code":-9,"at":"2030-01-02T03:04:05Z","later":1},"#,
            r#""memory_bytes":0,"later":2}],"later":3},"#,
            r#""source":{"kind":"node","value":"0a0a0a0a-0000-4000-8000-000000000001"},"#,
            r#""at":"2030-01-02T03:04:05Z","until":"2030-01-02T03:05:05Z"}}"#
        ));
        comes_back::<StepFacts>(
            r#"{"kind":"check","value":{"passed":true,"seen":"200","took_ms":12,"later":[1]}}"#,
        );
    }

    #[test]
    fn an_unknown_fact_is_refused_and_not_read_as_nothing() {
        refuses::<StepFacts>(r#"{"kind":"later"}"#);
        refuses::<StepFacts>(r#"{"kind":"none","value":1}"#);
    }

    #[test]
    fn a_silent_node_is_an_answer_of_its_own() {
        assert_eq!(
            comes_back::<StepAnswer>(r#"{"kind":"silent"}"#),
            StepAnswer::Silent
        );
        comes_back::<StepAnswer>(r#"{"kind":"became","value":{"kind":"never_received"}}"#);
        comes_back::<StepAnswer>(
            r#"{"kind":"observed","value":{"kind":"already","value":{"kind":"none"}}}"#,
        );
    }
}
