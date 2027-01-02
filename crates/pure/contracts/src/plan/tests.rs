//! The digest of a plan, held against the other implementation and against each of its fields.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use super::{LedgerDraft, Line, Lines, OnceNeed, Plan, Premise};
use crate::bounded::List;
use crate::canonical::Value;
use crate::change::Changes;
use crate::digest::Digest;
use crate::effect::{Effect, Risk, WayBack};
use crate::examples::example;
use crate::id::FleetId;
use crate::problem::Params;
use crate::sorted::Sorted;
use crate::step::{BackStep, Step};
use crate::time::Seconds;
use crate::wire::tests::{changed, refuses, with_unknown};
use crate::word::TextId;

/// The object of the example: what the digest covers.
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Covered {
    format: String,
    fleet: FleetId,
    changes: Changes,
    steps: List<Step>,
    back: List<BackStep>,
    premises: Sorted<Premise>,
    effects: Sorted<Effect>,
    risk: Risk,
    way_back: WayBack,
    ledger: List<LedgerDraft>,
    once: List<OnceNeed>,
}

#[derive(Deserialize)]
struct Changed {
    with: BTreeMap<String, Value>,
    plan_digest: Digest,
}

#[derive(Deserialize)]
struct Start {
    object: Covered,
    plan_digest: Digest,
    changed: Vec<Changed>,
}

fn line(text: &str) -> Line {
    Line {
        text_id: TextId::try_from(text).unwrap(),
        params: Params::default(),
    }
}

fn plan(of: &Covered) -> Plan {
    Plan {
        steps: of.steps.clone(),
        back: of.back.clone(),
        premises: of.premises.clone(),
        effects: of.effects.clone(),
        locks: Sorted::default(),
        claims: List::default(),
        ledger: of.ledger.clone(),
        once: of.once.clone(),
        lines: Lines {
            interruption: line("start.interruption"),
            data: line("start.data"),
            openings: line("start.openings"),
            way_back: line("start.way_back"),
            cost: line("start.cost"),
        },
        duration_s: Seconds::new(60),
        way_back: of.way_back,
        tightens: false,
    }
}

/// The plan of the example `plan_start` with its changes.
pub(crate) fn start_plan() -> (Plan, Changes) {
    let start: Start = example("plan_start");
    (plan(&start.object), start.object.changes)
}

fn digest(of: &Covered) -> Digest {
    plan(of).digest(of.fleet, &of.changes, of.risk).unwrap()
}

#[test]
fn a_plan_has_the_digest_of_the_other_implementation() {
    let start: Start = example("plan_start");
    assert_eq!(start.object.format, "plan/v1");
    assert_eq!(digest(&start.object), start.plan_digest);
}

#[test]
fn each_changed_field_gives_another_digest_the_same_in_both_implementations() {
    let start: Start = example("plan_start");
    let mut places = Vec::new();
    for case in start.changed {
        let mut object = start.object.clone();
        for (place, value) in &case.with {
            let text = changed(&object, place, value);
            object = serde_json::from_str(&text).expect(place);
        }
        places.extend(case.with.into_keys());
        let place = places.last().unwrap();
        assert_eq!(digest(&object), case.plan_digest, "{place}");
        assert_ne!(case.plan_digest, start.plan_digest, "{place}");
    }

    // No field of these types is left without a case.
    let fields = |value: &dyn Fn() -> String, start: &str| {
        let fields: BTreeMap<String, Value> = serde_json::from_str(&value()).unwrap();
        for field in fields.into_keys().filter(|field| field != "format") {
            let place = format!("{start}{field}");
            assert!(places.iter().any(|p| p.starts_with(&place)), "{place}");
        }
    };
    let step = &start.object.steps.as_slice()[2];
    fields(&|| serde_json::to_string(&start.object).unwrap(), "/");
    fields(&|| serde_json::to_string(step).unwrap(), "/steps/2/");
}

#[test]
fn texts_estimates_locks_and_claims_may_change_without_a_new_question() {
    let start: Start = example("plan_start");
    let Covered { fleet, changes, .. } = &start.object;
    let mut plan = plan(&start.object);
    plan.lines.cost = line("start.cheaper");
    plan.duration_s = Seconds::new(61);
    plan.tightens = true;
    plan.locks = Sorted::of(vec![super::Lock {
        target: plan.premises.as_slice()[0].target,
        mode: super::LockMode::Alone,
    }])
    .unwrap();
    let digest = plan.digest(*fleet, changes, Risk::Light).unwrap();
    assert_eq!(digest, start.plan_digest);
}

#[test]
fn a_step_cannot_hide_its_risk_and_an_area_cannot_lower_it() {
    let start: Start = example("plan_start");
    let Covered { fleet, changes, .. } = &start.object;
    let of = |plan: &Plan, risk| plan.digest(*fleet, changes, risk).unwrap();
    let light = plan(&start.object);
    assert_eq!(light.risk(), Risk::Light);

    let node =
        r#"{"kind":"removes_node","node":"0a0a0a0a-0000-4000-8000-000000000001","dead":true}"#;
    let removes: Effect = serde_json::from_str(node).unwrap();
    let add = |effects: &List<Effect>| {
        let all: Vec<_> = effects.iter().cloned().chain([removes.clone()]).collect();
        List::try_from(all).unwrap()
    };
    let mut forward: Vec<Step> = light.steps.iter().cloned().collect();
    forward[0].effects = add(&forward[0].effects);
    let mut back: Vec<BackStep> = light.back.iter().cloned().collect();
    back[0].step.effects = add(&back[0].step.effects);
    let forward = Plan {
        steps: forward.try_into().unwrap(),
        ..light.clone()
    };
    let back = Plan {
        back: back.try_into().unwrap(),
        ..light.clone()
    };
    assert_eq!(forward.risk(), Risk::Serious);
    assert_eq!(back.risk(), Risk::Serious);
    assert_eq!(of(&back, Risk::Light), of(&back, Risk::Serious));

    // An effect of a forward step has to be shown before anybody can approve the plan.
    assert_eq!(forward.hidden_effect(), Some(&removes));
    assert!(forward.digest(*fleet, changes, Risk::Serious).is_err());
    let all = light.effects.as_slice().iter().cloned().chain([removes]);
    let shown = Plan {
        effects: Sorted::of(all.collect()).unwrap(),
        ..forward
    };
    assert_eq!(shown.hidden_effect(), None);
    assert_eq!(of(&shown, Risk::Light), of(&shown, Risk::Serious));
    assert_ne!(of(&light, Risk::Light), of(&light, Risk::Serious));
}

#[test]
fn a_plan_has_nothing_unknown_and_one_order_of_its_lists() {
    let start: Start = example("plan_start");
    let plan = plan(&start.object);
    for place in [
        "",
        "/steps/0",
        "/steps/0/does",
        "/back/0",
        "/premises/0",
        "/effects/0",
        "/lines",
        "/lines/cost",
    ] {
        refuses::<Plan>(&with_unknown(&plan, place));
    }
    for list in ["/premises", "/effects"] {
        let turned: Vec<Value> = match list {
            "/premises" => serde_json::from_str(&serde_json::to_string(&plan.premises).unwrap()),
            _ => serde_json::from_str(&serde_json::to_string(&plan.effects).unwrap()),
        }
        .unwrap();
        let turned: Vec<_> = turned.into_iter().rev().collect();
        refuses::<Plan>(&changed(&plan, list, turned));
    }
}
