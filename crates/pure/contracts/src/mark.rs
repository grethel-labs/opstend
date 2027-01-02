//! The mark by which a thing in the real world is known to be ours.

use serde::{Deserialize, Serialize};

use crate::bounded::Short;
use crate::id::{FleetId, OrderId, Uuid};
use crate::object_kind::Target;

/// Stands at every container, machine and volume we made.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Mark {
    /// The fleet.
    pub fleet: FleetId,
    /// The object it belongs to.
    pub owner: Target,
    /// The order that made it.
    pub created_by: OrderId,
}

/// Which thing in the real world is meant. Hosts give numbers again, and a copy carries the mark of the first, so only
/// both together say it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    /// The system that knows the thing.
    pub system: Uuid,
    /// Its name there, as it was when we made or adopted it.
    pub native_id: Short,
    /// The mark at it.
    pub mark: Mark,
}
