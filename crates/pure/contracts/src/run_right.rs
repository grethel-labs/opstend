//! The right to run what may run only once (`kernel.md` 2.2 and 4.3). The kernel writes it, and nobody else.

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::history::Epoch;
use crate::id::NodeId;
use crate::object_kind::Target;
use crate::wire::{empty, opt, value};

/// Who has the run right.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Holder {
    /// This node.
    #[serde(with = "value")]
    Known(NodeId),
    /// Nobody.
    #[serde(with = "empty")]
    None,
    /// Nobody can say, for example after a new history. Then nothing starts.
    #[serde(with = "empty")]
    Unknown,
}

/// Who may run something, and since which epoch.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunRight {
    /// Who has it.
    pub holder: Holder,
    /// The newest epoch that was given. Missing if there was none yet.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub epoch: Option<Epoch>,
    /// Who had it last. It stays when the right is released.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub last_holder: Option<NodeId>,
    /// What goes with it: the live instance, its volumes and its service.
    pub members: List<Target>,
}
