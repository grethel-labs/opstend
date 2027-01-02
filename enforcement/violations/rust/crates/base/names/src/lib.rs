//! Names and documentation.
//= G-1 R-2 D-2
#![deny(missing_docs)]
pub struct S(u8); //~ missing_docs
impl S {
    /// Consumes by its name, borrows by its signature.
    pub fn into_x(&self) -> u8 { //~ wrong_self_convention
        let größe = self.0; //~ non_ascii_idents
        größe
    }
}
