//! The checked out repository as the input of the checks.

use std::path::PathBuf;

use crate::shell::env::Config;
use crate::shell::git::Git;
use crate::shell::program::Program;
use crate::shell::{clock, files};
use crate::tree::{Input, Tree};

const VIOLATIONS: &str = "enforcement/violations/";

pub(crate) struct Repo {
    pub(crate) root: PathBuf,
    pub(crate) config: Config,
    pub(crate) git: Git,
    /// The merge base, if there is one.
    pub(crate) base: Option<String>,
    /// Without the intentional violations.
    pub(crate) input: Input,
}

/// What the comparisons need of the merge base.
fn base_tree(git: &Git, commit: &str, changed: &[String]) -> Result<Tree, String> {
    let mut tree = Tree::default();
    let compared = [
        "Cargo.toml",
        "enforcement/exceptions.toml",
        "enforcement/layers.toml",
        "docs/architecture/enforcement.md",
    ];
    // Sources that changed, to see whether a line only includes a new file.
    let source = |p: &str| [".rs", ".ts", ".tsx"].iter().any(|s| p.ends_with(s));
    let wanted = |p: &str| {
        p.starts_with("contracts/")
            || compared.contains(&p)
            || source(p) && changed.iter().any(|c| c == p)
    };
    for path in git.paths_at(commit)?.into_iter().filter(|p| wanted(p)) {
        let text = git.show(commit, &path)?;
        tree.insert(path, text);
    }
    Ok(tree)
}

impl Repo {
    pub(crate) fn open(root: PathBuf, config: Config, base: Option<&str>) -> Result<Self, String> {
        let git = Git::new(&config.path, &root)?;
        let base = match base {
            Some(rev) => Some(git.merge_base(rev)?),
            None if git.knows("origin/next") => Some(git.merge_base("origin/next")?),
            None => None,
        };
        let paths: Vec<String> = git
            .files()?
            .into_iter()
            .filter(|p| !p.starts_with(VIOLATIONS))
            .collect();
        let head = files::load(&root, &paths)?;
        let changed = base
            .as_deref()
            .map(|c| git.changed(c))
            .transpose()?
            .unwrap_or_default();
        let old = base
            .as_deref()
            .map(|c| base_tree(&git, c, &changed))
            .transpose()?;
        let input = Input {
            head,
            base: old,
            changed,
            today: clock::today(),
        };
        Ok(Self {
            root,
            config,
            git,
            base,
            input,
        })
    }

    /// Where throwaway copies and build results go.
    pub(crate) fn target(&self) -> PathBuf {
        self.config
            .target_dir
            .clone()
            .unwrap_or_else(|| self.root.join("target"))
    }

    /// A program of the `PATH`, started in the repository root.
    pub(crate) fn program(&self, name: &str) -> Result<Program, String> {
        Program::find(&self.config.path, name, &self.root)
    }
}
