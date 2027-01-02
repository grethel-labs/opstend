use std::io::{self, Write};
use std::sync::{Arc, Mutex};

use opstend_contracts::secret::Secret;
use tracing::level_filters::LevelFilter;

use super::{TEXT_MAX, causes, subscriber};
use crate::clock::SystemClock;
use crate::error::SysError;
use crate::redact::Redactor;

#[derive(Clone, Default)]
struct Out {
    written: Arc<Mutex<Vec<u8>>>,
    broken: Arc<Mutex<bool>>,
}

impl Write for Out {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if *self.broken.lock().unwrap() {
            return Err(io::ErrorKind::BrokenPipe.into());
        }
        self.written.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// The lines that `work` logs, without time and place.
fn logged(redactor: &Redactor, work: impl FnOnce(&Out)) -> Vec<String> {
    let out = Out::default();
    let clock = Arc::new(SystemClock::start());
    let subscriber = subscriber(clock, redactor.clone(), LevelFilter::INFO, out.clone());
    tracing::subscriber::with_default(subscriber, || work(&out));
    let written = String::from_utf8(out.written.lock().unwrap().clone()).unwrap();
    assert!(written.is_empty() || written.ends_with('\n'));
    let without = |line: &str| {
        let (_, rest) = line.split_once(r#""level":"#).unwrap();
        let (level, rest) = rest.split_once(r#","at":"#).unwrap();
        let (_, rest) = rest.split_once(',').unwrap();
        format!("{level} {}", rest.trim_end_matches('}'))
    };
    written.lines().map(without).collect()
}

fn ready() -> Redactor {
    let redactor = Redactor::default();
    let value = Secret::new("correct-horse".into());
    let number = Secret::new("4711".into());
    redactor.know(&[value, number]).unwrap();
    redactor
}

#[test]
fn a_line_has_time_level_place_and_typed_fields() {
    let out = Out::default();
    let clock = Arc::new(SystemClock::start());
    let subscriber = subscriber(clock, ready(), LevelFilter::INFO, out.clone());
    tracing::subscriber::with_default(subscriber, || {
        tracing::info!(
            size = 7_u64,
            below = -1_i64,
            part = 0.5,
            on = true,
            name = "a\nb",
            "done"
        );
    });
    let line = String::from_utf8(out.written.lock().unwrap().clone()).unwrap();
    let (start, rest) = line.split_once(r#"Z","unix_ms":"#).unwrap();
    assert!(start.starts_with(r#"{"time":"20"#), "{line}");
    let (_, rest) = rest.split_once(',').unwrap();
    let place = "crates/base/sys/src/log/tests.rs:";
    assert!(
        rest.starts_with(&format!(r#""level":"INFO","at":"{place}"#)),
        "{line}"
    );
    let fields =
        r#""message":"done","fields":{"below":-1,"name":"a\nb","on":true,"part":0.5,"size":7}}"#;
    assert!(line.ends_with(&format!("{fields}\n")), "{line}");
}

#[test]
fn a_line_carries_the_fields_of_the_spans_around_it_and_its_own_win() {
    let lines = logged(&ready(), |_| {
        let order = tracing::info_span!(
            "order",
            order = "a",
            step = 1,
            attempt = tracing::field::Empty
        );
        order.in_scope(|| {
            order.record("attempt", 2);
            tracing::info_span!("inner", step = 3).in_scope(|| tracing::warn!(size = 4, "x"));
        });
        tracing::debug!("below the level");
        tracing::info!("y");
    });
    assert_eq!(
        lines,
        [
            r#""WARN" "message":"x","fields":{"attempt":2,"order":"a","size":4,"step":3"#,
            r#""INFO" "message":"y","fields":{"#,
        ]
    );
}

#[test]
fn no_secret_gets_into_a_line_whatever_way_it_takes() {
    let secret = "correct-horse";
    let error = SysError::File {
        action: "open",
        path: "/x".into(),
        source: io::Error::other(secret),
    };
    let lines = logged(&ready(), |_| {
        let span = tracing::info_span!("s", a = secret, late = tracing::field::Empty);
        span.record("late", secret);
        span.in_scope(
            || tracing::info!(b = %secret, c = ?secret, d = 4711, e = -4711, "m {secret}"),
        );
        tracing::info!(error = %causes(&error));
        tracing::info!(error = &error as &dyn std::error::Error);
    });
    assert_eq!(
        lines,
        [
            r#""INFO" "message":"m [hidden]","fields":{"a":"[hidden]","b":"[hidden]","c":"\"[hidden]\"","d":"[hidden]","e":-4711,"late":"[hidden]""#,
            r#""INFO" "message":null,"fields":{"error":"cannot open /x: [hidden]""#,
            r#""INFO" "message":null,"fields":{"error":"cannot open /x: [hidden]""#,
        ]
    );
}

#[test]
fn before_the_secrets_are_known_only_names_and_switches_leave() {
    let lines = logged(&Redactor::default(), |_| {
        tracing::info!(name = "text", size = 7, on = true, "free text");
    });
    let expected = r#""INFO" "message":null,"fields":{"name":null,"on":true,"size":null"#;
    assert_eq!(lines, [expected]);
}

#[test]
fn nobody_else_gets_a_text_out_by_naming_it_like_the_place_of_a_panic() {
    let lines = logged(&Redactor::default(), |_| tracing::info!(panic_at = "text"));
    let expected = r#""INFO" "message":null,"fields":{"panic_at":null"#;
    assert_eq!(lines, [expected]);
}

#[test]
fn a_long_text_is_cut_after_its_secrets_are_hidden() {
    let text = format!("{}correct-horse", "ä".repeat(TEXT_MAX / 2 - 3));
    let lines = logged(&ready(), |_| tracing::info!(text));
    let line = lines.first().unwrap();
    assert!(
        line.ends_with("ää[hidde…\""),
        "{}",
        &line.chars().rev().take(20).collect::<String>()
    );
}

#[test]
fn lines_that_could_not_be_written_are_counted_in_the_next_one() {
    let lines = logged(&ready(), |out| {
        *out.broken.lock().unwrap() = true;
        tracing::info!("lost");
        tracing::info!("lost");
        *out.broken.lock().unwrap() = false;
        tracing::info!("a");
        tracing::info!("b");
    });
    assert_eq!(
        lines,
        [
            r#""INFO" "lost_before":2,"message":"a","fields":{"#,
            r#""INFO" "message":"b","fields":{"#,
        ]
    );
}

/// A process of its own, because the log and the hook are global.
#[test]
fn a_panic_before_the_secrets_are_known_shows_its_place_and_not_its_text() {
    let out = Out::default();
    let clock = Arc::new(SystemClock::start());
    super::install(clock, Redactor::default(), LevelFilter::INFO, out.clone()).unwrap();
    let ended = std::panic::catch_unwind(|| panic!("with correct-horse"));
    assert!(ended.is_err());
    let line = String::from_utf8(out.written.lock().unwrap().clone()).unwrap();
    let place = r#""at":"crates/base/sys/src/log/tests.rs:"#;
    assert!(line.contains(place), "{line}");
    assert!(line.contains(r#""fields":{"panic":null}"#), "{line}");
    assert!(!line.contains("horse"), "{line}");
}

/// A process of its own, because both are global.
#[test]
fn a_panic_is_a_line_of_the_log_and_nothing_else() {
    let out = Out::default();
    let clock = Arc::new(SystemClock::start());
    super::install(clock.clone(), ready(), LevelFilter::INFO, out.clone()).unwrap();
    let again = super::install(clock, ready(), LevelFilter::INFO, out.clone());
    assert!(again.is_err());
    let ended = std::panic::catch_unwind(|| panic!("with correct-horse"));
    assert!(ended.is_err());
    let line = String::from_utf8(out.written.lock().unwrap().clone()).unwrap();
    assert_eq!(line.lines().count(), 1);
    assert!(
        line.contains(r#""message":"panic","fields":{"panic":"with [hidden]"}"#),
        "{line}"
    );
}
