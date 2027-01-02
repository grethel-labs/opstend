//! The worked examples of `formats.md` 11 with their keys, and a browser that answers wrongly.

use std::collections::BTreeMap;

use aws_lc_rs::digest::{SHA256, digest as sha};
use aws_lc_rs::rand::SystemRandom;
use aws_lc_rs::rsa::KeySize;
use aws_lc_rs::signature::{
    ECDSA_P256_SHA256_ASN1_SIGNING, EcdsaKeyPair, Ed25519KeyPair, KeyPair, RSA_PKCS1_SHA256,
    RsaKeyPair,
};
use opstend_contracts::blob::Blob;
use opstend_contracts::digest::{Digest, KeyId};
use opstend_contracts::failure::Refused;
use opstend_contracts::purpose::{self, Purpose};
use opstend_contracts::signed::{Alg, Joint, Method, Signature, Verifier};
use serde::Deserialize;

use super::{KeyRing, Public, PublicKey};
use crate::passkey::Flaw;
use crate::signing::{Seed, SigningKey};

const HOST: &str = "sign.example.org";

#[derive(Deserialize)]
struct Examples {
    keys: BTreeMap<String, StoredKey>,
    ledger: Ledger,
    joint: Touch,
    approval: Example,
    once_proof: Example,
    once_proof_command_line: Example,
    node_order: Example,
    receipt: Example,
    start_manifest: Example,
}

fn examples() -> Examples {
    let text = include_str!("../../../../../contracts/formats/v1/examples.json");
    serde_json::from_str(text).unwrap()
}

#[derive(Deserialize)]
struct StoredKey {
    alg: Alg,
    key_id: KeyId,
    method: Method,
    public: Public,
    rp_id: Option<String>,
    seed_hex: Option<String>,
}

impl StoredKey {
    fn read(&self) -> PublicKey {
        let key = match &self.rp_id {
            Some(rp_id) => PublicKey::passkey(self.alg, &self.public, rp_id),
            None => PublicKey::own(self.method, &self.public),
        };
        key.unwrap()
    }
}

fn stored() -> BTreeMap<String, StoredKey> {
    examples().keys
}

fn ring() -> KeyRing {
    KeyRing::new(stored().values().map(StoredKey::read)).unwrap()
}

fn seed(hex: &str) -> Seed {
    let digits = hex.as_bytes().as_chunks::<2>().0.iter();
    let bytes: Vec<u8> = digits
        .map(|two| u8::from_str_radix(std::str::from_utf8(two).unwrap(), 16).unwrap())
        .collect();
    Seed::new(bytes.try_into().unwrap())
}

#[derive(Deserialize)]
struct Example {
    digest: Digest,
    signatures: Vec<Signature>,
}

#[derive(Deserialize)]
struct Ledger {
    entries: Vec<Example>,
    fork: Example,
}

#[derive(Deserialize)]
struct Half {
    digest: Digest,
}

#[derive(Deserialize)]
struct Touch {
    entry: Half,
    once_proof: Half,
    signature: Signature,
    signature_command_line: Signature,
}

fn refused(result: Result<KeyId, Refused>) {
    assert_eq!(result, Err(Refused::signature()));
}

#[test]
fn every_key_of_the_examples_has_its_identifier() {
    for (name, key) in stored() {
        assert_eq!(key.read().id(), key.key_id, "{name}");
    }
}

#[test]
fn every_signature_of_the_examples_is_accepted_and_only_for_its_purpose() {
    let ring = ring();
    let mut all = vec![];
    let examples = examples();
    let ledger = examples.ledger;
    let entries = ledger.entries.into_iter().chain([ledger.fork]);
    all.extend(entries.map(|entry| (Purpose::LedgerEntry, entry)));
    all.extend([
        (Purpose::Approval, examples.approval),
        (Purpose::OnceProof, examples.once_proof),
        (Purpose::OnceProof, examples.once_proof_command_line),
        (Purpose::NodeOrder, examples.node_order),
        (Purpose::Receipt, examples.receipt),
        (Purpose::StartPackage, examples.start_manifest),
    ]);
    let other = purpose::digest(Purpose::Plan, "another object").unwrap();
    let mut seen = vec![];
    for (purpose, example) in all {
        for signature in &example.signatures {
            let by = ring.verify(purpose, &example.digest, signature);
            assert_eq!(by, Ok(signature.signer));
            refused(ring.verify(purpose, &other, signature));
            seen.push(signature.alg);
        }
    }
    for alg in [Alg::Es256, Alg::EdDsa, Alg::Rs256, Alg::MlDsa65] {
        assert!(seen.contains(&alg), "{alg:?}");
    }
}

#[test]
fn one_touch_is_accepted_for_its_two_halves_and_nothing_else() {
    let ring = ring();
    let examples = examples();
    let touch = examples.joint;
    let (entry, once) = (touch.entry.digest, touch.once_proof.digest);
    let other = examples.once_proof.digest;
    for signature in [touch.signature, touch.signature_command_line] {
        let by = Ok(signature.signer);
        assert_eq!(ring.verify(Purpose::LedgerEntry, &entry, &signature), by);
        assert_eq!(ring.verify(Purpose::OnceProof, &once, &signature), by);
        refused(ring.verify(Purpose::OnceProof, &other, &signature));
        refused(ring.verify(Purpose::LedgerEntry, &other, &signature));
        refused(ring.verify(Purpose::Approval, &once, &signature));

        let mut changed = signature.clone();
        changed.joint.as_mut().unwrap().once = other;
        refused(ring.verify(Purpose::OnceProof, &other, &changed));
        changed.joint = None;
        refused(ring.verify(Purpose::OnceProof, &once, &changed));
    }
}

fn own(name: &str) -> (SigningKey, StoredKey) {
    let stored = stored().remove(name).unwrap();
    let seed = seed(stored.seed_hex.as_ref().unwrap());
    (SigningKey::from_seed(stored.method, &seed).unwrap(), stored)
}

#[test]
fn our_own_signature_is_accepted_for_what_was_signed() {
    let (key, stored) = own("command_line");
    assert_eq!((key.id(), key.public()), (stored.key_id, &stored.public));
    let ring = ring();
    let signature = key.sign(Purpose::Approval, "x").unwrap();
    let digest = purpose::digest(Purpose::Approval, "x").unwrap();
    assert!(ring.verify(Purpose::Approval, &digest, &signature).is_ok());
    let digest = purpose::digest(Purpose::Plan, "x").unwrap();
    refused(ring.verify(Purpose::Plan, &digest, &signature));

    let [ledger, once] = [1, 2].map(|byte| Digest::sha384([byte; 48]));
    let signature = key.sign_joint(Joint { ledger, once }).unwrap();
    assert!(
        ring.verify(Purpose::LedgerEntry, &ledger, &signature)
            .is_ok()
    );
    assert!(ring.verify(Purpose::OnceProof, &once, &signature).is_ok());
    refused(ring.verify(Purpose::OnceProof, &ledger, &signature));
}

#[test]
fn no_passkey_is_made_here() {
    assert!(SigningKey::from_seed(Method::Passkey, &Seed::new([1; 32])).is_err());
    let public = &stored()["node"].public;
    assert!(PublicKey::own(Method::Passkey, public).is_err());
}

#[test]
fn the_key_of_a_server_cannot_pass_for_a_command_line() {
    let (node, _) = own("node");
    let digest = purpose::digest(Purpose::OnceProof, "x").unwrap();
    let mut signature = node.sign(Purpose::OnceProof, "x").unwrap();
    let ring = ring();
    assert!(ring.verify(Purpose::OnceProof, &digest, &signature).is_ok());
    for method in [Method::CommandLine, Method::Code] {
        signature.method = method;
        assert_eq!(ring.check(&digest, &signature), Err(Flaw::Kind));
        refused(ring.verify(Purpose::OnceProof, &digest, &signature));
    }
}

#[test]
fn a_key_belongs_to_one_method_only() {
    let public = &stored()["node"].public;
    let keys = [Method::Node, Method::CommandLine].map(|m| PublicKey::own(m, public).unwrap());
    assert!(KeyRing::new(keys).is_err());
}

#[test]
fn a_key_that_is_not_in_the_ring_signs_nothing() {
    let (node, _) = own("node");
    let digest = purpose::digest(Purpose::Receipt, "x").unwrap();
    let signature = node.sign(Purpose::Receipt, "x").unwrap();
    let empty = KeyRing::default();
    assert_eq!(empty.check(&digest, &signature), Err(Flaw::Signer));
    refused(empty.verify(Purpose::Receipt, &digest, &signature));
}

type Sign = Box<dyn Fn(&[u8]) -> Vec<u8>>;

/// A passkey and the browser around it. Every part can be wrong.
struct Browser {
    alg: Alg,
    public: Vec<u8>,
    sign: Sign,
    rp_id: &'static str,
    flags: u8,
    json: fn(&str) -> String,
}

fn honest(challenge: &str) -> String {
    format!(
        r#"{{"type":"webauthn.get","challenge":"{challenge}","origin":"https://{HOST}","crossOrigin":false,"later":[1.5]}}"#
    )
}

fn es256() -> Browser {
    let key = EcdsaKeyPair::generate(&ECDSA_P256_SHA256_ASN1_SIGNING).unwrap();
    let (x, y) = key.public_key().as_ref()[1..].split_at(32);
    let start: &[u8] = b"\xa5\x01\x02\x03\x26\x20\x01\x21\x58\x20";
    Browser {
        alg: Alg::Es256,
        public: [start, x, b"\x22\x58\x20", y].concat(),
        sign: Box::new(move |bytes| {
            let value = key.sign(&SystemRandom::new(), bytes).unwrap();
            value.as_ref().to_vec()
        }),
        rp_id: HOST,
        flags: 5,
        json: honest,
    }
}

fn ed25519() -> Browser {
    let key = Ed25519KeyPair::generate().unwrap();
    let start: &[u8] = b"\xa4\x01\x01\x03\x27\x20\x06\x21\x58\x20";
    Browser {
        alg: Alg::EdDsa,
        public: [start, key.public_key().as_ref()].concat(),
        sign: Box::new(move |bytes| key.sign(bytes).as_ref().to_vec()),
        ..es256()
    }
}

fn rs256() -> Browser {
    let key = RsaKeyPair::generate(KeySize::Rsa2048).unwrap();
    // PKCS #1: both numbers in DER, and the exponent takes the last five bytes.
    let der = key.public_key().as_ref();
    let n = &der[der.len() - 5 - 256..der.len() - 5];
    let start: &[u8] = b"\xa4\x01\x03\x03\x39\x01\x00\x20\x59\x01\x00";
    Browser {
        alg: Alg::Rs256,
        public: [start, n, b"\x21\x43\x01\x00\x01"].concat(),
        sign: Box::new(move |bytes| {
            let mut value = vec![0; key.public_modulus_len()];
            let random = SystemRandom::new();
            key.sign(&RSA_PKCS1_SHA256, &random, bytes, &mut value)
                .unwrap();
            value
        }),
        ..es256()
    }
}

impl Browser {
    fn key(&self) -> PublicKey {
        let public = Public::try_from(self.public.clone()).unwrap();
        PublicKey::passkey(self.alg, &public, HOST).unwrap()
    }

    fn touch(&self, digest: &Digest) -> Signature {
        let challenge = Blob::<48, 48>::try_from(digest.as_bytes().to_vec()).unwrap();
        let client = (self.json)(&challenge.to_string()).into_bytes();
        let party = sha(&SHA256, self.rp_id.as_bytes());
        let data = [party.as_ref(), &[self.flags, 0, 0, 0, 0]].concat();
        let signed = [&data, sha(&SHA256, &client).as_ref()].concat();
        Signature {
            signer: self.key().id(),
            method: Method::Passkey,
            alg: self.alg,
            value: (self.sign)(&signed).try_into().unwrap(),
            authenticator_data: Some(data.try_into().unwrap()),
            client_data_json: Some(client.try_into().unwrap()),
            joint: None,
        }
    }

    fn checked(&self) -> Result<(), Flaw> {
        let digest = purpose::digest(Purpose::LedgerEntry, "x").unwrap();
        self.key().check(&digest, &self.touch(&digest))
    }
}

#[test]
fn every_kind_of_passkey_is_accepted_and_one_changed_bit_is_not() {
    let digest = purpose::digest(Purpose::LedgerEntry, "x").unwrap();
    for browser in [es256(), ed25519(), rs256()] {
        let (key, good) = (browser.key(), browser.touch(&digest));
        assert_eq!(key.check(&digest, &good), Ok(()), "{:?}", browser.alg);

        let flip = |bytes: &[u8]| {
            let mut bytes = bytes.to_vec();
            *bytes.last_mut().unwrap() ^= 1;
            bytes
        };
        let mut bad = good.clone();
        bad.value = flip(good.value.as_bytes()).try_into().unwrap();
        assert_eq!(key.check(&digest, &bad), Err(Flaw::Value));
        // The last byte belongs to the counter, which no other step looks at.
        let data = good.authenticator_data.as_ref().unwrap();
        let mut bad = good.clone();
        bad.authenticator_data = Some(flip(data.as_bytes()).try_into().unwrap());
        assert_eq!(key.check(&digest, &bad), Err(Flaw::Value));
        // A name that is ignored is signed too.
        let text = String::from_utf8(good.client_data_json.as_ref().unwrap().as_bytes().to_vec());
        let text = text.unwrap().replace("later", "later2").into_bytes();
        let mut bad = good.clone();
        bad.client_data_json = Some(text.try_into().unwrap());
        assert_eq!(key.check(&digest, &bad), Err(Flaw::Value));
    }
}

#[test]
fn a_signature_of_another_algorithm_or_passkey_is_refused() {
    let digest = purpose::digest(Purpose::LedgerEntry, "x").unwrap();
    let (one, two) = (es256(), es256());
    let mut signature = one.touch(&digest);
    assert_eq!(two.key().check(&digest, &signature), Err(Flaw::Value));
    signature.alg = Alg::EdDsa;
    assert_eq!(one.key().check(&digest, &signature), Err(Flaw::Kind));
}

#[test]
fn each_wrong_answer_of_a_browser_is_refused_for_its_own_reason() {
    let changed = |json| Browser { json, ..es256() }.checked();
    for (json, flaw) in [
        (
            (|c| honest(c).replace("webauthn.get", "webauthn.create")) as fn(&str) -> String,
            Flaw::Type,
        ),
        (
            |c| honest(&c.chars().rev().collect::<String>()),
            Flaw::Challenge,
        ),
        (|c| honest(&format!("{c}=")), Flaw::Challenge),
        (
            |c| honest(c).replace("https://sign.", "https://"),
            Flaw::Origin,
        ),
        (|c| honest(c).replace("https:", "http:"), Flaw::Origin),
        (|c| honest(c).replace(".org", ".org:8443"), Flaw::Origin),
        (|c| honest(c).replace("false", "true"), Flaw::Embedded),
        (|c| honest(c).replace("later", "topOrigin"), Flaw::Embedded),
        (
            |c| honest(c).replace("\"later\":[1.5]", "\"topOrigin\":null"),
            Flaw::Embedded,
        ),
        (|c| honest(c).replace("later", "origin"), Flaw::Parts),
        (|c| honest(c).replace("later", "type"), Flaw::Parts),
        (|c| honest(c).replace("\"type\"", "\"Type\""), Flaw::Parts),
        (|c| honest(c) + "x", Flaw::Parts),
        (|_| String::from("[]"), Flaw::Parts),
    ] {
        assert_eq!(changed(json), Err(flaw), "{}", json("CC"));
    }
    // Absent is as good as false.
    assert_eq!(
        changed(|c| honest(c).replace("\"crossOrigin\":false,", "")),
        Ok(())
    );

    // The mark at the beginning belongs to the encoding.
    assert_eq!(changed(|c| format!("\u{feff}{}", honest(c))), Ok(()));

    let flags = |flags| Browser { flags, ..es256() }.checked();
    assert_eq!(flags(0x1d), Ok(()));
    assert_eq!(flags(0x0d), Ok(()));
    assert_eq!(flags(0x04), Err(Flaw::NotPresent));
    assert_eq!(flags(0x01), Err(Flaw::NotVerified));
    assert_eq!(flags(0x15), Err(Flaw::BackupFlags));
    let rp_id = "example.org";
    assert_eq!(Browser { rp_id, ..es256() }.checked(), Err(Flaw::RpId));
}

#[test]
fn a_key_of_another_form_is_refused() {
    let refused = |alg, bytes: Vec<u8>| {
        let public = Public::try_from(bytes).unwrap();
        assert!(PublicKey::passkey(alg, &public, HOST).is_err(), "{alg:?}");
    };
    let (p256, edwards, rsa) = (es256().public, ed25519().public, rs256().public);
    for (alg, good) in [
        (Alg::Es256, &p256),
        (Alg::EdDsa, &edwards),
        (Alg::Rs256, &rsa),
    ] {
        refused(alg, [good.as_slice(), &[0]].concat());
        refused(alg, good[..good.len() - 1].to_vec());
        refused(Alg::MlDsa65, good.clone());
    }
    refused(Alg::EdDsa, p256.clone());
    // Not on the curve.
    let mut bytes = p256;
    bytes[12] ^= 1;
    refused(Alg::Es256, bytes);
    // 1,024 and 2,047 bits. Odd, because the library refuses an even number anyway.
    let mut short = [&rsa[..9], b"\x00\x80", &rsa[11..139]].concat();
    *short.last_mut().unwrap() |= 1;
    refused(
        Alg::Rs256,
        [&short, b"\x21\x43\x01\x00\x01".as_slice()].concat(),
    );
    let mut short = rsa.clone();
    short[11] = 0x7f;
    refused(Alg::Rs256, short);
    // Another exponent.
    let mut bytes = rsa;
    *bytes.last_mut().unwrap() = 3;
    refused(Alg::Rs256, bytes);
    let public = Public::try_from(vec![1; 1951]).unwrap();
    assert!(PublicKey::own(Method::Node, &public).is_err());
}
