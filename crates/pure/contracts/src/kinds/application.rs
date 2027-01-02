//! `Application` (`apps.md` 2).

use serde::{Deserialize, Serialize};

use super::fields;
use crate::bounded::List;
use crate::condition::Condition;
use crate::id::NodeId;
use crate::instance::{IdRange, UnitDefinition};
use crate::object::Stored;
use crate::object_kind::Application;
use crate::opaque::OpaqueFields;
use crate::run_right::RunRight;
use crate::time::Seconds;
use crate::wire::opt;

/// What an application consists of. From S2 on a package gives it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Definition {
    /// Its parts.
    pub units: List<UnitDefinition>,
    /// How long it may take to stop.
    pub stop_grace_s: Seconds,
}

/// Whether it should run. It survives restart, update, backup, restore and move.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Run {
    /// It should.
    Running,
    /// It should not.
    Stopped,
}

/// What is wanted of an application.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApplicationSpec {
    /// What it consists of.
    pub definition: Definition,
    /// Whether it should run.
    pub run: Run,
    /// Where.
    pub place: NodeId,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// Where an application stands (`apps.md` 2.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApplicationState {
    /// An order installs it.
    Installing,
    /// That was taken back.
    FailedInstall,
    /// It runs.
    Running,
    /// It should not run, and does not.
    Stopped,
    /// It runs, and something of it does not work.
    Degraded,
    /// Nobody knows. Nothing is deleted or made anew from it.
    Unknown,
    /// An order removes it.
    Removing,
    /// It is gone, and its data stays.
    RemovedKept,
}

/// What is known of an application.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApplicationStatus {
    /// Where it stands.
    pub state: ApplicationState,
    /// Who may run it.
    pub run_right: RunRight,
    /// Its range of user numbers.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub id_range: Option<IdRange>,
    /// What people should see.
    pub conditions: List<Condition>,
    /// Fields of a newer version.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

fields!(ApplicationSpec, ApplicationStatus);

impl Stored for Application {
    type Spec = ApplicationSpec;
    type Status = ApplicationStatus;
}
