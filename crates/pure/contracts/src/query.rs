//! How the store is asked for many objects, and what it tells while they change.

use serde::{Deserialize, Serialize};

use crate::bounded::{Map, Short};
use crate::error::Malformed;
use crate::id::NodeId;
use crate::instance::InstanceState;
use crate::mark::Mark;
use crate::number::{Position, Revision};
use crate::object_kind::{KindName, Target};
use crate::wire::opt;
use crate::word::Name;

/// Which objects. Everything that is given must fit.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Filter {
    /// What they belong to.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub parent: Option<Target>,
    /// Labels they have.
    pub labels: Map<Name, Short>,
    /// A text in their name.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub text: Option<Short>,
}

/// How many entries a page has: 1 to 500.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "u16", into = "u16")]
pub struct PageLimit(u16);

impl TryFrom<u16> for PageLimit {
    type Error = Malformed;

    fn try_from(limit: u16) -> Result<Self, Malformed> {
        if (1..=500).contains(&limit) {
            Ok(Self(limit))
        } else {
            Err(Malformed::Form {
                what: "limit from 1 to 500",
            })
        }
    }
}

impl From<PageLimit> for u16 {
    fn from(limit: PageLimit) -> Self {
        limit.0
    }
}

/// Which part of a long list.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Page {
    /// How many entries.
    pub limit: PageLimit,
    /// Where the page before ended. Missing for the first one.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub cursor: Option<Short>,
}

/// An object changed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    /// The place in the order of all changes.
    pub position: Position,
    /// Which object.
    pub target: Target,
    /// Its revision afterwards.
    pub revision: Revision,
    /// It is not there any more.
    pub gone: bool,
}

/// Something that exists on a node, ours or not.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Found {
    /// Where.
    pub node: NodeId,
    /// Its name there.
    pub native_id: Short,
    /// As which kind it would be assigned.
    pub object_kind: KindName,
    /// The mark at it. Missing if it has none.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub mark: Option<Mark>,
    /// How it runs.
    pub state: InstanceState,
}

#[cfg(test)]
mod tests {
    use super::{Filter, Found, Page};
    use crate::wire::tests::{comes_back, refuses};

    const ID: &str = "0a0a0a0a-0000-4000-8000-000000000001";

    #[test]
    fn a_page_has_1_to_500_entries() {
        comes_back::<Page>(r#"{"limit":1}"#);
        comes_back::<Page>(r#"{"limit":500,"cursor":"abc"}"#);
        refuses::<Page>(r#"{"limit":0}"#);
        refuses::<Page>(r#"{"limit":501}"#);
        refuses::<Page>("{}");
    }

    #[test]
    fn an_unknown_filter_is_refused_and_not_ignored() {
        comes_back::<Filter>(r#"{"labels":{"room":"cellar"},"text":"web"}"#);
        refuses::<Filter>(r#"{"labels":{},"label":"room"}"#);
    }

    #[test]
    fn something_found_may_have_no_mark() {
        comes_back::<Found>(&format!(
            r#"{{"node":"{ID}","native_id":"101","object_kind":"Instance","state":{{"phase":"running","units":[]}}}}"#
        ));
    }
}
