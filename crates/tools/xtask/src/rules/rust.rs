//! G-5 file size, R-9 dropped errors, R-16 `select!`, R-8 proof types, D-1 notes.

use crate::finding::Finding;
use crate::source::{Language, Line, lines};
use crate::tree::Input;

const FILE_LINES: usize = 400;

fn is_test_file(path: &str) -> bool {
    path.split('/').any(|part| part == "tests")
        || path.ends_with("_tests.rs")
        || path.ends_with("/tests.rs")
}

/// The lines of code of a file without its `#[cfg(test)]` modules.
fn code_lines(source: &[Line]) -> usize {
    let mut count = 0;
    let mut waiting = false;
    let mut depth = 0_usize;
    for line in source {
        let code = line.code.trim();
        let opens = code.matches('{').count();
        let closes = code.matches('}').count();
        if depth > 0 {
            depth = (depth + opens).saturating_sub(closes);
        } else if code.starts_with("#[cfg(test)]") {
            waiting = true;
        } else if waiting && opens > 0 {
            waiting = false;
            depth = opens.saturating_sub(closes);
        } else if waiting && code.ends_with(';') {
            waiting = false;
        } else if !waiting && !code.is_empty() {
            count += 1;
        }
    }
    count
}

/// The comment right above a line, and on it.
fn comment_above(source: &[Line], index: usize) -> String {
    let above = source
        .iter()
        .take(index)
        .rev()
        .take_while(|l| l.code.trim().is_empty() && !l.comment.is_empty());
    let own = source.get(index).map(|l| l.comment.as_str());
    above
        .map(|l| l.comment.as_str())
        .chain(own)
        .collect::<Vec<_>>()
        .join("\n")
}

fn selects(file: &str, source: &[Line]) -> Vec<Finding> {
    let lines = source
        .iter()
        .enumerate()
        .filter(|(_, l)| l.code.contains("select!"));
    lines
        .filter(|(index, _)| !comment_above(source, *index).contains("cancel safe:"))
        .map(|(index, _)| {
            Finding::new(
                "R-16",
                file,
                index + 1,
                "select! without `// cancel safe: why`",
            )
        })
        .collect()
}

/// `Err(_)`, `if let Ok` and `let Ok(..) else` turn an error into silence. Clippy reports the methods that do.
fn dropped(file: &str, source: &[Line]) -> Vec<Finding> {
    let silent = |code: &str| code.contains("Err(_)") || code.contains("let Ok(");
    let lines = source.iter().enumerate();
    lines
        .filter(|(_, l)| silent(&l.code))
        .map(|(index, _)| Finding::new("R-9", file, index + 1, "the error is dropped: name it"))
        .collect()
}

/// A type below the line `// proof` may not be made from outside.
fn proofs(file: &str, source: &[Line]) -> Vec<Finding> {
    let mut found = Vec::new();
    let marks = source
        .iter()
        .enumerate()
        .filter(|(_, l)| l.comment.trim() == "proof");
    for (start, _) in marks {
        let mut declared = None;
        for (index, line) in source.iter().enumerate().skip(start) {
            let code = line.code.trim();
            if code.starts_with("#[derive")
                && (code.contains("Default") || code.contains("Deserialize"))
            {
                found.push(Finding::new(
                    "R-8",
                    file,
                    index + 1,
                    "a proof has no Default or Deserialize",
                ));
            }
            if declared.is_none() {
                declared = type_name(code);
            }
            if declared.is_some()
                && code
                    .split_once(['{', '('])
                    .is_some_and(|(_, f)| f.trim_start().starts_with("pub "))
                || declared.is_some() && code.starts_with("pub ") && code.contains(':')
            {
                found.push(Finding::new(
                    "R-8",
                    file,
                    index + 1,
                    "the fields of a proof are private",
                ));
            }
            if declared.is_some() && (code.ends_with('}') || code.ends_with(';')) {
                break;
            }
        }
        found.extend(
            declared
                .iter()
                .flat_map(|name| hand_written(file, source, name)),
        );
    }
    found
}

fn type_name(code: &str) -> Option<String> {
    let mut words = code.split(|c: char| !(c.is_alphanumeric() || c == '_'));
    words.find(|w| *w == "struct" || *w == "enum")?;
    words.find(|w| !w.is_empty()).map(str::to_owned)
}

fn hand_written<'a>(
    file: &'a str,
    source: &'a [Line],
    name: &'a str,
) -> impl Iterator<Item = Finding> + 'a {
    let impls = source.iter().enumerate().filter(move |(_, l)| {
        let code = l.code.trim();
        let forbidden = code.contains("Default for") || code.contains("Deserialize<");
        code.starts_with("impl") && forbidden && code.split([' ', '<', '{']).any(|w| w == name)
    });
    impls.map(move |(index, _)| {
        Finding::new(
            "R-8",
            file,
            index + 1,
            "a proof has no Default or Deserialize",
        )
    })
}

/// A note for later (`TODO`, `FIXME`) carries an issue number.
pub(super) fn notes(file: &str, source: &[Line]) -> Vec<Finding> {
    let open_note = |comment: &str| {
        let words = comment.trim_start_matches(['/', '!', '*', ' ']);
        words.starts_with("TODO") || words.starts_with("FIXME")
    };
    let numbered = |c: &str| {
        c.split('#')
            .skip(1)
            .any(|r| r.starts_with(|d: char| d.is_ascii_digit()))
    };
    let lines = source.iter().enumerate();
    lines
        .filter(|(_, l)| open_note(&l.comment) && !numbered(&l.comment))
        .map(|(index, _)| Finding::new("D-1", file, index + 1, "TODO without an issue number"))
        .collect()
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = Vec::new();
    for (file, text) in input.head.with_suffix(&[".rs"]) {
        let source = lines(text, Language::Rust);
        let size = code_lines(&source);
        if size > FILE_LINES && !is_test_file(file) {
            found.push(Finding::new(
                "G-5",
                file,
                0,
                format!("{size} lines of code, at most {FILE_LINES}"),
            ));
        }
        found.extend(dropped(file, &source));
        found.extend(selects(file, &source));
        found.extend(proofs(file, &source));
        found.extend(notes(file, &source));
    }
    found
}

#[cfg(test)]
mod tests {
    use super::{Language, code_lines, lines};

    #[test]
    fn test_modules_comments_and_blank_lines_do_not_count() {
        let text =
            "fn a() {}\n\n// note\n#[cfg(test)]\nmod tests {\n    fn b() { }\n}\nfn c() {}\n";
        assert_eq!(code_lines(&lines(text, Language::Rust)), 2);
    }
}
