//! Names of files, and the names this module keeps for itself.

use opstend_contracts::error::Malformed;

/// Every name that starts like this belongs to this module.
const OURS: &str = ".opstend-";

/// The name of one file or folder: a single part of a path, at most 200 bytes.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct FileName(String);

impl FileName {
    /// Linux allows 255; the rest is for the name during the writing.
    pub const MAX: usize = 200;

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }

    /// Where the new content stands until it is complete.
    pub(super) fn while_writing(&self) -> String {
        format!("{OURS}new-{}", self.0)
    }
}

impl TryFrom<&str> for FileName {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        if text.len() > Self::MAX {
            return Err(Malformed::TooLong { max: Self::MAX });
        }
        let path = matches!(text, "" | "." | "..") || text.contains(['/', '\0']);
        if path || text.starts_with(OURS) {
            return Err(Malformed::Form { what: "file name" });
        }
        Ok(Self(text.to_owned()))
    }
}

#[cfg(test)]
mod tests {
    use super::FileName;

    #[test]
    fn a_name_is_one_part_of_a_path_and_not_one_of_ours() {
        for good in ["a", ".env", "a b", "..."] {
            assert!(FileName::try_from(good).is_ok(), "{good:?}");
        }
        let long = "a".repeat(201);
        for bad in ["", ".", "..", "a/b", "/", "a\0", ".opstend-new-a", &long] {
            assert!(FileName::try_from(bad).is_err(), "{bad:?}");
        }
    }
}
