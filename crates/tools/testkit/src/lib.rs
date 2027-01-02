//! Test tools. A test that uses them gets the same result every time: time moves only when the test says so,
//! random values repeat from their seed, and the power of the file system fails where the test wants it.

pub mod clock;
pub mod fs;
pub mod ids;
pub mod random;
