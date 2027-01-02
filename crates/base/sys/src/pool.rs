//! Work that blocks a thread: files, hashing, the database (R-18).

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use tokio_util::task::TaskTracker;

use crate::error::SysError;
use crate::lanes::{Lane, Limits};

/// Threads for blocking work, with a limit for what runs and for what waits.
#[derive(Debug, Clone)]
pub struct Pool {
    lane: Arc<Lane>,
    tasks: TaskTracker,
    ended: Arc<Mutex<bool>>,
}

impl Pool {
    #[must_use]
    pub fn new(limits: Limits) -> Self {
        Self {
            lane: Arc::new(Lane::new(limits)),
            tasks: TaskTracker::new(),
            ended: Arc::default(),
        }
    }

    /// Does the work on a thread of its own, or is `busy` if too much waits already.
    ///
    /// Work that has begun goes on to its end, also if this future is dropped, and keeps its turn until then.
    pub async fn run<T: Send + 'static>(
        &self,
        work: impl FnOnce() -> T + Send + 'static,
    ) -> Result<T, SysError> {
        let turn = self.lane.enter().await?;
        let done = {
            let ended = self.ended();
            // Another thread may have ended the pool since the turn was given.
            if *ended {
                return Err(SysError::Closed { source: None });
            }
            self.tasks.spawn_blocking(move || {
                let _turn = turn;
                work()
            })
        };
        done.await.map_err(|source| SysError::Panicked { source })
    }

    /// Work begins only while this is held, so nothing begins behind the back of [`Pool::shut_down`].
    fn ended(&self) -> MutexGuard<'_, bool> {
        self.ended.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Takes no more work and waits for what has begun.
    pub async fn shut_down(&self) {
        self.lane.close();
        *self.ended() = true;
        self.tasks.close();
        self.tasks.wait().await;
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{Arc, Barrier, mpsc};

    use futures_util::FutureExt;
    use opstend_contracts::kind::ErrorKind;

    use super::{Limits, Pool};

    const ROUNDS: u32 = 5000;

    fn pool() -> Pool {
        Pool::new(Limits {
            running: 1,
            waiting: 0,
        })
    }

    #[tokio::test]
    async fn work_gives_its_result_and_a_panic_becomes_an_error() {
        let pool = pool();
        assert_eq!(pool.run(|| 7).await.unwrap(), 7);
        let panics: fn() = || panic!("on purpose");
        let error = pool.run(panics).await.unwrap_err();
        assert_eq!(error.kind(), ErrorKind::Failed);
        assert_eq!(pool.run(|| 8).await.unwrap(), 8);
    }

    #[tokio::test]
    async fn dropped_work_keeps_its_turn_and_the_end_waits_for_it() {
        let pool = pool();
        let (go, wait) = mpsc::sync_channel::<()>(1);
        let mut work = Box::pin(pool.run(move || wait.recv()));
        assert!(work.as_mut().now_or_never().is_none());
        drop(work);
        let second = pool.run(|| ()).await.unwrap_err();
        assert_eq!(second.kind(), ErrorKind::Busy);

        let mut end = Box::pin(pool.shut_down());
        assert!(end.as_mut().now_or_never().is_none());
        go.send(()).unwrap();
        end.await;
        let late = pool.run(|| ()).await.unwrap_err();
        assert_eq!(late.kind(), ErrorKind::Aborted);
    }

    /// The turn is given away when the first work ends, but nobody has looked at it yet.
    #[tokio::test]
    async fn who_got_a_turn_does_not_begin_after_the_end() {
        let pool = Pool::new(Limits {
            running: 1,
            waiting: 1,
        });
        let (go, wait) = mpsc::sync_channel::<()>(1);
        let mut first = Box::pin(pool.run(move || wait.recv()));
        assert!(first.as_mut().now_or_never().is_none());
        let mut second = Box::pin(pool.run(|| ()));
        assert!(second.as_mut().now_or_never().is_none());
        go.send(()).unwrap();
        first.await.unwrap().unwrap();
        pool.shut_down().await;
        assert_eq!(second.await.unwrap_err().kind(), ErrorKind::Aborted);
    }

    /// Two threads meet between the turn and the beginning. Chance decides when, so there are many rounds.
    #[test]
    fn no_work_begins_after_the_end_on_another_thread() {
        let runtime = || {
            let mut runtime = tokio::runtime::Builder::new_current_thread();
            runtime.build().unwrap()
        };
        let (works, ends) = (runtime(), runtime());
        for _ in 0..ROUNDS {
            let (pool, ended) = (pool(), Arc::new(AtomicBool::new(false)));
            let (own, seen) = (pool.clone(), ended.clone());
            let start = Arc::new(Barrier::new(2));
            let together = start.clone();
            std::thread::scope(|scope| {
                scope.spawn(|| {
                    let work = move || seen.load(Ordering::SeqCst);
                    together.wait();
                    let late = works.block_on(own.run(work));
                    assert!(!matches!(late, Ok(true)), "began after the end");
                });
                start.wait();
                ends.block_on(pool.shut_down());
                ended.store(true, Ordering::SeqCst);
            });
        }
    }
}
