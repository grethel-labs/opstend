//! What can go wrong in a lab run.

#[derive(Debug, thiserror::Error)]
pub(crate) enum LabError {
    #[error("local file: {0}")]
    Config(String),
    #[error("{vm} is not a number of this lab")]
    OutOfRange { vm: u32 },
    #[error("virtual machine {vm} was not made by this lab: {why}")]
    Foreign { vm: u32, why: String },
    #[error("{what} failed: {detail}")]
    Command { what: String, detail: String },
    #[error("not enough {0}")]
    NotEnough(String),
    #[error("no free place: {0}")]
    Occupied(String),
    #[error("gave up waiting for {0}")]
    Timeout(String),
    #[error("not deleted: {0}")]
    NotGone(String),
    #[error("{path}: {source}")]
    Io {
        path: String,
        #[source]
        source: std::io::Error,
    },
}

pub(crate) type Outcome<T> = Result<T, LabError>;

pub(crate) fn io(path: &std::path::Path) -> impl FnOnce(std::io::Error) -> LabError {
    let path = path.display().to_string();
    move |source| LabError::Io { path, source }
}
