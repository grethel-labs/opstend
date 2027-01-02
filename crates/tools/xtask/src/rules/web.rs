//! W-10 literal colours, D-1 notes in TypeScript.

use super::rust::notes;
use crate::finding::Finding;
use crate::source::{Language, lines};
use crate::tree::Input;

/// `#rgb` to `#rrggbbaa`, or a colour function.
fn is_colour(text: &str) -> bool {
    let hex = text.split('#').skip(1).any(|rest| {
        let digits = rest.chars().take_while(char::is_ascii_hexdigit).count();
        let ends = !rest
            .chars()
            .nth(digits)
            .is_some_and(|c| c.is_alphanumeric() || c == '_' || c == '-');
        matches!(digits, 3 | 4 | 6 | 8) && ends
    });
    hex || ["rgb(", "rgba(", "hsl(", "hsla(", "oklch("]
        .iter()
        .any(|f| text.contains(f))
}

pub(super) fn check(input: &Input) -> Vec<Finding> {
    let mut found = Vec::new();
    let sources = input.head.with_suffix(&[".ts", ".tsx", ".css"]);
    for (file, text) in sources.filter(|(file, _)| file.starts_with("web/")) {
        let source = lines(text, Language::TypeScript);
        found.extend(notes(file, &source));
        let component = file.starts_with("web/src/") && !file.contains(".test.");
        let coloured = source.iter().enumerate().filter(|(_, l)| {
            component && (is_colour(&l.strings) || file.ends_with(".css") && is_colour(&l.code))
        });
        let text = "a literal colour; use a token of the design library";
        found.extend(coloured.map(|(index, _)| Finding::new("W-10", file, index + 1, text)));
    }
    found
}
