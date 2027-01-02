//! The one error of this crate.

use std::io;
use std::path::PathBuf;

use opstend_contracts::kind::ErrorKind;
use tokio::sync::{AcquireError, TryAcquireError};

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
    #[error("the queue is full")]
    Busy {
        #[source]
        source: TryAcquireError,
    },
    #[error("there are queues for {max} targets already")]
    TooManyTargets { max: usize },
    #[error("the queue is closed")]
    Closed {
        #[source]
        source: Option<AcquireError>,
    },
    #[error("the work ended with a panic")]
    Panicked {
        #[source]
        source: tokio::task::JoinError,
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
    #[error("cannot {action} {}", path.display())]
    File {
        action: &'static str,
        path: PathBuf,
        #[source]
        source: io::Error,
    },
    #[error("{} is larger than {max} bytes", path.display())]
    FileTooLarge { path: PathBuf, max: u32 },
    #[error("{} belongs to somebody else", path.display())]
    NotOurs { path: PathBuf },
    #[error("these tasks did not end when asked: {}", names.join(", "))]
    TasksLeft { names: Vec<&'static str> },
    #[error("more than {max} secrets")]
    TooManySecrets { max: usize },
    #[error("the secrets cannot be searched for")]
    Values {
        #[source]
        source: aho_corasick::BuildError,
    },
    #[error("the forms of keys cannot be searched for")]
    Form {
        #[source]
        source: regex::Error,
    },
    #[error("this process has a log already")]
    LogInstalled {
        #[source]
        source: tracing::subscriber::SetGlobalDefaultError,
    },
    #[error("{left} processes of {program} do not end")]
    StillRunning { program: &'static str, left: usize },
}

impl SysError {
    /// The error kind that programs read.
    #[must_use]
    pub fn kind(&self) -> ErrorKind {
        match self {
            Self::ProgramMissing { .. } => ErrorKind::Unsupported,
            Self::Busy { .. } | Self::TooManyTargets { .. } => ErrorKind::Busy,
            Self::Closed { .. } => ErrorKind::Aborted,
            Self::Deadline { .. } => ErrorKind::Timeout,
            Self::File { source, .. } => of_file(source.kind()),
            Self::Random { .. }
            | Self::Start { .. }
            | Self::Panicked { .. }
            | Self::Pipe { .. }
            | Self::Processes { .. }
            | Self::TooMuchOutput { .. }
            | Self::FileTooLarge { .. }
            | Self::NotOurs { .. }
            | Self::TasksLeft { .. }
            | Self::TooManySecrets { .. }
            | Self::Values { .. }
            | Self::Form { .. }
            | Self::LogInstalled { .. }
            | Self::StillRunning { .. } => ErrorKind::Failed,
        }
    }
}

fn of_file(source: io::ErrorKind) -> ErrorKind {
    if source == io::ErrorKind::NotFound {
        ErrorKind::NotFound
    } else if matches!(
        source,
        io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded
    ) {
        ErrorKind::Unavailable
    } else {
        ErrorKind::Failed
    }
}
