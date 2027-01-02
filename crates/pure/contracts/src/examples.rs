//! The worked examples of `formats.md` 11, computed by another implementation (`contracts/formats/v1/examples.py`).

use serde::Deserialize;

use crate::canonical::{Value, to_text};
use crate::digest::Digest;
use crate::purpose::with_name;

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
