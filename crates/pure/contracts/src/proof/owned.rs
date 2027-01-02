use super::mismatch;
use crate::failure::Refused;
use crate::mark::Binding;
use crate::object_kind::Target;

/// The thing in the real world is the one we mean, so it is ours and may be changed or removed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OwnedBy {
    owner: Target,
}

impl OwnedBy {
    /// Compares what was read at the thing itself with what we know. Neither the mark nor the number is enough alone.
    pub fn verify(read: &Binding, expected: &Binding) -> Result<Self, Refused> {
        if read == expected {
            Ok(Self {
                owner: read.mark.owner,
            })
        } else {
            Err(mismatch())
        }
    }

    /// The object it belongs to.
    #[must_use]
    pub fn owner(&self) -> Target {
        self.owner
    }
}
