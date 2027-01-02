//! Identifiers. Each kind of object has its own type, so two of them cannot be swapped.

use std::cmp::Ordering;
use std::fmt;
use std::hash::{Hash, Hasher};
use std::marker::PhantomData;

use crate::error::Malformed;
use crate::hex;
use crate::object_kind as kinds;
use crate::wire::as_text;

/// A UUID of RFC 9562, such as a request or a boot id. As text it has lower-case digits.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Uuid([u8; 16]);

const WHAT: Malformed = Malformed::Form { what: "uuid" };

impl Uuid {
    /// A new identifier of version 7, from the time in milliseconds since 1970 and random bytes.
    ///
    /// Both come from the ports `Clock` and `Ids`. Only the lower 48 bits of the time are used.
    #[must_use]
    pub fn v7(unix_ms: u64, random: [u8; 10]) -> Self {
        let [_, _, t0, t1, t2, t3, t4, t5] = unix_ms.to_be_bytes();
        let [a0, a1, b0, b1, b2, b3, b4, b5, b6, b7] = random;
        let (a0, b0) = (0x70 | (a0 & 0x0f), 0x80 | (b0 & 0x3f));
        Self([
            t0, t1, t2, t3, t4, t5, a0, a1, b0, b1, b2, b3, b4, b5, b6, b7,
        ])
    }

    fn is_valid(self) -> bool {
        let [_, _, _, _, _, _, version, _, variant, ..] = self.0;
        (1..=8).contains(&(version >> 4)) && variant >> 6 == 0b10
    }
}

impl TryFrom<&str> for Uuid {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        let mut parts = text.split('-');
        let mut digits = String::with_capacity(32);
        for length in [8, 4, 4, 4, 12] {
            let part = parts.next().filter(|p| p.len() == length).ok_or(WHAT)?;
            digits.push_str(part);
        }
        let bytes = hex::decode(&digits).ok_or(WHAT)?;
        let id = Self(bytes);
        if parts.next().is_some() || !id.is_valid() {
            return Err(WHAT);
        }
        Ok(id)
    }
}

impl fmt::Display for Uuid {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        for (at, byte) in self.0.iter().enumerate() {
            let dash = if matches!(at, 4 | 6 | 8 | 10) {
                "-"
            } else {
                ""
            };
            write!(f, "{dash}{byte:02x}")?;
        }
        Ok(())
    }
}

impl fmt::Debug for Uuid {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

as_text!([] Uuid);

/// The identifier of one object of the kind `K`.
///
/// ```compile_fail,E0308
/// use opstend_contracts::id::{InstanceId, NodeId};
/// fn stop(node: NodeId, instance: InstanceId) {}
/// fn swapped(node: NodeId, instance: InstanceId) {
///     stop(instance, node);
/// }
/// ```
pub struct Uid<K>(Uuid, PhantomData<fn() -> K>);

impl<K> Uid<K> {
    /// The identifier without its kind.
    #[must_use]
    pub fn uuid(self) -> Uuid {
        self.0
    }
}

impl<K> From<Uuid> for Uid<K> {
    fn from(id: Uuid) -> Self {
        Self(id, PhantomData)
    }
}

impl<K> TryFrom<&str> for Uid<K> {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        Uuid::try_from(text).map(Self::from)
    }
}

// Written by hand, because a derive would ask the same of `K`.
impl<K> Clone for Uid<K> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<K> Copy for Uid<K> {}

impl<K> PartialEq for Uid<K> {
    fn eq(&self, other: &Self) -> bool {
        self.0 == other.0
    }
}

impl<K> Eq for Uid<K> {}

impl<K> PartialOrd for Uid<K> {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl<K> Ord for Uid<K> {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.cmp(&other.0)
    }
}

impl<K> Hash for Uid<K> {
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.0.hash(state);
    }
}

impl<K> fmt::Display for Uid<K> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

impl<K> fmt::Debug for Uid<K> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(&self.0, f)
    }
}

as_text!([K] Uid<K>);

/// The fleet. It is no object, so it has no kind.
#[derive(Debug)]
pub enum Fleet {}

/// Identifies a fleet.
pub type FleetId = Uid<Fleet>;
/// Identifies a node.
pub type NodeId = Uid<kinds::Node>;
/// Identifies an order.
pub type OrderId = Uid<kinds::Order>;
/// Identifies an application.
pub type AppId = Uid<kinds::Application>;
/// Identifies an instance.
pub type InstanceId = Uid<kinds::Instance>;
/// Identifies a volume.
pub type VolumeId = Uid<kinds::Volume>;

#[cfg(test)]
mod tests {
    use super::{NodeId, Uuid};

    const NODE: &str = "0a0a0a0a-0000-4000-8000-000000000001";

    #[test]
    fn an_identifier_comes_back_as_it_was_written() {
        let json = format!("\"{NODE}\"");
        let read: NodeId = serde_json::from_str(&json).unwrap();
        assert_eq!(serde_json::to_string(&read).unwrap(), json);
    }

    #[test]
    fn other_texts_are_refused() {
        for text in [
            "",
            "node-1",
            "0A0A0A0A-0000-4000-8000-000000000001",
            "0a0a0a0a00004000800000000000000001",
            "0a0a0a0a-0000-4000-8000-00000000001",
            "0a0a0a0a-0000-4000-8000-000000000001-",
            "0a0a0a0g-0000-4000-8000-000000000001",
            "{0a0a0a0a-0000-4000-8000-00000000001",
            "00000000-0000-0000-0000-000000000000",
            "0a0a0a0a-0000-4000-c000-000000000001",
            "0a0a0a0a-0000-9000-8000-000000000001",
        ] {
            assert!(Uuid::try_from(text).is_err(), "{text:?}");
        }
    }

    /// The example of RFC 9562, A.6.
    #[test]
    fn a_new_identifier_is_of_version_7() {
        let random = [0xfc, 0xc3, 0x18, 0xc4, 0xdc, 0x0c, 0x0c, 0x07, 0x39, 0x8f];
        let made = Uuid::v7(0x017f_22e2_79b0, random);
        assert_eq!(made.to_string(), "017f22e2-79b0-7cc3-98c4-dc0c0c07398f");
        assert_eq!(Uuid::try_from(made.to_string()), Ok(made));
    }

    #[test]
    fn a_later_identifier_sorts_later() {
        assert!(Uuid::v7(1, [0xff; 10]) < Uuid::v7(2, [0; 10]));
    }
}
