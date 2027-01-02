//! `xtask pr`: P-1 title, P-3 size, P-4 one honest box.

use std::num::ParseIntError;

use crate::finding::Finding;

const TYPES: [&str; 11] = [
    "feat", "fix", "perf", "refactor", "docs", "test", "build", "ci", "chore", "revert", "security",
];
/// The boxes of `.github/pull_request_template.md`.
pub(crate) const BOXES: [&str; 3] = [
    "Tested by hand on the real path",
    "Tested by tests only",
    "Not tested",
];
const LIMIT: u64 = 800;
/// Generated files, texts and examples do not count.
const UNCOUNTED: [&str; 6] = [
    "Cargo.lock",
    "package-lock.json",
    "/api/generated/",
    "/texts/",
    "/good/",
    "/bad/",
];

#[derive(Default)]
pub(crate) struct Pr {
    pub(crate) title: String,
    pub(crate) body: String,
    pub(crate) labels: String,
    /// `added<TAB>deleted<TAB>path` per line, as `git diff --numstat` writes it.
    pub(crate) numstat: String,
}

fn conventional(title: &str) -> bool {
    let Some((head, effect)) = title.split_once(": ") else {
        return false;
    };
    let head = head.strip_suffix('!').unwrap_or(head);
    let (kind, scope) = match head.split_once('(') {
        Some((kind, rest)) => (kind, rest.strip_suffix(')')),
        None => (head, Some("any")),
    };
    let named = scope
        .is_some_and(|s| !s.is_empty() && s.chars().all(|c| c.is_ascii_lowercase() || c == '-'));
    TYPES.contains(&kind) && named && !effect.trim().is_empty()
}

fn ticked(body: &str) -> usize {
    let lines = body.lines().map(str::trim);
    lines
        .filter_map(|l| {
            l.strip_prefix("- [x] ")
                .or_else(|| l.strip_prefix("- [X] "))
        })
        .filter(|rest| BOXES.iter().any(|b| rest.starts_with(b)))
        .count()
}

/// `git` writes `-` for a binary file, which has no lines.
fn number(column: &str) -> Result<u64, ParseIntError> {
    if column == "-" { Ok(0) } else { column.parse() }
}

fn changed_lines(numstat: &str) -> Result<u64, ParseIntError> {
    let mut sum = 0;
    for row in numstat.lines() {
        let mut parts = row.split('\t');
        let (Some(added), Some(deleted), Some(path)) = (parts.next(), parts.next(), parts.next())
        else {
            continue;
        };
        if !UNCOUNTED.iter().any(|g| path.contains(g)) {
            sum += number(added)? + number(deleted)?;
        }
    }
    Ok(sum)
}

pub(crate) fn check(pr: &Pr) -> Vec<Finding> {
    let mut found = Vec::new();
    if !conventional(&pr.title) {
        found.push(Finding::new(
            "P-1",
            "title",
            0,
            "use `type(scope): effect` of Conventional Commits",
        ));
    }
    let boxes = ticked(&pr.body);
    if boxes != 1 {
        found.push(Finding::new(
            "P-4",
            "body",
            0,
            format!("tick exactly one box, found {boxes}"),
        ));
    }
    let large = pr.labels.split([',', '\n']).any(|l| l.trim() == "large");
    let problem = match changed_lines(&pr.numstat) {
        Ok(size) => {
            (size > LIMIT && !large).then(|| format!("{size} changed lines need the label `large`"))
        }
        Err(error) => Some(format!("the sizes are unreadable: {error}")),
    };
    found.extend(problem.map(|text| Finding::new("P-3", "diff", 0, text)));
    found
}

#[cfg(test)]
mod tests {
    use super::{changed_lines, conventional, ticked};

    #[test]
    fn titles_follow_conventional_commits() {
        for good in [
            "feat: a",
            "fix(net): a port",
            "security!: a",
            "feat(web-app)!: a",
        ] {
            assert!(conventional(good), "{good}");
        }
        for bad in [
            "Update stuff",
            "fix : a",
            "fix(): a",
            "fix: ",
            "wip: a",
            "fix(net: a",
        ] {
            assert!(!conventional(bad), "{bad}");
        }
    }

    #[test]
    fn only_the_boxes_of_the_template_count() {
        assert_eq!(
            ticked("- [x] Not tested\n- [x] something else\n- [ ] Tested by tests only"),
            1
        );
    }

    #[test]
    fn generated_texts_examples_and_binary_files_do_not_count() {
        assert_eq!(
            changed_lines("1\t2\ta.rs\n9\t9\tweb/package-lock.json\n-\t-\timage.png"),
            Ok(3)
        );
        let data = "900\t0\tweb/src/texts/de.json\n900\t0\tcontracts/x/v1/good/a.json\n\
            900\t0\tcontracts/x/v1/bad/a.json";
        assert_eq!(changed_lines(data), Ok(0));
    }
}
