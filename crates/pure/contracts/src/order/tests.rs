//! An order in every state, and with everything it can hold.

use serde_json::json;

use super::{Button, Order, OrderState, WaitFor};
use crate::order_run::{OrderRun, Paused, Request};
use crate::plan::tests::start_plan;
use crate::wire::tests::{changed, comes_back, refuses, with_unknown};

const ID: &str = "0a0a0a0a-0000-4000-8000-000000000001";
const AT: &str = "2030-01-02T03:04:05Z";

/// An order that runs and has everything it can have at the same time.
fn order() -> Order {
    let (plan, changes) = start_plan();
    let digest = format!("sha384:{}", "0".repeat(96));
    let key = json!({"order": ID, "direction": "forward", "step": "prove", "attempt": 0});
    let term = json!({"history": {"counter": 1}, "number": 5});
    let order = json!({
        "id": ID, "number": 12, "plan_digest": digest, "risk": "light", "state": {"kind": "running"},
        "wish": {
            "changes": changes, "flow": "start", "flow_version": 1, "origin": "person", "reason": "after the repair",
            "requested_by": {"who": {"kind": "person", "value": ID}, "session": ID, "language": "de"},
            "because_of": ID, "not_before": AT, "in_window": ID, "bundle_day": AT, "parent": ID,
        },
        "approvals": [{"by": ID, "how": "click", "plan_digest": digest, "at": AT, "void": AT}],
        "run": {
            "flow": "start", "version": 1, "steps": plan.steps, "back": plan.back, "direction": "forward",
            "cursor": 1, "attempt": 0, "seq": 1, "turned": false, "owed": [key], "cancel": false,
            "intents": [{"key": key, "seq": 1, "term": term, "at": AT, "answer": {"kind": "silent"}}],
            "facts": {"prove": {"kind": "none"}},
            "paused": {"kind": "waiting", "on": {"kind": "node", "value": ID}, "until": AT},
        },
        "outcome": {"kind": "failed", "left": "unchanged", "cut_off_by": ID},
        "left_to_do": [{"who": "person", "text_id": "app.look", "params": {}}],
        "undo_until": AT, "successor": ID, "preview": plan,
    });
    serde_json::from_value(order).unwrap()
}

#[test]
fn an_order_comes_back_as_it_was_stored() {
    let order = order();
    let text = serde_json::to_string(&order).unwrap();
    assert!(comes_back::<Order>(&text) == order);
}

#[test]
fn an_order_has_nothing_unknown() {
    for place in [
        "",
        "/wish",
        "/wish/requested_by",
        "/wish/requested_by/who",
        "/approvals/0",
        "/state",
        "/preview",
        "/run",
        "/run/intents/0",
        "/run/paused",
        "/run/paused/on",
        "/outcome",
    ] {
        refuses::<Order>(&with_unknown(&order(), place));
    }
}

#[test]
fn each_state_has_its_own_form() {
    let halted = json!({
        "kind": "halted", "buttons": [{"kind": "resume"}, {"kind": "server_gone", "value": ID}], "tries_again": AT,
        "reason": {"kind": "unavailable", "sub": "node_silent", "text_id": "node.silent", "params": {}, "undone": [], "next": []},
    });
    for state in [
        json!({"kind": "waiting", "value": {"kind": "person"}}),
        json!({"kind": "returning"}),
        json!({"kind": "ended"}),
        halted.clone(),
    ] {
        let text = changed(&order(), "/state", state);
        assert!(serde_json::from_str::<Order>(&text).is_ok());
    }
    let paused = changed(&order(), "/run/paused", halted);
    assert!(serde_json::from_str::<Order>(&paused).is_ok());
    refuses::<OrderState>(r#"{"kind":"halted","buttons":[]}"#);
    refuses::<Paused>(r#"{"kind":"running"}"#);
}

#[test]
fn what_it_waits_for_and_what_a_person_can_do_are_closed_lists() {
    for plain in ["person", "window"] {
        comes_back::<WaitFor>(&format!(r#"{{"kind":"{plain}"}}"#));
    }
    for of in ["lock", "node", "memory"] {
        comes_back::<WaitFor>(&format!(r#"{{"kind":"{of}","value":"{ID}"}}"#));
    }
    comes_back::<WaitFor>(&format!(r#"{{"kind":"date","value":"{AT}"}}"#));
    for plain in ["resume", "go_back", "accept_as_is"] {
        comes_back::<Button>(&format!(r#"{{"kind":"{plain}"}}"#));
        comes_back::<Request>(&format!(r#"{{"kind":"{plain}"}}"#));
    }
    comes_back::<Request>(r#"{"kind":"cancel"}"#);
    comes_back::<Request>(r#"{"kind":"server_gone","value":{"kind":"declared","closes":7}}"#);
    refuses::<Request>(r#"{"kind":"server_gone"}"#);
    refuses::<Button>(r#"{"kind":"delete"}"#);
}

#[test]
fn a_run_without_a_pause_leaves_it_out() {
    let run = order().run.unwrap();
    let going = OrderRun {
        paused: None,
        ..run
    };
    let text = serde_json::to_string(&going).unwrap();
    assert!(!text.contains("paused"));
    comes_back::<OrderRun>(&text);
}
