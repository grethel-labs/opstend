//! The places between two calls to the system, where a test ends the process.

/// Here the process may be killed, and nothing may be half done.
#[cfg(not(test))]
pub(super) const fn step() {}

#[cfg(test)]
pub(super) use self::killing::{kill_at, step};

#[cfg(test)]
mod killing {
    use std::sync::atomic::{AtomicU32, Ordering};

    use rustix::process::{Signal, getpid, kill_process};

    static LEFT: AtomicU32 = AtomicU32::new(u32::MAX);

    /// Kills this process at the step with this number, counted from zero.
    pub(in crate::files) fn kill_at(number: u32) {
        LEFT.store(number, Ordering::Relaxed);
    }

    pub(in crate::files) fn step() {
        if LEFT.fetch_sub(1, Ordering::Relaxed) == 0 {
            kill_process(getpid(), Signal::KILL).unwrap();
        }
    }
}
