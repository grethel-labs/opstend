//! `xtask public` (G-6): no internal address and no forbidden name in the repository.

use std::net::{Ipv4Addr, Ipv6Addr};

use crate::finding::Finding;
use crate::tree::Input;

/// Files whose numbers are versions and checksums.
const GENERATED: [&str; 2] = ["Cargo.lock", "package-lock.json"];

fn internal_v4(address: Ipv4Addr) -> bool {
    let [first, second, ..] = address.octets();
    let shared = first == 100 && (64..128).contains(&second);
    address.is_private() || address.is_link_local() || shared
}

fn internal_v6(address: Ipv6Addr) -> bool {
    address.is_unique_local() || address.is_unicast_link_local()
}

fn has_internal_address(line: &str) -> bool {
    let tokens = line.split(|c: char| !(c.is_ascii_hexdigit() || c == '.' || c == ':'));
    tokens.map(|t| t.trim_end_matches(['.', ':'])).any(|token| {
        let mut parts = token.split(':');
        let v4 = parts
            .next()
            .is_some_and(|t| t.parse().is_ok_and(internal_v4));
        v4 || token.parse().is_ok_and(internal_v6)
    })
}

/// `name` as a whole word, without regard to case.
fn has_word(line: &str, name: &str) -> bool {
    let (line, name) = (line.to_lowercase(), name.to_lowercase());
    let free = |c: Option<char>| !c.is_some_and(char::is_alphanumeric);
    line.match_indices(&name).any(|(at, _)| {
        let before = line.get(..at).and_then(|s| s.chars().last());
        let after = line.get(at + name.len()..).and_then(|s| s.chars().next());
        free(before) && free(after)
    })
}

/// One name per line or comma; `#` starts a comment line.
pub(crate) fn names(text: &str) -> Vec<String> {
    let lines = text.lines().filter(|l| !l.trim_start().starts_with('#'));
    lines
        .flat_map(|l| l.split(','))
        .map(str::trim)
        .filter(|n| !n.is_empty())
        .map(str::to_owned)
        .collect()
}

/// A finding never repeats what it found, so that logs stay clean.
pub(crate) fn check(input: &Input, forbidden: &[String]) -> Vec<Finding> {
    let mut found = Vec::new();
    let files = input
        .head
        .iter()
        .filter(|(path, _)| !GENERATED.iter().any(|g| path.ends_with(g)));
    for (file, text) in files {
        for (index, line) in text.lines().enumerate() {
            if has_internal_address(line) {
                found.push(Finding::new("G-6", file, index + 1, "an internal address"));
            }
            let hits = forbidden
                .iter()
                .enumerate()
                .filter(|(_, name)| has_word(line, name));
            found.extend(hits.map(|(n, _)| {
                Finding::new(
                    "G-6",
                    file,
                    index + 1,
                    format!("forbidden name number {}", n + 1),
                )
            }));
        }
        if let Some((n, _)) = forbidden
            .iter()
            .enumerate()
            .find(|(_, name)| has_word(file, name))
        {
            found.push(Finding::new(
                "G-6",
                "a file path",
                0,
                format!("forbidden name number {}", n + 1),
            ));
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::{has_internal_address, has_word};

    #[test]
    fn private_addresses_are_found_and_example_ranges_are_not() {
        let private = [[10, 1, 2, 3], [192, 168, 0, 1], [100, 64, 0, 9]];
        for octets in private {
            let line = format!("at {}.", octets.map(|o| o.to_string()).join("."));
            assert!(has_internal_address(&line), "{line}");
        }
        for line in [
            "192.0.2.7",
            "2001:db8::1",
            "127.0.0.1",
            "version 1.10.1.2.3",
            "a::b",
            "12:30:00",
        ] {
            assert!(!has_internal_address(line), "{line}");
        }
        assert!(has_internal_address(&["fd12", "", "1"].join(":")));
    }

    #[test]
    fn a_name_counts_as_a_whole_word() {
        assert!(has_word("at Secretco.", "secretco"));
        assert!(!has_word("secretcorner", "secretco"));
    }
}
