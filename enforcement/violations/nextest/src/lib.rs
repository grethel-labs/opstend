//! Tests that the test runner refuses.
//= T-4
#[cfg(test)]
mod tests {
    #[test]
    fn hangs() { //~ TIMEOUT
        std::thread::sleep(std::time::Duration::from_secs(60));
    }

    #[test]
    fn leaves_a_process() { //~ LEAK-FAIL
        let child = std::process::Command::new("sleep").arg("5").spawn();
        assert!(child.is_ok());
    }
}
