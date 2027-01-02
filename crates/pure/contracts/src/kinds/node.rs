//! `Node` (`kernel.md` 2.1).

use serde::{Deserialize, Serialize};

use super::fields;
use crate::bounded::{Map, Short};
use crate::digest::KeyId;
use crate::effect::NodeRole;
use crate::id::{Uid, Uuid};
use crate::number::Bytes;
use crate::object::Stored;
use crate::object_kind::{Node, Site};
use crate::observation::{Can, Observation};
use crate::opaque::OpaqueFields;
use crate::wire::opt;
use crate::word::{Name, Word};

/// Whether new things may come to a node.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Schedulable {
    /// They may.
    Open,
    /// They may not, and what is there moves away.
    Draining,
    /// They may not, and what is there stands still.
    Maintenance,
}

/// What is wanted of a node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeSpec {
    /// Where it stands.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub site: Option<Uid<Site>>,
    /// Whether new things may come to it.
    pub schedulable: Schedulable,
    /// Names by which people and rules choose nodes.
    pub labels: Map<Name, Short>,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// The memory of a node, as counted for promises (`memory.md` 1).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryFact {
    /// All of it.
    pub total_bytes: Bytes,
    /// What the system, the agent and the control plane use.
    pub own_use_bytes: Bytes,
    /// What nobody gets.
    pub reserve_bytes: Bytes,
    /// What is promised.
    pub claimed_bytes: Bytes,
    /// What can still be promised.
    pub free_bytes: Bytes,
}

/// What is known of a node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeStatus {
    /// What it may do in the fleet, copied from the ledger.
    pub role: NodeRole,
    /// The key with which it signs receipts.
    pub key: KeyId,
    /// Whether it answers.
    pub reachable: Observation<bool>,
    /// The version of its program.
    pub version: Observation<Short>,
    /// What it can do.
    pub capabilities: Map<Word, Can>,
    /// Its memory.
    pub memory: Observation<MemoryFact>,
    /// Changes with every start of the machine.
    pub boot_id: Observation<Uuid>,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

fields!(NodeSpec, NodeStatus);

impl Stored for Node {
    type Spec = NodeSpec;
    type Status = NodeStatus;
}
