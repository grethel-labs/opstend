//! The one place that starts programs: by absolute path, with an argument list, without a shell (R-24).
//! There is no deadline here; the pipeline limits each job.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub(crate) struct Output {
    pub(crate) ok: bool,
    pub(crate) stdout: String,
    pub(crate) stderr: String,
}

impl Output {
    pub(crate) fn all(&self) -> String {
        format!("{}{}", self.stdout, self.stderr)
    }

    fn failed(text: String) -> Self {
        Self {
            ok: false,
            stdout: String::new(),
            stderr: text,
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) struct Program {
    path: PathBuf,
    args: Vec<OsString>,
    dir: PathBuf,
    env: Vec<(String, OsString)>,
}

impl Program {
    /// Looks `name` up in `search`. A missing program is an error, never a skipped check.
    pub(crate) fn find(search: &[PathBuf], name: &str, dir: &Path) -> Result<Self, String> {
        let found = search
            .iter()
            .map(|d| d.join(name))
            .find(|p| p.is_absolute() && p.is_file());
        let path = found.ok_or_else(|| format!("program `{name}` not found in PATH"))?;
        Ok(Self {
            path,
            args: Vec::new(),
            dir: dir.to_owned(),
            env: Vec::new(),
        })
    }

    pub(crate) fn args<I>(mut self, args: I) -> Self
    where
        I: IntoIterator,
        I::Item: Into<OsString>,
    {
        self.args.extend(args.into_iter().map(Into::into));
        self
    }

    pub(crate) fn env(mut self, name: &str, value: impl Into<OsString>) -> Self {
        self.env.push((name.to_owned(), value.into()));
        self
    }

    #[expect(
        clippy::disallowed_methods,
        reason = "this is where the task runner starts programs"
    )]
    pub(crate) fn run(&self) -> Output {
        let mut command = Command::new(&self.path);
        command
            .args(&self.args)
            .current_dir(&self.dir)
            .stdin(Stdio::null());
        command.envs(self.env.iter().map(|(k, v)| (k, v)));
        match command.output() {
            Ok(done) => Output {
                ok: done.status.success(),
                stdout: String::from_utf8_lossy(&done.stdout).into_owned(),
                stderr: String::from_utf8_lossy(&done.stderr).into_owned(),
            },
            Err(error) => Output::failed(format!("{}: {error}", self.path.display())),
        }
    }
}
