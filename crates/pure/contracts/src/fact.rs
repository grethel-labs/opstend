//! How facts reach pure code: an area lists what it needs, the kernel reads it, and the area plans with the answers.

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::digest::Digest;
use crate::id::{NodeId, Uid, Uuid, VolumeId};
use crate::kinds::node::MemoryFact;
use crate::number::Number;
use crate::object::AnyObject;
use crate::object_kind::{BackupPoint, KindName, Target};
use crate::observation::{Can, Observation, UnknownReason};
use crate::time::Time;
use crate::wire::{empty, opt, value};
use crate::word::{TextId, Word};

/// A question to the store, to a node or to another area.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum FactQuery {
    /// This object.
    #[serde(with = "value")]
    Object(Target),
    /// All objects of a kind that belong to another one.
    ByParent {
        /// The kind.
        object_kind: KindName,
        /// What they belong to.
        parent: Target,
    },
    /// Whether a node can do something.
    Capability {
        /// The node.
        node: NodeId,
        /// What.
        key: Word,
    },
    /// The memory of a node.
    #[serde(with = "value")]
    Memory(NodeId),
    /// Whether an image is on a node.
    Image {
        /// The node.
        node: NodeId,
        /// The image.
        digest: Digest,
    },
    /// How a volume can get to a node.
    VolumeWay {
        /// The volume.
        volume: VolumeId,
        /// The node.
        to: NodeId,
    },
    /// The newest backup of something.
    #[serde(with = "value")]
    NewestPoint(Target),
    /// Whether something can be reached from somewhere.
    Reach {
        /// What.
        target: Target,
        /// From which circle.
        circle: Word,
    },
    /// The ledger entry about something.
    #[serde(with = "value")]
    Ledger(Target),
}

/// How a volume gets to a node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum VolumeWay {
    /// On the same storage, at once.
    #[serde(with = "empty")]
    Clone,
    /// By the storage itself.
    #[serde(with = "empty")]
    Replicate,
    /// File by file.
    #[serde(with = "empty")]
    CopyFiles,
    /// Not at all.
    None {
        /// Why not.
        reason: TextId,
    },
}

/// A backup of something.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PointFact {
    /// Which one.
    pub point: Uid<BackupPoint>,
    /// From when it is.
    pub at: Time,
    /// It was restored once as a test.
    pub verified: bool,
    /// Where it lies.
    pub place: Target,
}

/// The answer to a [`FactQuery`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Fact {
    /// To `object`.
    #[serde(with = "value")]
    Object(AnyObject),
    /// To `by_parent`.
    #[serde(with = "value")]
    Objects(List<AnyObject>),
    /// To `capability`.
    #[serde(with = "value")]
    Can(Can),
    /// To `memory`.
    #[serde(with = "value")]
    Memory(MemoryFact),
    /// To `image`.
    #[serde(with = "value")]
    Present(bool),
    /// To `volume_way`.
    #[serde(with = "value")]
    Way(VolumeWay),
    /// To `newest_point`.
    Point {
        /// Missing if there is no backup.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        newest: Option<PointFact>,
    },
    /// To `reach`.
    #[serde(with = "value")]
    Reach(bool),
    /// To `ledger`.
    Entry {
        /// Its number. Missing if there is none.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        no: Option<Number>,
    },
}

impl Fact {
    /// Whether this is an answer to the question, and about the object that was asked for.
    #[must_use]
    pub fn answers(&self, query: &FactQuery) -> bool {
        match query {
            FactQuery::Object(target) => {
                matches!(self, Self::Object(object) if object.target() == *target)
            }
            FactQuery::ByParent {
                object_kind,
                parent,
            } => {
                let fits = |object: &AnyObject| {
                    object.target().kind == *object_kind && object.parent() == Some(*parent)
                };
                matches!(self, Self::Objects(objects) if objects.iter().all(fits))
            }
            FactQuery::Capability { .. } => matches!(self, Self::Can(_)),
            FactQuery::Memory(_) => matches!(self, Self::Memory(_)),
            FactQuery::Image { .. } => matches!(self, Self::Present(_)),
            FactQuery::VolumeWay { .. } => matches!(self, Self::Way(_)),
            FactQuery::NewestPoint(_) => matches!(self, Self::Point { .. }),
            FactQuery::Reach { .. } => matches!(self, Self::Reach(_)),
            FactQuery::Ledger(_) => matches!(self, Self::Entry { .. }),
        }
    }
}

/// A question with its answer.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Answered {
    /// The question.
    pub query: FactQuery,
    /// The answer.
    pub answer: Observation<Fact>,
}

/// Everything an area sees while it plans. It reads no clock, no store and no network.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct View {
    /// The present time.
    pub at: Time,
    /// The objects the changes are about.
    pub objects: List<AnyObject>,
    /// The answers.
    pub facts: List<Answered>,
    /// Fresh identifiers for what the plan creates.
    pub ids: List<Uuid>,
}

impl View {
    /// The answer to a question, as it stands now. Nobody asked, too old, or an answer to something else: all of that
    /// is unknown, and never a reason to go on.
    #[must_use]
    pub fn fact(&self, query: &FactQuery) -> Observation<Fact> {
        let Some(found) = self.facts.iter().find(|fact| fact.query == *query) else {
            return Observation::Unknown {
                reason: UnknownReason::NotReadYet,
            };
        };
        match found.answer.clone().at_time(self.at) {
            Observation::Known { value, .. } if !value.answers(query) => Observation::Unknown {
                reason: UnknownReason::Unreadable,
            },
            answer @ (Observation::Known { .. } | Observation::Unknown { .. }) => answer,
        }
    }

    /// The object, if the view has it.
    #[must_use]
    pub fn object(&self, target: Target) -> Option<&AnyObject> {
        self.objects.iter().find(|object| object.target() == target)
    }
}

#[cfg(test)]
mod tests;
