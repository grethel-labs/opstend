//! Values that must not show up anywhere.

/// A secret. It has no `Debug`, `Display` or `Serialize`, so it cannot be logged or stored by accident.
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
