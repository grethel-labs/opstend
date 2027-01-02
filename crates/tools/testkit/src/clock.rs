//! A clock that only moves when the test moves it (T-4).

use std::future::Future;
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::task::{Context, Poll, Waker};
use std::time::Duration;

use opstend_contracts::time::{Seconds, Time};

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

    /// The time of day, in whole seconds.
    #[must_use]
    pub fn now(&self) -> Time {
        let state = self.state();
        match u32::try_from(state.passed.as_secs()) {
            Ok(seconds) => state.start.after(Seconds::new(seconds)),
            Err(_beyond_the_last_time) => state.start.after(Seconds::new(u32::MAX)),
        }
    }

    /// Monotonic time since the start.
    #[must_use]
    pub fn monotonic(&self) -> Duration {
        self.state().passed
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

    /// Ready once the clock has advanced by `time` from now.
    pub fn sleep(&self, time: Duration) -> Sleep {
        Sleep {
            clock: self.clone(),
            until: self.monotonic().saturating_add(time),
        }
    }
}

#[derive(Debug)]
#[must_use = "a sleep does nothing until it is awaited"]
pub struct Sleep {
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
