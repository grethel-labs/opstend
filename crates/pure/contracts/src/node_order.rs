//! What the leader tells a node to do, signed once per order, node and term. Nothing unknown is accepted here.

use serde::{Deserialize, Serialize};

use crate::bounded::{List, Map, Short};
use crate::digest::Digest;
use crate::effect::Effect;
use crate::failure::Refused;
use crate::history::{Epoch, Term};
use crate::id::{FleetId, NodeId, OrderId, Uuid};
use crate::kind::ErrorKind;
use crate::mark::Mark;
use crate::number::Number;
use crate::operation::Operation;
use crate::proof::StopEvidence;
use crate::purpose::Purpose;
use crate::receipt::{Direction, StepKey};
use crate::signed::{Format, FormatOf};
use crate::time::Time;
use crate::wire::{opt, value};
use crate::word::Word;

/// The limit of a value that is known only at run time.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bound {
    /// Which value.
    pub field: Word,
    /// What it may be.
    pub allowed: BoundSet,
}

/// What a value may be.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum BoundSet {
    /// One of these texts.
    #[serde(with = "value")]
    OneOf(List<Short>),
    /// A number from the first to the last, both included.
    Range {
        /// The first one.
        from: Number,
        /// The last one.
        to: Number,
    },
}

/// Where the node finds the proof that a person permitted it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum ProofRef {
    /// The ledger entry with this number.
    #[serde(with = "value")]
    Entry(Number),
    /// The once-proof that was redeemed for this order.
    #[serde(with = "value")]
    Once(OrderId),
}

/// The epochs a step may carry, both included.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EpochRange {
    /// The lowest one.
    pub from: Epoch,
    /// The highest one.
    pub to: Epoch,
}

/// One step for this node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NodeStep {
    /// Its name in the flow.
    pub name: Word,
    /// The way it belongs to.
    pub direction: Direction,
    /// What to do.
    pub does: Operation,
    /// The limits of values known only at run time.
    pub bounds: List<Bound>,
    /// The epochs it may carry.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub epochs: Option<EpochRange>,
    /// The mark that must be found at the thing itself.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub expected_mark: Option<Mark>,
    /// What it does to the world. The node computes it itself and refuses if it differs.
    pub effects: List<Effect>,
}

/// All steps of an order for one node, in both directions.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NodeOrder {
    /// `node-order/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// The term of the leader that signs.
    pub term: Term,
    /// The order.
    pub order: OrderId,
    /// The plan a person saw.
    pub plan_digest: Digest,
    /// The flow.
    pub flow: Word,
    /// Its version.
    pub version: u16,
    /// The node it is for.
    pub node: NodeId,
    /// After this time no step begins any more.
    pub deadline: Time,
    /// What permits it.
    pub proofs: List<ProofRef>,
    /// The steps.
    pub steps: List<NodeStep>,
}

impl Format for NodeOrder {
    const FORMAT: &'static str = "node-order/v1";
    const PURPOSE: Purpose = Purpose::NodeOrder;
}

/// What a node reads of an order it could not read as [`NodeOrder`], to say why.
#[derive(Debug, Deserialize)]
pub struct Outline {
    signed: OutlineOrder,
}

#[derive(Debug, Deserialize)]
struct OutlineOrder {
    steps: List<OutlineStep>,
}

#[derive(Debug, Deserialize)]
struct OutlineStep {
    does: OutlineOperation,
}

#[derive(Debug, Deserialize)]
struct OutlineOperation {
    kind: Word,
}

impl Outline {
    /// The answer to the leader. An operation this version does not know is `unsupported`, in whichever step it stands,
    /// so the order stops before anything has changed. Every other fault of the form is `invalid`.
    #[must_use]
    pub fn refused(&self) -> Refused {
        let known = |step: &OutlineStep| Operation::NAMES.contains(&step.does.kind.as_str());
        let kind = if self.signed.steps.iter().all(known) {
            ErrorKind::Invalid
        } else {
            ErrorKind::Unsupported
        };
        Refused { kind, sub: None }
    }
}

/// The call of one step of a node order that the node already has.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StepCall {
    /// The session. Only the newest one counts.
    pub session: Uuid,
    /// Which attempt of which step.
    pub key: StepKey,
    /// Rises with every new key of the order.
    pub seq: Number,
    /// Values inside the bounds of the step.
    pub values: Map<Word, Short>,
    /// What proves that somebody else has stopped. The node checks it itself.
    pub evidence: List<StopEvidence>,
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::{NodeOrder, Outline, StepCall};
    use crate::kind::ErrorKind;
    use crate::purpose;
    use crate::receipt::Direction;
    use crate::signed::{Format, Signed};
    use crate::wire::tests::{changed, refuses, with_unknown, without};

    const ID: &str = "0a0a0a0a-0000-4000-8000-000000000001";
    const OTHER: &str = "0b0b0b0b-0000-4000-8000-000000000002";

    fn node_order() -> NodeOrder {
        let app = json!({"kind": "Application", "uid": ID});
        let epoch = |number| json!({"history": {"counter": 1}, "number": number});
        let order = json!({
            "format": "node-order/v1", "fleet": ID, "term": epoch(5), "order": ID,
            "plan_digest": format!("sha384:{}", "0".repeat(96)), "flow": "start", "version": 1, "node": ID,
            "deadline": "2030-01-02T04:04:05Z",
            "proofs": [{"kind": "entry", "value": 3}, {"kind": "once", "value": ID}],
            "steps": [{
                "name": "start", "direction": "forward",
                "does": {"kind": "instance.start", "instance": ID, "epoch": epoch(4), "quiet": false},
                "bounds": [
                    {"field": "address", "allowed": {"kind": "one_of", "value": ["a", "b"]}},
                    {"field": "port", "allowed": {"kind": "range", "from": 1, "to": 9}},
                ],
                "epochs": {"from": epoch(4), "to": epoch(5)},
                "expected_mark": {"fleet": ID, "owner": app, "created_by": ID},
                "effects": [{"kind": "starts", "instance": ID, "role": {"kind": "live"}, "epoch": epoch(4)}],
            }],
        });
        serde_json::from_value(order).unwrap()
    }

    /// The places of a node order where something unknown could stand.
    const PLACES: [&str; 9] = [
        "",
        "/term",
        "/proofs/0",
        "/steps/0",
        "/steps/0/does",
        "/steps/0/bounds/1",
        "/steps/0/bounds/1/allowed",
        "/steps/0/epochs",
        "/steps/0/effects/0",
    ];

    #[test]
    fn a_node_order_has_nothing_unknown_at_any_place() {
        for place in PLACES {
            refuses::<NodeOrder>(&with_unknown(&node_order(), place));
        }
        refuses::<NodeOrder>(&changed(&node_order(), "/format", "node-order/v2"));
    }

    #[test]
    fn each_field_of_a_node_order_is_under_the_signature() {
        let digest = |order: &NodeOrder| purpose::digest(NodeOrder::PURPOSE, order).unwrap();
        let signed = digest(&node_order());
        let changes = [
            ("/fleet", json!(OTHER)),
            ("/term/number", json!(6)),
            ("/order", json!(OTHER)),
            ("/plan_digest", json!(format!("sha384:{}", "1".repeat(96)))),
            ("/flow", json!("restart")),
            ("/version", json!(2)),
            ("/node", json!(OTHER)),
            ("/deadline", json!("2030-01-02T04:04:06Z")),
            ("/proofs", json!([])),
            ("/steps/0/name", json!("again")),
            ("/steps/0/direction", json!("back")),
            ("/steps/0/does/quiet", json!(true)),
            ("/steps/0/bounds/1/allowed/to", json!(10)),
            ("/steps/0/epochs/to/number", json!(6)),
            ("/steps/0/expected_mark/created_by", json!(OTHER)),
            ("/steps/0/effects", json!([])),
        ];
        let order = serde_json::to_value(node_order()).unwrap();
        for field in order.as_object().unwrap().keys() {
            let start = format!("/{field}");
            let tested = field == "format" || changes.iter().any(|c| c.0.starts_with(&start));
            assert!(tested, "{field}");
        }
        for (place, value) in changes {
            let other = changed(&node_order(), place, value);
            let other: NodeOrder = serde_json::from_str(&other).expect(place);
            assert_ne!(digest(&other), signed, "{place}");
        }
    }

    #[test]
    fn a_newer_operation_in_any_step_is_unsupported_and_any_other_fault_invalid() {
        let mut order = node_order();
        let mut steps: Vec<_> = order.steps.iter().cloned().collect();
        steps.push(steps[0].clone());
        steps[1].direction = Direction::Back;
        order.steps = steps.try_into().unwrap();
        let sent = Signed {
            signed: order,
            signatures: Vec::new().try_into().unwrap(),
        };
        for step in ["/signed/steps/0/does", "/signed/steps/1/does"] {
            let answer = |text: String| {
                refuses::<Signed<NodeOrder>>(&text);
                serde_json::from_str::<Outline>(&text)
                    .unwrap()
                    .refused()
                    .kind
            };
            let newer = json!({"kind": "machine.later", "x": 1});
            let less = json!({"kind": "instance.start"});
            assert_eq!(answer(changed(&sent, step, newer)), ErrorKind::Unsupported);
            assert_eq!(answer(changed(&sent, step, less)), ErrorKind::Invalid);
            assert_eq!(answer(with_unknown(&sent, step)), ErrorKind::Invalid);
        }
    }

    #[test]
    fn a_call_names_its_session_and_its_attempt() {
        let call = json!({
            "session": ID, "seq": 3, "values": {"address": "a"}, "evidence": [{"kind": "declared", "closes": 2}],
            "key": {"order": ID, "direction": "forward", "step": "start", "attempt": 0},
        });
        let call: StepCall = serde_json::from_value(call).unwrap();
        for field in ["session", "key", "seq", "values", "evidence"] {
            refuses::<StepCall>(&without(&call, field));
        }
    }
}
