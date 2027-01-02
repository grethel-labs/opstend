//! What the store holds: one head for every kind, and the closed list of kinds that have a form already.

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::condition::Hold;
use crate::id::{OrderId, Uid};
use crate::mark::Binding;
use crate::number::{Number, Revision};
use crate::object_kind::{Application, Instance, Kind, KindName, Node, Target};
use crate::opaque::OpaqueFields;
use crate::wire::opt;
use crate::word::Name;

/// A kind whose fields are fixed.
pub trait Stored: Kind {
    /// What is wanted. Only orders write it.
    type Spec: Fields;
    /// What is. Only the area that owns the kind writes it.
    type Status: Fields;
}

/// The fields of an object that this version does not know.
pub trait Fields {
    /// They were written by a newer version, are kept, and never change a decision.
    fn unknown(&self) -> &OpaqueFields;
}

/// An object. In JSON its kind stands in `kind`, which [`AnyObject`] writes and reads.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(bound(
    serialize = "K::Spec: Serialize, K::Status: Serialize",
    deserialize = "K::Spec: Deserialize<'de>, K::Status: Deserialize<'de>"
))]
pub struct Object<K: Stored> {
    /// Its name, unique in its kind.
    pub name: Name,
    /// Its identifier, which never changes.
    pub uid: Uid<K>,
    /// Rises with every change.
    pub revision: Revision,
    /// Rises with every change of `spec`.
    pub generation: Number,
    /// What it belongs to. It ends with it.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub parent: Option<Target>,
    /// What alone may change it, if not everybody.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub managed_by: Option<Target>,
    /// What is wanted.
    pub spec: K::Spec,
    /// What is.
    pub status: K::Status,
    /// The thing in the real world.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub binding: Option<Binding>,
    /// The order that deletes it.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub deleting: Option<OrderId>,
    /// Who needs it.
    pub holds: List<Hold>,
    /// Fields of a newer version, kept when it is written back.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

impl<K: Stored> Object<K> {
    /// Kind and identifier.
    #[must_use]
    pub fn target(&self) -> Target {
        self.uid.into()
    }

    /// Whether this version knows every field of the head, of `spec` and of `status`. A request with another one is
    /// `invalid`; stored data may have some.
    #[must_use]
    pub fn is_understood(&self) -> bool {
        let fields = [&self.unknown, self.spec.unknown(), self.status.unknown()];
        fields.iter().all(|fields| fields.is_empty())
    }
}

macro_rules! any_object {
    ($($(#[$doc:meta])* $kind:ident,)+) => {
        /// An object of any kind that has a form. The list grows with the slices.
        #[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
        #[serde(tag = "kind")]
        pub enum AnyObject {
            $($(#[$doc])* $kind(Box<Object<$kind>>),)+
        }

        impl AnyObject {
            /// The kinds that have a form.
            pub const KINDS: &[KindName] = &[$(<$kind as Kind>::NAME,)+];

            /// Kind and identifier.
            #[must_use]
            pub fn target(&self) -> Target {
                match self {
                    $(Self::$kind(object) => object.target(),)+
                }
            }

            /// What it belongs to.
            #[must_use]
            pub fn parent(&self) -> Option<Target> {
                match self {
                    $(Self::$kind(object) => object.parent,)+
                }
            }

            /// Its revision.
            #[must_use]
            pub fn revision(&self) -> Revision {
                match self {
                    $(Self::$kind(object) => object.revision,)+
                }
            }

            /// Whether this version knows all its fields, see [`Object::is_understood`].
            #[must_use]
            pub fn is_understood(&self) -> bool {
                match self {
                    $(Self::$kind(object) => object.is_understood(),)+
                }
            }
        }

        $(
            impl From<Object<$kind>> for AnyObject {
                fn from(object: Object<$kind>) -> Self {
                    Self::$kind(Box::new(object))
                }
            }
        )+
    };
}

any_object! {
    /// A server.
    Node,
    /// An application.
    Application,
    /// One running form of an application.
    Instance,
}

#[cfg(test)]
pub(crate) mod tests;
