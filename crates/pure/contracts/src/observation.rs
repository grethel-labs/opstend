//! Statements about the real world. A missing answer is never read as a good one.

/// Milliseconds since 1970-01-01 in UTC.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Timestamp {
    ms: i64,
}

impl Timestamp {
    /// A time from milliseconds since 1970 in UTC.
    #[must_use]
    pub fn from_ms(ms: i64) -> Self {
        Self { ms }
    }
}

/// Who measured a value.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Source {
    /// Read from the system that owns the value.
    System,
    /// Reported by an agent.
    Agent,
    /// Said by a person.
    Person,
}

/// Why a value is not known.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UnknownReason {
    /// Nobody has read it yet.
    NeverRead,
    /// The source did not answer.
    Unreachable,
    /// The answer could not be understood.
    Unreadable,
    /// The last answer is too old.
    Expired,
}

/// A value with source and time, or the reason why there is none.
///
/// There is no conversion to `bool` or `Option` and no default: a caller answers both cases.
///
/// ```compile_fail,E0277
/// use opstend_contracts::observation::{Observation, UnknownReason};
/// let seen: Observation<bool> = Observation::Unknown { reason: UnknownReason::NeverRead };
/// let healthy: bool = seen.into();
/// ```
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Observation<T> {
    /// The value was read.
    Known {
        /// What was read.
        value: T,
        /// Who read it.
        source: Source,
        /// When it was read.
        at: Timestamp,
        /// Until when it may be used.
        until: Timestamp,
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
    pub fn at_time(self, now: Timestamp) -> Self {
        match self {
            Self::Known { until, .. } if now > until => Self::Unknown {
                reason: UnknownReason::Expired,
            },
            seen @ (Self::Known { .. } | Self::Unknown { .. }) => seen,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Observation, Source, Timestamp, UnknownReason};

    fn seen() -> Observation<u8> {
        Observation::Known {
            value: 1,
            source: Source::Agent,
            at: Timestamp::from_ms(10),
            until: Timestamp::from_ms(20),
        }
    }

    #[test]
    fn a_value_stays_known_until_its_end() {
        assert_eq!(seen().at_time(Timestamp::from_ms(20)), seen());
    }

    #[test]
    fn an_old_value_becomes_unknown() {
        let expected = Observation::Unknown {
            reason: UnknownReason::Expired,
        };
        assert_eq!(seen().at_time(Timestamp::from_ms(21)), expected);
    }
}
