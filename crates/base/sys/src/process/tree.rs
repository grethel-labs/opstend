//! Everything a started program started itself, also what left its group or lost its parent.

use std::collections::BTreeSet;
use std::io;
use std::time::Duration;

use opstend_contracts::id::Uuid;
use rustix::process::{Pid, PidfdFlags, Signal, pidfd_open, pidfd_send_signal};

use super::table::{self, Entry};
use crate::clock::Clock;
use crate::error::SysError;

/// The variable that every process of a program inherits. It finds those without a living parent.
pub(super) const MARK: &str = "OPSTEND_PROCESS";

/// How long the kernel may take to remove a killed process.
const KILLED_WITHIN: Duration = Duration::from_secs(5);
const LOOK_AGAIN: Duration = Duration::from_millis(10);
/// How often a dropped tree is looked through. Each round finds what the one before overlooked.
const ROUNDS: u32 = 10;

/// The processes of one program. Dropping it kills all of them.
pub(super) struct Tree {
    program: &'static str,
    leader: Entry,
    /// As it stands in the environment.
    mark: Vec<u8>,
    gone: bool,
}

impl Tree {
    /// The tree of a process that was just started and not yet waited for.
    pub(super) fn of(program: &'static str, leader: i32, mark: Uuid) -> Result<Self, SysError> {
        let entry = table::entry(leader).map_err(|source| SysError::Processes { source })?;
        let source = io::Error::from(io::ErrorKind::NotFound);
        let leader = entry.ok_or(SysError::Processes { source })?;
        Ok(Self {
            program,
            leader,
            mark: format!("{MARK}={mark}").into_bytes(),
            gone: false,
        })
    }

    fn running(&self) -> Result<Vec<Entry>, SysError> {
        let look = || -> io::Result<Vec<Entry>> {
            let all = table::all()?;
            let mut marked = BTreeSet::new();
            // Nothing older than the leader belongs to it.
            for entry in all.iter().filter(|e| e.started >= self.leader.started) {
                if table::carries(entry.pid, &self.mark)? {
                    marked.insert(entry.pid);
                }
            }
            Ok(table::members(&all, &self.leader, &marked))
        };
        look().map_err(|source| SysError::Processes { source })
    }

    /// Signals every member and says how many there were.
    fn signal(&self, signal: Signal) -> Result<usize, SysError> {
        let running = self.running()?;
        for entry in &running {
            // An error means that the process has ended or may not be signalled; the next look tells which.
            if let Err(error) = signal_exactly(entry, signal) {
                tracing::debug!(program = self.program, %error, "a process was not signalled");
            }
        }
        Ok(running.len())
    }

    /// Ends everything: asks first, and kills what is left after `grace`.
    pub(super) async fn end(&mut self, clock: &dyn Clock, grace: Duration) -> Result<(), SysError> {
        if !grace.is_zero() {
            self.signal(Signal::TERM)?;
            let end = clock.moment().after(grace);
            while !self.running()?.is_empty() && clock.moment() < end {
                clock.sleep(LOOK_AGAIN).await;
            }
        }
        let end = clock.moment().after(KILLED_WITHIN);
        loop {
            let left = self.signal(Signal::KILL)?;
            // A process may start another one and end during one look, so it takes two.
            if left == 0 && self.running()?.is_empty() {
                self.gone = true;
                return Ok(());
            }
            if clock.moment() >= end {
                let program = self.program;
                return Err(SysError::StillRunning { program, left });
            }
            clock.sleep(LOOK_AGAIN).await;
        }
    }
}

impl Drop for Tree {
    fn drop(&mut self) {
        for _ in 0..ROUNDS {
            if self.gone {
                return;
            }
            match self.signal(Signal::KILL) {
                Ok(left) => self.gone = left == 0,
                Err(error) => {
                    tracing::error!(program = self.program, %error, "the program was not ended");
                }
            }
        }
    }
}

/// Signals this process and never another one that got its number meanwhile.
fn signal_exactly(entry: &Entry, signal: Signal) -> io::Result<()> {
    let Some(pid) = Pid::from_raw(entry.pid) else {
        return Ok(());
    };
    // From here on the handle names one process, whatever happens to the number.
    let handle = pidfd_open(pid, PidfdFlags::empty())?;
    let now = table::entry(entry.pid)?;
    if now.is_some_and(|now| now.started == entry.started) {
        pidfd_send_signal(&handle, signal)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use rustix::process::{Signal, getpid};

    use super::{signal_exactly, table};

    /// The stranger is this test itself: were it signalled, the test would end here.
    #[test]
    fn a_stranger_with_the_same_number_is_not_signalled() {
        let mut entry = table::entry(getpid().as_raw_nonzero().get())
            .unwrap()
            .unwrap();
        entry.started -= 1;
        signal_exactly(&entry, Signal::KILL).unwrap();
    }
}
