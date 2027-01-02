//! Reading the repository and its merge base.

use std::path::{Path, PathBuf};

use super::program::{Output, Program};

pub(crate) struct Git {
    program: Program,
}

impl Git {
    pub(crate) fn new(search: &[PathBuf], root: &Path) -> Result<Self, String> {
        let program = Program::find(search, "git", root)?.args(["-c", "core.quotepath=false"]);
        Ok(Self { program })
    }

    fn run(&self, args: &[&str]) -> Result<String, String> {
        let done: Output = self.program.clone().args(args).run();
        if done.ok {
            Ok(done.stdout)
        } else {
            Err(format!("git {}: {}", args.join(" "), done.stderr))
        }
    }

    fn list(&self, args: &[&str]) -> Result<Vec<String>, String> {
        Ok(self
            .run(args)?
            .split('\0')
            .filter(|p| !p.is_empty())
            .map(str::to_owned)
            .collect())
    }

    /// Tracked files and new files that are not ignored.
    pub(crate) fn files(&self) -> Result<Vec<String>, String> {
        self.list(&[
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ])
    }

    /// Whether `rev` names a commit here.
    pub(crate) fn knows(&self, rev: &str) -> bool {
        let args = ["rev-parse", "--verify", "--quiet", "--end-of-options", rev];
        self.program.clone().args(args).run().ok
    }

    /// The commit where `base` and the checked out branch parted.
    pub(crate) fn merge_base(&self, base: &str) -> Result<String, String> {
        Ok(self
            .run(&["merge-base", "--", base, "HEAD"])?
            .trim()
            .to_owned())
    }

    /// Paths that differ between `commit` and the working tree, new files included.
    pub(crate) fn changed(&self, commit: &str) -> Result<Vec<String>, String> {
        let mut paths = self.list(&["diff", "--name-only", "--no-renames", "-z", commit, "--"])?;
        paths.extend(self.list(&["ls-files", "-z", "--others", "--exclude-standard"])?);
        paths.sort();
        paths.dedup();
        Ok(paths)
    }

    /// `added<TAB>deleted<TAB>path` per file. A moved file counts with what changed in it, as GitHub counts it.
    pub(crate) fn numstat(&self, commit: &str) -> Result<String, String> {
        self.run(&["diff", "--numstat", "--find-renames", commit, "HEAD", "--"])
    }

    pub(crate) fn paths_at(&self, commit: &str) -> Result<Vec<String>, String> {
        self.list(&["ls-tree", "-r", "-z", "--name-only", commit])
    }

    pub(crate) fn show(&self, commit: &str, path: &str) -> Result<String, String> {
        self.run(&["show", &format!("{commit}:{path}")])
    }

    pub(crate) fn status(&self) -> Result<String, String> {
        self.run(&["status", "--porcelain"])
    }
}
