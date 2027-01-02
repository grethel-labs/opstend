//! What a step does: one closed list for the kernel and the nodes. Each variant has its whole input, so a step that
//! lacks a field does not compile. Later slices add variants.

use serde::{Deserialize, Serialize};

use crate::bounded::List;
use crate::digest::Digest;
use crate::error::Malformed;
use crate::history::Epoch;
use crate::id::{InstanceId, NodeId};
use crate::instance::{Check, ImageRef, InstanceDefinition};
use crate::mark::Mark;
use crate::number::Bytes;
use crate::object_kind::Target;
use crate::purpose::{self, Purpose};
use crate::time::{Seconds, Time};
use crate::wire::opt;
use crate::word::Name;

/// Something a node has only once and that is promised to one owner.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Claim {
    /// Memory.
    Memory {
        /// Where.
        node: NodeId,
        /// For whom.
        owner: Target,
        /// How much.
        ram_bytes: Bytes,
        /// Memory of a graphics card.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        gpu: Option<GpuClaim>,
        /// Until when. Missing until it is released.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        until: Option<Time>,
    },
    /// A range of user numbers.
    IdRange {
        /// Where.
        node: NodeId,
        /// For whom.
        owner: Target,
        /// How many.
        size: u32,
    },
}

/// Memory of a graphics card.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GpuClaim {
    /// Which card.
    pub card: Name,
    /// How much.
    pub memory_bytes: Bytes,
}

/// Why the run right may be given to somebody.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GrantOn {
    /// Nobody holds it.
    NoHolder,
    /// An earlier step of this order proved that the holder stopped.
    Stop,
    /// The same holder runs as a branch and says so.
    Branch,
}

/// One operation with its input. In JSON its name stands in `kind`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", deny_unknown_fields)]
pub enum Operation {
    /// Promises memory or user numbers.
    #[serde(rename = "claim_memory")]
    ClaimMemory {
        /// What is promised.
        claim: Claim,
    },
    /// Gives a promise back.
    #[serde(rename = "release_claim")]
    ReleaseClaim {
        /// What was promised.
        claim: Claim,
    },
    /// Gives the run right with the next epoch.
    #[serde(rename = "grant_run_right")]
    GrantRunRight {
        /// Whose run right.
        subject: Target,
        /// The epoch as it is now; missing if there was none yet.
        #[serde(default, with = "opt", skip_serializing_if = "Option::is_none")]
        expected_epoch: Option<Epoch>,
        /// Who gets it.
        holder: NodeId,
        /// Why it is free.
        evidence: GrantOn,
    },
    /// Takes the run right back. Nobody holds it then.
    #[serde(rename = "release_run_right")]
    ReleaseRunRight {
        /// Whose run right.
        subject: Target,
        /// The epoch as it is now.
        expected_epoch: Epoch,
    },
    /// Brings images to a node.
    #[serde(rename = "image.fetch")]
    ImageFetch {
        /// Which ones.
        images: List<ImageRef>,
    },
    /// Creates an instance without starting it.
    #[serde(rename = "instance.prepare")]
    InstancePrepare {
        /// What to create.
        definition: Box<InstanceDefinition>,
        /// What marks it as ours.
        mark: Mark,
    },
    /// Starts an instance.
    #[serde(rename = "instance.start")]
    InstanceStart {
        /// The instance.
        instance: InstanceId,
        /// The epoch it runs in.
        epoch: Epoch,
        /// Without a way out and without scheduled work.
        quiet: bool,
    },
    /// Checks from inside whether an instance works.
    #[serde(rename = "check.inside")]
    CheckInside {
        /// The instance.
        instance: InstanceId,
        /// All of them must pass.
        checks: List<Check>,
        /// How long it may take until they do.
        until_passed_s: Seconds,
    },
    /// Ends the epoch, then stops an instance.
    #[serde(rename = "instance.stop")]
    InstanceStop {
        /// The instance.
        instance: InstanceId,
        /// The epoch that ends.
        epoch: Epoch,
        /// How long it may take before it is killed.
        grace_s: Seconds,
    },
    /// Asks for the signed end of an epoch, also if the instance never started.
    #[serde(rename = "instance.stop_proof")]
    InstanceStopProof {
        /// The instance.
        instance: InstanceId,
        /// The epoch that must have ended.
        epoch: Epoch,
    },
    /// Removes an instance that has this mark.
    #[serde(rename = "instance.remove")]
    InstanceRemove {
        /// The instance.
        instance: InstanceId,
        /// The mark it must have.
        mark: Mark,
    },
    /// Reads the state of an instance.
    #[serde(rename = "instance.inspect")]
    InstanceInspect {
        /// The instance.
        instance: InstanceId,
    },
}

/// Who carries out an operation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunsOn {
    /// The kernel, as a store command.
    Kernel,
    /// The agent of a node.
    Node,
}

impl Operation {
    /// The name of each operation this version knows.
    pub const NAMES: [&str; 12] = [
        "claim_memory",
        "release_claim",
        "grant_run_right",
        "release_run_right",
        "image.fetch",
        "instance.prepare",
        "instance.start",
        "check.inside",
        "instance.stop",
        "instance.stop_proof",
        "instance.remove",
        "instance.inspect",
    ];

    /// Who carries it out.
    #[must_use]
    pub fn runs_on(&self) -> RunsOn {
        match self {
            Self::ClaimMemory { .. }
            | Self::ReleaseClaim { .. }
            | Self::GrantRunRight { .. }
            | Self::ReleaseRunRight { .. } => RunsOn::Kernel,
            Self::ImageFetch { .. }
            | Self::InstancePrepare { .. }
            | Self::InstanceStart { .. }
            | Self::CheckInside { .. }
            | Self::InstanceStop { .. }
            | Self::InstanceStopProof { .. }
            | Self::InstanceRemove { .. }
            | Self::InstanceInspect { .. } => RunsOn::Node,
        }
    }

    /// The digest of the operation with its whole input. Once-proofs and receipts name it.
    pub fn content(&self) -> Result<Digest, Malformed> {
        purpose::digest(Purpose::OnceContent, self)
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use super::{Operation, RunsOn};
    use crate::wire::tests::{comes_back, refuses};

    const ID: &str = r#""0a0a0a0a-0000-4000-8000-000000000001""#;

    /// The parts that several rows share.
    struct Parts {
        app: String,
        epoch: &'static str,
        mark: String,
        image: String,
        instance: String,
    }

    fn parts() -> Parts {
        let app = format!(r#"{{"kind":"Application","uid":{ID}}}"#);
        Parts {
            epoch: r#"{"history":{"counter":1},"number":4}"#,
            mark: format!(r#"{{"fleet":{ID},"owner":{app},"created_by":{ID}}}"#),
            image: format!(
                r#"{{"repository":"example/web","digest":"sha256:{}"}}"#,
                "0".repeat(64)
            ),
            instance: format!(r#""instance":{ID}"#),
            app,
        }
    }

    fn definition(image: &str) -> String {
        format!(
            concat!(
                r#"{{"instance":{},"application":{},"release":1,"role":{{"kind":"live"}},"id_range":{{"start":1,"size":2}},"#,
                r#""units":[{{"name":"web","image":{},"command":["run"],"environment":{{"A":"b"}},"mounts":[],"after":[],"#,
                r#""memory_low_bytes":1,"memory_max_bytes":2,"tasks_max":3,"read_only":true,"#,
                r#""health":{{"kind":"http","port":80,"path":"/","status":[200]}}}}],"stop_grace_s":30}}"#
            ),
            ID, ID, image
        )
    }

    fn kernel_rows() -> Vec<(&'static str, String)> {
        let Parts { app, epoch, .. } = parts();
        let claim = format!(
            r#""claim":{{"kind":"memory","node":{ID},"owner":{app},"ram_bytes":5,"gpu":{{"card":"gpu0","memory_bytes":1}}}}"#
        );
        let right = format!(r#""subject":{app},"expected_epoch":{epoch}"#);
        vec![
            ("claim_memory", claim.clone()),
            ("release_claim", claim),
            (
                "grant_run_right",
                format!(r#"{right},"holder":{ID},"evidence":"stop""#),
            ),
            ("release_run_right", right),
        ]
    }

    fn node_rows() -> Vec<(&'static str, String)> {
        let Parts {
            epoch,
            mark,
            image,
            instance,
            ..
        } = parts();
        let definition = definition(&image);
        let held = format!(r#"{instance},"epoch":{epoch}"#);
        vec![
            ("image.fetch", format!(r#""images":[{image}]"#)),
            (
                "instance.prepare",
                format!(r#""definition":{definition},"mark":{mark}"#),
            ),
            ("instance.start", format!(r#"{held},"quiet":false"#)),
            (
                "check.inside",
                format!(r#"{instance},"checks":[{{"kind":"tcp","port":80}}],"until_passed_s":60"#),
            ),
            ("instance.stop", format!(r#"{held},"grace_s":30"#)),
            ("instance.stop_proof", held),
            ("instance.remove", format!(r#"{instance},"mark":{mark}"#)),
            ("instance.inspect", instance),
        ]
    }

    fn rows() -> Vec<(&'static str, String, RunsOn)> {
        let kernel = kernel_rows()
            .into_iter()
            .map(|(k, f)| (k, f, RunsOn::Kernel));
        let node = node_rows().into_iter().map(|(k, f)| (k, f, RunsOn::Node));
        kernel.chain(node).collect()
    }

    #[test]
    fn each_operation_has_its_name_and_its_whole_input() {
        for (kind, fields, place) in rows() {
            let text = format!(r#"{{"kind":"{kind}",{fields}}}"#);
            assert_eq!(comes_back::<Operation>(&text).runs_on(), place, "{kind}");
            refuses::<Operation>(&format!(r#"{{"kind":"{kind}",{fields},"later":1}}"#));
            refuses::<Operation>(&format!(r#"{{"kind":"{kind}"}}"#));
        }
    }

    /// The table names the operations of the flows; the two that only give back stand in the way back.
    #[test]
    fn the_list_is_the_one_of_the_specification() {
        let document = include_str!("../../../../docs/architecture/contracts.md");
        let section = document
            .split("## 8. Operations of slice S1")
            .nth(1)
            .unwrap();
        let table = section.split("| Flow of S1").next().unwrap();
        let mut written: BTreeSet<&str> = table
            .lines()
            .filter_map(|line| line.strip_prefix("| `")?.split('`').next())
            .collect();
        written.extend(["release_claim", "release_run_right"]);
        let tested: BTreeSet<&str> = rows().iter().map(|row| row.0).collect();
        assert_eq!(tested, written);
        assert_eq!(tested, BTreeSet::from(Operation::NAMES));
    }

    #[test]
    fn another_input_is_another_content() {
        let contents: BTreeSet<_> = rows()
            .iter()
            .map(|(kind, fields, _)| {
                let text = format!(r#"{{"kind":"{kind}",{fields}}}"#);
                comes_back::<Operation>(&text).content().unwrap()
            })
            .collect();
        assert_eq!(contents.len(), rows().len());
    }
}
