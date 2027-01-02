//! What a missing, old or foreign answer becomes.

use serde_json::json;

use super::{Answered, Fact, FactQuery, View};
use crate::object::tests::all;
use crate::observation::{Observation, UnknownReason};
use crate::wire::tests::{comes_back, refuses};

const ID: &str = "0a0a0a0a-0000-4000-8000-000000000001";
const OTHER: &str = "0b0b0b0b-0000-4000-8000-000000000002";

fn query(text: &str) -> FactQuery {
    comes_back(text)
}

/// Each question, with the name of the fact that answers it.
fn queries() -> Vec<(FactQuery, &'static str)> {
    let app = format!(r#"{{"kind":"Application","uid":"{ID}"}}"#);
    let digest = format!("sha256:{}", "0".repeat(64));
    vec![
        (
            query(&format!(r#"{{"kind":"object","value":{app}}}"#)),
            "object",
        ),
        (
            query(&format!(
                r#"{{"kind":"by_parent","object_kind":"Instance","parent":{app}}}"#
            )),
            "objects",
        ),
        (
            query(&format!(
                r#"{{"kind":"capability","node":"{ID}","key":"udp"}}"#
            )),
            "can",
        ),
        (
            query(&format!(r#"{{"kind":"memory","value":"{ID}"}}"#)),
            "memory",
        ),
        (
            query(&format!(
                r#"{{"kind":"image","node":"{ID}","digest":"{digest}"}}"#
            )),
            "present",
        ),
        (
            query(&format!(
                r#"{{"kind":"volume_way","volume":"{ID}","to":"{OTHER}"}}"#
            )),
            "way",
        ),
        (
            query(&format!(r#"{{"kind":"newest_point","value":{app}}}"#)),
            "point",
        ),
        (
            query(&format!(
                r#"{{"kind":"reach","target":{app},"circle":"home"}}"#
            )),
            "reach",
        ),
        (
            query(&format!(r#"{{"kind":"ledger","value":{app}}}"#)),
            "entry",
        ),
    ]
}

fn facts() -> Vec<(Fact, &'static str)> {
    let [_, application, instance]: [_; 3] =
        all().try_into().unwrap_or_else(|_| panic!("three kinds"));
    let memory = json!({"kind": "memory", "value": {
        "total_bytes": 10, "own_use_bytes": 1, "reserve_bytes": 2, "claimed_bytes": 3, "free_bytes": 4,
    }});
    let point = json!({"point": ID, "at": "2030-01-02T03:04:05Z", "verified": true, "place": {"kind": "StorageTarget", "uid": ID}});
    vec![
        (Fact::Object(application), "object"),
        (Fact::Objects(vec![instance].try_into().unwrap()), "objects"),
        (
            comes_back(r#"{"kind":"can","value":{"kind":"yes"}}"#),
            "can",
        ),
        (serde_json::from_value(memory).unwrap(), "memory"),
        (comes_back(r#"{"kind":"present","value":true}"#), "present"),
        (
            comes_back(r#"{"kind":"way","value":{"kind":"copy_files"}}"#),
            "way",
        ),
        (
            serde_json::from_value(json!({"kind": "point", "newest": point})).unwrap(),
            "point",
        ),
        (comes_back(r#"{"kind":"reach","value":false}"#), "reach"),
        (comes_back(r#"{"kind":"entry"}"#), "entry"),
    ]
}

fn view(query: &FactQuery, fact: &Fact, now: &str) -> View {
    let answer = json!({
        "kind": "known", "value": fact, "source": {"kind": "store"},
        "at": "2030-01-02T03:04:05Z", "until": "2030-01-02T03:05:05Z",
    });
    let fact = Answered {
        query: query.clone(),
        answer: serde_json::from_value(answer).unwrap(),
    };
    let view = json!({"at": now, "objects": all(), "facts": [fact], "ids": [ID]});
    serde_json::from_value(view).unwrap()
}

const NOW: &str = "2030-01-02T03:04:06Z";

fn unknown(reason: UnknownReason) -> Observation<Fact> {
    Observation::Unknown { reason }
}

#[test]
fn only_the_fact_that_answers_the_question_is_known() {
    for (query, wanted) in queries() {
        for (fact, name) in facts() {
            let seen = view(&query, &fact, NOW).fact(&query);
            if name == wanted {
                assert!(
                    matches!(seen, Observation::Known { value, .. } if value == fact),
                    "{name}"
                );
            } else {
                assert!(
                    seen == unknown(UnknownReason::Unreadable),
                    "{name} for {wanted}"
                );
            }
        }
    }
}

#[test]
fn an_answer_about_another_object_is_none() {
    let other = format!(r#"{{"kind":"object","value":{{"kind":"Application","uid":"{OTHER}"}}}}"#);
    let parent = format!(
        r#"{{"kind":"by_parent","object_kind":"Instance","parent":{{"kind":"Application","uid":"{OTHER}"}}}}"#
    );
    for (query, number) in [(query(&other), 0), (query(&parent), 1)] {
        let fact = facts()[number].0.clone();
        let seen = view(&query, &fact, NOW).fact(&query);
        assert!(seen == unknown(UnknownReason::Unreadable));
    }
}

#[test]
fn what_nobody_asked_or_what_is_too_old_is_unknown() {
    let ((asked, _), (fact, _)) = (queries().swap_remove(4), facts().swap_remove(4));
    let (not_asked, _) = queries().swap_remove(7);
    assert!(view(&asked, &fact, NOW).fact(&not_asked) == unknown(UnknownReason::NotReadYet));
    let late = view(&asked, &fact, "2030-01-02T03:05:06Z").fact(&asked);
    assert!(late == unknown(UnknownReason::Expired));
}

#[test]
fn a_view_finds_its_objects() {
    let (query, fact) = (queries().swap_remove(4).0, facts().swap_remove(4).0);
    let view = view(&query, &fact, NOW);
    for object in all() {
        assert!(view.object(object.target()) == Some(&object));
    }
    refuses::<View>(r#"{"at":"2030-01-02T03:04:05Z","objects":[],"facts":[]}"#);
}
