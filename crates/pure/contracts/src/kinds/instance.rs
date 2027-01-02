//! `Instance` (`apps.md` 2).

use serde::{Deserialize, Serialize};

use super::fields;
use crate::history::Epoch;
use crate::id::{AppId, NodeId};
use crate::instance::{CheckResult, InstanceState, Role};
use crate::object::Stored;
use crate::object_kind::Instance;
use crate::observation::Observation;
use crate::opaque::OpaqueFields;
use crate::wire::opt;

/// What is wanted of an instance.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstanceSpec {
    /// Of which application.
    pub application: AppId,
    /// With which release.
    pub release: u32,
    /// As what.
    pub role: Role,
    /// Where.
    pub node: NodeId,
    /// The epoch it was last started in. Missing if it never was.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub epoch: Option<Epoch>,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// What is known of an instance.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstanceStatus {
    /// How it runs.
    pub state: Observation<InstanceState>,
    /// What its check saw last.
    pub check: Observation<CheckResult>,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

fields!(InstanceSpec, InstanceStatus);

impl Stored for Instance {
    type Spec = InstanceSpec;
    type Status = InstanceStatus;
}
