//! Who does something, and from where it came.

use serde::{Deserialize, Serialize};

use crate::bounded::Short;
use crate::id::{Uid, Uuid};
use crate::object_kind::{Person, Rule, Run};
use crate::wire::{empty, opt, value};
use crate::word::Name;

/// Who it is.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum ActorKind {
    /// A person.
    #[serde(with = "value")]
    Person(Uid<Person>),
    /// A program with its own access.
    #[serde(with = "value")]
    Program(Name),
    /// Zorec, in this run.
    #[serde(with = "value")]
    Zorec(Uid<Run>),
    /// A rule.
    #[serde(with = "value")]
    Rule(Uid<Rule>),
    /// OpsTend itself.
    #[serde(with = "empty")]
    System,
}

/// Who does something.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Actor {
    /// Who it is.
    pub who: ActorKind,
    /// The session, if there is one.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub session: Option<Uuid>,
    /// The language of answers, as in `Accept-Language`.
    pub language: Short,
}

/// From where an order came.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Origin {
    /// A person wanted it.
    Person,
    /// A rule.
    Rule,
    /// A program.
    Program,
    /// Zorec.
    Zorec,
    /// It only takes something away.
    Tighten,
}
