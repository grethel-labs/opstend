//! Every line with a tilde comment is reported with that lint.
//= G-4 G-5 R-4 R-5 R-9 R-10 R-11 R-12 R-13 R-14 R-15 R-17 R-18 R-19 R-20 R-21 R-22 R-23 R-24 R-26 T-7
#![expect(dead_code, reason = "probe")]
use std::collections::HashMap;
use std::sync::Mutex;
use std::fmt::{self, *}; //~ wildcard_imports

mod inner {
    pub fn too_open() {} //~ unreachable_pub
}
pub fn w(f: &mut Formatter<'_>) -> fmt::Result { f.write_str("x") }
#[allow(dead_code, reason = "x")] //~ allow_attributes
fn allowed() {}
pub enum Kind { A, B, C }

pub fn p1(x: Option<u8>) -> u8 { x.unwrap() } //~ unwrap_used
pub fn p2(x: Option<u8>) -> u8 { x.expect("x") } //~ expect_used
pub fn p3() { panic!("x") } //~ panic
pub fn p4(x: u8) { if x > 1 { unreachable!() } } //~ unreachable
pub fn p5() { todo!() } //~ todo
pub fn p6() { unimplemented!() } //~ unimplemented
pub fn p7(v: &[u8]) -> u8 { v[0] } //~ indexing_slicing
pub fn p8(v: &str) -> &str { &v[1..] } //~ string_slice
pub fn p9() { std::process::exit(1) } //~ exit
fn fails() -> std::result::Result<u8, String> { Err(String::new()) }
pub fn e1() { let _ = fails(); } //~ let_underscore_must_use
pub fn e3() { fails().ok(); } //~ unused_result_ok disallowed_methods
pub fn lost_result1() -> Option<u8> { fails().ok() } //~ disallowed_methods
pub fn lost_result2() -> u8 { fails().unwrap_or(0) } //~ disallowed_methods
pub fn lost_result3() -> u8 { fails().unwrap_or_default() } //~ disallowed_methods
pub fn lost_result4() -> u8 { fails().map_or(0, |v| v / 2) } //~ disallowed_methods
pub fn free_option1(x: Option<u8>) -> u8 { x.unwrap_or(0) }
pub fn free_option2(x: Option<u8>) -> u8 { x.unwrap_or_default() }
pub fn free_option3(x: Option<u8>) -> u8 { x.map_or(0, |v| v / 2) }
pub fn owned_file1() { drop(std::fs::File::create("x")); } //~ disallowed_methods
pub fn owned_file2() { drop(std::fs::OpenOptions::new()); } //~ disallowed_methods
pub fn owned_file3() { drop(std::fs::remove_file("x")); } //~ disallowed_methods
pub fn owned_file4() { drop(std::fs::rename("x", "y")); } //~ disallowed_methods
pub fn e4() -> std::result::Result<u8, String> { "1".parse::<u8>().map_err(|_| String::new()) } //~ map_err_ignore
pub fn e5() { fails(); } //~ unused_must_use
fn add(a: u8) -> u8 { a }
pub fn m1(k: Kind) -> u8 { match k { Kind::A => 1, _ => 2 } } //~ wildcard_enum_match_arm
pub fn m2(k: &std::io::Error) -> u8 { match k.kind() { std::io::ErrorKind::NotFound => 1, _ => 2 } } //~ wildcard_enum_match_arm
pub fn m3(k: &std::io::Error) -> bool { matches!(k.kind(), std::io::ErrorKind::NotFound) }
pub fn m4(k: &std::io::Error) -> u8 { match k.kind() { std::io::ErrorKind::NotFound => 1, other => u8::from(other == std::io::ErrorKind::Other) } } //~ wildcard_enum_match_arm
pub fn h1(m: &HashMap<u8, u8>) -> u8 { let mut s = 0; for v in m.values() { s ^= v; } s } //~ iter_over_hash_type
pub fn c1(x: u64) -> u8 { x as u8 } //~ cast_possible_truncation
pub fn c2(x: u64) -> i64 { x as i64 } //~ cast_possible_wrap
pub fn c3(x: i64) -> u64 { x as u64 } //~ cast_sign_loss
pub fn b1(a: bool, b: bool) -> bool { a && b } //~ fn_params_excessive_bools
pub async fn a1(m: &Mutex<u8>) { let g = m.lock().unwrap_or_else(std::sync::PoisonError::into_inner); tokio::task::yield_now().await; drop(g); } //~ await_holding_lock
pub async fn a2() { let s = tracing::info_span!("x"); let e = s.enter(); tokio::task::yield_now().await; drop(e); } //~ await_holding_invalid_type
async fn big() { let b = [0_u8; 20000]; tokio::task::yield_now().await; std::hint::black_box(&b); }
pub async fn a3() { big().await; } //~ large_futures
pub async fn a4() -> u8 { 1 } //~ unused_async
pub fn a5() { loop { std::hint::spin_loop(); } } //~ infinite_loop
pub fn o1() { println!("x"); } //~ print_stdout
pub fn o2() { eprintln!("x"); } //~ print_stderr
pub fn o3(x: u8) -> u8 { dbg!(x) } //~ dbg_macro
pub fn d1() -> std::time::SystemTime { std::time::SystemTime::now() } //~ disallowed_methods
pub fn d2() -> std::time::Instant { std::time::Instant::now() } //~ disallowed_methods
pub fn d3() -> tokio::time::Instant { tokio::time::Instant::now() } //~ disallowed_methods
pub async fn d4() { tokio::time::sleep(std::time::Duration::ZERO).await; } //~ disallowed_methods
pub async fn d5(t: tokio::time::Instant) { tokio::time::sleep_until(t).await; } //~ disallowed_methods
pub fn d6() -> tokio::time::Interval { tokio::time::interval(std::time::Duration::MAX) } //~ disallowed_methods
pub fn d7() { std::thread::sleep(std::time::Duration::ZERO); } //~ disallowed_methods
pub fn d8() -> uuid::Uuid { uuid::Uuid::new_v4() } //~ disallowed_methods
pub fn d9() -> uuid::Uuid { uuid::Uuid::now_v7() } //~ disallowed_methods
pub fn d10() -> std::process::Command { std::process::Command::new("ls") } //~ disallowed_methods
pub fn d11() -> tokio::process::Command { tokio::process::Command::new("ls") } //~ disallowed_methods
pub fn d12() { drop(tokio::spawn(async {})); } //~ disallowed_methods
pub fn d13() { drop(tokio::task::spawn(async {})); } //~ disallowed_methods
pub fn d14() { drop(tokio::task::spawn_blocking(|| ())); } //~ disallowed_methods
pub fn d15() { drop(tokio::sync::mpsc::unbounded_channel::<u8>()); } //~ disallowed_methods
pub fn d16() { drop(std::sync::mpsc::channel::<u8>()); } //~ disallowed_methods
pub fn d17() { drop(std::env::var("X")); } //~ disallowed_methods
pub fn d18() { drop(std::env::var_os("X")); } //~ disallowed_methods
pub fn d19() { drop(std::env::vars()); } //~ disallowed_methods
pub fn d20() { drop(std::fs::write("x", "y")); } //~ disallowed_methods
pub async fn d21() { drop(tokio::fs::write("x", "y").await); } //~ disallowed_methods
pub fn d22() { drop(std::fs::remove_dir_all("x")); } //~ disallowed_methods
pub async fn d23() { drop(tokio::fs::remove_dir_all("x").await); } //~ disallowed_methods
pub async fn d24() { drop(reqwest::get("x").await); } //~ disallowed_methods
pub fn d25() -> reqwest::Client { reqwest::Client::new() } //~ disallowed_methods
pub fn d26(l: &serde_json::Value) -> bool { l.is_null() } //~ disallowed_types
pub fn d28(l: &anyhow::Error) -> String { l.to_string() } //~ disallowed_types
pub fn d30() { drop(std::thread::spawn(|| ())); } //~ disallowed_methods
pub fn d27() -> std::time::SystemTime { let f = std::time::SystemTime::now; f() } //~ disallowed_methods
pub fn s1(a: u8, b: u8, c: u8, d: u8, e: u8, f: u8, g: u8) -> u8 { a ^ b ^ c ^ d ^ e ^ f ^ g } //~ too_many_arguments
pub fn n1(a: u8) { if a > 1 { if a > 2 { println!("a"); if a > 3 { println!("b"); if a > 4 { println!("c"); if a > 5 { println!("d"); } } } } } } //~ excessive_nesting print_stdout collapsible_if
#[expect(clippy::unwrap_used)] //~ allow_attributes_without_reason
pub fn x1(x: Option<u8>) -> u8 { x.unwrap() }
#[expect(clippy::unwrap_used, reason = "no longer true")] //~ unfulfilled_lint_expectations
pub fn x2() {}
#[expect(clippy::unwrap_used, reason = "the probe shows a correct exception")]
pub fn x3(x: Option<u8>) -> u8 { x.unwrap() }
#[cfg(feature = "ghost")] //~ unexpected_cfgs
pub fn x4() {}
mod folder;
pub fn long() -> u64 { //~ too_many_lines
    let mut a = 1_u64;
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a = a.wrapping_mul(3);
    a
}

#[cfg(test)]
mod tests {
    #[test] #[ignore] fn t() {} //~ ignore_without_reason
    #[test] fn ok() { assert_eq!("1".parse::<u8>().unwrap(), 1); }
    fn helper() -> u8 { "1".parse().unwrap() }
    #[test] fn ok2() { helper(); }
}
