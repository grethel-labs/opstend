//! Time as an input (R-22). Nothing else reads a clock or waits.

use std::pin::Pin;
use std::time::{Duration, SystemTime};

use opstend_contracts::time::Time;

/// The boxed future of every port.
pub type Pending<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// A point of a clock that only goes forward. It measures durations and has no date.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Moment(Duration);

impl Moment {
    /// The point so long after the start of its clock.
    #[must_use]
    pub const fn from_start(passed: Duration) -> Self {
        Self(passed)
    }

    #[must_use]
    pub fn after(self, duration: Duration) -> Self {
        Self(self.0.saturating_add(duration))
    }

    /// The time from `earlier` until this point; zero if it is not earlier.
    #[must_use]
    pub fn since(self, earlier: Self) -> Duration {
        self.0.saturating_sub(earlier.0)
    }
}

/// The time of day, a clock that only goes forward, and waiting for it.
pub trait Clock: Send + Sync {
    /// Milliseconds since 1970 in UTC. May jump when somebody sets the clock.
    fn unix_ms(&self) -> u64;

    /// A point of the clock that only goes forward.
    fn moment(&self) -> Moment;

    /// Waits until `end`. Cancel safe: it has no state beside `end`.
    fn sleep_until(&self, end: Moment) -> Pending<'_, ()>;

    /// The time of day as it is stored and signed.
    fn now(&self) -> Time {
        Time::clamped((self.unix_ms() / 1000).cast_signed())
    }

    fn sleep(&self, duration: Duration) -> Pending<'_, ()> {
        self.sleep_until(self.moment().after(duration))
    }
}

/// The clock of this computer.
#[derive(Debug, Clone, Copy)]
pub struct SystemClock {
    start: tokio::time::Instant,
}

impl SystemClock {
    #[expect(clippy::disallowed_methods, reason = "this is the system clock")]
    #[must_use]
    pub fn start() -> Self {
        Self {
            start: tokio::time::Instant::now(),
        }
    }
}

impl Clock for SystemClock {
    #[expect(clippy::disallowed_methods, reason = "this is the system clock")]
    fn unix_ms(&self) -> u64 {
        let passed = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
        // Linux cannot set its clock before 1970.
        let passed = passed.unwrap_or_else(|before| before.duration());
        passed.as_secs().saturating_mul(1000) + u64::from(passed.subsec_millis())
    }

    fn moment(&self) -> Moment {
        Moment(self.start.elapsed())
    }

    #[expect(clippy::disallowed_methods, reason = "this is the system clock")]
    fn sleep_until(&self, end: Moment) -> Pending<'_, ()> {
        match self.start.checked_add(end.0) {
            Some(end) => Box::pin(tokio::time::sleep_until(end)),
            None => Box::pin(std::future::pending()),
        }
    }
}

/// `work` within `limit`, or `None`. The work is dropped when the time is over.
pub async fn within<T>(
    clock: &dyn Clock,
    limit: Duration,
    work: impl Future<Output = T>,
) -> Option<T> {
    // cancel safe: the loser is dropped and never polled again, sleep has no state
    tokio::select! {
        biased;
        done = work => Some(done),
        () = clock.sleep(limit) => None,
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::{Clock, Moment, SystemClock, within};

    const SECOND: Duration = Duration::from_secs(1);

    #[tokio::test(start_paused = true)]
    async fn waiting_moves_the_clock_by_the_duration() {
        let clock = SystemClock::start();
        let before = clock.moment();
        clock.sleep(SECOND).await;
        assert_eq!(clock.moment().since(before), SECOND);
    }

    #[tokio::test(start_paused = true)]
    async fn work_over_its_limit_is_given_up() {
        let clock = SystemClock::start();
        let slow = clock.sleep(SECOND * 2);
        assert_eq!(within(&clock, SECOND, slow).await, None);
        assert_eq!(within(&clock, SECOND, async { 7 }).await, Some(7));
    }

    #[test]
    fn the_time_of_day_is_the_one_of_this_computer() {
        let clock = SystemClock::start();
        // 2026-01-01, before this was written.
        assert!(clock.now().unix() > 1_767_225_600);
    }

    #[test]
    fn a_moment_never_overflows() {
        let end = Moment::from_start(Duration::MAX).after(SECOND);
        assert_eq!(Moment::from_start(SECOND).since(end), Duration::ZERO);
    }
}
