//! The environment is read once, here (R-23).

use std::path::PathBuf;

#[derive(Debug, Default)]
pub(crate) struct Config {
    /// Where programs are looked up.
    pub(crate) path: Vec<PathBuf>,
    pub(crate) target_dir: Option<PathBuf>,
    /// Names that must not appear in the repository. Never printed.
    pub(crate) forbidden_names: Option<String>,
    pub(crate) forbidden_names_file: Option<PathBuf>,
    pub(crate) pr_title: Option<String>,
    pub(crate) pr_body: Option<String>,
    pub(crate) pr_labels: Option<String>,
}

#[expect(
    clippy::disallowed_methods,
    reason = "the configuration is read at the start"
)]
pub(crate) fn read() -> Config {
    let text = |name: &str| std::env::var(name).ok().filter(|v| !v.is_empty());
    let path = std::env::var_os("PATH").map(|p| std::env::split_paths(&p).collect());
    Config {
        path: path.unwrap_or_default(),
        target_dir: text("CARGO_TARGET_DIR").map(PathBuf::from),
        forbidden_names: text("OPSTEND_FORBIDDEN_NAMES"),
        forbidden_names_file: text("OPSTEND_FORBIDDEN_NAMES_FILE").map(PathBuf::from),
        pr_title: text("PR_TITLE"),
        pr_body: text("PR_BODY"),
        pr_labels: text("PR_LABELS"),
    }
}
