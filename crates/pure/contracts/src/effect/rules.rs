//! The risk of an effect and what a node demands for it: the two right columns of the table.

use serde::{Deserialize, Serialize};

use super::{CommandClass, Cuts, Effect, HaltLevel, OpeningSize};
use crate::ledger::EntryType;

/// How much a person should think before. The highest one of all effects counts.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Risk {
    /// A person's own order runs at once.
    Light,
    /// Preview and one click.
    Noticeable,
    /// The same click with a passkey.
    Serious,
}

/// A row of the allowlist (`agent.md` 4.1): free within the limit that the agent checks itself.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Allowed {
    /// Read and probe.
    Read,
    /// Tighten, and halt up to `changes`.
    Tighten,
    /// Start, stop and move what is known.
    Run,
    /// Install from a known publisher.
    Install,
    /// Small openings from the signed package.
    OpenSmall,
    /// Settings and actions the package names.
    Configure,
    /// System updates from present sources.
    UpdateSystem,
    /// Back up, restore beside and clean up.
    KeepData,
    /// Renew with the same names and rights.
    Renew,
    /// Guests from our templates.
    Guests,
}

impl Allowed {
    /// The number of the row.
    #[must_use]
    pub fn row(self) -> u8 {
        match self {
            Self::Read => 1,
            Self::Tighten => 2,
            Self::Run => 3,
            Self::Install => 4,
            Self::OpenSmall => 5,
            Self::Configure => 6,
            Self::UpdateSystem => 7,
            Self::KeepData => 8,
            Self::Renew => 9,
            Self::Guests => 10,
        }
    }
}

/// What a node demands before it does something with this effect.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Permission {
    /// It happens on no node.
    NotOnNode,
    /// Free by this row of the allowlist.
    Free(Allowed),
    /// A ledger entry of this type.
    Entry(EntryType),
    /// A once-proof.
    Once,
    /// Both.
    EntryAndOnce(EntryType),
    /// A once-proof, or the entry `close` that names what to delete.
    OnceOrClose,
}

/// One of two, by a condition.
fn either<T>(condition: bool, yes: T, no: T) -> T {
    if condition { yes } else { no }
}

fn halt(level: HaltLevel) -> Permission {
    let all = level == HaltLevel::Everything;
    either(all, Permission::Once, Permission::Free(Allowed::Tighten))
}

fn opening(size: OpeningSize) -> Permission {
    match size {
        OpeningSize::Small => Permission::Free(Allowed::OpenSmall),
        OpeningSize::Large => Permission::Entry(EntryType::Opening),
    }
}

/// Commands always need the opening of the node. A changing one also needs a person, unless a window is open.
fn command(class: CommandClass, in_window: bool) -> Permission {
    if in_window || class == CommandClass::Reading {
        Permission::Entry(EntryType::Opening)
    } else {
        Permission::EntryAndOnce(EntryType::Opening)
    }
}

fn network(cuts_management: Cuts, widens: bool) -> Permission {
    if widens || cuts_management != Cuts::No {
        Permission::Once
    } else {
        Permission::Free(Allowed::OpenSmall)
    }
}

impl Effect {
    /// The risk. A module may raise it, never lower it.
    #[must_use]
    pub fn risk(&self) -> Risk {
        use Risk::{Light, Noticeable, Serious};
        match self {
            Self::Reads { .. }
            | Self::Renames { .. }
            | Self::Starts { .. }
            | Self::Tightens { .. }
            | Self::CleansUp { .. }
            | Self::Renews { .. } => Light,

            Self::ReleasesHalt { .. }
            | Self::Installs { .. }
            | Self::SetsValue { .. }
            | Self::ReplacesData { .. }
            | Self::ChangesDevice { .. }
            | Self::UpdatesSystem { .. }
            | Self::CreatesGuest { .. }
            | Self::Adopts { .. }
            | Self::UpdatesOpstend { .. }
            | Self::SendsOut { .. }
            | Self::Costs { .. } => Noticeable,

            Self::LowersDistance { .. }
            | Self::ShortensKeeping { .. }
            | Self::GivesVolume { .. }
            | Self::PreparesDisk { .. }
            | Self::AdmitsNode { .. }
            | Self::RemovesNode { .. }
            | Self::ChangesKey { .. }
            | Self::Trusts { .. }
            | Self::GrantsProgram { .. }
            | Self::RevealsSecret { .. }
            | Self::RemovesPackages { .. }
            | Self::GoesBelowFloor { .. }
            | Self::ExceedsMemory { .. } => Serious,

            Self::Interrupts { target, .. } => either(target.is_node(), Noticeable, Light),
            Self::Halts { level, .. } => either(*level == HaltLevel::Everything, Serious, Light),
            Self::RunsAction { writes, .. } => either(*writes, Noticeable, Light),
            Self::UsesPlace { deputy, .. } => either(*deputy, Noticeable, Serious),
            Self::Opens { size, .. } => either(*size == OpeningSize::Small, Noticeable, Serious),
            Self::Deletes { is_final, .. } => either(*is_final, Serious, Noticeable),
            Self::ChangesPerson { rights, sudo, .. } => {
                either(*sudo || !rights.as_slice().is_empty(), Serious, Noticeable)
            }
            Self::RunsCommand {
                class, in_window, ..
            } => {
                let small = *in_window || *class == CommandClass::Reading;
                either(small, Noticeable, Serious)
            }
            Self::ChangesNetwork {
                cuts_management, ..
            } => either(*cuts_management == Cuts::No, Noticeable, Serious),
        }
    }

    /// What a node demands.
    #[must_use]
    pub fn permission(&self) -> Permission {
        use Permission::{Entry, Free, NotOnNode, Once, OnceOrClose};
        match self {
            Self::Renames { .. }
            | Self::ReleasesHalt { .. }
            | Self::RevealsSecret { .. }
            | Self::SendsOut { .. }
            | Self::Costs { .. } => NotOnNode,

            Self::Reads { .. } => Free(Allowed::Read),
            Self::Tightens { .. } => Free(Allowed::Tighten),
            Self::Starts { .. } | Self::Interrupts { .. } => Free(Allowed::Run),
            Self::UpdatesOpstend { .. } => Free(Allowed::Install),
            Self::SetsValue { .. } | Self::RunsAction { .. } => Free(Allowed::Configure),
            Self::UpdatesSystem { .. } => Free(Allowed::UpdateSystem),
            Self::ReplacesData { .. } | Self::CleansUp { .. } => Free(Allowed::KeepData),
            Self::Renews { .. } => Free(Allowed::Renew),
            Self::CreatesGuest { .. } | Self::Adopts { .. } => Free(Allowed::Guests),

            Self::LowersDistance { .. }
            | Self::GrantsProgram { .. }
            | Self::ChangesDevice { .. } => Entry(EntryType::Opening),
            Self::AdmitsNode { .. } => Entry(EntryType::Node),
            Self::RemovesNode { .. } => Entry(EntryType::Close),
            Self::ChangesKey { .. } => Entry(EntryType::Key),
            Self::Trusts { .. } => Entry(EntryType::Publisher),

            Self::ShortensKeeping { .. }
            | Self::GivesVolume { .. }
            | Self::PreparesDisk { .. }
            | Self::RemovesPackages { .. }
            | Self::GoesBelowFloor { .. }
            | Self::ExceedsMemory { .. } => Once,

            Self::Halts { level, .. } => halt(*level),
            Self::Installs { publisher, .. } => either(
                publisher.is_some(),
                Free(Allowed::Install),
                Entry(EntryType::Package),
            ),
            Self::UsesPlace { deputy, .. } => {
                either(*deputy, Free(Allowed::Run), Entry(EntryType::Node))
            }
            Self::Opens { size, .. } => opening(*size),
            Self::Deletes { is_final, .. } => {
                either(*is_final, OnceOrClose, Free(Allowed::KeepData))
            }
            // `sudo` always works on nodes.
            Self::ChangesPerson { on_nodes, sudo, .. } => {
                either(*on_nodes || *sudo, Entry(EntryType::Account), NotOnNode)
            }
            Self::RunsCommand {
                class, in_window, ..
            } => command(*class, *in_window),
            Self::ChangesNetwork {
                cuts_management,
                widens,
                ..
            } => network(*cuts_management, *widens),
        }
    }
}
