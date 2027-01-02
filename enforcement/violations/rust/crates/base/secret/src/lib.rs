//! A secret cannot be printed.
//= R-8
/// Tries to.
pub fn f(secret: &opstend_contracts::secret::Secret) -> String {
    format!("{secret:?}") //~ E0277
}
