//! What can be left after the power failed, and the test that looks at every such state.

use std::collections::BTreeMap;

use super::{Content, CrashFs, FsError};

#[derive(Debug, Clone, Copy)]
enum Data {
    Lost,
    /// Half of what was not synced survived.
    Torn,
    Survived,
}

fn after_power(content: &Content, data: Data) -> Content {
    let left = match data {
        Data::Lost => content.synced.clone(),
        Data::Survived => content.written.clone(),
        Data::Torn => {
            let synced = match content.written.starts_with(&content.synced) {
                true => content.synced.len(),
                false => 0,
            };
            let half = synced + (content.written.len() - synced) / 2;
            content.written.iter().take(half).copied().collect()
        }
    };
    Content {
        written: left.clone(),
        synced: left,
    }
}

impl CrashFs {
    /// The sets of names that may survive: none of the changes that no folder sync made certain, all of them,
    /// and each one alone.
    fn name_states(&self) -> Vec<BTreeMap<String, usize>> {
        let mut states = vec![self.kept.clone(), self.names.clone()];
        let paths = self.kept.keys().chain(self.names.keys());
        for path in paths {
            let mut one = self.kept.clone();
            match self.names.get(path) {
                Some(at) => one.insert(path.clone(), *at),
                None => one.remove(path),
            };
            states.push(one);
        }
        states
    }

    /// Every state the machine may start with again.
    #[must_use]
    pub fn survivors(&self) -> Vec<CrashFs> {
        let mut found = Vec::new();
        for names in self.name_states() {
            for data in [Data::Lost, Data::Torn, Data::Survived] {
                found.push(CrashFs {
                    contents: self.contents.iter().map(|c| after_power(c, data)).collect(),
                    kept: names.clone(),
                    names: names.clone(),
                    changes: 0,
                    cut_at: None,
                });
            }
        }
        found
    }
}

/// Whether the program had finished when the power failed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reached {
    Cut,
    Done,
}

/// Runs `work` once to the end and once with a power cut instead of each change. `check` sees every state
/// that may be left, and the number of the cut change. Returns how many changes `work` makes.
///
/// # Errors
/// The error of `work`, if it fails although the power stays on.
pub fn every_crash(
    before: &CrashFs,
    work: impl Fn(&mut CrashFs) -> Result<(), FsError>,
    mut check: impl FnMut(CrashFs, Reached, u64),
) -> Result<u64, FsError> {
    let mut whole = before.clone();
    whole.changes = 0;
    work(&mut whole)?;
    let total = whole.changes;
    whole
        .survivors()
        .into_iter()
        .for_each(|left| check(left, Reached::Done, total));
    for cut in 0..total {
        let mut fs = before.clone();
        fs.changes = 0;
        fs.cut_at(cut);
        match work(&mut fs) {
            Err(FsError::Off) => {}
            Ok(()) => {}
            Err(other) => return Err(other),
        }
        fs.survivors()
            .into_iter()
            .for_each(|left| check(left, Reached::Cut, cut));
    }
    Ok(total)
}
