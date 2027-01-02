//! Keeps secrets out of text that leaves the process: `redact/v1`.
//!
//! This is the second net. The first is that a secret does not reach text at all, see
//! [`Secret`](opstend_contracts::secret::Secret).

mod encodings;
mod forms;
mod output;

use std::borrow::Cow;
use std::collections::BTreeSet;
use std::ops::Range;
use std::sync::{Arc, PoisonError, RwLock};

use aho_corasick::AhoCorasick;
use opstend_contracts::secret::Secret;
use regex::Regex;

pub use self::output::{LINE_MAX, Output};
use crate::error::SysError;

/// Stands in the place of a secret.
pub const HIDDEN: &str = "[hidden]";

/// A shorter value is hidden only where it stands alone: it would be found in ordinary text by chance.
const SHORTEST: usize = 8;

/// So many values may be known.
pub const VALUES_MAX: usize = 2000;

struct Known {
    /// Every value in every encoding. It holds them in clear, like the process itself.
    values: AhoCorasick,
    short: BTreeSet<String>,
    forms: Vec<Regex>,
}

/// Knows the secrets of this process. Before [`Redactor::know`] it lets no text pass.
#[derive(Clone, Default)]
pub struct Redactor {
    known: Arc<RwLock<Option<Arc<Known>>>>,
}

impl Redactor {
    /// From now on exactly these values are hidden, beside everything that looks like a key. A value that was
    /// replaced stays in the list as long as it is valid anywhere.
    ///
    /// After an error no text passes any more.
    pub fn know<'a>(&self, values: impl IntoIterator<Item = &'a Secret>) -> Result<(), SysError> {
        let known = Known::new(values).map(Arc::new);
        let (known, result) = match known {
            Ok(known) => (Some(known), Ok(())),
            Err(error) => (None, Err(error)),
        };
        *self.known.write().unwrap_or_else(PoisonError::into_inner) = known;
        result
    }

    /// One whole text without secrets, or `None` if the values are not known yet: then only names and switches
    /// may leave.
    ///
    /// For text that arrives in pieces there is [`Redactor::output`]; here a secret that is cut in two is not
    /// found.
    #[must_use]
    pub fn text<'a>(&self, text: &'a str) -> Option<Cow<'a, str>> {
        let known = {
            let known = self.known.read().unwrap_or_else(PoisonError::into_inner);
            Arc::clone(known.as_ref()?)
        };
        Some(known.text(text))
    }

    /// For the output of a program, which arrives in pieces that may cut a secret in two.
    #[must_use]
    pub fn output(&self) -> Output {
        Output::new(self.clone())
    }
}

impl Known {
    fn new<'a>(values: impl IntoIterator<Item = &'a Secret>) -> Result<Self, SysError> {
        let mut short = BTreeSet::new();
        let mut long = BTreeSet::new();
        for (count, value) in values.into_iter().enumerate() {
            if count >= VALUES_MAX {
                return Err(SysError::TooManySecrets { max: VALUES_MAX });
            }
            let value = value.expose();
            if is_short(value) {
                short.insert(value.to_owned());
            } else {
                // Its lines too, because a program may print them one by one.
                let lines = value.lines().filter(|line| !is_short(line));
                let parts = lines.chain([value]);
                long.extend(parts.flat_map(encodings::all));
            }
        }
        let values = AhoCorasick::new(&long).map_err(|source| SysError::Values { source })?;
        let forms = forms::all().map_err(|source| SysError::Form { source })?;
        Ok(Self {
            values,
            short,
            forms,
        })
    }

    fn text<'a>(&self, text: &'a str) -> Cow<'a, str> {
        if self.short.contains(text) && !text.is_empty() {
            return Cow::Borrowed(HIDDEN);
        }
        let mut hidden: Vec<Range<usize>> = self
            .values
            .find_overlapping_iter(text)
            .map(|found| found.range())
            .collect();
        for form in &self.forms {
            hidden.extend(forms::secret_parts(form, text));
        }
        if hidden.is_empty() {
            return Cow::Borrowed(text);
        }
        hidden.sort_by_key(|range| range.start);
        let mut out = String::with_capacity(text.len());
        let mut done = 0;
        for range in hidden {
            // A range that touches the one before continues it.
            if range.start > done || done == 0 {
                out.extend(text.get(done..range.start));
                out.push_str(HIDDEN);
            }
            done = done.max(range.end);
        }
        out.extend(text.get(done..));
        Cow::Owned(out)
    }
}

fn is_short(value: &str) -> bool {
    value.chars().count() < SHORTEST
}

#[cfg(test)]
mod tests;
