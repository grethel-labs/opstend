//! One statement about an object that people should see.

use serde::{Deserialize, Serialize};

use crate::object_kind::Target;
use crate::observation::Observation;
use crate::problem::Params;
use crate::time::Time;
use crate::wire::opt;
use crate::word::{TextId, Word};

/// Whether something holds for an object, and what helps if not.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Condition {
    /// Which statement.
    pub kind: Word,
    /// Whether it holds.
    pub state: Observation<bool>,
    /// The text for people.
    pub text_id: TextId,
    /// The values of its placeholders.
    pub params: Params,
    /// What it waits for.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub waits_for: Option<Target>,
    /// The operation that helps.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub helps: Option<Word>,
}

/// Somebody needs an object, so it cannot be deleted.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Hold {
    /// Who needs it.
    pub by: Target,
    /// Why.
    pub reason: TextId,
    /// Until when.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub until: Option<Time>,
}
