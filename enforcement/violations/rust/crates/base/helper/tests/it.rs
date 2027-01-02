//! Integration test.
fn helper(x: Option<u8>) -> u8 {
    x.unwrap() //~ unwrap_used
}

#[cfg(test)]
mod adding {
    #[test]
    fn keeps_the_value() {
        assert_eq!(super::helper(Some(1)), 1);
    }
}
