//! Work that blocks a thread: files, hashing, the database (R-18).

use std::sync::Arc;

use tokio_util::task::TaskTracker;

use crate::error::SysError;
use crate::lanes::{Lane, Limits};

/// Threads for blocking work, with a limit for what runs and for what waits.
#[derive(Debug, Clone)]
pub struct Pool {
    lane: Arc<Lane>,
    tasks: TaskTracker,
}

impl Pool {
    #[must_use]
    pub fn new(limits: Limits) -> Self {
        Self {
            lane: Arc::new(Lane::new(limits)),
            tasks: TaskTracker::new(),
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
        let done = self.tasks.spawn_blocking(move || {
            let _turn = turn;
            work()
        });
        done.await.map_err(|source| SysError::Panicked { source })
    }

    /// Takes no more work and waits for what has begun.
    pub async fn shut_down(&self) {
        self.lane.close();
        self.tasks.close();
        self.tasks.wait().await;
    }
}

#[cfg(test)]
mod tests {
    use std::sync::mpsc;

    use futures_util::FutureExt;
    use opstend_contracts::kind::ErrorKind;

    use super::{Limits, Pool};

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
}
