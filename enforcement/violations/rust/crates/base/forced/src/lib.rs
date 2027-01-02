//! `unsafe_code` is forbidden, not denied: no exception reaches it.
//= R-25
#[expect(unsafe_code, reason = "try")] //~ E0453
pub fn f() {}
