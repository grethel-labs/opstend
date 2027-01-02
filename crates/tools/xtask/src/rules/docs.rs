//! D-3: a relative link in a document leads to a file.

use crate::finding::Finding;
use crate::tree::Input;

/// The path a link of `file` points to, from the repository root.
fn resolve(file: &str, link: &str) -> String {
    let mut parts: Vec<&str> = file.split('/').collect();
    parts.pop();
    for part in link.split('/') {
        match part {
            "." | "" => {}
            ".." => {
                parts.pop();
            }
            name => parts.push(name),
        }
    }
    parts.join("/")
}

fn links(line: &str) -> impl Iterator<Item = &str> {
    line.split("](")
        .skip(1)
        .filter_map(|rest| rest.split_once(')'))
        .map(|(link, _)| link)
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = Vec::new();
    for (file, text) in input.head.with_suffix(&[".md"]) {
        let mut fenced = false;
        for (index, line) in text.lines().enumerate() {
            fenced ^= line.trim_start().starts_with("```");
            let local = links(line).filter(|l| {
                !fenced && !l.contains("://") && !l.starts_with('#') && !l.starts_with("mailto:")
            });
            for link in local {
                let target = resolve(file, link.split('#').next().unwrap_or(link));
                let folder = format!("{target}/");
                if input.head.get(&target).is_none() && input.head.below(&folder).next().is_none() {
                    found.push(Finding::new(
                        "D-3",
                        file,
                        index + 1,
                        format!("dead link `{link}`"),
                    ));
                }
            }
        }
    }
    found
}
