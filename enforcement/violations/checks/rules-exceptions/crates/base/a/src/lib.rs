#![allow(dead_code)] //~ G-4
#[allow(unused)] //~ G-4
fn a() {}
#[expect(clippy::unwrap_used, reason = "not in the list")]
fn b() {}
