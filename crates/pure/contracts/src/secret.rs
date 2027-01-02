//! Values that must not show up anywhere.

use zeroize::{Zeroize, ZeroizeOnDrop};

/// A secret. It has no `Debug`, `Display` or `Serialize`, so it cannot be logged or stored by accident.
/// It clears its memory when it is dropped.
///
/// ```
/// let secret = opstend_contracts::secret::Secret::new(String::from("x"));
/// assert_eq!(secret.expose(), "x");
/// ```
///
/// ```compile_fail,E0277
/// let secret = opstend_contracts::secret::Secret::new(String::from("x"));
/// println!("{secret:?}");
/// ```
///
/// ```compile_fail,E0277
/// let secret = opstend_contracts::secret::Secret::new(String::from("x"));
/// println!("{secret}");
/// ```
///
/// ```compile_fail,E0277
/// let secret = opstend_contracts::secret::Secret::new(String::from("x"));
/// let text = serde_json::to_string(&secret);
/// ```
#[derive(Zeroize, ZeroizeOnDrop)]
pub struct Secret(String);

impl Secret {
    /// Wraps a secret text.
    #[must_use]
    pub fn new(text: String) -> Self {
        Self(text)
    }

    /// The secret itself. Call this only where it is handed to what needs it.
    #[must_use]
    pub fn expose(&self) -> &str {
        &self.0
    }
}

#[cfg(test)]
mod tests {
    use zeroize::ZeroizeOnDrop;

    use super::Secret;

    fn clears_itself<T: ZeroizeOnDrop>() {}

    #[test]
    fn a_secret_clears_its_memory_on_drop() {
        clears_itself::<Secret>();
    }
}
