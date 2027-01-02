//! The strict and the reading form of an answer (C-3).

use super::{Problem, ReadProblem};

const NEWER: &str = r#"{"type":"about:blank","title":"t","status":409,"kind":"conflict","text_id":"a.b",
    "params":{},"added":{"later":[1,-2,0.5,true,null,"x"]},"next":[{"who":"nobody","text_id":"a.d","params":{}}],
    "undone":[{"text_id":"a.c","params":{},"complete":false,"added":1}]}"#;

#[test]
fn the_strict_form_refuses_a_field_it_does_not_know() {
    let refused = serde_json::from_str::<Problem>(NEWER).map(|_| ());
    assert!(refused.unwrap_err().to_string().contains("unknown field"));
}

#[test]
fn the_reading_form_keeps_unknown_fields_also_in_lists() {
    let read: ReadProblem = serde_json::from_str(NEWER).unwrap();
    assert!(!read.unknown.is_empty());
    let written = serde_json::to_string(&read).unwrap();
    let compare = |text| serde_json::from_str::<crate::unknown::UnknownFields>(text).unwrap();
    assert_eq!(compare(&written), compare(NEWER));
}

#[test]
fn an_answer_without_a_next_step_cannot_be_read() {
    let empty =
        |list: &str| NEWER.replace(r#"[{"who":"nobody","text_id":"a.d","params":{}}]"#, list);
    assert!(serde_json::from_str::<ReadProblem>(&empty("[]")).is_err());
}
