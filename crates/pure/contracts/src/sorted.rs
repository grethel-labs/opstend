//! Lists whose order is part of what is signed, so that everybody computes the same digest.

use serde::{Deserialize, Deserializer, Serialize};

use crate::bounded::List;
use crate::error::Malformed;

/// What a list is sorted by.
pub trait SortKey {
    /// The fields that count, in their order.
    type Key: Ord;

    /// The place of this entry.
    fn sort_key(&self) -> Self::Key;
}

/// A list in the order of its keys, in which each key stands once.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(transparent, bound(serialize = "T: Serialize + Clone"))]
pub struct Sorted<T, const MAX: usize = 256>(List<T, MAX>);

const WHAT: Malformed = Malformed::Form {
    what: "sorted list with each key once",
};

impl<T, const MAX: usize> Sorted<T, MAX> {
    /// The entries.
    #[must_use]
    pub fn as_slice(&self) -> &[T] {
        self.0.as_slice()
    }
}

// Written by hand, because a derive would ask the same of `T`.
impl<T, const MAX: usize> Default for Sorted<T, MAX> {
    fn default() -> Self {
        Self(List::default())
    }
}

impl<T: SortKey + PartialEq, const MAX: usize> Sorted<T, MAX> {
    /// Sorts the entries. The same entry twice becomes one; two different ones with the same key are refused.
    pub fn of(mut entries: Vec<T>) -> Result<Self, Malformed> {
        entries.sort_by_cached_key(T::sort_key);
        entries.dedup();
        Self::in_order(List::try_from(entries)?)
    }
}

impl<T: SortKey, const MAX: usize> Sorted<T, MAX> {
    fn in_order(entries: List<T, MAX>) -> Result<Self, Malformed> {
        let keys: Vec<T::Key> = entries.iter().map(T::sort_key).collect();
        if keys.is_sorted_by(|one, next| one < next) {
            Ok(Self(entries))
        } else {
            Err(WHAT)
        }
    }
}

// What was signed is never sorted anew: another order is another text, and it is refused.
impl<'de, T: SortKey + Deserialize<'de>, const MAX: usize> Deserialize<'de> for Sorted<T, MAX> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let entries = List::deserialize(deserializer)?;
        Self::in_order(entries).map_err(serde::de::Error::custom)
    }
}

#[cfg(test)]
mod tests {
    use super::{SortKey, Sorted};
    use crate::wire::tests::{comes_back, refuses};

    impl SortKey for (u8, u8) {
        type Key = u8;

        fn sort_key(&self) -> u8 {
            self.0
        }
    }

    type Pairs = Sorted<(u8, u8), 2>;

    #[test]
    fn entries_are_sorted_and_the_same_one_twice_becomes_one() {
        let sorted = Pairs::of(vec![(2, 0), (1, 5), (2, 0)]).unwrap();
        assert_eq!(sorted.as_slice(), [(1, 5), (2, 0)]);
    }

    #[test]
    fn two_entries_with_one_key_are_refused() {
        assert!(Pairs::of(vec![(1, 5), (1, 6)]).is_err());
    }

    #[test]
    fn a_list_in_another_order_is_refused_and_not_repaired() {
        comes_back::<Pairs>("[[1,5],[2,0]]");
        refuses::<Pairs>("[[2,0],[1,5]]");
        refuses::<Pairs>("[[1,5],[1,5]]");
        refuses::<Pairs>("[[1,0],[2,0],[3,0]]");
    }
}
