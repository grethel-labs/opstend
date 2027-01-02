//! Tasks that run as long as the program (R-20): each has a name, somebody who restarts it, and an end.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tokio::task::{JoinError, JoinSet};
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

use crate::clock::{Clock, within};
use crate::error::SysError;

/// How often a task may be started again.
#[derive(Debug, Clone, Copy)]
pub struct Restarts {
    /// So many times...
    pub max: usize,
    /// ...within this time. Older ones are forgotten.
    pub within: Duration,
    /// How long to wait before each.
    pub pause: Duration,
}

/// A task ended although nobody asked it to.
#[derive(Debug)]
pub struct Incident {
    pub task: &'static str,
    /// Set if it panicked; otherwise it just returned.
    pub panic: Option<JoinError>,
    /// Otherwise it stays away, because its restarts are used up.
    pub starts_again: bool,
}

/// Who hears of incidents. Called from the supervisor, so it must not block.
pub type Report = Arc<dyn Fn(Incident) + Send + Sync>;

type Names = Vec<&'static str>;

/// The long-running tasks of a program. Dropping it ends them without waiting.
pub struct Tasks {
    clock: Arc<dyn Clock>,
    report: Report,
    /// Asks them to end.
    stop: CancellationToken,
    /// Ends them at their next `.await`.
    kill: CancellationToken,
    supervisors: TaskTracker,
    running: Arc<Mutex<Names>>,
}

impl Tasks {
    #[must_use]
    pub fn new(clock: Arc<dyn Clock>, report: Report) -> Self {
        Self {
            clock,
            report,
            stop: CancellationToken::new(),
            kill: CancellationToken::new(),
            supervisors: TaskTracker::new(),
            running: Arc::default(),
        }
    }

    /// Starts a task that runs until its token is cancelled. `task` is called again for each restart.
    pub fn start<F>(
        &self,
        name: &'static str,
        restarts: Restarts,
        task: impl FnMut(CancellationToken) -> F + Send + 'static,
    ) where
        F: Future<Output = ()> + Send + 'static,
    {
        let supervisor = Supervisor {
            name,
            restarts,
            clock: Arc::clone(&self.clock),
            report: Arc::clone(&self.report),
            stop: self.stop.clone(),
        };
        let (kill, running) = (self.kill.clone(), Arc::clone(&self.running));
        names(&running).push(name);
        self.supervisors.spawn(async move {
            // Dropping the supervisor ends its task too.
            kill.run_until_cancelled_owned(supervisor.run(task)).await;
            let mut names = names(&running);
            if let Some(at) = names.iter().position(|n| *n == name) {
                names.swap_remove(at);
            }
        });
    }

    /// Asks all tasks to end and waits for them. Who still runs after `limit` is ended and named in the error.
    pub async fn shut_down(self, limit: Duration) -> Result<(), SysError> {
        self.stop.cancel();
        self.supervisors.close();
        let ended = within(&*self.clock, limit, self.supervisors.wait()).await;
        if ended.is_some() {
            return Ok(());
        }
        let names = names(&self.running).clone();
        self.kill.cancel();
        self.supervisors.wait().await;
        Err(SysError::TasksLeft { names })
    }
}

impl Drop for Tasks {
    fn drop(&mut self) {
        self.kill.cancel();
    }
}

fn names(running: &Mutex<Names>) -> MutexGuard<'_, Names> {
    // A panic cannot leave the list half changed.
    running.lock().unwrap_or_else(PoisonError::into_inner)
}

struct Supervisor {
    name: &'static str,
    restarts: Restarts,
    clock: Arc<dyn Clock>,
    report: Report,
    stop: CancellationToken,
}

impl Supervisor {
    async fn run<F>(self, mut task: impl FnMut(CancellationToken) -> F)
    where
        F: Future<Output = ()> + Send + 'static,
    {
        let mut earlier = VecDeque::new();
        loop {
            // A set of its own, because it ends its task when it is dropped.
            let mut set = JoinSet::new();
            set.spawn(task(self.stop.child_token()));
            let panic = set.join_next().await.and_then(Result::err);
            if panic.is_none() && self.stop.is_cancelled() {
                return;
            }
            let now = self.clock.moment();
            earlier.retain(|start| now.since(*start) < self.restarts.within);
            let starts_again = earlier.len() < self.restarts.max && !self.stop.is_cancelled();
            self.tell(panic, starts_again);
            if !starts_again {
                return;
            }
            earlier.push_back(now);
            let pause = self.clock.sleep(self.restarts.pause);
            if self.stop.run_until_cancelled(pause).await.is_none() {
                return;
            }
        }
    }

    fn tell(&self, panic: Option<JoinError>, starts_again: bool) {
        let task = self.name;
        match &panic {
            Some(error) => tracing::error!(task, starts_again, %error, "a task panicked"),
            None => tracing::error!(task, starts_again, "a task ended by itself"),
        }
        (self.report)(Incident {
            task,
            panic,
            starts_again,
        });
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    use tokio::sync::mpsc;

    use super::{Restarts, Tasks};
    use crate::clock::{Clock, SystemClock};
    use crate::error::SysError;

    const SECOND: Duration = Duration::from_secs(1);
    const RESTARTS: Restarts = Restarts {
        max: 2,
        within: Duration::from_secs(60),
        pause: SECOND,
    };

    type Seen = (&'static str, bool, bool);

    /// The tasks, their clock, and name, panic and restart of each incident.
    fn tasks() -> (Tasks, Arc<SystemClock>, mpsc::Receiver<Seen>) {
        let clock = Arc::new(SystemClock::start());
        let (said, heard) = mpsc::channel(10);
        let report = Arc::new(move |incident: super::Incident| {
            let seen = (
                incident.task,
                incident.panic.is_some(),
                incident.starts_again,
            );
            said.try_send(seen).unwrap();
        });
        (Tasks::new(clock.clone(), report), clock, heard)
    }

    #[tokio::test(start_paused = true)]
    async fn a_task_that_ends_by_itself_is_an_incident_and_starts_again_until_the_budget_is_used() {
        let (tasks, clock, mut heard) = tasks();
        let start = clock.moment();
        let mut runs = 0;
        tasks.start("reader", RESTARTS, move |_| {
            runs += 1;
            async move { assert_ne!(runs, 2, "on purpose") }
        });
        assert_eq!(heard.recv().await, Some(("reader", false, true)));
        assert_eq!(heard.recv().await, Some(("reader", true, true)));
        assert_eq!(heard.recv().await, Some(("reader", false, false)));
        assert_eq!(clock.moment().since(start), SECOND * 2);
        tasks.shut_down(SECOND).await.unwrap();
        assert_eq!(heard.recv().await, None);
    }

    #[tokio::test(start_paused = true)]
    async fn old_restarts_are_forgotten() {
        let (tasks, clock, mut heard) = tasks();
        let own = clock.clone();
        tasks.start("slow", RESTARTS, move |_| {
            let clock = own.clone();
            async move { clock.sleep(SECOND * 31).await }
        });
        for _ in 0..5 {
            assert_eq!(heard.recv().await, Some(("slow", false, true)));
        }
        tasks.shut_down(SECOND * 32).await.unwrap();
    }

    #[tokio::test(start_paused = true)]
    async fn a_task_that_ends_when_asked_is_no_incident_and_is_waited_for() {
        let (tasks, clock, mut heard) = tasks();
        let done = Arc::new(Mutex::new(false));
        let (own, finished) = (clock.clone(), done.clone());
        tasks.start("writer", RESTARTS, move |stop| {
            let (clock, finished) = (own.clone(), finished.clone());
            async move {
                stop.cancelled().await;
                clock.sleep(SECOND).await;
                *finished.lock().unwrap() = true;
            }
        });
        clock.sleep(SECOND).await;
        tasks.shut_down(SECOND * 2).await.unwrap();
        assert!(*done.lock().unwrap());
        assert_eq!(heard.recv().await, None);
    }

    #[tokio::test(start_paused = true)]
    async fn nobody_waits_for_a_restart_after_the_end() {
        let (tasks, clock, mut heard) = tasks();
        let restarts = Restarts {
            pause: SECOND * 3600,
            ..RESTARTS
        };
        tasks.start("rests", restarts, |_| async {});
        heard.recv().await.unwrap();
        let start = clock.moment();
        tasks.shut_down(SECOND).await.unwrap();
        assert_eq!(clock.moment().since(start), Duration::ZERO);
    }

    #[tokio::test(start_paused = true)]
    async fn who_does_not_listen_is_ended_and_named() {
        let (tasks, _clock, mut heard) = tasks();
        let (held, mut gone) = mpsc::channel::<()>(1);
        tasks.start("deaf", RESTARTS, move |_| {
            let held = held.clone();
            async move {
                std::future::pending::<()>().await;
                drop(held);
            }
        });
        tasks.start(
            "polite",
            RESTARTS,
            |stop| async move { stop.cancelled().await },
        );
        let error = tasks.shut_down(SECOND).await.unwrap_err();
        let SysError::TasksLeft { names } = error else {
            panic!("{error}");
        };
        assert_eq!(names, ["deaf"]);
        assert_eq!(gone.recv().await, None);
        assert_eq!(heard.recv().await, None);
    }

    #[tokio::test(start_paused = true)]
    async fn dropping_the_owner_ends_its_tasks() {
        let (tasks, clock, _heard) = tasks();
        let (held, mut gone) = mpsc::channel::<()>(1);
        tasks.start("left", RESTARTS, move |_| {
            let held = held.clone();
            async move {
                std::future::pending::<()>().await;
                drop(held);
            }
        });
        clock.sleep(SECOND).await;
        drop(tasks);
        assert_eq!(gone.recv().await, None);
    }
}
