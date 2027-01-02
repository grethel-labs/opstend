//! Time as it is stored and signed: UTC, whole seconds.

use std::fmt;

use serde::{Deserialize, Serialize};

use crate::error::Malformed;
use crate::wire::as_text;

const DAY: i64 = 86_400;
/// `0000-01-01T00:00:00Z`.
const FIRST: i64 = -62_167_219_200;
/// `9999-12-31T23:59:59Z`.
const LAST: i64 = 253_402_300_799;
const WHAT: Malformed = Malformed::Form { what: "time" };

/// Seconds since 1970 in UTC. As text `2030-01-02T03:04:05Z` and nothing else (RFC 3339).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Time(i64);

impl Time {
    /// A time from seconds since 1970; refused outside the years 0 to 9999.
    pub fn from_unix(seconds: i64) -> Result<Self, Malformed> {
        if (FIRST..=LAST).contains(&seconds) {
            Ok(Self(seconds))
        } else {
            Err(WHAT)
        }
    }

    /// The nearest time of the years 0 to 9999, for reading a clock, which must not fail.
    ///
    /// A limited time is no good time. Whether the clock can be believed is said by the port `Time`
    /// (`plausible`), and deadlines and proofs go by that.
    #[must_use]
    pub fn clamped(seconds: i64) -> Self {
        Self(seconds.clamp(FIRST, LAST))
    }

    /// Seconds since 1970.
    #[must_use]
    pub fn unix(self) -> i64 {
        self.0
    }

    /// The time after this duration, at most the end of the year 9999.
    #[must_use]
    pub fn after(self, duration: Seconds) -> Self {
        Self(self.0.saturating_add(i64::from(duration.0)).min(LAST))
    }
}

/// Days since 1970 of a date of the Gregorian calendar.
fn days(year: i64, month: i64, day: i64) -> i64 {
    // The year begins in March, so the leap day is its last day.
    let year = if month <= 2 { year - 1 } else { year };
    let (era, in_era) = (year.div_euclid(400), year.rem_euclid(400));
    let in_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    era * 146_097 + in_era * 365 + in_era / 4 - in_era / 100 + in_year - 719_468
}

/// The date of a day since 1970: the inverse of [`days`].
fn date(day: i64) -> (i64, i64, i64) {
    let day = day + 719_468;
    let (era, in_era) = (day.div_euclid(146_097), day.rem_euclid(146_097));
    let of_era = (in_era - in_era / 1460 + in_era / 36_524 - in_era / 146_096) / 365;
    let in_year = in_era - (365 * of_era + of_era / 4 - of_era / 100);
    let shifted = (5 * in_year + 2) / 153;
    let month = (shifted + 2) % 12 + 1;
    let year = era * 400 + of_era + i64::from(month <= 2);
    (year, month, in_year - (153 * shifted + 2) / 5 + 1)
}

impl TryFrom<&str> for Time {
    type Error = Malformed;

    fn try_from(text: &str) -> Result<Self, Malformed> {
        let mut values = [0_i64; 6];
        let mut rest = text;
        let shape = [(4, '-'), (2, '-'), (2, 'T'), (2, ':'), (2, ':'), (2, 'Z')];
        for (value, (length, end)) in values.iter_mut().zip(shape) {
            let (digits, tail) = rest.split_once(end).ok_or(WHAT)?;
            if digits.len() != length || !digits.bytes().all(|b| b.is_ascii_digit()) {
                return Err(WHAT);
            }
            *value = digits
                .bytes()
                .fold(0, |sum, b| sum * 10 + i64::from(b - b'0'));
            rest = tail;
        }
        let [year, month, day, hour, minute, second] = values;
        let on = days(year, month, day);
        // A day or month that does not exist comes back as another date.
        if !rest.is_empty()
            || date(on) != (year, month, day)
            || hour > 23
            || minute > 59
            || second > 59
        {
            return Err(WHAT);
        }
        Self::from_unix(on * DAY + hour * 3600 + minute * 60 + second)
    }
}

impl fmt::Display for Time {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (year, month, day) = date(self.0.div_euclid(DAY));
        let second = self.0.rem_euclid(DAY);
        let (hour, minute, second) = (second / 3600, second / 60 % 60, second % 60);
        write!(
            f,
            "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z"
        )
    }
}

as_text!([] Time);

/// A duration. A field of this type ends in `_s` in JSON.
#[derive(
    Debug, Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize,
)]
#[serde(transparent)]
pub struct Seconds(u32);

impl Seconds {
    /// A duration of so many seconds.
    #[must_use]
    pub const fn new(seconds: u32) -> Self {
        Self(seconds)
    }

    /// How many seconds.
    #[must_use]
    pub const fn get(self) -> u32 {
        self.0
    }
}

#[cfg(test)]
mod tests {
    use super::{FIRST, LAST, Seconds, Time};

    fn read(text: &str) -> Option<i64> {
        Time::try_from(text).map_or_else(|_| None, |t| Some(t.unix()))
    }

    #[test]
    fn known_times_have_their_seconds() {
        for (text, seconds) in [
            ("1970-01-01T00:00:00Z", 0),
            ("1969-12-31T23:59:59Z", -1),
            ("2000-02-29T12:00:00Z", 951_825_600),
            ("2030-01-02T03:04:05Z", 1_893_553_445),
            ("0000-01-01T00:00:00Z", FIRST),
            ("9999-12-31T23:59:59Z", LAST),
        ] {
            assert_eq!(read(text), Some(seconds), "{text}");
            assert_eq!(Time::from_unix(seconds).unwrap().to_string(), text);
        }
    }

    #[test]
    fn every_day_of_four_centuries_comes_back() {
        for day in -146_097..146_097 {
            let time = Time::from_unix(day * super::DAY).unwrap();
            assert_eq!(Time::try_from(time.to_string()), Ok(time));
        }
    }

    #[test]
    fn another_form_or_a_day_that_does_not_exist_is_refused() {
        for text in [
            "",
            "2030-01-02",
            "2030-01-02T03:04:05",
            "2030-01-02t03:04:05z",
            "2030-01-02 03:04:05Z",
            "2030-01-02T03:04:05+00:00",
            "2030-01-02T03:04:05.0Z",
            "2030-01-02T03:04:05Z ",
            "2030-1-02T03:04:05Z",
            "+030-01-02T03:04:05Z",
            "2030-02-29T00:00:00Z",
            "1900-02-29T00:00:00Z",
            "2030-00-01T00:00:00Z",
            "2030-13-01T00:00:00Z",
            "2030-01-00T00:00:00Z",
            "2030-04-31T00:00:00Z",
            "2030-01-02T24:00:00Z",
            "2030-01-02T03:60:00Z",
            "2016-12-31T23:59:60Z",
        ] {
            assert_eq!(read(text), None, "{text:?}");
        }
        assert!(Time::from_unix(LAST + 1).is_err());
        assert!(Time::from_unix(FIRST - 1).is_err());
    }

    #[test]
    fn a_clock_outside_the_calendar_gives_its_first_or_last_second() {
        assert_eq!(Time::clamped(5).unix(), 5);
        assert_eq!(Time::clamped(i64::MIN).unix(), FIRST);
        assert_eq!(Time::clamped(i64::MAX).unix(), LAST);
    }

    #[test]
    fn a_duration_moves_a_time_but_not_past_the_end() {
        let at = |seconds| Time::from_unix(seconds).unwrap();
        assert_eq!(at(5).after(Seconds::new(10)), at(15));
        assert_eq!(at(LAST).after(Seconds::new(1)), at(LAST));
    }
}
