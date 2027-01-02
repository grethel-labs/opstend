//! The log of a process (R-21): one JSON object in each line, and every text in it went through the [`Redactor`].

use std::collections::BTreeMap;
use std::error::Error;
use std::fmt::{Debug, Display};
use std::io::{self, Write};
use std::sync::{Arc, Mutex, PoisonError};

use opstend_contracts::time::Time;
use serde::Serialize;
use tracing::field::{Field, Visit};
use tracing::level_filters::LevelFilter;
use tracing::span::{Attributes, Id, Record};
use tracing::{Event, Subscriber};
use tracing_subscriber::layer::{Context, Layer, SubscriberExt};
use tracing_subscriber::registry::LookupSpan;

use crate::clock::Clock;
use crate::error::SysError;
use crate::redact::Redactor;

/// A longer text is cut, after the secrets in it were hidden.
pub const TEXT_MAX: usize = 8 * 1024;

/// Only the hook for panics logs under this name.
const PANIC: &str = "opstend::panic";

/// An error with everything that caused it, for a field of the log: `error = %causes(&error)`.
pub fn causes(error: &dyn Error) -> impl Display {
    let mut text = error.to_string();
    let mut next = error.source();
    while let Some(cause) = next {
        text.push_str(": ");
        text.push_str(&cause.to_string());
        next = cause.source();
    }
    text
}

/// From now on every event of this process goes to `out`, and panics too. Once for each process.
pub fn install(
    clock: Arc<dyn Clock>,
    redactor: Redactor,
    level: LevelFilter,
    out: impl Write + Send + 'static,
) -> Result<(), SysError> {
    let subscriber = subscriber(clock, redactor, level, out);
    tracing::subscriber::set_global_default(subscriber)
        .map_err(|source| SysError::LogInstalled { source })?;
    // The hook of Rust would print the text of a panic as it is.
    std::panic::set_hook(Box::new(|panic| {
        let text = panic.payload_as_str();
        let panic_at = panic.location().map(ToString::to_string);
        tracing::error!(target: PANIC, panic = text, panic_at, "panic");
    }));
    Ok(())
}

fn subscriber(
    clock: Arc<dyn Clock>,
    redactor: Redactor,
    level: LevelFilter,
    out: impl Write + Send + 'static,
) -> impl Subscriber + Send + Sync {
    let out = Mutex::new(Sink { out, lost: 0 });
    let log = JsonLines {
        clock,
        redactor,
        out,
    };
    tracing_subscriber::registry().with(level).with(log)
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(untagged)]
enum Number {
    Unsigned(u64),
    Signed(i64),
    Part(f64),
}

#[derive(Debug, Clone, Serialize)]
#[serde(untagged)]
enum Shown {
    Switch(bool),
    Number(Number),
    Text(String),
    /// Not checked for secrets, so only the name of the field is shown.
    Unchecked(()),
}

/// What an event or a span says.
#[derive(Debug, Clone, Default)]
struct Said {
    /// Where a panic began.
    panic_at: Option<String>,
    message: Option<String>,
    fields: BTreeMap<&'static str, Shown>,
}

/// Collects fields, already without secrets.
struct Collect<'a> {
    redactor: &'a Redactor,
    said: &'a mut Said,
    /// The event comes from the hook for panics.
    of_panic: bool,
}

impl Collect<'_> {
    fn text(&mut self, field: &Field, text: &str) {
        let text = self.redactor.text(text).map(|text| cut(&text));
        if field.name() == "message" {
            self.said.message = text;
        } else {
            self.show(field, text.map_or(Shown::Unchecked(()), Shown::Text));
        }
    }

    /// A number may be a secret too, like a PIN.
    fn number(&mut self, field: &Field, number: Number, digits: &str) {
        match self.redactor.text(digits) {
            Some(text) if text == digits => self.show(field, Shown::Number(number)),
            _ => self.text(field, digits),
        }
    }

    fn show(&mut self, field: &Field, shown: Shown) {
        self.said.fields.insert(field.name(), shown);
    }
}

impl Visit for Collect<'_> {
    fn record_bool(&mut self, field: &Field, value: bool) {
        self.show(field, Shown::Switch(value));
    }

    fn record_u64(&mut self, field: &Field, value: u64) {
        self.number(field, Number::Unsigned(value), &value.to_string());
    }

    fn record_i64(&mut self, field: &Field, value: i64) {
        self.number(field, Number::Signed(value), &value.to_string());
    }

    fn record_f64(&mut self, field: &Field, value: f64) {
        self.number(field, Number::Part(value), &value.to_string());
    }

    fn record_str(&mut self, field: &Field, value: &str) {
        if self.of_panic && field.name() == "panic_at" {
            // A place in the code, as in every line: known before any secret is.
            self.said.panic_at = Some(value.to_owned());
        } else {
            self.text(field, value);
        }
    }

    fn record_error(&mut self, field: &Field, value: &(dyn Error + 'static)) {
        self.text(field, &causes(value).to_string());
    }

    fn record_debug(&mut self, field: &Field, value: &dyn Debug) {
        self.text(field, &format!("{value:?}"));
    }
}

fn cut(text: &str) -> String {
    if text.len() <= TEXT_MAX {
        return text.to_owned();
    }
    let (start, _) = text.split_at(text.floor_char_boundary(TEXT_MAX));
    format!("{start}…")
}

#[derive(Serialize)]
struct Line<'a> {
    time: Time,
    unix_ms: u64,
    level: &'a str,
    /// The file and the line in it.
    at: String,
    /// So many lines before this one could not be written.
    #[serde(skip_serializing_if = "Option::is_none")]
    lost_before: Option<u64>,
    message: Option<String>,
    fields: BTreeMap<&'a str, Shown>,
}

struct Sink<W> {
    out: W,
    lost: u64,
}

impl<W: Write> Sink<W> {
    fn write(&mut self, line: &mut Line<'_>) -> io::Result<()> {
        line.lost_before = (self.lost > 0).then_some(self.lost);
        let mut bytes = serde_json::to_vec(line)?;
        bytes.push(b'\n');
        self.out.write_all(&bytes)?;
        self.out.flush()
    }
}

struct JsonLines<W> {
    clock: Arc<dyn Clock>,
    redactor: Redactor,
    out: Mutex<Sink<W>>,
}

impl<W> JsonLines<W> {
    fn collect<'a>(&'a self, said: &'a mut Said) -> Collect<'a> {
        Collect {
            redactor: &self.redactor,
            said,
            of_panic: false,
        }
    }
}

impl<S, W> Layer<S> for JsonLines<W>
where
    S: Subscriber + for<'a> LookupSpan<'a>,
    W: Write + Send + 'static,
{
    fn on_new_span(&self, attributes: &Attributes<'_>, id: &Id, context: Context<'_, S>) {
        let mut said = Said::default();
        attributes.record(&mut self.collect(&mut said));
        if let Some(span) = context.span(id) {
            span.extensions_mut().insert(said);
        }
    }

    fn on_record(&self, id: &Id, values: &Record<'_>, context: Context<'_, S>) {
        if let Some(span) = context.span(id)
            && let Some(said) = span.extensions_mut().get_mut::<Said>()
        {
            values.record(&mut self.collect(said));
        }
    }

    fn on_event(&self, event: &Event<'_>, context: Context<'_, S>) {
        let mut said = Said::default();
        let spans = context.event_scope(event).into_iter();
        for span in spans.flat_map(|scope| scope.from_root()) {
            if let Some(around) = span.extensions().get::<Said>() {
                said.fields.extend(around.fields.clone());
            }
        }
        let place = event.metadata();
        let mut collect = self.collect(&mut said);
        collect.of_panic = place.target() == PANIC;
        event.record(&mut collect);
        let file = place.file().unwrap_or_else(|| place.target());
        let here = || format!("{file}:{}", place.line().unwrap_or_default());
        let mut line = Line {
            time: self.clock.now(),
            unix_ms: self.clock.unix_ms(),
            level: place.level().as_str(),
            at: said.panic_at.unwrap_or_else(here),
            lost_before: None,
            message: said.message,
            fields: said.fields,
        };
        let mut sink = self.out.lock().unwrap_or_else(PoisonError::into_inner);
        match sink.write(&mut line) {
            Ok(()) => sink.lost = 0,
            // There is no other place to tell it. The next line that arrives says how many are missing.
            Err(_source) => sink.lost = sink.lost.saturating_add(1),
        }
    }
}

#[cfg(test)]
mod tests;
