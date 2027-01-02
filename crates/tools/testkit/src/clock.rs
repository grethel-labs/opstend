//! A clock that only moves when the test moves it (T-4).

use std::future::Future;
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::task::{Context, Poll, Waker};
use std::time::Duration;

use opstend_contracts::time::Time;
use opstend_sys::clock::{Clock, Moment, Pending};

#[derive(Debug)]
struct State {
    start: Time,
    passed: Duration,
    waiting: Vec<(Duration, Waker)>,
}

/// Clones share one time.
#[derive(Debug, Clone)]
pub struct FakeClock(Arc<Mutex<State>>);

impl FakeClock {
    #[must_use]
    pub fn starting_at(start: Time) -> Self {
        Self(Arc::new(Mutex::new(State {
            start,
            passed: Duration::ZERO,
            waiting: Vec::new(),
        })))
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Moves the time and wakes every sleeper whose time has come.
    pub fn advance(&self, by: Duration) {
        let due: Vec<Waker> = {
            let mut state = self.state();
            state.passed = state.passed.saturating_add(by);
            let passed = state.passed;
            let (due, later): (Vec<_>, Vec<_>) = std::mem::take(&mut state.waiting)
                .into_iter()
                .partition(|(until, _)| *until <= passed);
            state.waiting = later;
            due.into_iter().map(|(_, waker)| waker).collect()
        };
        due.into_iter().for_each(Waker::wake);
    }
}

impl Clock for FakeClock {
    fn unix_ms(&self) -> u64 {
        let state = self.state();
        let start = u64::try_from(state.start.unix());
        let passed = u64::try_from(state.passed.as_millis());
        match (start, passed) {
            (Ok(start), Ok(passed)) => start.saturating_mul(1000).saturating_add(passed),
            // Like the system clock, it cannot stand before 1970.
            (Err(_before_1970), _) => 0,
            (Ok(_), Err(_too_far)) => u64::MAX,
        }
    }

    fn moment(&self) -> Moment {
        Moment::from_start(self.state().passed)
    }

    fn sleep_until(&self, end: Moment) -> Pending<'_, ()> {
        Box::pin(Sleep {
            clock: self.clone(),
            until: end.since(Moment::from_start(Duration::ZERO)),
        })
    }
}

#[derive(Debug)]
struct Sleep {
    clock: FakeClock,
    until: Duration,
}

impl Future for Sleep {
    type Output = ();

    fn poll(self: Pin<&mut Self>, context: &mut Context<'_>) -> Poll<()> {
        let mut state = self.clock.state();
        if state.passed >= self.until {
            return Poll::Ready(());
        }
        state.waiting.push((self.until, context.waker().clone()));
        Poll::Pending
    }
}

#[cfg(test)]
mod tests;
