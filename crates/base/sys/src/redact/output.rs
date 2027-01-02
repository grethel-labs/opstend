//! Text that arrives in pieces.

use std::borrow::Cow;

use super::{HIDDEN, Redactor};

/// A longer line is not checked, and nothing of it leaves.
pub const LINE_MAX: usize = 1024 * 1024;

const KEY_BEGINS: &str = "-----BEGIN PRIVATE KEY-----\n";

/// The output of one program. Each line leaves as a whole when its end is there, so that a secret cut in two by
/// the pieces is found. A private key over several lines waits for its own end.
pub struct Output {
    redactor: Redactor,
    /// The line whose end is still missing.
    line: Vec<u8>,
    /// Its beginning was too long and is gone.
    skips: bool,
    /// Whole lines from the beginning of a private key.
    key: String,
    /// Something could not be checked. What comes after it might be the second half of a secret.
    closed: bool,
}

impl Output {
    pub(super) fn new(redactor: Redactor) -> Self {
        Self {
            redactor,
            line: Vec::new(),
            skips: false,
            key: String::new(),
            closed: false,
        }
    }

    /// Takes a piece and gives what may leave now. `None` if the values are not known; then nothing leaves any
    /// more.
    pub fn push(&mut self, piece: &[u8]) -> Option<String> {
        let mut text = std::mem::take(&mut self.key);
        for part in piece.split_inclusive(|byte| *byte == b'\n') {
            self.take(part, &mut text);
        }
        if let Some(begin) = open_key(&text) {
            self.key = text.split_off(begin);
            if self.key.len() > LINE_MAX {
                // All of it will be hidden, so its beginning is enough to remember.
                KEY_BEGINS.clone_into(&mut self.key);
            }
        }
        self.leave(&text)
    }

    /// Adds a line to the text when it is whole.
    fn take(&mut self, part: &[u8], text: &mut String) {
        let ends = part.ends_with(b"\n");
        if !self.skips {
            self.line.extend_from_slice(part);
            if self.line.len() > LINE_MAX {
                self.line = Vec::new();
                self.skips = true;
                text.push_str(HIDDEN);
            } else if ends {
                text.push_str(&String::from_utf8_lossy(&self.line));
                self.line.clear();
            }
        }
        if self.skips && ends {
            self.skips = false;
            text.push('\n');
        }
    }

    fn leave(&mut self, text: &str) -> Option<String> {
        if self.closed {
            return None;
        }
        let text = self.redactor.text(text);
        self.closed = text.is_none();
        text.map(Cow::into_owned)
    }

    /// Gives the rest.
    pub fn finish(mut self) -> Option<String> {
        let mut text = std::mem::take(&mut self.key);
        text.push_str(&String::from_utf8_lossy(&self.line));
        self.leave(&text)
    }
}

/// Where a private key begins whose end is missing.
fn open_key(text: &str) -> Option<usize> {
    let begin = text.rfind("-----BEGIN ")?;
    let (_, key) = text.split_at_checked(begin)?;
    (key.contains("PRIVATE KEY") && !key.contains("-----END ")).then_some(begin)
}

#[cfg(test)]
mod tests {
    use super::{LINE_MAX, Redactor};

    #[test]
    fn a_key_that_never_ends_does_not_fill_the_memory() {
        let redactor = Redactor::default();
        redactor.know(&[]).unwrap();
        let mut output = redactor.output();
        assert_eq!(output.push(b"-----BEGIN PRIVATE KEY-----\n").unwrap(), "");
        for _ in 0..3 {
            let lines = b"MIIE\n".repeat(LINE_MAX / 10);
            assert_eq!(output.push(&lines).unwrap(), "");
        }
        assert!(output.key.len() <= LINE_MAX);
        let end = output.push(b"-----END PRIVATE KEY-----\n");
        assert_eq!(end.unwrap(), "[hidden]\n");
    }
}
