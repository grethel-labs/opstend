//! Repeating calls to one target (R-19): only when it was not reached, with growing pauses, and not for ever.

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use opstend_contracts::kind::ErrorKind;
use opstend_contracts::time::Time;

use crate::clock::{Clock, Moment};
use crate::ids::{Ids, random};
use crate::log::causes;

/// When to try again, and when to leave the target alone.
#[derive(Debug, Clone, Copy)]
pub struct Pace {
    /// The pause after the first failure. Each further one doubles it.
    pub first: Duration,
    /// No pause is longer.
    pub longest: Duration,
    /// After so many failures in a row the target rests. Calls made at the same time count together.
    pub attempts: u32,
    /// How long it rests. Then a single failure is enough to rest again.
    pub rest: Duration,
}

/// Why there is no result.
#[derive(Debug, thiserror::Error)]
pub enum GaveUp<E> {
    /// What the last attempt said.
    #[error("the call failed")]
    Failed {
        #[source]
        source: E,
    },
    /// The target was not asked at all.
    #[error("the target rests after repeated failures, next attempt at {next}")]
    Resting { next: Time },
}

#[derive(Debug, Default)]
struct State {
    /// In a row.
    failures: u32,
    rests_until: Option<Moment>,
}

/// Repeats the calls to one target and remembers how they went.
pub struct Repeater {
    clock: Arc<dyn Clock>,
    ids: Arc<dyn Ids>,
    pace: Pace,
    state: Mutex<State>,
}

impl Repeater {
    #[must_use]
    pub fn new(clock: Arc<dyn Clock>, ids: Arc<dyn Ids>, pace: Pace) -> Self {
        Self {
            clock,
            ids,
            pace,
            state: Mutex::new(State::default()),
        }
    }

    /// Calls until there is an answer, or until the target has to rest.
    ///
    /// Only for calls that may be made twice: after a `timeout` nobody knows whether the first one worked. `call`
    /// gets the number of the attempt, from 1, and has a deadline of its own.
    pub async fn run<T, E, F>(
        &self,
        kind: fn(&E) -> ErrorKind,
        mut call: impl FnMut(u32) -> F,
    ) -> Result<T, GaveUp<E>>
    where
        F: Future<Output = Result<T, E>>,
    {
        if let Some(next) = self.next_attempt() {
            return Err(GaveUp::Resting { next });
        }
        let mut attempt = 0_u32;
        loop {
            attempt = attempt.saturating_add(1);
            let error = match call(attempt).await {
                Ok(answer) => {
                    self.answered();
                    return Ok(answer);
                }
                Err(error) => error,
            };
            if !matches!(kind(&error), ErrorKind::Unavailable | ErrorKind::Timeout) {
                // It was reached and said no.
                self.answered();
                return Err(GaveUp::Failed { source: error });
            }
            let Some(pause) = self.failed() else {
                return Err(GaveUp::Failed { source: error });
            };
            self.clock.sleep(pause).await;
            if self.next_attempt().is_some() {
                // Another call has sent the target to rest meanwhile.
                return Err(GaveUp::Failed { source: error });
            }
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        // Every change is a single assignment, so a panic leaves nothing half done.
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn answered(&self) {
        *self.state() = State::default();
    }

    /// Counts a failure. Gives the pause before the next attempt, or nothing if the target rests now.
    fn failed(&self) -> Option<Duration> {
        let failures = {
            let mut state = self.state();
            state.failures = state.failures.saturating_add(1);
            if state.failures >= self.pace.attempts {
                state.rests_until = Some(self.clock.moment().after(self.pace.rest));
                return None;
            }
            state.failures
        };
        let doubled = 2_u32.saturating_pow(failures - 1);
        let pause = self.pace.first.saturating_mul(doubled);
        Some(self.shortened(pause.min(self.pace.longest)))
    }

    /// Takes away up to a half by chance, so that not everybody comes back at the same time.
    fn shortened(&self, pause: Duration) -> Duration {
        match random::<1>(&*self.ids) {
            Ok([chance]) => pause / 2 + pause / 2 * u32::from(chance) / 255,
            Err(error) => {
                tracing::warn!(error = %causes(&error), "a pause has its full length");
                pause
            }
        }
    }

    /// When the target is asked again, if it rests now.
    #[must_use]
    pub fn next_attempt(&self) -> Option<Time> {
        let until = self.state().rests_until?;
        let left = until.since(self.clock.moment());
        let left = left.as_secs() + u64::from(left.subsec_nanos() > 0);
        let now = self.clock.now().unix();
        (left > 0).then(|| Time::clamped(now.saturating_add_unsigned(left)))
    }
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;
    use std::sync::Arc;
    use std::time::Duration;

    use futures_util::FutureExt;
    use opstend_contracts::id::Uuid;
    use opstend_contracts::kind::ErrorKind;

    use super::{GaveUp, Pace, Repeater};
    use crate::clock::{Clock, SystemClock};
    use crate::error::SysError;
    use crate::ids::Ids;

    const SECOND: Duration = Duration::from_secs(1);
    const PACE: Pace = Pace {
        first: SECOND,
        longest: Duration::from_secs(5),
        attempts: 5,
        rest: Duration::from_secs(600),
    };

    /// Every random byte is this one.
    struct Always(u8);

    impl Ids for Always {
        fn fill(&self, bytes: &mut [u8]) -> Result<(), SysError> {
            bytes.fill(self.0);
            Ok(())
        }

        fn uuid(&self) -> Result<Uuid, SysError> {
            Ok(Uuid::v7(0, [self.0; 10]))
        }
    }

    /// A target that gives these answers one after the other, and when it was asked.
    struct Target {
        clock: Arc<SystemClock>,
        repeater: Repeater,
        asked: RefCell<Vec<(u32, u64)>>,
    }

    fn target(random: u8) -> Target {
        let clock = Arc::new(SystemClock::start());
        Target {
            repeater: Repeater::new(clock.clone(), Arc::new(Always(random)), PACE),
            clock,
            asked: RefCell::default(),
        }
    }

    impl Target {
        /// Every attempt fails like this, until the one with the number `good`.
        async fn call(&self, kind: ErrorKind, good: u32) -> Result<u32, GaveUp<ErrorKind>> {
            let start = self.clock.moment();
            self.asked.borrow_mut().clear();
            let call = |attempt| async move {
                let passed = self.clock.moment().since(start).as_millis();
                let passed = u64::try_from(passed).unwrap();
                self.asked.borrow_mut().push((attempt, passed));
                if attempt == good {
                    Ok(attempt)
                } else {
                    Err(kind)
                }
            };
            self.repeater.run(|kind| *kind, call).await
        }
    }

    #[tokio::test(start_paused = true)]
    async fn pauses_double_up_to_the_longest() {
        let target = target(255);
        let error = target.call(ErrorKind::Unavailable, 9).await.unwrap_err();
        assert!(matches!(error, GaveUp::Failed { .. }));
        let asked = [(1, 0), (2, 1000), (3, 3000), (4, 7000), (5, 12_000)];
        assert_eq!(*target.asked.borrow(), asked);
    }

    #[tokio::test(start_paused = true)]
    async fn chance_makes_a_pause_shorter_but_at_most_by_half() {
        let target = target(0);
        assert_eq!(target.call(ErrorKind::Timeout, 2).await.unwrap(), 2);
        assert_eq!(*target.asked.borrow(), [(1, 0), (2, 500)]);
    }

    #[tokio::test(start_paused = true)]
    async fn an_answer_is_final_also_a_refusal() {
        let target = target(0);
        for kind in ErrorKind::ALL {
            let again = matches!(kind, ErrorKind::Unavailable | ErrorKind::Timeout);
            assert_eq!(target.call(kind, 2).await.is_ok(), again, "{kind:?}");
        }
        assert!(target.repeater.next_attempt().is_none());
    }

    #[tokio::test(start_paused = true)]
    async fn a_target_that_rests_is_not_asked_and_shows_when_it_is() {
        let target = target(0);
        let fails = || target.call(ErrorKind::Unavailable, 9);
        fails().await.unwrap_err();
        let until = target.repeater.next_attempt().unwrap().unix();
        let expected = target.clock.now().unix() + 600;
        assert!((expected - 1..=expected + 1).contains(&until));

        target.clock.sleep(SECOND * 599).await;
        let error = fails().await.unwrap_err();
        assert!(matches!(error, GaveUp::Resting { .. }));
        assert!(target.asked.borrow().is_empty());

        // One attempt, and it rests again.
        target.clock.sleep(SECOND).await;
        assert!(target.repeater.next_attempt().is_none());
        assert!(matches!(fails().await.unwrap_err(), GaveUp::Failed { .. }));
        assert_eq!(target.asked.borrow().len(), 1);
        assert!(target.repeater.next_attempt().is_some());
    }

    #[tokio::test(start_paused = true)]
    async fn an_answer_gives_all_attempts_back() {
        let target = target(0);
        target.call(ErrorKind::Unavailable, 5).await.unwrap();
        target.call(ErrorKind::Unavailable, 5).await.unwrap();
        // Refused at the last attempt: it was reached, so it counts as an answer.
        let refuses = |attempt| async move {
            Err::<(), _>(if attempt < 5 {
                ErrorKind::Unavailable
            } else {
                ErrorKind::Denied
            })
        };
        let error = target.repeater.run(|kind| *kind, refuses).await;
        let source = ErrorKind::Denied;
        assert!(matches!(error, Err(GaveUp::Failed { source: s }) if s == source));
        target.call(ErrorKind::Unavailable, 5).await.unwrap();
    }

    #[tokio::test(start_paused = true)]
    async fn who_waits_for_its_next_attempt_gives_up_when_the_target_rests_meanwhile() {
        let target = target(0);
        let mut waits = Box::pin(target.call(ErrorKind::Unavailable, 2));
        assert!(waits.as_mut().now_or_never().is_none());
        // Other calls fail at the same time.
        while target.repeater.failed().is_some() {}
        let error = waits.await.unwrap_err();
        assert!(matches!(error, GaveUp::Failed { .. }));
        assert_eq!(target.asked.borrow().len(), 1);
    }
}
