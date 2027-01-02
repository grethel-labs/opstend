//! How an order ended. There is no success without a measurement (`results.md` 1).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::bounded::{NonEmpty, Text};
use crate::error::Malformed;
use crate::id::OrderId;
use crate::object_kind::Target;
use crate::observation::Source;
use crate::plan::Line;
use crate::time::Time;
use crate::wire::{empty, opt, value};

/// A value that was read where the effect is used.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Measured {
    /// At which object.
    pub target: Target,
    /// What was read, as the sentence that every surface shows.
    pub what: Line,
    /// Who read it.
    pub source: Source,
    /// When the leader asked for it, by the clock of the leader. The time that the node reports stands in the
    /// `Observation`: a clock that runs ahead would make an old value look newer than the change.
    pub at: Time,
}

/// When an order last changed a target.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Changed {
    /// Which object.
    pub target: Target,
    /// When its last change had ended, by the clock of the leader.
    pub at: Time,
}

/// Every changed target was measured after its last change. It cannot be built otherwise, nor read from the store.
///
/// ```compile_fail,E0451
/// use opstend_contracts::outcome::Success;
/// fn forged(other: Success) -> Success {
///     Success { measured: todo!(), ..other }
/// }
/// ```
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "Parts", into = "Parts")]
pub struct Success {
    changed: NonEmpty<Changed>,
    measured: NonEmpty<Measured>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Parts {
    changed: NonEmpty<Changed>,
    measured: NonEmpty<Measured>,
}

impl TryFrom<Parts> for Success {
    type Error = Malformed;

    fn try_from(parts: Parts) -> Result<Self, Malformed> {
        Self::of(parts.changed, parts.measured)
    }
}

impl From<Success> for Parts {
    fn from(success: Success) -> Self {
        Self {
            changed: success.changed,
            measured: success.measured,
        }
    }
}

impl Success {
    /// Refuses if a changed target has no measurement later than its last change. What a person says is none.
    pub fn of(changed: NonEmpty<Changed>, measured: NonEmpty<Measured>) -> Result<Self, Malformed> {
        let mut newest: BTreeMap<Target, Time> = BTreeMap::new();
        for read in measured.iter() {
            match read.source {
                Source::Node(_) | Source::System(_) | Source::Store => {
                    let at = newest.entry(read.target).or_insert(read.at);
                    *at = read.at.max(*at);
                }
                Source::Person(_) => {}
            }
        }
        let later = |change: &Changed| newest.get(&change.target).is_some_and(|at| *at > change.at);
        if changed.iter().all(later) {
            Ok(Self { changed, measured })
        } else {
            Err(Malformed::Form {
                what: "success with a measurement after each change",
            })
        }
    }

    /// What was measured, where and when.
    #[must_use]
    pub fn measured(&self) -> &NonEmpty<Measured> {
        &self.measured
    }
}

/// What a failed order left behind.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Left {
    /// Everything is as before.
    Unchanged,
    /// Nobody can say for certain.
    Unclear,
}

/// What a person answers to a proposal.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Answer {
    /// Not at the moment.
    #[serde(with = "empty")]
    NotNow,
    /// Do not propose it again.
    #[serde(with = "empty")]
    Never,
    /// In another way.
    #[serde(with = "value")]
    Differently(Text),
}

/// How an order ended.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Outcome {
    /// It did what was wanted, and that was measured.
    #[serde(with = "value")]
    Succeeded(Success),
    /// Everything was taken back.
    #[serde(with = "empty")]
    TakenBack,
    /// It ended without the one or the other.
    Failed {
        /// What it left behind.
        left: Left,
        /// The order that cut it off.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        cut_off_by: Option<OrderId>,
    },
    /// A person did not want it.
    #[serde(with = "value")]
    Declined(Answer),
    /// The reason for it was measured as gone.
    #[serde(with = "empty")]
    Resolved,
    /// A newer order for the same target took its place.
    #[serde(with = "empty")]
    Superseded,
}

#[cfg(test)]
mod tests {
    use super::{Answer, Outcome, Success};
    use crate::wire::tests::{comes_back, refuses};

    const APP: &str = r#"{"kind":"Application","uid":"0a0a0a0a-0000-4000-8000-000000000001"}"#;
    const NODE: &str = r#"{"kind":"Node","uid":"0a0a0a0a-0000-4000-8000-000000000001"}"#;
    const STORE: &str = r#"{"kind":"store"}"#;

    fn success(changed: &[(&str, u8)], measured: &[(&str, &str, u8)]) -> String {
        let time = |second: &u8| format!("2030-01-02T03:04:{second:02}Z");
        let changed = changed
            .iter()
            .map(|(target, at)| format!(r#"{{"target":{target},"at":"{}"}}"#, time(at)));
        let measured = measured.iter().map(|(target, source, at)| {
            format!(
                r#"{{"target":{target},"what":{{"text_id":"app.answers","params":{{}}}},"source":{source},"at":"{}"}}"#,
                time(at)
            )
        });
        format!(
            r#"{{"changed":[{}],"measured":[{}]}}"#,
            changed.collect::<Vec<_>>().join(","),
            measured.collect::<Vec<_>>().join(",")
        )
    }

    /// RES-1.
    #[test]
    fn success_needs_a_measurement_at_each_changed_target_after_its_last_change() {
        let both = [(APP, 5), (NODE, 7)];
        comes_back::<Success>(&success(&both, &[(APP, STORE, 6), (NODE, STORE, 8)]));
        comes_back::<Success>(&success(&[(APP, 5)], &[(APP, STORE, 6), (APP, STORE, 1)]));
        refuses::<Success>(&success(&both, &[]));
        refuses::<Success>(&success(&[], &[(APP, STORE, 6)]));
        refuses::<Success>(&success(&both, &[(APP, STORE, 6)]));
        refuses::<Success>(&success(&both, &[(APP, STORE, 6), (NODE, STORE, 7)]));
        refuses::<Success>(&success(&[(APP, 5), (APP, 9)], &[(APP, STORE, 6)]));
    }

    #[test]
    fn what_a_person_says_is_no_measurement() {
        let person = r#"{"kind":"person","value":"0a0a0a0a-0000-4000-8000-000000000001"}"#;
        refuses::<Success>(&success(&[(APP, 5)], &[(APP, person, 6)]));
        let node = r#"{"kind":"node","value":"0a0a0a0a-0000-4000-8000-000000000001"}"#;
        comes_back::<Success>(&success(&[(APP, 5)], &[(APP, person, 9), (APP, node, 6)]));
    }

    #[test]
    fn each_outcome_has_its_own_form() {
        let done = success(&[(APP, 5)], &[(APP, STORE, 6)]);
        comes_back::<Outcome>(&format!(r#"{{"kind":"succeeded","value":{done}}}"#));
        for text in [
            r#"{"kind":"taken_back"}"#,
            r#"{"kind":"failed","left":"unclear"}"#,
            r#"{"kind":"declined","value":{"kind":"not_now"}}"#,
            r#"{"kind":"resolved"}"#,
            r#"{"kind":"superseded"}"#,
        ] {
            comes_back::<Outcome>(text);
        }
        refuses::<Outcome>(r#"{"kind":"succeeded"}"#);
        comes_back::<Answer>(r#"{"kind":"differently","value":"on Sunday"}"#);
    }
}
