//! The one error of this crate.

use std::io;

use opstend_contracts::kind::ErrorKind;

/// What went wrong between us and the system.
#[derive(Debug, thiserror::Error)]
pub enum SysError {
    #[error("the system gives no random bytes")]
    Random {
        #[source]
        source: rustix::io::Errno,
    },
    #[error("{program} is not installed")]
    ProgramMissing { program: &'static str },
    #[error("{program} does not start")]
    Start {
        program: &'static str,
        #[source]
        source: io::Error,
    },
    #[error("the connection to {program} broke")]
    Pipe {
        program: &'static str,
        #[source]
        source: io::Error,
    },
    #[error("the processes of this computer are not readable")]
    Processes {
        #[source]
        source: io::Error,
    },
    #[error("{program} did not end in time")]
    Deadline { program: &'static str },
    #[error("{program} wrote more than {max} bytes")]
    TooMuchOutput { program: &'static str, max: usize },
    #[error("{left} processes of {program} do not end")]
    StillRunning { program: &'static str, left: usize },
}

impl SysError {
    /// The error kind that programs read.
    #[must_use]
    pub fn kind(&self) -> ErrorKind {
        match self {
            Self::ProgramMissing { .. } => ErrorKind::Unsupported,
            Self::Deadline { .. } => ErrorKind::Timeout,
            Self::Random { .. }
            | Self::Start { .. }
            | Self::Pipe { .. }
            | Self::Processes { .. }
            | Self::TooMuchOutput { .. }
            | Self::StillRunning { .. } => ErrorKind::Failed,
        }
    }
}
