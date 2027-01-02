//! What a digest was made for. A signature is always made over such a digest, so one made for one purpose never
//! fits another (FMT-2).

use serde::Serialize;
use sha2::{Digest as _, Sha384};

use crate::canonical;
use crate::digest::Digest;
use crate::error::Malformed;

macro_rules! purposes {
    ($($(#[$doc:meta])* $name:ident = $text:literal,)+) => {
        /// The purposes of `formats.md` 2.
        #[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
        pub enum Purpose {
            $($(#[$doc])* $name,)+
        }

        impl Purpose {
            /// Every purpose, in the order of the declaration.
            pub const ALL: &[Self] = &[$(Self::$name,)+];

            /// The name inside the digest.
            #[must_use]
            pub fn as_str(self) -> &'static str {
                match self {
                    $(Self::$name => $text,)+
                }
            }
        }
    };
}

purposes! {
    /// The head of a ledger entry.
    LedgerEntry = "ledger-entry",
    /// The body of a ledger entry.
    LedgerBody = "ledger-body",
    /// A once-proof.
    OnceProof = "once-proof",
    /// The operation a once-proof permits.
    OnceContent = "once-content",
    /// One touch for a ledger entry and a once-proof.
    Joint = "joint",
    /// The approval of orders.
    Approval = "approval",
    /// A plan.
    Plan = "plan",
    /// What a node is told to do.
    NodeOrder = "node-order",
    /// What a node did.
    Receipt = "receipt",
    /// The head of an audit log.
    LogHead = "log-head",
    /// An entry of the desired state a node holds.
    HeldEntry = "held-entry",
    /// The link key and the seal key of a node.
    ServerKeys = "server-keys",
    /// The vote of a controller for a leader.
    LeaderGrant = "leader-grant",
    /// Who votes.
    VoterRoster = "voter-roster",
    /// The record of a lease.
    Lease = "lease",
    /// The answer whether instances may start.
    MayStart = "may-start",
    /// The renewal of leases.
    Renew = "renew",
    /// What a node says about its run rights.
    RightsReport = "rights-report",
    /// The key of a repository.
    KeyFile = "key-file",
    /// The secrets beside a backup point.
    SecretsFile = "secrets-file",
    /// The manifest of an emergency package.
    StartPackage = "start-package",
    /// The label beside an emergency package.
    StartLabel = "start-label",
    /// The proof beside a snapshot of the secrets store.
    UnsealProof = "unseal-proof",
    /// A package.
    Package = "package",
    /// A public key; gives its identifier.
    Key = "key",
}

/// `D(purpose, object)`: SHA-384 over `opstend:` + purpose + `:v1`, one zero byte and the canonical JSON.
pub fn digest<T: Serialize + ?Sized>(purpose: Purpose, object: &T) -> Result<Digest, Malformed> {
    with_name(purpose.as_str(), object)
}

pub(crate) fn with_name<T: Serialize + ?Sized>(
    purpose: &str,
    object: &T,
) -> Result<Digest, Malformed> {
    let bytes = format!("opstend:{purpose}:v1\0{}", canonical::to_text(object)?);
    Ok(Digest::sha384(Sha384::digest(bytes).into()))
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use super::{Purpose, digest};

    #[test]
    fn each_purpose_gives_another_digest_of_the_same_object() {
        let digests: BTreeSet<_> = Purpose::ALL
            .iter()
            .map(|purpose| digest(*purpose, "same").unwrap())
            .collect();
        assert_eq!(digests.len(), Purpose::ALL.len());
    }
}
