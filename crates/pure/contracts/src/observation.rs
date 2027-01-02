//! Statements about the real world. A missing answer is never read as a good one.

use serde::{Deserialize, Serialize};

use crate::failure::Next;
use crate::id::{NodeId, Uid};
use crate::object_kind::{ExternalSystem, Person};
use crate::time::Time;
use crate::wire::{empty, opt, value};
use crate::word::TextId;

/// Who measured a value.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Source {
    /// Reported by the agent of this node.
    #[serde(with = "value")]
    Node(NodeId),
    /// Read from this external system.
    #[serde(with = "value")]
    System(Uid<ExternalSystem>),
    /// Said by this person.
    #[serde(with = "value")]
    Person(Uid<Person>),
    /// Known from our own store.
    #[serde(with = "empty")]
    Store,
}

/// Why a value is not known.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum UnknownReason {
    /// The last answer is too old.
    Expired,
    /// The source did not answer.
    Silent,
    /// The source cannot tell.
    NotSupported,
    /// Nobody has read it yet.
    NotReadYet,
    /// The answer could not be understood.
    Unreadable,
    /// Two sources say different things.
    Contradiction,
}

/// A value with source and time, or the reason why there is none.
///
/// There is no conversion to `bool` or `Option` and no default: a caller answers both cases.
///
/// ```compile_fail,E0277
/// use opstend_contracts::observation::{Observation, UnknownReason};
/// let seen: Observation<bool> = Observation::Unknown { reason: UnknownReason::NotReadYet };
/// let healthy: bool = seen.into();
/// ```
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Observation<T> {
    /// The value was read.
    Known {
        /// What was read.
        value: T,
        /// Who read it.
        source: Source,
        /// When it was read.
        at: Time,
        /// Until when it may be used.
        until: Time,
    },
    /// The value is not known.
    Unknown {
        /// Why not.
        reason: UnknownReason,
    },
}

impl<T> Observation<T> {
    /// The observation as it stands at `now`: after `until` the value is unknown.
    #[must_use]
    pub fn at_time(self, now: Time) -> Self {
        match self {
            Self::Known { until, .. } if now > until => Self::Unknown {
                reason: UnknownReason::Expired,
            },
            seen @ (Self::Known { .. } | Self::Unknown { .. }) => seen,
        }
    }
}

/// Whether something can do what is asked. Not knowing is an answer of its own.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Can {
    /// It can.
    #[serde(with = "empty")]
    Yes,
    /// It cannot.
    No {
        /// Why not.
        reason: TextId,
        /// What would help.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        remedy: Option<Next>,
    },
    /// Nobody can tell at the moment.
    Unknown {
        /// Why not.
        reason: UnknownReason,
    },
}

#[cfg(test)]
mod tests {
    use super::{Can, Observation, Source, UnknownReason};
    use crate::time::Time;
    use crate::wire::tests::{comes_back, refuses};

    fn at(seconds: i64) -> Time {
        Time::from_unix(seconds).unwrap()
    }

    fn seen() -> Observation<u8> {
        Observation::Known {
            value: 1,
            source: Source::Store,
            at: at(10),
            until: at(20),
        }
    }

    #[test]
    fn a_value_stays_known_until_its_end() {
        assert_eq!(seen().at_time(at(20)), seen());
    }

    #[test]
    fn an_old_value_becomes_unknown() {
        let expected = Observation::Unknown {
            reason: UnknownReason::Expired,
        };
        assert_eq!(seen().at_time(at(21)), expected);
    }

    #[test]
    fn a_choice_names_its_variant_in_kind_and_a_single_value_in_value() {
        comes_back::<Observation<u8>>(
            r#"{"kind":"known","value":1,"source":{"kind":"node","value":"0a0a0a0a-0000-4000-8000-000000000001"},"at":"2030-01-02T03:04:05Z","until":"2030-01-02T03:04:06Z"}"#,
        );
        comes_back::<Source>(r#"{"kind":"store"}"#);
        comes_back::<Can>(r#"{"kind":"yes"}"#);
        comes_back::<Can>(r#"{"kind":"no","reason":"net.no_forwarding"}"#);
    }

    #[test]
    fn no_variant_accepts_an_unknown_field() {
        refuses::<Can>(r#"{"kind":"yes","x":1}"#);
        refuses::<Can>(r#"{"kind":"unknown","reason":"silent","x":1}"#);
        refuses::<Can>(r#"{"kind":"no","reason":"a.b","remedy":null}"#);
        refuses::<Source>(r#"{"kind":"store","value":1}"#);
        refuses::<Source>(
            r#"{"kind":"node","value":"0a0a0a0a-0000-4000-8000-000000000001","x":1}"#,
        );
    }
}
