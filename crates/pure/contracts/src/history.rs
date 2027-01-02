//! Which state is newer: the history of the fleet, the epoch of a run right and the term of a leader.

use std::cmp::Ordering;

use serde::{Deserialize, Serialize};

use crate::digest::Digest;
use crate::number::Number;
use crate::wire::opt;

/// How two states relate. A fork is neither less nor greater: it is refused, and a person decides.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Compared {
    /// The first one is older.
    Less,
    /// Both are the same.
    Equal,
    /// The first one is newer.
    Greater,
    /// Two restorations at the same time.
    Fork,
}

impl From<Ordering> for Compared {
    fn from(ordering: Ordering) -> Self {
        match ordering {
            Ordering::Less => Self::Less,
            Ordering::Equal => Self::Equal,
            Ordering::Greater => Self::Greater,
        }
    }
}

/// The history of a fleet. A new one begins when it is restored without its majority or from an older state.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct History {
    /// How many histories there were, this one included.
    pub counter: u32,
    /// The digest of the ledger entry `key` that began it; missing only before the first such entry.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub digest: Option<Digest>,
}

impl History {
    /// How this history relates to `other`.
    ///
    /// A history without a digest is the time before the first `key` entry, so it is older than the same
    /// counter with one.
    #[must_use]
    pub fn compare(&self, other: &Self) -> Compared {
        match (self.counter.cmp(&other.counter), self.digest, other.digest) {
            (Ordering::Equal, Some(mine), Some(theirs)) if mine != theirs => Compared::Fork,
            (Ordering::Equal, mine, theirs) => mine.is_some().cmp(&theirs.is_some()).into(),
            (ordering @ (Ordering::Less | Ordering::Greater), _, _) => ordering.into(),
        }
    }
}

macro_rules! counted {
    ($(#[$doc:meta])* $name:ident) => {
        $(#[$doc])*
        #[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
        #[serde(deny_unknown_fields)]
        pub struct $name {
            /// The history in which the number was given.
            pub history: History,
            /// Rises within the history.
            pub number: Number,
        }

        impl $name {
            /// How this one relates to `other`: the history counts first, then the number.
            #[must_use]
            pub fn compare(&self, other: &Self) -> Compared {
                match self.history.compare(&other.history) {
                    Compared::Equal => self.number.cmp(&other.number).into(),
                    different @ (Compared::Less | Compared::Greater | Compared::Fork) => different,
                }
            }
        }
    };
}

counted!(
    /// Who may write a subject's data. Raised by every `grant_run_right`.
    Epoch
);
counted!(
    /// Which leader speaks. Raised by every election.
    Term
);

#[cfg(test)]
mod tests {
    use super::{Compared, Epoch, History};
    use crate::digest::Digest;
    use crate::number::Number;
    use crate::wire::tests::comes_back;

    fn history(counter: u32, digest: Option<u8>) -> History {
        let digest = digest.map(|byte| Digest::sha384([byte; 48]));
        History { counter, digest }
    }

    fn epoch(history: History, number: u32) -> Epoch {
        let number = Number::from(number);
        Epoch { history, number }
    }

    #[test]
    fn the_higher_counter_wins_over_any_number() {
        let (old, new) = (
            epoch(history(1, Some(1)), 900),
            epoch(history(2, Some(2)), 1),
        );
        assert_eq!(old.compare(&new), Compared::Less);
        assert_eq!(new.compare(&old), Compared::Greater);
    }

    #[test]
    fn within_a_history_the_number_counts() {
        let at = |number| epoch(history(1, Some(1)), number);
        assert_eq!(at(1).compare(&at(2)), Compared::Less);
        assert_eq!(at(2).compare(&at(2)), Compared::Equal);
        assert_eq!(at(3).compare(&at(2)), Compared::Greater);
    }

    #[test]
    fn the_same_counter_with_another_digest_is_a_fork_whatever_the_number() {
        for number in [1, 2, 3] {
            let (here, there) = (
                epoch(history(2, Some(1)), number),
                epoch(history(2, Some(2)), 2),
            );
            assert_eq!(here.compare(&there), Compared::Fork);
        }
    }

    #[test]
    fn the_time_before_the_first_key_entry_is_older() {
        let (before, after) = (history(1, None), history(1, Some(1)));
        assert_eq!(before.compare(&after), Compared::Less);
        assert_eq!(after.compare(&before), Compared::Greater);
        assert_eq!(before.compare(&before.clone()), Compared::Equal);
    }

    #[test]
    fn a_missing_digest_is_left_out() {
        comes_back::<Epoch>(r#"{"history":{"counter":1},"number":1}"#);
    }
}
