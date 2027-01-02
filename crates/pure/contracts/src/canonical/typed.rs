//! From a [`Value`] to a type of ours, as strictly as that type reads JSON text.

use serde::de::value::{MapDeserializer, SeqDeserializer, StringDeserializer};
use serde::de::{Deserializer, Error, IntoDeserializer, Visitor};
use serde::forward_to_deserialize_any;

use super::{Key, Value, WHAT};
use crate::error::Malformed;

impl Error for Malformed {
    /// The message may hold what was read, so only the kind stays.
    fn custom<T: std::fmt::Display>(_: T) -> Self {
        WHAT
    }
}

impl IntoDeserializer<'_, Malformed> for Key {
    type Deserializer = StringDeserializer<Malformed>;

    fn into_deserializer(self) -> Self::Deserializer {
        self.0.into_deserializer()
    }
}

impl IntoDeserializer<'_, Malformed> for Value {
    type Deserializer = Self;

    fn into_deserializer(self) -> Self {
        self
    }
}

impl<'de> Deserializer<'de> for Value {
    type Error = Malformed;

    fn deserialize_any<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Malformed> {
        match self {
            Self::Bool(yes) => visitor.visit_bool(yes),
            Self::Integer(number) => match u64::try_from(number) {
                Ok(number) => visitor.visit_u64(number),
                Err(_negative) => visitor.visit_i64(number),
            },
            Self::Text(text) => visitor.visit_string(text),
            Self::List(entries) => {
                let mut entries = SeqDeserializer::new(entries.into_iter());
                let read = visitor.visit_seq(&mut entries)?;
                entries.end()?;
                Ok(read)
            }
            Self::Object(fields) => {
                let mut fields = MapDeserializer::new(fields.into_iter());
                let read = visitor.visit_map(&mut fields)?;
                fields.end()?;
                Ok(read)
            }
        }
    }

    /// There is no `null`, so a value that stands here is there.
    fn deserialize_option<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Malformed> {
        visitor.visit_some(self)
    }

    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        _name: &'static str,
        visitor: V,
    ) -> Result<V::Value, Malformed> {
        visitor.visit_newtype_struct(self)
    }

    /// A choice without fields is a text. One with fields has its `kind` inside and is read as an object.
    fn deserialize_enum<V: Visitor<'de>>(
        self,
        _name: &'static str,
        _variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Malformed> {
        match self {
            Self::Text(variant) => visitor.visit_enum(variant.into_deserializer()),
            Self::Bool(_) | Self::Integer(_) | Self::List(_) | Self::Object(_) => Err(WHAT),
        }
    }

    forward_to_deserialize_any! {
        bool i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f32 f64 char str string bytes byte_buf unit unit_struct
        seq tuple tuple_struct map struct identifier ignored_any
    }
}

#[cfg(test)]
mod tests {
    use serde::Deserialize;

    use super::Value;
    use crate::bounded::{List, Map, Short};
    use crate::digest::Digest;
    use crate::ledger::EntryType;
    use crate::number::Number;
    use crate::wire::opt;

    #[derive(Debug, PartialEq, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Typed {
        text: Short,
        number: Number,
        #[serde(default, with = "opt")]
        below: Option<i32>,
        choice: EntryType,
        #[serde(default, with = "opt")]
        list: Option<List<Inner>>,
        #[serde(default, with = "opt")]
        map: Option<Map<Short, bool>>,
        #[serde(default, with = "opt")]
        digest: Option<Digest>,
    }

    #[derive(Debug, PartialEq, Deserialize)]
    #[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
    enum Inner {
        One { a: u8 },
        Two {},
    }

    const FULL: &str = concat!(
        r#"{"text":"a","number":9007199254740991,"below":-5,"choice":"close","#,
        r#""list":[{"kind":"one","a":1},{"kind":"two"}],"map":{"x":true}}"#
    );

    /// Reading the value gives the same as reading the text, also when both refuse.
    #[track_caller]
    fn same(text: &str) -> bool {
        let value: Value = serde_json::from_str(text).unwrap();
        let (typed, direct) = (Typed::deserialize(value), serde_json::from_str(text));
        match (typed, direct) {
            (Ok(typed), Ok(direct)) => {
                let direct: Typed = direct;
                assert_eq!(typed, direct);
                true
            }
            (Err(_refused), Err(_too)) => false,
            (typed, direct) => panic!("{text}: {typed:?}, {direct:?}"),
        }
    }

    #[test]
    fn a_value_is_read_like_its_text() {
        assert!(same(FULL));
        assert!(same(r#"{"text":"","number":0,"choice":"key"}"#));
    }

    #[test]
    fn what_the_type_refuses_in_text_it_refuses_here() {
        for (from, to) in [
            (r#""text":"a""#, r#""text":1"#),
            (r#""text":"a","#, ""),
            (r#""text":"a""#, r#""text":"a","later":1"#),
            ("9007199254740991", "-1"),
            ("9007199254740991", r#""1""#),
            (r#""close""#, r#""later""#),
            (r#""close""#, r#"{"close":1}"#),
            (r#""a":1"#, r#""a":256"#),
            (r#""a":1"#, r#""a":1,"b":1"#),
            (r#"{"kind":"two"}"#, r#"{"kind":"two","b":1}"#),
            (r#"{"kind":"two"}"#, r#"{"kind":"three"}"#),
            (r#"{"x":true}"#, r#"{"x":1}"#),
            (r#"{"x":true}"#, "[]"),
            (r#""map""#, r#""digest":"sha384:00","map""#),
        ] {
            let text = FULL.replacen(from, to, 1);
            assert_ne!(text, FULL, "{from}");
            assert!(!same(&text), "{text}");
        }
    }
}
