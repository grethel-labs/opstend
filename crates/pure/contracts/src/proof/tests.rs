//! Every proof against evidence that does not prove it.

use std::collections::BTreeMap;

use serde::Serialize;
use serde::de::DeserializeOwned;

use super::{Expected, How, Leader, LeaseRecord, NoHolder, Nobody, StopEvidence, StopProof};
use crate::digest::{Digest, KeyId};
use crate::failure::Refused;
use crate::history::{Epoch, History};
use crate::id::NodeId;
use crate::ledger::{LedgerEntry, LedgerView};
use crate::number::Number;
use crate::object_kind::Target;
use crate::purpose::Purpose;
use crate::receipt::{Receipt, SignedReceipt};
use crate::signed::{Format, Method, Signature, Signed, Verifier};
use crate::time::Time;

mod permits;

const NODE: &str = "0a0a0a0a-0000-4000-8000-000000000001";
const OTHER: &str = "0b0b0b0b-0000-4000-8000-000000000002";
const FLEET: &str = "f1e2d3c4-0000-4000-8000-000000000001";
const APP: &str = "a0a0a0a0-0000-4000-8000-000000000005";
const ORDER: &str = "c0c0c0c0-0000-4000-8000-000000000003";

fn read<T: DeserializeOwned>(text: &str) -> T {
    serde_json::from_str(text).unwrap()
}

fn digest(byte: u8) -> Digest {
    Digest::sha384([byte; 48])
}

fn key(byte: u8) -> KeyId {
    KeyId::try_from(digest(byte).to_string().as_str()).unwrap()
}

fn time(seconds: i64) -> Time {
    Time::from_unix(seconds).unwrap()
}

fn node(text: &str) -> NodeId {
    NodeId::try_from(text).unwrap()
}

fn app() -> Target {
    read(&format!(r#"{{"kind":"Application","uid":"{APP}"}}"#))
}

fn epoch(number: u32) -> Epoch {
    read(&format!(
        r#"{{"history":{{"counter":1}},"number":{number}}}"#
    ))
}

/// Takes a signature for valid if its value is the digest it should be made over.
struct Keys;

impl Verifier for Keys {
    fn verify(
        &self,
        purpose: Purpose,
        digest: &Digest,
        signature: &Signature,
    ) -> Result<KeyId, Refused> {
        let over = signature.made_over(purpose, digest)?;
        if signature.value.as_bytes() == over.as_bytes() {
            Ok(signature.signer)
        } else {
            Err(Refused::signature())
        }
    }
}

fn sign<T: Format + Serialize>(signed: T, signer: u8, method: Method) -> Signed<T> {
    let mut signed = Signed {
        signed,
        signatures: Vec::new().try_into().unwrap(),
    };
    let over = signed.digest().unwrap().as_bytes().to_vec();
    let person = method == Method::Passkey;
    let signature = Signature {
        signer: key(signer),
        method,
        alg: if person {
            crate::signed::Alg::Es256
        } else {
            crate::signed::Alg::MlDsa65
        },
        value: over.try_into().unwrap(),
        authenticator_data: person.then(|| vec![0; 37].try_into().unwrap()),
        client_data_json: person.then(|| vec![0].try_into().unwrap()),
        joint: None,
    };
    signed.signatures.push(signature).unwrap();
    signed
}

/// The node has the key 1, the other one the key 2.
#[derive(Default)]
struct Ledger {
    closed_nodes: Vec<&'static str>,
    entries: BTreeMap<Number, LedgerEntry>,
    closed: Vec<Number>,
    dead: Vec<Number>,
}

impl LedgerView for Ledger {
    fn node_key(&self, asked: NodeId) -> Option<KeyId> {
        let keys = [(NODE, 1), (OTHER, 2)].into_iter();
        keys.filter(|(name, _)| !self.closed_nodes.contains(name))
            .find_map(|(name, byte)| (node(name) == asked).then(|| key(byte)))
    }

    fn entry(&self, no: Number) -> Option<&LedgerEntry> {
        self.entries.get(&no)
    }

    fn is_closed(&self, no: Number) -> bool {
        self.closed.contains(&no) || !self.entries.contains_key(&no)
    }

    fn declares_dead(&self, no: Number) -> bool {
        self.dead.contains(&no)
    }
}

fn entry(entry_type: &str, subject: &str, extra: &str) -> LedgerEntry {
    read(&format!(
        r#"{{"signed":{{"format":"ledger/v1","fleet":"{FLEET}","history":{{"counter":1}},"no":7,
        "entry_type":"{entry_type}","body":"{}"{extra}}},
        "body":{{"salt":"AAAAAAAAAAAAAAAAAAAAAA","subject":{subject},"content":{{}}}},"signatures":[]}}"#,
        digest(0)
    ))
}

fn receipt(at: &str, number: u32, extra: &str) -> Receipt {
    read(&format!(
        r#"{{"format":"receipt/v1","fleet":"{FLEET}","node":"{at}","key":{{"order":"{ORDER}",
        "direction":"forward","step":"stop","attempt":0}},"seq":3,"begun":true,
        "result":{{"kind":"ok","value":{{"kind":"epoch_ended","value":{{"subject":{{"kind":"Application",
        "uid":"{APP}"}},"epoch":{{"history":{{"counter":1}},"number":{number}}},"ended":"clean",
        "started_ever":true}}}}}},"content":"{}","started_at":"2030-01-02T03:04:05Z",
        "ended_at":"2030-01-02T03:04:07Z","boot_id":"5e5e5e5e-0000-4000-8000-000000000004"{extra}}}"#,
        digest(0)
    ))
}

fn stopped(signed: SignedReceipt) -> StopEvidence {
    StopEvidence::Receipt(Box::new(signed))
}

/// Asks for the end of epoch 4 at the node.
fn check(
    evidence: &StopEvidence,
    ledger: &Ledger,
    leader: Option<&Leader>,
    now: i64,
) -> Result<StopProof, Refused> {
    let epoch = epoch(4);
    let expected = Expected {
        fleet: read(&format!("\"{FLEET}\"")),
        subject: app(),
        epoch: &epoch,
        holder: node(NODE),
        history: &epoch.history,
        now: time(now),
        leader,
        ledger,
    };
    StopProof::verify(evidence, &Keys, &expected)
}

fn refused(evidence: &StopEvidence) {
    assert!(check(evidence, &Ledger::default(), None, 0).is_err());
}

#[test]
fn the_receipt_of_the_holder_proves_exactly_its_epoch() {
    let by_node = |r| stopped(sign(r, 1, Method::Node));
    let evidence = by_node(receipt(NODE, 4, ""));
    let proof = check(&evidence, &Ledger::default(), None, 0).unwrap();
    assert_eq!((proof.how(), proof.epoch()), (How::Exited, &epoch(4)));

    refused(&by_node(receipt(NODE, 3, "")));
    refused(&by_node(receipt(NODE, 5, "")));
    refused(&by_node(receipt(OTHER, 4, "")));
    refused(&stopped(sign(receipt(NODE, 4, ""), 2, Method::Node)));
    refused(&stopped(sign(receipt(OTHER, 4, ""), 2, Method::Node)));
}

#[test]
fn an_unknown_field_changes_no_decision_and_is_signed() {
    let newer = receipt(NODE, 4, r#","later":{"ended":"never"}"#);
    let signed = sign(newer, 1, Method::Node);
    let proof = check(&stopped(signed.clone()), &Ledger::default(), None, 0).unwrap();
    let plain = stopped(sign(receipt(NODE, 4, ""), 1, Method::Node));
    assert_eq!(check(&plain, &Ledger::default(), None, 0), Ok(proof));

    // Taken out or changed, the signature does not fit any more.
    for other in ["", r#","later":{"ended":"maybe"}"#] {
        let mut changed = signed.clone();
        changed.signed = receipt(NODE, 4, other);
        refused(&stopped(changed));
    }
}

#[test]
fn a_receipt_about_something_else_proves_nothing() {
    for (from, to) in [(APP, OTHER), (FLEET, ORDER)] {
        let text = serde_json::to_string(&receipt(NODE, 4, "")).unwrap();
        let changed = read(&text.replacen(from, to, 1));
        refused(&stopped(sign(changed, 1, Method::Node)));
    }
    let mut without_end = receipt(NODE, 4, "");
    without_end.result = read(r#"{"kind":"ok","value":{"kind":"none"}}"#);
    refused(&stopped(sign(without_end, 1, Method::Node)));
}

#[test]
fn a_node_that_was_closed_proves_nothing_any_more() {
    let ledger = Ledger {
        closed_nodes: vec![NODE],
        ..Ledger::default()
    };
    let evidence = stopped(sign(receipt(NODE, 4, ""), 1, Method::Node));
    assert!(check(&evidence, &ledger, None, 0).is_err());
}

fn lease(term: u32, last_request: i64, waited_from: i64) -> LeaseRecord {
    LeaseRecord {
        format: crate::signed::FormatOf::default(),
        fleet: read(&format!("\"{FLEET}\"")),
        subject: app(),
        epoch: epoch(4),
        node: node(NODE),
        last_request: time(last_request),
        waited_from: time(waited_from),
        stop_grace_s: read("30"),
        term: read(&format!(r#"{{"history":{{"counter":1}},"number":{term}}}"#)),
    }
}

#[test]
fn a_lease_proves_the_end_only_after_the_whole_wait_of_the_present_leader() {
    let leader = Leader {
        term: lease(9, 0, 0).term,
        key: key(3),
    };
    let signed = |record, signer| StopEvidence::Lease(Box::new(sign(record, signer, Method::Node)));
    let ask = |evidence: &StopEvidence, leader, now| {
        check(evidence, &Ledger::default(), leader, now).map(|proof| proof.how())
    };
    // 8 minutes, 30 seconds to stop and 2 minutes more.
    let over = 1_000 + 630;
    for record in [lease(9, 1_000, 0), lease(9, 0, 1_000)] {
        let evidence = signed(record, 3);
        assert!(ask(&evidence, Some(&leader), over - 1).is_err());
        assert_eq!(ask(&evidence, Some(&leader), over), Ok(How::LeaseExpired));
        assert!(ask(&evidence, None, over).is_err());
    }
    let late = 1_000_000;
    assert!(ask(&signed(lease(9, 0, 0), 2), Some(&leader), late).is_err());
    assert!(ask(&signed(lease(8, 0, 0), 3), Some(&leader), late).is_err());
}

#[test]
fn a_lease_of_an_older_history_proves_nothing() {
    let leader = Leader {
        term: lease(9, 0, 0).term,
        key: key(3),
    };
    let evidence = StopEvidence::Lease(Box::new(sign(lease(9, 0, 0), 3, Method::Node)));
    let newer: History = read(r#"{"counter":2}"#);
    let epoch = epoch(4);
    let expected = Expected {
        fleet: read(&format!("\"{FLEET}\"")),
        subject: app(),
        epoch: &epoch,
        holder: node(NODE),
        history: &newer,
        now: time(1_000_000),
        leader: Some(&leader),
        ledger: &Ledger::default(),
    };
    assert!(StopProof::verify(&evidence, &Keys, &expected).is_err());
}

#[test]
fn only_a_close_of_the_node_itself_declares_it_dead() {
    let closes = Number::from(7);
    let with = |entry: LedgerEntry, closed_nodes, dead| {
        let ledger = Ledger {
            closed_nodes,
            entries: BTreeMap::from([(closes, entry)]),
            closed: Vec::new(),
            dead,
        };
        check(&StopEvidence::Declared { closes }, &ledger, None, 0).map(|proof| proof.how())
    };
    let ask = |entry, closed_nodes| with(entry, closed_nodes, vec![closes]);
    let about = |name: &str| format!(r#"{{"kind":"Node","uid":"{name}"}}"#);
    let right = entry("close", &about(NODE), "");
    assert_eq!(ask(right.clone(), vec![NODE]), Ok(How::DeclaredDead));
    // The node left in order, or came back after it was declared dead: it may still run.
    assert!(with(right.clone(), vec![NODE], vec![]).is_err());
    // The entry is about the node but ended something else, for the node still has its key.
    assert!(ask(right, vec![]).is_err());
    assert!(ask(entry("close", &about(OTHER), ""), vec![NODE]).is_err());
    assert!(ask(entry("node", &about(NODE), ""), vec![NODE]).is_err());
    refused(&StopEvidence::Declared { closes });
}

#[test]
fn nobody_holds_a_right_only_if_every_earlier_holder_said_so() {
    let end = |at, number, signer| sign(receipt(at, number, ""), signer, Method::Node);
    let ask = |ends: &[SignedReceipt], earlier: &[(NodeId, Epoch)]| {
        let expected = Nobody {
            fleet: read(&format!("\"{FLEET}\"")),
            subject: app(),
            earlier,
            ledger: &Ledger::default(),
        };
        NoHolder::verify(ends, &Keys, &expected).is_ok()
    };
    let both = [(node(NODE), epoch(4)), (node(OTHER), epoch(5))];
    assert!(ask(&[], &[]));
    assert!(ask(&[end(NODE, 4, 1), end(OTHER, 6, 2)], &both));
    assert!(!ask(&[end(NODE, 4, 1)], &both));
    assert!(!ask(&[end(NODE, 4, 1), end(OTHER, 4, 2)], &both));
    assert!(!ask(&[end(NODE, 4, 1), end(OTHER, 6, 1)], &both));
}
