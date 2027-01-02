//! The one error of this crate. A signature that does not fit is a
//! [`Refused`](opstend_contracts::failure::Refused) instead.

use aws_lc_rs::error::{KeyRejected, Unspecified};
use opstend_contracts::error::Malformed;
use opstend_contracts::kind::ErrorKind;

/// What went wrong with a key.
#[derive(Debug, thiserror::Error)]
pub enum CryptoError {
    #[error("this is no {what}")]
    Form { what: &'static str },
    #[error("the value is not well formed")]
    Malformed {
        #[from]
        source: Malformed,
    },
    /// It says no more, because every detail would tell something of the code.
    #[error("the code has a typing error")]
    Typo,
    #[error("the same key is there twice")]
    Twice,
    #[error("the library refuses the key")]
    Key {
        #[from]
        source: KeyRejected,
    },
    /// The library gives no reason.
    #[error("cannot {action}")]
    Failed {
        action: &'static str,
        #[source]
        source: Unspecified,
    },
}

impl CryptoError {
    /// The error kind that programs read.
    #[must_use]
    pub fn kind(&self) -> ErrorKind {
        match self {
            Self::Form { .. } | Self::Typo | Self::Twice | Self::Key { .. } => ErrorKind::Invalid,
            Self::Malformed { source } => source.kind(),
            Self::Failed { .. } => ErrorKind::Failed,
        }
    }
}
