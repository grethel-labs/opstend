//! Writing: from a Rust type to a [`Value`], and from there to text.

use std::collections::BTreeMap;
use std::fmt::Display;

use serde::Serialize;
use serde::ser::{
    Error, Impossible, SerializeMap, SerializeSeq, SerializeStruct, SerializeTuple, Serializer,
};

use super::{Key, Value, WHAT, to_value};
use crate::error::Malformed;

fn text(text: &str, out: &mut String) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{8}' => out.push_str("\\b"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\u{c}' => out.push_str("\\f"),
            '\r' => out.push_str("\\r"),
            '\0'..='\u{1f}' => {
                out.push_str("\\u00");
                let code = u32::from(c);
                out.extend([code >> 4, code & 15].map(|d| char::from_digit(d, 16).unwrap_or('0')));
            }
            _ => out.push(c),
        }
    }
    out.push('"');
}

/// The text of a value. The names of an object are sorted already.
pub(super) fn value(value: &Value, out: &mut String) {
    match value {
        Value::Bool(yes) => out.push_str(if *yes { "true" } else { "false" }),
        Value::Integer(number) => out.push_str(&number.to_string()),
        Value::Text(content) => text(content, out),
        Value::List(entries) => {
            out.push('[');
            for (at, entry) in entries.iter().enumerate() {
                if at > 0 {
                    out.push(',');
                }
                self::value(entry, out);
            }
            out.push(']');
        }
        Value::Object(fields) => {
            out.push('{');
            for (at, (Key(name), field)) in fields.iter().enumerate() {
                if at > 0 {
                    out.push(',');
                }
                text(name, out);
                out.push(':');
                self::value(field, out);
            }
            out.push('}');
        }
    }
}

impl Error for Malformed {
    /// The message is about one of our own types, so its kind says enough.
    fn custom<T: Display>(_: T) -> Self {
        WHAT
    }
}

/// Builds a [`Value`] from any type with `Serialize`.
pub(super) struct ToValue;

pub(super) struct ListOf(Vec<Value>);

#[derive(Default)]
pub(super) struct ObjectOf {
    fields: BTreeMap<Key, Value>,
    name: Option<Key>,
}

impl ObjectOf {
    fn insert<T: Serialize + ?Sized>(&mut self, name: Key, value: &T) -> Result<(), Malformed> {
        match self.fields.insert(name, to_value(value)?) {
            Some(_) => Err(WHAT),
            None => Ok(()),
        }
    }
}

macro_rules! refused {
    ($($name:ident($($arg:ty),*))+) => {
        $(fn $name(self, $(_: $arg),*) -> Result<Value, Malformed> {
            Err(WHAT)
        })+
    };
}

macro_rules! integers {
    ($($name:ident($number:ty) $form:ident)+) => {
        $(fn $name(self, number: $number) -> Result<Value, Malformed> {
            Value::$form(number.into()).ok_or(WHAT)
        })+
    };
}

impl Serializer for ToValue {
    type Ok = Value;
    type Error = Malformed;
    type SerializeSeq = ListOf;
    type SerializeTuple = ListOf;
    type SerializeTupleStruct = Impossible<Value, Malformed>;
    type SerializeTupleVariant = Impossible<Value, Malformed>;
    type SerializeMap = ObjectOf;
    type SerializeStruct = ObjectOf;
    type SerializeStructVariant = Impossible<Value, Malformed>;

    integers! {
        serialize_i8(i8) signed serialize_i16(i16) signed serialize_i32(i32) signed
        serialize_i64(i64) signed serialize_u8(u8) unsigned serialize_u16(u16) unsigned
        serialize_u32(u32) unsigned serialize_u64(u64) unsigned
    }

    refused! {
        serialize_f32(f32) serialize_f64(f64) serialize_bytes(&[u8]) serialize_none()
        serialize_unit() serialize_unit_struct(&'static str)
    }

    fn serialize_bool(self, yes: bool) -> Result<Value, Malformed> {
        Ok(Value::Bool(yes))
    }

    fn serialize_char(self, c: char) -> Result<Value, Malformed> {
        Ok(Value::Text(c.to_string()))
    }

    fn serialize_str(self, text: &str) -> Result<Value, Malformed> {
        Ok(Value::Text(text.to_owned()))
    }

    fn serialize_some<T: Serialize + ?Sized>(self, value: &T) -> Result<Value, Malformed> {
        value.serialize(self)
    }

    fn serialize_unit_variant(
        self,
        _: &'static str,
        _: u32,
        name: &'static str,
    ) -> Result<Value, Malformed> {
        self.serialize_str(name)
    }

    fn serialize_newtype_struct<T: Serialize + ?Sized>(
        self,
        _: &'static str,
        value: &T,
    ) -> Result<Value, Malformed> {
        value.serialize(self)
    }

    // A choice carries its name in `kind` (C-2), so serde's other forms of a variant do not appear.
    fn serialize_newtype_variant<T: Serialize + ?Sized>(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: &T,
    ) -> Result<Value, Malformed> {
        Err(WHAT)
    }

    fn serialize_seq(self, _: Option<usize>) -> Result<ListOf, Malformed> {
        Ok(ListOf(Vec::new()))
    }

    fn serialize_tuple(self, _: usize) -> Result<ListOf, Malformed> {
        Ok(ListOf(Vec::new()))
    }

    fn serialize_tuple_struct(
        self,
        _: &'static str,
        _: usize,
    ) -> Result<Self::SerializeTupleStruct, Malformed> {
        Err(WHAT)
    }

    fn serialize_tuple_variant(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: usize,
    ) -> Result<Self::SerializeTupleVariant, Malformed> {
        Err(WHAT)
    }

    fn serialize_map(self, _: Option<usize>) -> Result<ObjectOf, Malformed> {
        Ok(ObjectOf::default())
    }

    fn serialize_struct(self, _: &'static str, _: usize) -> Result<ObjectOf, Malformed> {
        Ok(ObjectOf::default())
    }

    fn serialize_struct_variant(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: usize,
    ) -> Result<Self::SerializeStructVariant, Malformed> {
        Err(WHAT)
    }
}

impl SerializeSeq for ListOf {
    type Ok = Value;
    type Error = Malformed;

    fn serialize_element<T: Serialize + ?Sized>(&mut self, entry: &T) -> Result<(), Malformed> {
        self.0.push(to_value(entry)?);
        Ok(())
    }

    fn end(self) -> Result<Value, Malformed> {
        Ok(Value::List(self.0))
    }
}

impl SerializeTuple for ListOf {
    type Ok = Value;
    type Error = Malformed;

    fn serialize_element<T: Serialize + ?Sized>(&mut self, entry: &T) -> Result<(), Malformed> {
        SerializeSeq::serialize_element(self, entry)
    }

    fn end(self) -> Result<Value, Malformed> {
        SerializeSeq::end(self)
    }
}

impl SerializeMap for ObjectOf {
    type Ok = Value;
    type Error = Malformed;

    fn serialize_key<T: Serialize + ?Sized>(&mut self, name: &T) -> Result<(), Malformed> {
        let Value::Text(name) = to_value(name)? else {
            return Err(WHAT);
        };
        self.name = Some(Key(name));
        Ok(())
    }

    fn serialize_value<T: Serialize + ?Sized>(&mut self, value: &T) -> Result<(), Malformed> {
        let name = self.name.take().ok_or(WHAT)?;
        self.insert(name, value)
    }

    fn end(self) -> Result<Value, Malformed> {
        Ok(Value::Object(self.fields))
    }
}

impl SerializeStruct for ObjectOf {
    type Ok = Value;
    type Error = Malformed;

    fn serialize_field<T: Serialize + ?Sized>(
        &mut self,
        name: &'static str,
        value: &T,
    ) -> Result<(), Malformed> {
        self.insert(Key(name.to_owned()), value)
    }

    fn end(self) -> Result<Value, Malformed> {
        Ok(Value::Object(self.fields))
    }
}
