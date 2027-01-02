//! The fields of each kind. A slice adds what it needs; kinds without an own file have no form yet.

pub mod application;
pub mod instance;
pub mod node;

macro_rules! fields {
    ($($name:ident),+) => {
        $(impl crate::object::Fields for $name {
            fn unknown(&self) -> &crate::opaque::OpaqueFields {
                &self.unknown
            }
        })+
    };
}
use fields;
