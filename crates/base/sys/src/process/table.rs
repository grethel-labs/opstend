//! The processes of this computer, read from `/proc`, and which of them belong together.

use std::collections::BTreeSet;
use std::error::Error;
use std::io::{self, ErrorKind};
use std::str::FromStr;

use rustix::io::Errno;

/// A process as `/proc/<pid>/stat` describes it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Entry {
    pub(super) pid: i32,
    pub(super) parent: i32,
    pub(super) group: i32,
    /// Ticks since the boot. Number and start together never come twice.
    pub(super) started: u64,
    /// It has ended, and only its result waits for somebody to ask.
    pub(super) ended: bool,
}

fn field<T: FromStr<Err: Error + Send + Sync + 'static>>(text: Option<&str>) -> io::Result<T> {
    let text = text.ok_or(ErrorKind::InvalidData)?;
    text.parse()
        .map_err(|error| io::Error::new(ErrorKind::InvalidData, error))
}

impl FromStr for Entry {
    type Err = io::Error;

    fn from_str(stat: &str) -> io::Result<Self> {
        // The name stands in brackets and may itself contain brackets and spaces.
        let (head, tail) = stat.rsplit_once(')').ok_or(ErrorKind::InvalidData)?;
        let mut fields = tail.split_ascii_whitespace();
        let state = fields.next().ok_or(ErrorKind::InvalidData)?;
        Ok(Self {
            pid: field(head.split_whitespace().next())?,
            parent: field(fields.next())?,
            group: field(fields.next())?,
            started: field(fields.nth(16))?,
            ended: matches!(state, "Z" | "X" | "x"),
        })
    }
}

/// The content of a file below `/proc`. `None` if the process has ended or belongs to somebody else.
fn content(path: &str) -> io::Result<Option<Vec<u8>>> {
    match std::fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) => {
            let hidden = matches!(
                error.kind(),
                ErrorKind::NotFound | ErrorKind::PermissionDenied
            );
            let ended = error.raw_os_error() == Some(Errno::SRCH.raw_os_error());
            if hidden || ended {
                Ok(None)
            } else {
                Err(error)
            }
        }
    }
}

/// The process with this number, also if it has ended and nobody has asked for its result.
pub(super) fn entry(pid: i32) -> io::Result<Option<Entry>> {
    let stat = content(&format!("/proc/{pid}/stat"))?;
    stat.map(|stat| String::from_utf8_lossy(&stat).parse())
        .transpose()
}

/// Every process.
pub(super) fn all() -> io::Result<Vec<Entry>> {
    let mut found = Vec::new();
    for folder in std::fs::read_dir("/proc")? {
        let name = folder?.file_name();
        let digits = name.as_encoded_bytes().iter().all(u8::is_ascii_digit);
        if let Some(name) = name.to_str().filter(|_| digits) {
            found.extend(entry(field(Some(name))?)?);
        }
    }
    Ok(found)
}

/// Whether the process was started with this variable, written `NAME=value`, in its environment.
pub(super) fn carries(pid: i32, variable: &[u8]) -> io::Result<bool> {
    let environment = content(&format!("/proc/{pid}/environ"))?;
    Ok(environment.is_some_and(|e| e.split(|b| *b == 0).any(|v| v == variable)))
}

/// The running members among `all`, by number: the group of the leader, what is `marked`, and everything they started.
///
/// After the last member of a group has ended, the system may give its number to a stranger.
pub(super) fn members(all: &[Entry], leader: &Entry, marked: &BTreeSet<i32>) -> Vec<Entry> {
    let taken = all
        .iter()
        .any(|e| e.pid == leader.pid && e.started != leader.started);
    let mut found: BTreeSet<i32> = all
        .iter()
        .filter(|e| (!taken && e.group == leader.pid) || marked.contains(&e.pid))
        .map(|e| e.pid)
        .collect();
    loop {
        let children: Vec<i32> = all
            .iter()
            .filter(|e| found.contains(&e.parent) && !found.contains(&e.pid))
            .map(|e| e.pid)
            .collect();
        if children.is_empty() {
            break;
        }
        found.extend(children);
    }
    let running = all.iter().filter(|e| !e.ended && found.contains(&e.pid));
    running.copied().collect()
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use super::{Entry, members};

    fn entry(pid: i32, parent: i32, group: i32) -> Entry {
        Entry {
            pid,
            parent,
            group,
            started: 5,
            ended: false,
        }
    }

    fn found(all: &[Entry], marked: &[i32]) -> Vec<i32> {
        let marked: BTreeSet<i32> = marked.iter().copied().collect();
        let found = members(all, &entry(10, 1, 10), &marked);
        found.iter().map(|e| e.pid).collect()
    }

    #[test]
    fn a_name_with_brackets_and_spaces_does_not_move_the_fields() {
        let stat = "7 (a) S 1 (b) S 3 7 7 0 -1 4 0 0 0 0 1 2 3 4 20 0 1 0 99 1000 1";
        let read: Entry = stat.parse().unwrap();
        assert_eq!((read.pid, read.parent, read.group), (7, 3, 7));
        assert_eq!((read.started, read.ended), (99, false));
    }

    #[test]
    fn children_in_other_groups_and_marked_orphans_belong_to_it() {
        let all = [
            entry(10, 1, 10),
            entry(11, 10, 11),
            entry(12, 11, 12),
            entry(13, 1, 13),
            entry(14, 13, 14),
            entry(15, 1, 15),
        ];
        assert_eq!(found(&all, &[13]), [10, 11, 12, 13, 14]);
    }

    #[test]
    fn a_stranger_with_the_number_of_the_leader_is_spared() {
        let mut stranger = entry(10, 1, 10);
        stranger.started = 6;
        let all = [stranger, entry(11, 10, 10), entry(12, 1, 12)];
        assert_eq!(found(&all, &[12]), [12]);
    }

    #[test]
    fn what_has_ended_is_no_member_but_its_children_are() {
        let mut ended = entry(10, 1, 10);
        ended.ended = true;
        assert_eq!(found(&[ended, entry(11, 10, 11)], &[]), [11]);
    }
}
