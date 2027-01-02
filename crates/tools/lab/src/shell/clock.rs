//! Waiting (R-22).

use std::time::Duration;

#[expect(
    clippy::disallowed_methods,
    reason = "the lab waits for a real machine to boot"
)]
pub(crate) fn pause(time: Duration) {
    std::thread::sleep(time);
}
