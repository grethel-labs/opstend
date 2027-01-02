//! The lints of the crate that may use unsafe.
//= R-25
/// Reads.
pub fn f(x: &u8) -> u8 {
    unsafe { std::ptr::read(x) } //~ undocumented_unsafe_blocks
}
