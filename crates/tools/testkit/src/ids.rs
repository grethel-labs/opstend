//! The port `Ids` with values that repeat: the same seed and the same clock give the same identifiers.

use std::sync::{Arc, Mutex, PoisonError};

use opstend_contracts::id::Uuid;
use opstend_sys::clock::Clock;
use opstend_sys::error::SysError;
use opstend_sys::ids::{Ids, random};

use crate::random::Seeded;

#[derive(Debug)]
pub struct SeededIds<C> {
    random: Mutex<Seeded>,
    clock: Arc<C>,
}

impl<C: Clock> SeededIds<C> {
    #[must_use]
    pub fn new(seed: u64, clock: Arc<C>) -> Self {
        Self {
            random: Mutex::new(Seeded::new(seed)),
            clock,
        }
    }
}

impl<C: Clock> Ids for SeededIds<C> {
    fn fill(&self, bytes: &mut [u8]) -> Result<(), SysError> {
        let mut random = self.random.lock().unwrap_or_else(PoisonError::into_inner);
        random.fill(bytes);
        Ok(())
    }

    fn uuid(&self) -> Result<Uuid, SysError> {
        Ok(Uuid::v7(self.clock.unix_ms(), random(self)?))
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;
    use std::time::Duration;

    use opstend_contracts::time::Time;
    use opstend_sys::ids::{Ids, random};

    use super::SeededIds;
    use crate::clock::FakeClock;

    fn ids(seed: u64) -> (SeededIds<FakeClock>, Arc<FakeClock>) {
        let clock = Arc::new(FakeClock::starting_at(Time::from_unix(1000).unwrap()));
        (SeededIds::new(seed, Arc::clone(&clock)), clock)
    }

    #[test]
    fn the_same_seed_gives_the_same_identifiers() {
        let take = |seed| {
            let (ids, _) = ids(seed);
            let bytes = random::<16>(&ids).unwrap();
            (bytes, ids.uuid().unwrap(), ids.uuid().unwrap())
        };
        let (bytes, first, second) = take(3);
        assert_eq!((bytes, first, second), take(3));
        assert_ne!(first, second);
        assert_ne!(take(4).1, first);
    }

    #[test]
    fn identifiers_carry_the_time_of_the_clock() {
        let (ids, clock) = ids(1);
        let early = ids.uuid().unwrap();
        clock.advance(Duration::from_millis(1));
        assert!(early.to_string() < ids.uuid().unwrap().to_string());
    }
}
