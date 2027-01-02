//! What runs on a node: the definition of an instance and what a runtime says about it.

use serde::{Deserialize, Serialize};

use crate::bounded::{List, Map, Short, Text};
use crate::digest::Digest;
use crate::id::{AppId, InstanceId, VolumeId};
use crate::number::Bytes;
use crate::opaque::OpaqueFields;
use crate::time::{Seconds, Time};
use crate::wire::{empty, opt, value};
use crate::word::Name;

/// An image, always by its digest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ImageRef {
    /// Where it lies.
    pub repository: Short,
    /// Which one.
    pub digest: Digest,
}

/// One instance with all its units.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InstanceDefinition {
    /// The instance.
    pub instance: InstanceId,
    /// The application it is a copy of.
    pub application: AppId,
    /// Which release of the application.
    pub release: u32,
    /// What it is for.
    pub role: Role,
    /// The users inside. Missing until the node gave one.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub id_range: Option<IdRange>,
    /// Its units.
    pub units: List<UnitDefinition>,
    /// How long it may take to stop.
    pub stop_grace_s: Seconds,
}

/// One container of an instance.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UnitDefinition {
    /// Unique in the instance.
    pub name: Name,
    /// What runs.
    pub image: ImageRef,
    /// Replaces the command of the image; empty keeps it.
    pub command: List<Text>,
    /// Values for the program. A secret never stands here.
    pub environment: Map<Short, Text>,
    /// Its volumes.
    pub mounts: List<Mount>,
    /// The units that must run before it.
    pub after: List<Name>,
    /// What it always gets.
    pub memory_low_bytes: Bytes,
    /// What it never exceeds.
    pub memory_max_bytes: Bytes,
    /// The most processes and threads.
    pub tasks_max: u32,
    /// Whether the image is mounted read-only.
    pub read_only: bool,
    /// How to see that it works.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub health: Option<Check>,
}

/// A folder of a volume inside a unit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Mount {
    /// The volume.
    pub volume: VolumeId,
    /// The folder in it.
    pub folder: Name,
    /// The path inside the unit.
    pub path: Short,
    /// Whether the unit may write.
    pub write: bool,
}

/// How to see that something works.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Check {
    /// A page answers with one of these codes.
    Http {
        /// The port.
        port: u16,
        /// The path.
        path: Short,
        /// The codes that count as good.
        status: List<u16>,
    },
    /// A port accepts a connection.
    Tcp {
        /// The port.
        port: u16,
    },
    /// A command ends with 0.
    Command {
        /// Where it runs.
        unit: Name,
        /// The program and its arguments.
        argv: List<Text>,
    },
}

/// The users an instance has on its node.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IdRange {
    /// The first one.
    pub start: u32,
    /// How many.
    pub size: u32,
}

/// What an instance is for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Role {
    /// People use it.
    #[serde(with = "empty")]
    Live,
    /// Some people use it, beside the live one.
    #[serde(with = "empty")]
    Pilot,
    /// It proves that an update works.
    #[serde(with = "empty")]
    Trial,
    /// It is kept for a while.
    #[serde(with = "value")]
    Kept(KeptAs),
    /// It builds an image.
    #[serde(with = "empty")]
    Build,
}

/// Why an instance is kept.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum KeptAs {
    /// A newer one took its place.
    Replaced,
    /// People wrote into it after the lines parted.
    Branch,
}

/// What the runtime says about an instance.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstanceState {
    /// As a whole.
    pub phase: Phase,
    /// Each unit.
    pub units: List<UnitState>,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// How far an instance is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    /// The runtime does not know it.
    Missing,
    /// It was created and never started.
    Prepared,
    /// At least one unit runs.
    Running,
    /// No unit runs.
    Stopped,
}

/// What the runtime says about a unit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnitState {
    /// The unit.
    pub name: Name,
    /// Whether it runs.
    pub running: bool,
    /// Since when it is so.
    pub since: Time,
    /// How often it was started again.
    pub restarts: u32,
    /// How it ended the last time.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub ended: Option<EndedBy>,
    /// The memory it uses.
    pub memory_bytes: Bytes,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// The end of a unit.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EndedBy {
    /// Who ended it.
    pub by: EndReason,
    /// How.
    pub how: Ended,
    /// Its exit code.
    pub code: i32,
    /// When.
    pub at: Time,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// Who ended a unit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EndReason {
    /// The program itself. Only this is healed.
    Itself,
    /// A person.
    Person,
    /// The node went down.
    Shutdown,
    /// Nobody can tell.
    Unknown,
}

/// How something ended. This is all a driver may say; it is no proof.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Ended {
    /// It ended by itself after it was asked.
    Clean,
    /// It was killed when its time was over.
    Killed,
}

/// The result of a check.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckResult {
    /// Whether everything was as expected.
    pub passed: bool,
    /// What was seen, for people.
    pub seen: Short,
    /// How long it took.
    pub took_ms: u32,
    /// Fields of a newer version. They are kept, because the signature of a receipt covers them.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

/// Whether a machine has power.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PowerState {
    /// It has.
    On,
    /// It has not, read back from the power control.
    Off,
    /// Nobody can tell.
    Unknown,
}
