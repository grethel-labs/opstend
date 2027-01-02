//! Permits of persons, and the mark.

use std::collections::BTreeMap;

use super::{
    APP, FLEET, Keys, Ledger, NODE, ORDER, OTHER, app, digest, entry, epoch, node, read, sign, time,
};
use crate::approval::OnceProof;
use crate::blob::Blob;
use crate::ledger::{EntryType, LedgerEntry};
use crate::mark::Binding;
use crate::number::Number;
use crate::proof::{Challenge, LedgerPermit, OncePermit, OwnedBy, Permitted};
use crate::signed::{Method, Signed};

#[test]
fn a_ledger_permit_needs_an_entry_that_is_understood_and_holds() {
    let no = Number::from(7);
    let ask = |entry: LedgerEntry, closed: Vec<Number>, now| {
        let ledger = Ledger {
            closed,
            entries: BTreeMap::from([(no, entry)]),
            ..Ledger::default()
        };
        let expected = Permitted {
            entry_type: EntryType::Opening,
            subject: Some(app()),
            now: time(now),
            ledger: &ledger,
        };
        LedgerPermit::verify(no, &expected).is_ok()
    };
    let subject = serde_json::to_string(&app()).unwrap();
    let until = r#","until":"1970-01-01T00:01:40Z""#;
    assert!(ask(entry("opening", &subject, until), vec![], 99));
    assert!(!ask(entry("opening", &subject, until), vec![], 100));
    assert!(!ask(entry("opening", &subject, ""), vec![no], 0));
    assert!(!ask(entry("package", &subject, ""), vec![], 0));
    assert!(!ask(
        entry("opening", &subject, r#","only_at_night":true"#),
        vec![],
        0
    ));
    let other = format!(r#"{{"kind":"Application","uid":"{OTHER}"}}"#);
    assert!(!ask(entry("opening", &other, ""), vec![], 0));
    let mut hidden = entry("opening", &subject, "");
    hidden.body = None;
    assert!(!ask(hidden, vec![], 0));
}

fn once() -> OnceProof {
    read(&format!(
        r#"{{"format":"once-proof/v1","fleet":"{FLEET}","history":{{"counter":1}},
        "orders":[{{"request":"{ORDER}","plan":"{}"}}],
        "grants":[{{"node":"{NODE}","request":"{ORDER}","content":"{}",
        "value":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}}]}}"#,
        digest(5),
        digest(6)
    ))
}

/// Asks for the grant of [`once`], after one thing was changed.
fn redeem(proof: &Signed<OnceProof>, change: fn(&mut Challenge<'_>)) -> bool {
    let (history, value) = (epoch(1).history, Blob::try_from(vec![0; 32]).unwrap());
    let mut asked = Challenge {
        fleet: read(&format!("\"{FLEET}\"")),
        history: &history,
        node: node(NODE),
        request: read(&format!("\"{ORDER}\"")),
        plan: digest(5),
        content: digest(6),
        value: &value,
        until: time(300),
        now: time(300),
    };
    change(&mut asked);
    OncePermit::verify(proof, &Keys, &asked).is_ok()
}

#[test]
fn a_once_permit_fits_one_node_order_plan_content_and_five_minutes() {
    let proof = sign(once(), 4, Method::Passkey);
    assert!(redeem(&proof, |_| ()));
    assert!(redeem(&sign(once(), 4, Method::CommandLine), |_| ()));
    assert!(!redeem(&proof, |asked| asked.now = time(301)));
    assert!(!redeem(&proof, |asked| asked.node = node(OTHER)));
    assert!(!redeem(&proof, |asked| asked.plan = digest(6)));
    assert!(!redeem(&proof, |asked| asked.content = digest(5)));
    assert!(!redeem(&proof, |asked| asked.request = read(&format!("\"{APP}\""))));
    assert!(!redeem(&proof, |asked| asked.fleet = read(&format!("\"{APP}\""))));
}

#[test]
fn neither_a_node_nor_the_paper_code_gives_a_once_permit() {
    assert!(!redeem(&sign(once(), 1, Method::Node), |_| ()));
    assert!(!redeem(&sign(once(), 1, Method::Code), |_| ()));
    let mut unsigned = sign(once(), 4, Method::Passkey);
    unsigned.signatures = Vec::new().try_into().unwrap();
    assert!(!redeem(&unsigned, |_| ()));
}

/// A host gives a number again, a person copies or restores a machine: only mark and number together say which one it is.
#[test]
fn a_thing_with_another_mark_number_or_system_is_not_ours() {
    let thing = |fleet: &str, owner: &str, order: &str, system: &str, native: &str| -> Binding {
        read(&format!(
            concat!(
                r#"{{"system":"{}","native_id":"{}","mark":{{"fleet":"{}","#,
                r#""owner":{{"kind":"Instance","uid":"{}"}},"created_by":"{}"}}}}"#
            ),
            system, native, fleet, owner, order
        ))
    };
    let ours = thing(FLEET, APP, ORDER, NODE, "101");
    let owned = OwnedBy::verify(&ours, &ours).unwrap();
    assert_eq!(owned.owner(), ours.mark.owner);
    for other in [
        thing(OTHER, APP, ORDER, NODE, "101"),
        thing(FLEET, OTHER, ORDER, NODE, "101"),
        thing(FLEET, APP, OTHER, NODE, "101"),
        thing(FLEET, APP, ORDER, OTHER, "101"),
        thing(FLEET, APP, ORDER, NODE, "102"),
    ] {
        assert!(OwnedBy::verify(&other, &ours).is_err());
    }
}
