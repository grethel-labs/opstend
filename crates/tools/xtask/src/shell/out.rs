//! The one place that prints (R-21).

use std::io::Write as _;

/// Prints a line. A closed pipe ends the output, not the run.
pub(crate) fn line(text: &str) {
    if let Err(error) = writeln!(std::io::stdout(), "{text}") {
        report(&error);
    }
}

fn report(error: &std::io::Error) {
    if let Err(second) = writeln!(std::io::stderr(), "output failed: {error}") {
        drop(second);
    }
}
