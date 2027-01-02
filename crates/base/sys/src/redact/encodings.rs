//! How a value may look when it stands in a text.

use std::collections::BTreeSet;

/// The value itself and its usual encodings.
pub(super) fn all(value: &str) -> BTreeSet<String> {
    let mut all = BTreeSet::from([value.to_owned(), hex(value), hex(value).to_uppercase()]);
    all.extend(json(value));
    all.extend(url(value));
    for before in 0..3 {
        let base64url = inside_base64url(value, before);
        all.insert(base64url.replace('-', "+").replace('_', "/"));
        all.insert(base64url);
    }
    all
}

fn hex(value: &str) -> String {
    value.bytes().map(|byte| format!("{byte:02x}")).collect()
}

/// As a string in JSON, in JSON inside JSON, and as Rust shows it with `Debug`.
fn json(value: &str) -> BTreeSet<String> {
    let debug = format!("{value:?}");
    let debug = debug.strip_prefix('"').and_then(|d| d.strip_suffix('"'));
    let once = escaped(value);
    let ascii = only_ascii(&once);
    let mut all = BTreeSet::from([
        escaped(&once),
        escaped(&ascii),
        once.replace('/', "\\/"),
        ascii.replace('/', "\\/"),
        ascii,
        once,
    ]);
    all.extend(debug.map(str::to_owned));
    all
}

fn escaped(value: &str) -> String {
    let escape = |letter: char| match letter {
        '"' | '\\' => format!("\\{letter}"),
        '\n' => "\\n".to_owned(),
        '\r' => "\\r".to_owned(),
        '\t' => "\\t".to_owned(),
        '\u{8}' => "\\b".to_owned(),
        '\u{c}' => "\\f".to_owned(),
        '\0'..' ' => format!("\\u{:04x}", u32::from(letter)),
        _ => letter.to_string(),
    };
    value.chars().map(escape).collect()
}

fn only_ascii(json: &str) -> String {
    let escape = |letter: char| -> String {
        if letter.is_ascii() {
            return letter.to_string();
        }
        let mut units = [0; 2];
        let units = letter.encode_utf16(&mut units).iter();
        units.map(|unit| format!("\\u{unit:04x}")).collect()
    };
    json.chars().map(escape).collect()
}

/// Encoders differ in what they leave as it is, in the case of the digits and in the space.
fn url(value: &str) -> BTreeSet<String> {
    let encode = |keep: &str, upper: bool| -> String {
        let escape = |letter: char| -> String {
            if letter.is_ascii_alphanumeric() || "-_.~".contains(letter) || keep.contains(letter) {
                return letter.to_string();
            }
            let mut bytes = [0; 4];
            let bytes = letter.encode_utf8(&mut bytes).bytes();
            let digits: String = bytes.map(|byte| format!("%{byte:02x}")).collect();
            if upper { digits.to_uppercase() } else { digits }
        };
        value.chars().map(escape).collect()
    };
    let mut all = BTreeSet::new();
    for upper in [true, false] {
        // As a part, as a path, as browsers do it.
        for keep in ["", "/", "!*'()"] {
            all.insert(encode(keep, upper));
        }
        all.insert(encode("", upper).replace("%20", "+"));
    }
    all
}

const LETTERS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

/// The letters that this value alone decides when `before` bytes stand in front of it.
fn inside_base64url(value: &str, before: usize) -> String {
    let mut bytes = vec![0; before];
    bytes.extend(value.bytes());
    let byte = |at: usize| u16::from(bytes.get(at).copied().unwrap_or_default());
    let letter = |number: usize| {
        let bit = number * 6;
        let two = byte(bit / 8) << 8 | byte(bit / 8 + 1);
        let six = usize::from(two >> (10 - bit % 8) & 63);
        LETTERS.get(six).copied().map(char::from)
    };
    let own = (before * 8).div_ceil(6)..bytes.len() * 8 / 6;
    own.filter_map(letter).collect()
}
