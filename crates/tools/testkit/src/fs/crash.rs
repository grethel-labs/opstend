//! What can be left after the power failed, and the test that looks at every such state.

use std::collections::{BTreeMap, BTreeSet};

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
    /// The changed names that are not certain yet, those of one rename together.
    pub(super) fn pending(&self) -> Vec<BTreeSet<String>> {
        let paths = self.kept.keys().chain(self.names.keys());
        let changed = paths.filter(|path| self.kept.get(*path) != self.names.get(*path));
        let mut groups: Vec<BTreeSet<String>> = Vec::new();
        let single = changed.map(|path| BTreeSet::from([path.clone()]));
        let renamed = self.renames.iter().map(|r| r.iter().cloned().collect());
        for mut next in single.chain(renamed) {
            let (joined, apart): (Vec<_>, Vec<_>) =
                groups.into_iter().partition(|g| !g.is_disjoint(&next));
            next.extend(joined.into_iter().flatten());
            groups = apart;
            groups.push(next);
        }
        groups
    }

    /// Makes these names certain.
    pub(super) fn commit(&mut self, group: &BTreeSet<String>) {
        for path in group {
            match self.names.get(path) {
                Some(at) => self.kept.insert(path.clone(), *at),
                None => self.kept.remove(path),
            };
        }
        self.renames
            .retain(|r| !r.iter().any(|path| group.contains(path)));
    }

    /// The sets of names that may survive: none of the pending changes, all, each alone and all but one.
    fn name_states(&self) -> Vec<BTreeMap<String, usize>> {
        let groups = self.pending();
        let with = |chosen: &dyn Fn(usize) -> bool| {
            let mut left = self.clone();
            let picked = groups.iter().enumerate().filter(|(i, _)| chosen(*i));
            picked.for_each(|(_, group)| left.commit(group));
            left.kept
        };
        let mut states = vec![with(&|_| false), with(&|_| true)];
        for one in 0..groups.len() {
            states.push(with(&|i| i == one));
            states.push(with(&|i| i != one));
        }
        states
    }

    /// What may be left of the contents: all lost, all half, all there, and each unsynced file alone
    /// different from the others.
    fn content_states(&self) -> Vec<Vec<Content>> {
        let all = |chosen: &dyn Fn(usize) -> Data| -> Vec<Content> {
            let contents = self.contents.iter().enumerate();
            contents.map(|(i, c)| after_power(c, chosen(i))).collect()
        };
        let mut states = vec![
            all(&|_| Data::Lost),
            all(&|_| Data::Torn),
            all(&|_| Data::Survived),
        ];
        let contents = self.contents.iter().enumerate();
        let unsynced = contents.filter(|(_, c)| c.written != c.synced);
        for (one, _) in unsynced {
            let only = |alone: Data, others: Data| move |i| if i == one { alone } else { others };
            states.push(all(&only(Data::Survived, Data::Lost)));
            states.push(all(&only(Data::Lost, Data::Survived)));
        }
        states
    }

    /// Every state the machine may start with again, each once.
    #[must_use]
    pub fn survivors(&self) -> Vec<CrashFs> {
        let mut seen = BTreeSet::new();
        let mut found = Vec::new();
        let contents = self.content_states();
        for names in self.name_states() {
            for contents in &contents {
                let left = CrashFs {
                    contents: contents.clone(),
                    kept: names.clone(),
                    names: names.clone(),
                    renames: Vec::new(),
                    changes: 0,
                    cut_at: None,
                };
                let visible: Vec<(String, Vec<u8>)> = left
                    .names()
                    .filter_map(|n| Some((n.to_owned(), left.read(n)?.to_vec())))
                    .collect();
                if seen.insert(visible) {
                    found.push(left);
                }
            }
        }
        found
    }
}

/// Whether the program had reported success when the power failed.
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
        // A program that reports success although the power failed is held to it.
        let reached = match work(&mut fs) {
            Ok(()) => Reached::Done,
            Err(FsError::Off) => Reached::Cut,
            Err(other) => return Err(other),
        };
        fs.survivors()
            .into_iter()
            .for_each(|left| check(left, reached, cut));
    }
    Ok(total)
}
