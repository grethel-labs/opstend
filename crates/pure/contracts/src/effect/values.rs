use serde::{Deserialize, Serialize};

/// A side of the envelope around everything that runs (`security.md` 2.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Side {
    /// Users, rights and system calls.
    Kernel,
    /// Who reaches it.
    NetworkIn,
    /// Whom it reaches.
    NetworkOut,
    /// Data of others.
    Data,
    /// Credentials.
    Secrets,
    /// Rights at OpsTend itself.
    Identity,
    /// Hardware.
    Devices,
    /// Memory, processor, tasks and disk.
    Resources,
    /// Runtime, management and commands.
    Control,
    /// Who made it.
    Origin,
}

/// The direction of an opening.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Way {
    /// From outside to the subject.
    In,
    /// From the subject to outside.
    Out,
}

/// Who may permit an opening (`security.md` 4.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OpeningSize {
    /// The signed package may name it.
    Small,
    /// Always a person.
    Large,
}

/// What a halt stops. Each level includes the ones before.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HaltLevel {
    /// Rules, the assistant, healing and updates.
    Automation,
    /// Every change.
    Changes,
    /// Backups and protection as well.
    Everything,
}

/// What a node may do in the fleet.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NodeRole {
    /// Runs the control plane.
    Controller,
    /// Our own; may be a deputy.
    Member,
    /// Managed, never a deputy.
    Managed,
    /// Carries the outer gateway; never controller or deputy.
    Outer,
}

/// For what somebody is believed (`security.md` 2.3).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TrustKind {
    /// Signs packages.
    PackagePublisher,
    /// Repository of a base system.
    PackageSource,
    /// CA of the directory.
    TrustAnchor,
    /// Names vulnerabilities.
    DataSource,
    /// Keeps backups.
    BackupTarget,
}

/// What a command may do.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CommandClass {
    /// Only reads.
    Reading,
    /// May change something.
    Changing,
    /// A whole session.
    Console,
}

/// Whether we lose a node by a change.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Cuts {
    /// We do.
    Yes,
    /// We do not.
    No,
    /// Nobody can tell. It counts like yes.
    Unknown,
}

/// What undoing gives back.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WayBack {
    /// The state before.
    Exact,
    /// A state that does the same.
    Compensating,
    /// Nothing.
    None,
}
