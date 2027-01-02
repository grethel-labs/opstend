//! The programs that may be started. Each driver adds its own line; a shell or an interpreter never stands here.
//!
//! Neither does a program for the sake of something it leaves running, such as a container or a machine: that
//! would end together with the program.

/// A program by its absolute path. Only this file makes one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Executable {
    path: &'static str,
}

/// Reads and writes the packet filter.
pub const NFT: Executable = Executable {
    path: "/usr/sbin/nft",
};

/// Every permitted program.
pub const ALL: &[Executable] = &[NFT];

impl Executable {
    #[must_use]
    pub const fn path(self) -> &'static str {
        self.path
    }

    /// Any program, for the tests of this crate.
    #[cfg(test)]
    pub(crate) const fn any(path: &'static str) -> Self {
        Self { path }
    }
}

#[cfg(test)]
mod tests {
    use super::ALL;

    #[test]
    fn no_shell_no_interpreter_and_no_path_to_search() {
        const BANNED: [&str; 13] = [
            "sh", "bash", "dash", "ash", "zsh", "env", "python", "python3", "perl", "ruby", "node",
            "awk", "busybox",
        ];
        for program in ALL {
            let path = program.path();
            assert!(path.starts_with('/'), "{path}");
            let name = path.rsplit('/').next().unwrap();
            assert!(!BANNED.contains(&name), "{path}");
        }
    }
}
