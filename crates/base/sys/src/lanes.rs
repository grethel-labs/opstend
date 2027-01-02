//! Queues with a limit (R-19): each target has its own, so a slow one holds up nobody else, and full means `busy`.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, PoisonError};

use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::error::SysError;

/// How much one target gets.
#[derive(Debug, Clone, Copy)]
pub struct Limits {
    /// How many work at the same time.
    pub running: usize,
    /// How many may wait beside them. One more is refused.
    pub waiting: usize,
}

/// The queue of one target. Who comes first is served first.
#[derive(Debug)]
pub struct Lane {
    places: Arc<Semaphore>,
    running: Arc<Semaphore>,
}

/// The right to work now. Dropping it lets the next one in.
#[derive(Debug)]
#[must_use = "the turn ends when this is dropped"]
pub struct Turn {
    _running: OwnedSemaphorePermit,
    _place: OwnedSemaphorePermit,
}

impl Lane {
    #[must_use]
    pub fn new(limits: Limits) -> Self {
        let semaphore =
            |permits: usize| Arc::new(Semaphore::new(permits.min(Semaphore::MAX_PERMITS)));
        Self {
            places: semaphore(limits.running.saturating_add(limits.waiting)),
            running: semaphore(limits.running),
        }
    }

    /// Waits for a turn, or is `busy` at once if too many wait already.
    ///
    /// Cancel safe: who goes away loses its place and nothing else.
    pub async fn enter(&self) -> Result<Turn, SysError> {
        let place = Arc::clone(&self.places).try_acquire_owned();
        let place = place.map_err(|source| SysError::Busy { source })?;
        let running = Arc::clone(&self.running).acquire_owned().await;
        Ok(Turn {
            _running: running.map_err(|source| SysError::Closed {
                source: Some(source),
            })?,
            _place: place,
        })
    }

    /// Lets nobody in any more, also not those who wait.
    pub(crate) fn close(&self) {
        self.running.close();
    }

    fn is_idle(&self) -> bool {
        Arc::strong_count(&self.places) == 1
    }
}

/// One lane for each target: each node, each external system.
#[derive(Debug)]
pub struct Lanes<K> {
    limits: Limits,
    targets_max: usize,
    lanes: Mutex<BTreeMap<K, Arc<Lane>>>,
}

impl<K: Ord + Clone> Lanes<K> {
    /// Every target gets the same limits, and at most `targets_max` of them are in use at the same time.
    #[must_use]
    pub fn new(limits: Limits, targets_max: usize) -> Self {
        Self {
            limits,
            targets_max,
            lanes: Mutex::new(BTreeMap::new()),
        }
    }

    /// Waits for a turn at this target. Cancel safe, like [`Lane::enter`].
    pub async fn enter(&self, target: &K) -> Result<Turn, SysError> {
        let lane = self.lane(target)?;
        lane.enter().await
    }

    fn lane(&self, target: &K) -> Result<Arc<Lane>, SysError> {
        // A panic cannot leave the map half changed.
        let mut lanes = self.lanes.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(lane) = lanes.get(target) {
            return Ok(Arc::clone(lane));
        }
        if lanes.len() >= self.targets_max {
            lanes.retain(|_, lane| Arc::strong_count(lane) > 1 || !lane.is_idle());
        }
        if lanes.len() >= self.targets_max {
            let max = self.targets_max;
            return Err(SysError::TooManyTargets { max });
        }
        let lane = Arc::new(Lane::new(self.limits));
        lanes.insert(target.clone(), Arc::clone(&lane));
        Ok(lane)
    }
}

#[cfg(test)]
mod tests {
    use futures_util::FutureExt;
    use opstend_contracts::kind::ErrorKind;

    use super::{Lane, Lanes, Limits};

    const ONE_AND_ONE: Limits = Limits {
        running: 1,
        waiting: 1,
    };

    #[test]
    fn full_is_busy_at_once_and_a_place_comes_back() {
        let lane = Lane::new(ONE_AND_ONE);
        let first = lane.enter().now_or_never().unwrap().unwrap();
        let mut second = Box::pin(lane.enter());
        assert!(second.as_mut().now_or_never().is_none());
        let third = lane.enter().now_or_never().unwrap();
        assert_eq!(third.unwrap_err().kind(), ErrorKind::Busy);

        drop(first);
        let second = second.now_or_never().unwrap().unwrap();
        assert!(lane.enter().now_or_never().is_none());
        drop(second);
        assert!(lane.enter().now_or_never().unwrap().is_ok());
    }

    #[test]
    fn who_waits_when_it_closes_is_sent_away() {
        let lane = Lane::new(ONE_AND_ONE);
        let _turn = lane.enter().now_or_never().unwrap().unwrap();
        let mut waits = Box::pin(lane.enter());
        assert!(waits.as_mut().now_or_never().is_none());
        lane.close();
        let error = waits.now_or_never().unwrap().unwrap_err();
        assert_eq!(error.kind(), ErrorKind::Aborted);
    }

    #[test]
    fn a_full_target_holds_up_no_other_one() {
        let lanes = Lanes::new(
            Limits {
                running: 1,
                waiting: 0,
            },
            10,
        );
        let _a = lanes.enter(&"a").now_or_never().unwrap().unwrap();
        assert!(lanes.enter(&"a").now_or_never().unwrap().is_err());
        assert!(lanes.enter(&"b").now_or_never().unwrap().is_ok());
    }

    #[test]
    fn only_targets_in_use_count_and_their_limits_are_kept() {
        let lanes = Lanes::new(
            Limits {
                running: 1,
                waiting: 0,
            },
            2,
        );
        let a = lanes.enter(&"a").now_or_never().unwrap().unwrap();
        drop(lanes.enter(&"b").now_or_never().unwrap().unwrap());
        let _c = lanes.enter(&"c").now_or_never().unwrap().unwrap();
        // Forgetting `a` would let a second one in beside it.
        assert!(lanes.enter(&"a").now_or_never().unwrap().is_err());
        let error = lanes.enter(&"d").now_or_never().unwrap().unwrap_err();
        assert_eq!(error.kind(), ErrorKind::Busy);
        drop(a);
        assert!(lanes.enter(&"d").now_or_never().unwrap().is_ok());
    }
}
