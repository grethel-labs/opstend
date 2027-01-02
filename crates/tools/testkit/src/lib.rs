//! Test tools. A test that uses them gets the same result every time: time moves only when the test says so,
//! random values repeat from their seed, and the power of the file system fails where the test wants it.
//!
//! Inside the unit tests of `sys` itself, `Clock` and `Ids` are other types than the ones implemented here
//! (the crate is then built twice). There the fakes work only in tests below `tests/`.

pub mod clock;
pub mod fs;
pub mod ids;
pub mod random;
