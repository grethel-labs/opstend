//! The worked examples of `formats.md` 11, computed by another implementation (`contracts/formats/v1/examples.py`).

use std::collections::BTreeMap;
use std::fmt::Debug;

use serde::{Deserialize, Serialize};

use crate::approval::{OnceProof, OrderList};
use crate::blob::Blob;
use crate::canonical::{Value, to_text};
use crate::digest::Digest;
use crate::failure::Refused;
use crate::ledger::{EntryBody, EntryHead, LedgerEntry};
use crate::purpose::{Purpose, with_name};
use crate::receipt::{Receipt, StepResult};
use crate::signed::{Format, Signature, Signed};

#[derive(Deserialize)]
struct Canonical {
    input: String,
    canonical: String,
    digest_as_example: Digest,
}

#[derive(Deserialize)]
struct Examples {
    canonical: Vec<Canonical>,
    canonical_refused: Vec<String>,
}

fn examples<T: for<'de> Deserialize<'de>>() -> T {
    serde_json::from_str(include_str!(
        "../../../../contracts/formats/v1/examples.json"
    ))
    .unwrap()
}

#[test]
fn canonical_forms_and_their_digests_are_the_same_in_both_implementations() {
    for example in examples::<Examples>().canonical {
        let value: Value = serde_json::from_str(&example.input).unwrap();
        assert_eq!(to_text(&value).unwrap(), example.canonical);
        let digest = with_name("example", &value).unwrap();
        assert_eq!(digest, example.digest_as_example);
    }
}

#[test]
fn what_canonical_json_forbids_is_refused() {
    let refused = examples::<Examples>().canonical_refused;
    assert!(!refused.is_empty());
    for text in refused {
        assert!(serde_json::from_str::<Value>(&text).is_err(), "{text}");
    }
}

/// A signed thing as it stands in the examples, with its digest beside it.
#[derive(Deserialize)]
struct Example<T> {
    signed: T,
    digest: Digest,
    #[serde(default)]
    signatures: Vec<Signature>,
}

impl<T: Format + Serialize> Example<T> {
    /// Recomputes the digest and returns the object.
    fn checked(self) -> Signed<T> {
        let signed = Signed {
            signed: self.signed,
            signatures: self.signatures.try_into().unwrap(),
        };
        assert_eq!(signed.digest().unwrap(), self.digest, "{}", T::FORMAT);
        signed
    }
}

/// The example under `name`.
pub(crate) fn example<T: for<'de> Deserialize<'de>>(name: &str) -> T {
    let all: BTreeMap<String, Value> = examples();
    serde_json::from_str(&to_text(&all[name]).unwrap()).unwrap()
}

#[derive(Deserialize)]
struct Entry {
    signed: EntryHead,
    body: EntryBody,
    digest: Digest,
    signatures: Vec<Signature>,
}

impl Entry {
    fn checked(self) -> LedgerEntry {
        let entry = LedgerEntry {
            signed: self.signed,
            body: Some(self.body),
            signatures: self.signatures.try_into().unwrap(),
        };
        assert_eq!(entry.digest().unwrap(), self.digest);
        assert!(entry.body_fits().unwrap());
        entry
    }
}

#[derive(Deserialize)]
struct Ledger {
    entries: Vec<Entry>,
    fork: Entry,
}

#[derive(Deserialize)]
struct Touch {
    entry: Entry,
    once_proof: Example<OnceProof>,
    signature: Signature,
    signature_command_line: Signature,
    signed_digest: Digest,
}

#[test]
fn signed_objects_have_the_digest_of_the_other_implementation() {
    example::<Example<OrderList>>("approval").checked();
    example::<Example<OnceProof>>("once_proof").checked();
    example::<Example<OnceProof>>("once_proof_command_line").checked();
    example::<Example<Receipt>>("receipt").checked();
}

/// A receipt outlives an update and its way back, so nothing of it may get lost.
#[test]
fn a_receipt_keeps_a_field_of_a_newer_version_and_the_signature_covers_it() {
    let receipt = example::<Example<Receipt>>("receipt").checked();
    let mut text = serde_json::to_value(&receipt).unwrap();
    text["signed"]["later"] = 1.into();
    let newer: Signed<Receipt> = serde_json::from_value(text.clone()).unwrap();
    assert_eq!(serde_json::to_value(&newer).unwrap(), text);
    assert_ne!(newer.digest(), receipt.digest());

    let failed = serde_json::json!({"kind": "failed", "value": {"kind": "gone", "text_id": "image.gone",
        "params": {}, "undone": [], "next": [], "later": 1}});
    text["signed"]["result"] = failed;
    let failed: Signed<Receipt> = serde_json::from_value(text.clone()).unwrap();
    assert!(matches!(failed.signed.result, StepResult::Failed(_)));
    assert_eq!(serde_json::to_value(&failed).unwrap(), text);
}

#[test]
fn each_ledger_entry_names_the_one_before() {
    let ledger: Ledger = example("ledger");
    let mut previous = None;
    for entry in ledger.entries {
        let entry = entry.checked();
        assert_eq!(entry.signed.previous, previous);
        previous = Some(entry.digest().unwrap());
    }
    ledger.fork.checked();
}

#[test]
fn a_changed_or_unknown_field_of_an_entry_changes_its_digest() {
    let ledger: Ledger = example("ledger");
    for entry in ledger.entries {
        let entry = entry.checked();
        let mut text = serde_json::to_value(&entry).unwrap();
        text["signed"]["later"] = 1.into();
        text["body"]["later"] = 1.into();
        let changed: LedgerEntry = serde_json::from_value(text).unwrap();
        assert_ne!(changed.digest(), entry.digest());
        assert_eq!(changed.body_fits(), Ok(false));
    }
}

fn refused(result: Result<Digest, Refused>) {
    assert_eq!(result, Err(Refused::signature()));
}

#[test]
fn one_touch_fits_only_the_entry_and_the_once_proof_it_names() {
    let touch: Touch = example("joint");
    let entry = touch.entry.checked().digest().unwrap();
    let once = touch.once_proof.checked().digest().unwrap();
    let other_once = example::<Example<OnceProof>>("once_proof").digest;
    for signature in [touch.signature, touch.signature_command_line] {
        let over = |purpose, digest| signature.made_over(purpose, digest);
        assert_eq!(over(Purpose::LedgerEntry, &entry), Ok(touch.signed_digest));
        assert_eq!(over(Purpose::OnceProof, &once), Ok(touch.signed_digest));

        refused(over(Purpose::OnceProof, &other_once));
        refused(over(Purpose::LedgerEntry, &once));
        refused(over(Purpose::OnceProof, &entry));
        for purpose in Purpose::ALL {
            if !matches!(purpose, Purpose::LedgerEntry | Purpose::OnceProof) {
                refused(over(*purpose, &once));
                refused(over(*purpose, &entry));
            }
        }

        // Changed or removed, the signature was made over something else, which the verifier then sees.
        let mut changed = signature.clone();
        changed.joint.as_mut().unwrap().once = other_once;
        let made = changed.made_over(Purpose::OnceProof, &other_once);
        assert_ne!(made.unwrap(), touch.signed_digest);
        changed.joint = None;
        let made = changed.made_over(Purpose::OnceProof, &once);
        assert_ne!(made.unwrap(), touch.signed_digest);
    }
}

#[test]
fn a_signature_has_exactly_the_parts_of_its_method() {
    let touch: Touch = example("joint");
    let digest = touch.signed_digest;
    let (passkey, bare) = (touch.signature, touch.signature_command_line);
    let refuse = |change: fn(&mut Signature), signature: &Signature| {
        let mut signature = signature.clone();
        signature.joint = None;
        assert!(signature.made_over(Purpose::Approval, &digest).is_ok());
        change(&mut signature);
        refused(signature.made_over(Purpose::Approval, &digest));
    };
    refuse(|s| s.authenticator_data = None, &passkey);
    refuse(|s| s.client_data_json = None, &passkey);
    refuse(|s| s.alg = crate::signed::Alg::MlDsa65, &passkey);
    refuse(|s| s.method = crate::signed::Method::Node, &passkey);
    refuse(|s| s.alg = crate::signed::Alg::EdDsa, &bare);
    refuse(
        |s| s.client_data_json = Some(Blob::try_from(vec![0]).unwrap()),
        &bare,
    );
}

fn refuses_unknown<T: Serialize + for<'de> Deserialize<'de> + Debug>(value: &T) {
    let mut text = serde_json::to_value(value).unwrap();
    text["later"] = 1.into();
    assert!(serde_json::from_value::<T>(text).is_err());
}

#[test]
fn what_a_person_signs_has_no_unknown_field_and_no_other_format() {
    let approval = example::<Example<OrderList>>("approval").checked().signed;
    refuses_unknown(&approval);
    refuses_unknown(&approval.orders.as_slice()[0]);
    let once = example::<Example<OnceProof>>("once_proof").checked().signed;
    refuses_unknown(&once);
    refuses_unknown(&once.grants.as_slice()[0]);

    let mut text = serde_json::to_value(&approval).unwrap();
    text["format"] = "approval/v2".into();
    assert!(serde_json::from_value::<OrderList>(text).is_err());
}

#[test]
fn a_confirmation_comes_back_as_it_was() {
    use crate::approval::{Confirm, Proof};
    use crate::wire::tests::comes_back;

    let once = example::<Example<OnceProof>>("once_proof").checked();
    let confirm = |proof| Confirm {
        plan_digest: once.digest().unwrap(),
        proof,
    };
    let entries = || {
        let entry = example::<Ledger>("ledger").fork.checked();
        vec![entry].try_into().unwrap()
    };
    for proof in [
        None,
        Some(Proof::Once(once.clone())),
        Some(Proof::Ledger(entries())),
        Some(Proof::Both {
            entries: entries(),
            once: once.clone(),
        }),
    ] {
        let text = serde_json::to_string(&confirm(proof.clone())).unwrap();
        assert_eq!(comes_back::<Confirm>(&text), confirm(proof));
    }
}
