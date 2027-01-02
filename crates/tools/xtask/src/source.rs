//! Splits Rust and TypeScript into code, comments and string contents, line by line.
//! Regular expression literals of TypeScript are not recognised.

#[derive(Debug, Default, Clone)]
pub(crate) struct Line {
    /// The code, with the contents of string and character literals left out.
    pub(crate) code: String,
    pub(crate) comment: String,
    pub(crate) strings: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Language {
    Rust,
    TypeScript,
}

#[derive(Clone, Copy)]
enum State {
    Code,
    LineComment,
    BlockComment(u32),
    Quoted(char),
    Raw(usize),
}

struct Lexer {
    chars: Vec<char>,
    at: usize,
    language: Language,
    state: State,
    lines: Vec<Line>,
    line: Line,
}

impl Lexer {
    fn peek(&self, ahead: usize) -> Option<char> {
        self.chars.get(self.at.saturating_add(ahead)).copied()
    }

    fn skip(&mut self, count: usize) {
        self.at = self.at.saturating_add(count);
    }

    /// The number of `#` of a raw string that starts here, such as `r#"` or `br"`.
    fn raw_start(&self) -> Option<(usize, usize)> {
        let joined = self
            .line
            .code
            .chars()
            .last()
            .is_some_and(|c| c.is_alphanumeric() || c == '_');
        let prefix = usize::from(matches!(self.peek(0), Some('b' | 'c')));
        if joined || self.language != Language::Rust || self.peek(prefix) != Some('r') {
            return None;
        }
        let mut hashes = 0;
        while self.peek(prefix + 1 + hashes) == Some('#') {
            hashes += 1;
        }
        (self.peek(prefix + 1 + hashes) == Some('"')).then_some((hashes, prefix + 2 + hashes))
    }

    /// Whether `'` starts a character literal and not a lifetime.
    fn is_char_literal(&self) -> bool {
        self.peek(1) == Some('\\') || self.peek(2) == Some('\'')
    }

    fn code(&mut self, c: char) {
        if let Some((hashes, length)) = self.raw_start() {
            self.line.code.push('"');
            self.state = State::Raw(hashes);
            return self.skip(length);
        }
        let quote = match (c, self.language) {
            ('"', _) => true,
            ('\'', Language::Rust) => self.is_char_literal(),
            ('\'' | '`', Language::TypeScript) => true,
            _ => false,
        };
        match (c, self.peek(1)) {
            ('/', Some('/')) => self.state = State::LineComment,
            ('/', Some('*')) => self.state = State::BlockComment(1),
            _ => {
                self.line.code.push(c);
                if quote {
                    self.state = State::Quoted(c);
                }
                return self.skip(1);
            }
        }
        self.skip(2);
    }

    fn comment(&mut self, c: char, depth: u32) {
        let nests = self.language == Language::Rust;
        match (c, self.peek(1)) {
            ('*', Some('/')) => {
                self.state = if depth > 1 {
                    State::BlockComment(depth - 1)
                } else {
                    State::Code
                };
                self.skip(2);
            }
            ('/', Some('*')) if nests => {
                self.state = State::BlockComment(depth.saturating_add(1));
                self.skip(2);
            }
            _ => {
                self.line.comment.push(c);
                self.skip(1);
            }
        }
    }

    fn quoted(&mut self, c: char, quote: char) {
        if c == '\\' {
            self.line
                .strings
                .extend(self.peek(1).filter(|n| *n != '\n'));
            let keeps_newline = self.peek(1) == Some('\n');
            return self.skip(if keeps_newline { 1 } else { 2 });
        }
        if c == quote {
            self.line.code.push(c);
            self.line.strings.push(' ');
            self.state = State::Code;
        } else {
            self.line.strings.push(c);
        }
        self.skip(1);
    }

    fn raw(&mut self, c: char, hashes: usize) {
        let ends = c == '"' && (1..=hashes).all(|i| self.peek(i) == Some('#'));
        if ends {
            self.line.code.push('"');
            self.state = State::Code;
            self.skip(1 + hashes);
        } else {
            self.line.strings.push(c);
            self.skip(1);
        }
    }

    fn step(&mut self, c: char) {
        if c == '\n' {
            if matches!(self.state, State::LineComment) {
                self.state = State::Code;
            }
            self.lines.push(std::mem::take(&mut self.line));
            return self.skip(1);
        }
        match self.state {
            State::Code => self.code(c),
            State::LineComment => {
                self.line.comment.push(c);
                self.skip(1);
            }
            State::BlockComment(depth) => self.comment(c, depth),
            State::Quoted(quote) => self.quoted(c, quote),
            State::Raw(hashes) => self.raw(c, hashes),
        }
    }
}

/// The lines of a source file; index 0 is line 1.
pub(crate) fn lines(text: &str, language: Language) -> Vec<Line> {
    let mut lexer = Lexer {
        chars: text.chars().collect(),
        at: 0,
        language,
        state: State::Code,
        lines: Vec::new(),
        line: Line::default(),
    };
    while let Some(c) = lexer.peek(0) {
        lexer.step(c);
    }
    lexer.lines.push(lexer.line);
    lexer.lines
}

#[cfg(test)]
mod tests {
    use super::{Language, lines};

    #[test]
    fn strings_and_comments_are_not_code() {
        let text = "let a = \"// x\"; // y\n/* z /* n */ */ let b = r#\"q\"q\"#;\nfn f<'a>(c: char) { let d = '{'; }";
        let found = lines(text, Language::Rust);
        let code: Vec<&str> = found.iter().map(|l| l.code.trim()).collect();
        assert_eq!(
            code,
            [
                "let a = \"\";",
                "let b = \"\";",
                "fn f<'a>(c: char) { let d = ''; }"
            ]
        );
        assert_eq!(found.first().map(|l| l.comment.trim()), Some("y"));
    }

    #[test]
    fn typescript_quotes_are_strings() {
        let found = lines("const a = '#fff' + `x`; // c", Language::TypeScript);
        assert_eq!(found.first().map(|l| l.strings.trim()), Some("#fff x"));
    }
}
