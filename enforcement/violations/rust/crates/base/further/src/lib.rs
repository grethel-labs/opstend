//! Further ways to a banned thing, one line for each ban.
//= R-18 R-19 R-20 R-22 R-26
use std::time::Duration;
use tokio::runtime::{Handle, Runtime};

pub fn t1(h: &Handle) { drop(h.spawn(async {})); } //~ disallowed_methods
pub fn t2(r: &Runtime) { drop(r.spawn(async {})); } //~ disallowed_methods
pub fn t3() { drop(tokio::task::spawn_local(async {})); } //~ disallowed_methods
pub fn t4(h: &Handle) { drop(h.spawn_blocking(|| ())); } //~ disallowed_methods
pub fn c1(at: tokio::time::Instant) { drop(tokio::time::interval_at(at, Duration::MAX)); } //~ disallowed_methods
pub fn c2() { std::hint::black_box(chrono::Utc::now()); } //~ disallowed_methods
pub fn c3() { std::hint::black_box(chrono::Local::now()); } //~ disallowed_methods
pub fn c4() { std::hint::black_box(time::OffsetDateTime::now_utc()); } //~ disallowed_methods
pub fn c5() { std::hint::black_box(jiff::Timestamp::now()); } //~ disallowed_methods
pub fn c6() { drop(jiff::ZonedDateTime::now()); } //~ disallowed_methods
pub fn r1() { drop(rand::rng()); } //~ disallowed_methods
pub fn r2() -> u8 { rand::random() } //~ disallowed_methods
pub fn f1() { drop(std::fs::File::create_new("x")); } //~ disallowed_methods
pub fn f2() { std::hint::black_box(std::fs::File::options()); } //~ disallowed_methods
pub async fn f3() { drop(tokio::fs::File::create("x").await); } //~ disallowed_methods
pub async fn f4() { drop(tokio::fs::File::create_new("x").await); } //~ disallowed_methods
pub fn f5() { std::hint::black_box(tokio::fs::File::options()); } //~ disallowed_methods
pub fn f6() { std::hint::black_box(tokio::fs::OpenOptions::new()); } //~ disallowed_methods
pub async fn f7() { drop(tokio::fs::remove_file("x").await); } //~ disallowed_methods
pub async fn f8() { drop(tokio::fs::rename("x", "y").await); } //~ disallowed_methods
pub fn n1() { drop(reqwest::Client::builder()); } //~ disallowed_methods
pub fn n2() { drop(reqwest::ClientBuilder::new()); } //~ disallowed_methods
