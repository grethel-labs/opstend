use std::collections::BTreeMap;

use serde::Serialize;

use super::{Value, to_text};
use crate::number::NUMBER_MAX;

fn read(text: &str) -> Result<Value, serde_json::Error> {
    serde_json::from_str(text)
}

/// The examples of `contracts/formats/v1` are in `examples.rs`; these are the edges they leave out.
#[test]
fn every_control_character_has_one_form() {
    let text: String = ('\0'..=' ').chain(['"', '\\', '/', '\u{7f}']).collect();
    let expected = concat!(
        r#""\u0000\u0001\u0002\u0003\u0004\u0005\u0006\u0007\b\t\n\u000b\f\r\u000e\u000f"#,
        r#"\u0010\u0011\u0012\u0013\u0014\u0015\u0016\u0017\u0018\u0019\u001a\u001b\u001c\u001d\u001e\u001f"#,
        " \\\"\\\\/\u{7f}\""
    );
    assert_eq!(to_text(&text).unwrap(), expected);
}

#[test]
fn text_is_never_normalised() {
    let (one, two) = ("\u{e9}", "e\u{301}");
    assert_ne!(to_text(one).unwrap(), to_text(two).unwrap());
}

#[test]
fn a_name_twice_is_refused_at_every_depth_and_however_it_is_written() {
    assert!(read(r#"{"a":1,"b":2}"#).is_ok());
    assert!(read(r#"{"a":1,"a":2}"#).is_err());
    assert!(read(r#"{"x":[{"a":1,"a":1}]}"#).is_err());
}

#[test]
fn a_type_with_a_fraction_an_empty_option_or_a_large_number_is_refused() {
    #[derive(Serialize)]
    struct One<T> {
        value: T,
    }
    assert!(to_text(&One { value: Some(1) }).is_ok());
    assert!(to_text(&One { value: None::<u8> }).is_err());
    assert!(to_text(&One { value: 1.0 }).is_err());
    assert!(to_text(&One { value: NUMBER_MAX }).is_ok());
    assert!(
        to_text(&One {
            value: NUMBER_MAX + 1
        })
        .is_err()
    );
    assert!(to_text(&One { value: i64::MIN }).is_err());
}

#[test]
fn a_type_and_the_text_it_came_from_have_the_same_form() {
    let text = r#"{"b":[1,-2,true],"a":{"z":"ä","c":{}}}"#;
    let value = read(text).unwrap();
    assert_eq!(
        to_text(&value).unwrap(),
        "{\"a\":{\"c\":{},\"z\":\"\u{e4}\"},\"b\":[1,-2,true]}"
    );
    assert_eq!(read(&to_text(&value).unwrap()).unwrap(), value);
    let map = BTreeMap::from([(1_u8, 2_u8)]);
    assert!(to_text(&map).is_err(), "a name is a text");
}
