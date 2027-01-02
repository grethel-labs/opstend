//! What an order does to the world (`contracts.md` 5). The list is closed: the kernel computes the risk from it, and
//! the agent computes the effects of an operation itself and refuses if they differ.

mod rules;
mod values;

use serde::{Deserialize, Serialize};

use crate::bounded::{List, Short};
use crate::digest::{Digest, KeyId};
use crate::history::Epoch;
use crate::id::{InstanceId, NodeId, Uid, VolumeId};
use crate::instance::Role;
use crate::number::{Bytes, Number};
use crate::object_kind::{Disk, ExternalSystem, Halt, Machine, Person, Target};
use crate::time::{Seconds, Time};
use crate::wire::opt;
use crate::word::{Name, Word};

pub use self::rules::{Allowed, Permission, Risk};
pub use self::values::{
    CommandClass, Cuts, HaltLevel, NodeRole, OpeningSize, Side, TrustKind, Way, WayBack,
};

/// One effect. In JSON its name stands in `kind`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Effect {
    /// Reads, or probes.
    Reads {
        /// What is read.
        target: Target,
        /// Which part of it.
        what: Word,
    },
    /// Changes a name, label, schedule or note.
    Renames {
        /// The object.
        target: Target,
    },
    /// Starts an instance.
    Starts {
        /// The instance.
        instance: InstanceId,
        /// What it is for.
        role: Role,
        /// The epoch it runs in.
        epoch: Epoch,
    },
    /// Something cannot be used for a while.
    Interrupts {
        /// What.
        target: Target,
        /// For how long.
        duration_s: Seconds,
        /// Whether people use it.
        people: bool,
    },
    /// Closes something that was open.
    Tightens {
        /// Whose envelope.
        subject: Target,
        /// Which side.
        side: Side,
    },
    /// Stops automation, changes or everything.
    Halts {
        /// What stops.
        level: HaltLevel,
        /// Where; nothing for the whole fleet.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        scope: Option<Target>,
    },
    /// Ends a halt.
    ReleasesHalt {
        /// Which one.
        halt: Uid<Halt>,
    },
    /// Brings a package or an image to a node.
    Installs {
        /// Its name.
        package: Short,
        /// Its version, if it has one.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        version: Option<Short>,
        /// Its content.
        digest: Digest,
        /// Who signed it. Missing if the publisher is not known.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        publisher: Option<Short>,
    },
    /// Changes a setting.
    SetsValue {
        /// Of what.
        target: Target,
        /// Which one.
        field: Word,
    },
    /// Runs an action that the package names.
    RunsAction {
        /// Where.
        target: Target,
        /// Which one.
        action: Word,
        /// Whether it changes data.
        writes: bool,
    },
    /// Puts something on a node.
    UsesPlace {
        /// What.
        target: Target,
        /// Where.
        node: NodeId,
        /// Whether the node is a deputy.
        deputy: bool,
    },
    /// Makes a hole in an envelope.
    Opens {
        /// Whose envelope.
        subject: Target,
        /// Which side.
        side: Side,
        /// To whom, such as `internet`.
        target: Short,
        /// Which way.
        direction: Way,
        /// Small ones the package may name; large ones a person signs.
        size: OpeningSize,
    },
    /// Puts less between two things than the minimum distance.
    LowersDistance {
        /// Whose.
        subject: Target,
        /// What remains, 0 to 4.
        distance: u8,
        /// Until when.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        until: Option<Time>,
    },
    /// Puts other data in the place of present data, which is kept for a while.
    ReplacesData {
        /// The volume.
        volume: VolumeId,
        /// Until when the present data is kept.
        old_kept_until: Time,
    },
    /// Removes something a person may miss.
    Deletes {
        /// What.
        target: Target,
        /// Whether no copy remains.
        #[serde(rename = "final")]
        is_final: bool,
    },
    /// Removes caches and replaced data.
    CleansUp {
        /// What.
        target: Target,
    },
    /// Keeps backups for a shorter time.
    ShortensKeeping {
        /// Of what.
        target: Target,
        /// The time before.
        from_s: Seconds,
        /// The new time.
        to_s: Seconds,
    },
    /// Gives a volume to somebody else.
    GivesVolume {
        /// The volume.
        volume: VolumeId,
        /// The new owner.
        to_owner: Target,
    },
    /// Empties a disk.
    PreparesDisk {
        /// The disk.
        disk: Uid<Disk>,
    },
    /// A node joins, or gets another role.
    AdmitsNode {
        /// The node.
        node: NodeId,
        /// What it may do.
        role: NodeRole,
        /// Who may hold its data.
        deputies: List<NodeId>,
    },
    /// A node leaves.
    RemovesNode {
        /// The node.
        node: NodeId,
        /// Whether a person declared it dead.
        dead: bool,
    },
    /// Changes what a person may do.
    ChangesPerson {
        /// The person.
        person: Uid<Person>,
        /// The rights that are new.
        rights: List<Word>,
        /// Whether the person gets `sudo`.
        sudo: bool,
        /// Whether an account on nodes changes.
        on_nodes: bool,
    },
    /// Changes a key of a person or the paper code.
    ChangesKey {
        /// The key.
        key: KeyId,
        /// What happens to it.
        how: Word,
    },
    /// The fleet believes somebody new.
    Trusts {
        /// Whom.
        publisher: Short,
        /// For what.
        trust: TrustKind,
    },
    /// A program gets rights.
    GrantsProgram {
        /// The program.
        program: Name,
        /// Which rights.
        rights: List<Word>,
    },
    /// A person sees a secret.
    RevealsSecret {
        /// Its reference, never its value.
        reference: Short,
    },
    /// Renews a certificate, key or access with the same names and rights.
    Renews {
        /// What.
        target: Target,
    },
    /// Runs a command on a node.
    RunsCommand {
        /// The node.
        node: NodeId,
        /// What the command may do.
        class: CommandClass,
        /// Whether a person opened a window for commands that is still open.
        in_window: bool,
    },
    /// Changes addresses, forwarding or filters of a node.
    ChangesNetwork {
        /// The node.
        node: NodeId,
        /// Whether we lose the node by it.
        cuts_management: Cuts,
        /// Whether more can reach it than before.
        widens: bool,
    },
    /// Changes an object of an external system.
    ChangesDevice {
        /// The system.
        system: Uid<ExternalSystem>,
        /// Its name there.
        object: Short,
    },
    /// Updates the base system.
    UpdatesSystem {
        /// The node.
        node: NodeId,
        /// Whether it starts again.
        restart: bool,
        /// The way back.
        way_back: WayBack,
    },
    /// Removes packages of the base system.
    RemovesPackages {
        /// The node.
        node: NodeId,
        /// Which ones.
        names: List<Short>,
    },
    /// Installs a version with known holes.
    GoesBelowFloor {
        /// Of what.
        target: Target,
        /// Which version.
        version: Short,
    },
    /// Makes a virtual machine or container from our template.
    CreatesGuest {
        /// Where.
        node: NodeId,
        /// From what.
        template: Short,
    },
    /// Takes over a guest that was there.
    Adopts {
        /// The guest.
        guest: Uid<Machine>,
        /// How far we manage it.
        mode: Word,
    },
    /// Updates a part of OpsTend.
    UpdatesOpstend {
        /// Which part.
        part: Word,
        /// To which version.
        version: Short,
    },
    /// Data leaves the fleet.
    SendsOut {
        /// To whom.
        target: Target,
        /// What kind of data.
        data_class: Word,
    },
    /// Costs money.
    Costs {
        /// How much, in the smallest unit of the currency.
        amount: Number,
        /// Which currency, such as `eur`.
        currency: Word,
    },
    /// Starts an instance although its memory is not free (`options.md` 5).
    ExceedsMemory {
        /// The instance.
        instance: InstanceId,
        /// Where.
        node: NodeId,
        /// How much is missing.
        missing_bytes: Bytes,
        /// What may be ended for it, the first one first.
        may_end: List<Target>,
    },
}

#[cfg(test)]
mod tests;
