//! An entry of the signed ledger (`formats.md` 4). What its content means stands in the area of its type.

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::blob::Blob;
use crate::bounded::List;
use crate::digest::{Digest, KeyId};
use crate::error::Malformed;
use crate::history::History;
use crate::id::{FleetId, NodeId};
use crate::number::Number;
use crate::object_kind::Target;
use crate::opaque::OpaqueFields;
use crate::purpose::{self, Purpose};
use crate::signed::{Format, FormatOf, Signature};
use crate::time::Time;
use crate::wire::opt;

/// What an entry is about.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EntryType {
    /// Keys of people, the paper code, a new history.
    Key,
    /// A node with its key, site and role.
    Node,
    /// A place with its ranges and names.
    Site,
    /// Somebody the fleet believes.
    Publisher,
    /// An account of a person on nodes.
    Account,
    /// A device of a person, or one given to an application.
    Device,
    /// A hole in an envelope.
    Opening,
    /// Rights of a package beyond the small ones.
    Package,
    /// An attack rehearsal.
    Test,
    /// The end of an entry, or data to delete. It is final.
    Close,
}

/// The signed part. Every node holds it of every entry, so each can check the whole chain.
///
/// An unknown field stays in, so that the digest fits. Who reads the entry shows it as "not understood" and treats
/// what it concerns as closed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntryHead {
    /// `ledger/v1`.
    pub format: FormatOf<Self>,
    /// The fleet.
    pub fleet: FleetId,
    /// The history. In the entry that begins one, the digest is missing.
    pub history: History,
    /// Its number, without gaps.
    pub no: Number,
    /// The digest of the entry before; missing in the first.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub previous: Option<Digest>,
    /// What it is about.
    pub entry_type: EntryType,
    /// The digest of its body.
    pub body: Digest,
    /// When it ends by itself.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub until: Option<Time>,
    /// The plan that this signature approves at the same time.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub plan: Option<Digest>,
    /// Fields this version does not know.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

impl Format for EntryHead {
    const FORMAT: &'static str = "ledger/v1";
    const PURPOSE: Purpose = Purpose::LedgerEntry;
}

/// The part that only those get whom it concerns.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntryBody {
    /// Random, so that nobody guesses a hidden body from its digest.
    pub salt: Blob<16, 16>,
    /// What it concerns; missing if it is the whole fleet.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub subject: Option<Target>,
    /// The fields of its type.
    pub content: OpaqueFields,
    /// Fields this version does not know.
    #[serde(flatten)]
    pub unknown: OpaqueFields,
}

impl EntryBody {
    /// Reads the content as the type that belongs to its entry. Refused is whatever that type refuses in text, so a
    /// type with `deny_unknown_fields` reads only what this version understands whole.
    pub fn content_as<T: DeserializeOwned>(&self) -> Result<T, Malformed> {
        self.content.read()
    }
}

/// An entry as it is stored and sent.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerEntry {
    /// The signed part.
    pub signed: EntryHead,
    /// Missing for a node that it does not concern.
    #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
    pub body: Option<EntryBody>,
    /// May be empty: a signature hangs on the last entry of what a person confirms.
    pub signatures: List<Signature>,
}

impl LedgerEntry {
    /// The digest of the entry, which the next one names.
    pub fn digest(&self) -> Result<Digest, Malformed> {
        purpose::digest(Purpose::LedgerEntry, &self.signed)
    }

    /// Whether this version knows every field around the content. What is not understood permits nothing.
    #[must_use]
    pub fn is_understood(&self) -> bool {
        let body = self.body.as_ref();
        self.signed.unknown.is_empty() && body.is_none_or(|body| body.unknown.is_empty())
    }

    /// Whether the body is the one that was signed. An entry without a body has nothing to compare.
    pub fn body_fits(&self) -> Result<bool, Malformed> {
        let Some(body) = &self.body else {
            return Ok(true);
        };
        Ok(purpose::digest(Purpose::LedgerBody, body)? == self.signed.body)
    }
}

/// How the types here ask the checked ledger. Only `LedgerState` of the crate `ledger` implements it, and only
/// `Ledger::verify` makes one, so every entry it returns is signed as its type demands.
pub trait LedgerView {
    /// The key of a node whose entry is in force. A node that was closed has none.
    fn node_key(&self, node: NodeId) -> Option<KeyId>;

    /// The entry with this number.
    fn entry(&self, no: Number) -> Option<&LedgerEntry>;

    /// Whether another entry ended this one. Also true for a number that does not exist.
    fn is_closed(&self, no: Number) -> bool;

    /// Whether this `close` ended the newest entry of a node and says `dead: true`. Without that word it is an orderly
    /// leave. It is also false once a later entry let the node in again.
    fn declares_dead(&self, no: Number) -> bool;
}
