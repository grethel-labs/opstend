//! A ban whose path only an older release of a library has.
//= R-22
pub fn c1() { drop(jiff::Zoned::now()); } //~ disallowed_methods
