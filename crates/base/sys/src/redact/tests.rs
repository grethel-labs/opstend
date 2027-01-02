use opstend_contracts::secret::Secret;

use super::{HIDDEN, LINE_MAX, Redactor, VALUES_MAX};

/// Has something to encode in every encoding.
const VALUE: &str = "pä\"ss/w+rd &\\x";

fn knows(values: &[&str]) -> Redactor {
    let values: Vec<Secret> = values.iter().map(|v| Secret::new((*v).into())).collect();
    let redactor = Redactor::default();
    redactor.know(&values).unwrap();
    redactor
}

fn redacted(redactor: &Redactor, text: &str) -> String {
    redactor.text(text).unwrap().into_owned()
}

#[test]
fn no_text_passes_before_the_values_are_known() {
    assert!(Redactor::default().text("harmless").is_none());
}

#[test]
fn after_an_error_no_text_passes_either() {
    let redactor = knows(&[]);
    let many: Vec<Secret> = (0..=VALUES_MAX)
        .map(|n| Secret::new(format!("value-{n:09}")))
        .collect();
    assert!(redactor.know(&many).is_err());
    assert!(redactor.text("harmless").is_none());
    redactor.know(many.iter().take(VALUES_MAX)).unwrap();
    assert_eq!(redacted(&redactor, "value-000000007"), HIDDEN);
}

/// Made with Python, so that the encodings are not checked against themselves.
#[test]
fn a_value_is_hidden_in_every_usual_encoding() {
    let redactor = knows(&[VALUE]);
    for text in [
        "pä\"ss/w+rd &\\x",
        // urllib.parse.quote(v, safe=''), the same in small letters, quote(v), quote_plus(v)
        "p%C3%A4%22ss%2Fw%2Brd%20%26%5Cx",
        "p%c3%a4%22ss%2fw%2brd%20%26%5cx",
        "p%C3%A4%22ss/w%2Brd%20%26%5Cx",
        "p%C3%A4%22ss%2Fw%2Brd+%26%5Cx",
        // json.dumps(v, ensure_ascii=False), json.dumps(v), both again inside JSON
        "pä\\\"ss/w+rd &\\\\x",
        "p\\u00e4\\\"ss/w+rd &\\\\x",
        "pä\\\\\\\"ss/w+rd &\\\\\\\\x",
        "p\\\\u00e4\\\\\\\"ss/w+rd &\\\\\\\\x",
        // v.encode().hex()
        "70c3a42273732f772b726420265c78",
        "70C3A42273732F772B726420265C78",
        // base64.b64encode(v), b64encode(b'u:' + v + b'!'), b64encode(b'u' + v)
        "cMOkInNzL3crcmQgJlx4",
    ] {
        let line = format!("before {text} after");
        assert_eq!(
            redacted(&redactor, &line),
            "before [hidden] after",
            "{text}"
        );
    }
}

/// Inside a longer Base64 text the letters depend on what stands before the value.
#[test]
fn a_value_is_hidden_inside_a_longer_base64_text() {
    let redactor = knows(&["correct-horse"]);
    for (text, rest) in [
        // base64.b64encode(b'a:correct-horse'), b'ab:correct-horse', b'abc:correct-horse!'
        ("YTpjb3JyZWN0LWhvcnNl", "YTp[hidden]"),
        ("YWI6Y29ycmVjdC1ob3JzZQ==", "YWI6[hidden]Q=="),
        ("YWJjOmNvcnJlY3QtaG9yc2Uh", "YWJjOm[hidden]Uh"),
    ] {
        assert_eq!(redacted(&redactor, text), rest, "{text}");
    }
    // The two alphabets differ.
    let redactor = knows(&["\u{3ff}\u{3ff}\u{3ff}\u{3ff}\u{3ff}?>>>>"]);
    for text in ["z7/Pv8+/z7/Pvz8+Pj4+", "z7_Pv8-_z7_Pvz8-Pj4-"] {
        assert_eq!(redacted(&redactor, text), HIDDEN);
    }
}

#[test]
fn each_line_of_a_long_value_is_hidden_alone() {
    let redactor = knows(&["first-line-1\r\nsecond-line-2\nend\n"]);
    assert_eq!(redacted(&redactor, "> second-line-2"), "> [hidden]");
    assert_eq!(redacted(&redactor, "the end"), "the end");
}

#[test]
fn a_short_value_is_hidden_only_where_it_stands_alone() {
    let redactor = knows(&["1234567", "", "12345678"]);
    assert_eq!(redacted(&redactor, "1234567"), HIDDEN);
    assert_eq!(redacted(&redactor, "x1234567"), "x1234567");
    assert_eq!(redacted(&redactor, "x12345678"), "x[hidden]");
    assert_eq!(redacted(&redactor, ""), "");
}

#[test]
fn values_that_overlap_are_hidden_together() {
    let redactor = knows(&["abcdefgh-one", "one-ijklmnop", "abcdefgh"]);
    assert_eq!(redacted(&redactor, "<abcdefgh-one-ijklmnop>"), "<[hidden]>");
    assert_eq!(redacted(&redactor, "<abcdefgh-two>"), "<[hidden]-two>");
}

#[test]
fn what_looks_like_a_key_is_hidden_although_nobody_knows_it() {
    let redactor = knows(&[]);
    // Put together here, so that no scanner takes them for real ones.
    let long = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0";
    let upper = long.to_uppercase();
    let code = "QQQQ SYQC YQ5R QWZQ FPG9 SCRG WPUG PZYS NZS2 3V9C CRYD PK8Q ARC0 SMJV XUH";
    let begin = "-----BEGIN EC PRIVATE";
    for (text, rest) in [
        (
            format!("{begin} KEY-----\nMIG\n-----END EC PRIVATE KEY-----, more"),
            "[hidden], more",
        ),
        (format!("{begin} KEY-----\nMIG"), "[hidden]"),
        (format!("AGE-SECRET-KEY-1{upper}"), "[hidden]"),
        (format!("AGE-SECRET-KEY-PQ-1{upper}."), "[hidden]."),
        (format!("code OPSTEND1 {code}."), "code [hidden]."),
        (
            format!("code opstend1-{}", code.replace(' ', "-").to_lowercase()),
            "code [hidden]",
        ),
        (
            format!("token eyJ{long}.eyJ{long}.{long} end"),
            "token [hidden] end",
        ),
        (format!("hvs.{long}"), "[hidden]"),
        (
            format!("token=s.{}", long.replace('0', "")),
            "token=[hidden]",
        ),
        (format!("ghp_{long}"), "[hidden]"),
        (format!("github_pat_{long}"), "[hidden]"),
        (format!("glpat-{long}"), "[hidden]"),
        (format!("sk-proj-{long}"), "[hidden]"),
        (format!("xoxb-{long}"), "[hidden]"),
        (
            format!("PVEAPIToken=root@pam!x={long}"),
            "PVEAPIToken=[hidden]",
        ),
        (
            format!("curl -H 'Authorization: Basic {long}=='"),
            "curl -H 'Authorization: Basic [hidden]'",
        ),
        (
            format!(r#"{{"authorization":"Bearer {long}"}}"#),
            r#"{"authorization":"Bearer [hidden]"}"#,
        ),
        (format!("bearer {long}"), "bearer [hidden]"),
        (
            "postgres://app:pass@db/x".to_owned(),
            "postgres://app:[hidden]@db/x",
        ),
    ] {
        assert_eq!(redacted(&redactor, &text), rest, "{text}");
    }
}

#[test]
fn ordinary_text_stays_as_it_is() {
    let redactor = knows(&["not-in-there"]);
    for text in [
        "image registry.example/app@sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "commit 2fdc377622535e6b45ccdd112ee71cececce49ad by app@example.com",
        "order 01999f3c-7c1e-7000-8000-000000000005 step 3",
        "https://example.com:8443/path?x=1@2 and http://[2001:db8::1]:80/",
        "basic authentication is off, bearer tokens too",
        "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
        "opstend1 is the first release and everybody may look at it, which takes some time",
        "disks.example.com is down; ask-someone-who-knows-about-it, task-force-of-the-network",
        "age1pq1qqqqsyqcyq5rqwzqfpg9scrgwpugpzysnzs23v9ccrydpk8qarc0smjvxuh",
    ] {
        assert_eq!(redacted(&redactor, text), text);
    }
}

fn in_pieces(redactor: &Redactor, pieces: &[&[u8]]) -> Vec<String> {
    let mut output = redactor.output();
    let mut seen: Vec<String> = pieces.iter().map(|p| output.push(p).unwrap()).collect();
    seen.push(output.finish().unwrap());
    seen
}

#[test]
fn a_value_cut_in_two_anywhere_is_hidden() {
    let redactor = knows(&["correct-horse"]);
    let text = "password: correct-horse\nnext line\nlast";
    for cut in 0..=text.len() {
        let (one, two) = text.as_bytes().split_at(cut);
        let seen = in_pieces(&redactor, &[one, two]).concat();
        assert_eq!(seen, "password: [hidden]\nnext line\nlast", "{cut}");
    }
}

#[test]
fn whole_lines_leave_at_once() {
    let redactor = knows(&[]);
    let seen = in_pieces(&redactor, &[b"one\ntw", b"o\n", "\u{e4}".as_bytes()]);
    assert_eq!(seen, ["one\n", "two\n", "", "\u{e4}"]);
}

#[test]
fn a_key_over_many_lines_is_hidden_also_if_its_end_is_late_or_missing() {
    let redactor = knows(&[]);
    let begin = b"x\n-----BEGIN RSA PRIVATE KEY-----\nMIIE\n";
    let end = b"AAAA\n-----END RSA PRIVATE KEY-----\ny\n";
    let seen = in_pieces(&redactor, &[begin, end]);
    assert_eq!(seen, ["x\n", "[hidden]\ny\n", ""]);
    let seen = in_pieces(&redactor, &[begin, b"AAAA\n"]);
    assert_eq!(seen, ["x\n", "", "[hidden]"]);
}

#[test]
fn a_line_without_end_is_dropped_and_not_kept_for_ever() {
    let redactor = knows(&[]);
    let half = vec![b'x'; LINE_MAX / 2 + 1];
    let seen = in_pieces(&redactor, &[b"a\n", &half, &half, &half, b"x\nb\n"]);
    assert_eq!(seen, ["a\n", "", "[hidden]", "", "\nb\n", ""]);
}

#[test]
fn an_output_that_began_before_the_values_were_known_stays_closed() {
    let redactor = Redactor::default();
    let mut output = redactor.output();
    assert!(output.push(b"first half of a secr").is_none());
    redactor.know(&[]).unwrap();
    assert!(output.push(b"et\n").is_none());
    assert!(output.finish().is_none());
}
