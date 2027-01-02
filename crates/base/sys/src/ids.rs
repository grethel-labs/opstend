//! Random values and new identifiers as an input (R-22).

use std::sync::Arc;

use opstend_contracts::id::Uuid;
use rustix::rand::{GetRandomFlags, getrandom};

use crate::clock::Clock;
use crate::error::SysError;

/// Where identifiers and random values come from.
pub trait Ids: Send + Sync {
    /// Fills `bytes` with random values that nobody can guess.
    fn fill(&self, bytes: &mut [u8]) -> Result<(), SysError>;

    /// A new identifier. Later ones sort later, to the millisecond.
    fn uuid(&self) -> Result<Uuid, SysError>;
}

/// `N` random bytes.
pub fn random<const N: usize>(ids: &dyn Ids) -> Result<[u8; N], SysError> {
    let mut bytes = [0; N];
    ids.fill(&mut bytes)?;
    Ok(bytes)
}

/// The random values of the kernel.
#[derive(Clone)]
pub struct SystemIds {
    clock: Arc<dyn Clock>,
}

impl SystemIds {
    #[must_use]
    pub fn new(clock: Arc<dyn Clock>) -> Self {
        Self { clock }
    }
}

impl Ids for SystemIds {
    fn fill(&self, bytes: &mut [u8]) -> Result<(), SysError> {
        let mut rest = bytes;
        while !rest.is_empty() {
            let count = match getrandom(&mut *rest, GetRandomFlags::empty()) {
                Ok(count) => count,
                Err(rustix::io::Errno::INTR) => 0,
                Err(source) => return Err(SysError::Random { source }),
            };
            rest = rest.get_mut(count..).unwrap_or_default();
        }
        Ok(())
    }

    fn uuid(&self) -> Result<Uuid, SysError> {
        Ok(Uuid::v7(self.clock.unix_ms(), random(self)?))
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::{Ids, SystemIds, random};
    use crate::clock::SystemClock;

    #[test]
    fn every_byte_is_filled_also_of_a_long_value() {
        let ids = SystemIds::new(Arc::new(SystemClock::start()));
        // More than one call to the kernel gives at once.
        let mut bytes = vec![0; 600];
        ids.fill(&mut bytes).unwrap();
        assert!(bytes.chunks(20).all(|part| part.iter().any(|b| *b != 0)));
        assert_ne!(random::<32>(&ids).unwrap(), random::<32>(&ids).unwrap());
    }

    #[test]
    fn identifiers_differ_within_the_same_millisecond() {
        let ids = SystemIds::new(Arc::new(SystemClock::start()));
        assert_ne!(ids.uuid().unwrap(), ids.uuid().unwrap());
    }
}
