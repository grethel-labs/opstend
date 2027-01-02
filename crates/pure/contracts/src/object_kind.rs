//! The kinds of objects.

use std::fmt;

use serde::{Deserialize, Serialize};

use crate::id::{Uid, Uuid};

/// A kind as a type, for identifiers and objects.
pub trait Kind: fmt::Debug + 'static {
    /// Its name.
    const NAME: KindName;
}

macro_rules! kinds {
    ($($(#[$doc:meta])* $name:ident,)+) => {
        /// The name of a kind. In JSON it is written as here, for example `Application`.
        #[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
        pub enum KindName {
            $($(#[$doc])* $name,)+
        }

        impl KindName {
            /// Every kind, in the order of the declaration.
            pub const ALL: &[Self] = &[$(Self::$name,)+];

            /// The name as it stands in every contract.
            #[must_use]
            pub fn as_str(self) -> &'static str {
                match self {
                    $(Self::$name => stringify!($name),)+
                }
            }
        }

        $(
            $(#[$doc])*
            ///
            /// This type has no values; it only tells identifiers and objects apart.
            #[derive(Debug, Clone, Copy, PartialEq, Eq)]
            pub enum $name {}

            impl Kind for $name {
                const NAME: KindName = KindName::$name;
            }
        )+
    };
}

kinds! {
    /// A server of the fleet, or a guest with an agent.
    Node,
    /// A place with its own network.
    Site,
    /// A change somebody wishes, with its approval, run and result.
    Order,
    /// Permits or forbids automatic orders.
    Rule,
    /// When automation may work.
    Window,
    /// Stops automation, changes or everything.
    Halt,
    /// Something a person or program remarked about an object.
    Note,
    /// What can be installed: one version, never changed.
    Package,
    /// An installed package with its values.
    Application,
    /// One running or kept copy of an application.
    Instance,
    /// A virtual or physical machine.
    Machine,
    /// A disk of a node.
    Disk,
    /// A place outside a node that stores data.
    StorageTarget,
    /// The data of an application or machine.
    Volume,
    /// What is backed up, where to and how often.
    BackupSource,
    /// One saved state.
    BackupPoint,
    /// A fixed address of an application, machine or node.
    Service,
    /// Takes connections from people and passes them on.
    Gateway,
    /// A name under which people reach a service.
    Publication,
    /// A subnet with its pool of addresses.
    Network,
    /// What a filter permits, derived from an opening.
    NetRule,
    /// One end of the VPN.
    VpnPeer,
    /// A system of somebody else, with its driver.
    ExternalSystem,
    /// Something an external system reports.
    NetObject,
    /// A person with an account.
    Person,
    /// Persons with the same rights.
    Group,
    /// Which group may use an application.
    AppAccess,
    /// A zone of names and its records.
    DnsZone,
    /// A certificate and who uses it.
    Certificate,
    /// A credential. Its value is in no object.
    Access,
    /// A named hole in an envelope.
    Opening,
    /// An entry of the signed ledger.
    LedgerEntry,
    /// Something that is not as it should be.
    Finding,
    /// Findings with one cause.
    Incident,
    /// One piece of work of the assistant.
    Run,
}

/// Names one object of any kind.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Target {
    /// Its kind.
    pub kind: KindName,
    /// Its identifier.
    pub uid: Uuid,
}

impl Target {
    /// Whether it is a whole node.
    #[must_use]
    pub fn is_node(&self) -> bool {
        self.kind == KindName::Node
    }
}

impl<K: Kind> From<Uid<K>> for Target {
    fn from(uid: Uid<K>) -> Self {
        Self {
            kind: K::NAME,
            uid: uid.uuid(),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use super::{KindName, Target};
    use crate::id::NodeId;

    #[test]
    fn there_are_35_different_kinds() {
        let names: BTreeSet<&KindName> = KindName::ALL.iter().collect();
        assert_eq!(names.len(), 35);
        for kind in KindName::ALL {
            let written = serde_json::to_string(kind).unwrap();
            assert_eq!(written, format!("\"{}\"", kind.as_str()));
        }
    }

    #[test]
    fn a_target_says_the_kind_of_its_identifier() {
        let text = r#"{"kind":"Node","uid":"0a0a0a0a-0000-4000-8000-000000000001"}"#;
        let node = NodeId::try_from("0a0a0a0a-0000-4000-8000-000000000001").unwrap();
        assert_eq!(serde_json::from_str::<Target>(text).unwrap(), node.into());
        assert_eq!(serde_json::to_string(&Target::from(node)).unwrap(), text);
    }

    #[test]
    fn a_target_with_an_unknown_field_or_kind_is_refused() {
        let uid = r#""uid":"0a0a0a0a-0000-4000-8000-000000000001""#;
        for (case, text) in [
            ("field", format!(r#"{{"kind":"Node",{uid},"x":1}}"#)),
            ("kind", format!(r#"{{"kind":"node",{uid}}}"#)),
        ] {
            assert!(serde_json::from_str::<Target>(&text).is_err(), "{case}");
        }
    }
}
