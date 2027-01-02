//! What an order will do, before it does it. A person approves the digest of a plan.

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::canonical;
use crate::change::Changes;
use crate::digest::Digest;
use crate::effect::{Effect, Risk, WayBack};
use crate::error::Malformed;
use crate::id::{FleetId, NodeId, Uuid};
use crate::ledger::EntryType;
use crate::number::Revision;
use crate::object_kind::Target;
use crate::opaque::OpaqueFields;
use crate::operation::Claim;
use crate::problem::Params;
use crate::purpose::{self, Purpose};
use crate::signed::{Format, FormatOf};
use crate::sorted::{SortKey, Sorted};
use crate::step::{BackStep, Step};
use crate::time::{Seconds, Time};
use crate::wire::opt;
use crate::word::{TextId, Word};

/// The plan was made for this revision of an object.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Premise {
    /// Which object.
    pub target: Target,
    /// The revision.
    pub revision: Revision,
}

impl SortKey for Premise {
    type Key = (&'static str, Uuid);

    fn sort_key(&self) -> Self::Key {
        (self.target.kind.as_str(), self.target.uid)
    }
}

/// An effect stands in a plan by its canonical form. One that has none gives a plan without a digest.
impl SortKey for Effect {
    type Key = Result<String, Malformed>;

    fn sort_key(&self) -> Self::Key {
        canonical::to_text(self)
    }
}

/// Whether other orders may hold the same lock.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LockMode {
    /// Nobody else.
    Alone,
    /// Others that share it too.
    Shared,
}

/// What no other order may touch meanwhile.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Lock {
    /// Which object.
    pub target: Target,
    /// How.
    pub mode: LockMode,
}

impl SortKey for Lock {
    type Key = (&'static str, Uuid);

    fn sort_key(&self) -> Self::Key {
        (self.target.kind.as_str(), self.target.uid)
    }
}

/// A ledger entry that a person has to sign for this plan.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerDraft {
    /// Its type.
    pub entry_type: EntryType,
    /// What it is about. Missing if it concerns the whole fleet.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub subject: Option<Target>,
    /// What it says to programs.
    pub content: OpaqueFields,
    /// When it ends by itself.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub until: Option<Time>,
    /// What it says to the person. It is under the signature too.
    pub says: TextId,
}

/// An operation that a node does only with a once-proof.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OnceNeed {
    /// The node.
    pub node: NodeId,
    /// The step.
    pub step: Word,
    /// The digest of its operation.
    pub content: Digest,
}

/// A sentence for people.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Line {
    /// Which text.
    pub text_id: TextId,
    /// The values of its placeholders.
    pub params: Params,
}

/// The five sentences of every preview.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Lines {
    /// What stands still, and how long.
    pub interruption: Line,
    /// What happens to data.
    pub data: Line,
    /// What can be reached afterwards.
    pub openings: Line,
    /// How to get back.
    pub way_back: Line,
    /// What it costs.
    pub cost: Line,
}

/// Everything an order will do.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    /// The steps, in the order of the flow.
    pub steps: List<Step>,
    /// The way back.
    pub back: List<BackStep>,
    /// What must still be as it was.
    pub premises: Sorted<Premise>,
    /// What changes in the world. Every effect of a forward step stands here too, for a person sees only these;
    /// [`digest`](Self::digest) refuses a plan that hides one.
    pub effects: Sorted<Effect>,
    /// What no other order may touch.
    pub locks: Sorted<Lock>,
    /// What is promised to it.
    pub claims: List<Claim>,
    /// The ledger entries it needs.
    pub ledger: List<LedgerDraft>,
    /// The once-proofs it needs.
    pub once: List<OnceNeed>,
    /// What people read.
    pub lines: Lines,
    /// How long it will take.
    pub duration_s: Seconds,
    /// What undoing gives back.
    pub way_back: WayBack,
    /// It only takes something away from others. The kernel never believes it: it computes the true subset itself.
    pub tightens: bool,
}

/// What the digest of a plan covers (`formats.md` 6).
#[derive(Serialize)]
struct Covered<'a> {
    format: FormatOf<Self>,
    fleet: FleetId,
    changes: &'a Changes,
    steps: &'a List<Step>,
    back: &'a List<BackStep>,
    premises: &'a Sorted<Premise>,
    effects: &'a Sorted<Effect>,
    risk: Risk,
    way_back: WayBack,
    ledger: &'a List<LedgerDraft>,
    once: &'a List<OnceNeed>,
}

impl Format for Covered<'_> {
    const FORMAT: &'static str = "plan/v1";
    const PURPOSE: Purpose = Purpose::Plan;
}

impl Plan {
    /// The highest risk of all its effects, also of those that only a step names.
    #[must_use]
    pub fn risk(&self) -> Risk {
        let back = self.back.iter().map(|back| &back.step);
        let steps = self.steps.iter().chain(back);
        let effects = steps.flat_map(|step| step.effects.iter());
        effects
            .chain(self.effects.as_slice())
            .map(Effect::risk)
            .max()
            .unwrap_or(Risk::Light)
    }

    /// The first effect of a forward step that the plan does not show.
    #[must_use]
    pub fn hidden_effect(&self) -> Option<&Effect> {
        let shown = self.effects.as_slice();
        let mut effects = self.steps.iter().flat_map(|step| step.effects.iter());
        effects.find(|effect| !shown.contains(effect))
    }

    /// What a person approves: everything that will be done, and nothing that may change without a new question.
    /// An area may raise the risk with `at_least`, never lower it.
    pub fn digest(
        &self,
        fleet: FleetId,
        changes: &Changes,
        at_least: Risk,
    ) -> Result<Digest, Malformed> {
        if self.hidden_effect().is_some() {
            return Err(Malformed::Form {
                what: "plan that shows the effects of its steps",
            });
        }
        // Named one by one, so a new field cannot be forgotten here.
        let Self {
            steps,
            back,
            premises,
            effects,
            locks: _,
            claims: _,
            ledger,
            once,
            lines: _,
            duration_s: _,
            way_back,
            tightens: _,
        } = self;
        let covered = Covered {
            format: FormatOf::default(),
            fleet,
            changes,
            steps,
            back,
            premises,
            effects,
            risk: self.risk().max(at_least),
            way_back: *way_back,
            ledger,
            once,
        };
        purpose::digest(Covered::PURPOSE, &covered)
    }
}

#[cfg(test)]
pub(crate) mod tests;
