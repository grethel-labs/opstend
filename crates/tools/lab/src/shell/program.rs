//! The one place that starts programs: by absolute path, with an argument list, without a shell and with a
//! deadline (R-24, R-19).

use std::ffi::OsString;
use std::process::{Command, Stdio};

#[derive(Debug, Clone)]
pub(crate) struct Program {
    pub(crate) path: &'static str,
    pub(crate) args: Vec<OsString>,
    pub(crate) deadline_s: u32,
}

impl Program {
    pub(crate) fn new(path: &'static str, deadline_s: u32) -> Self {
        Self {
            path,
            args: Vec::new(),
            deadline_s,
        }
    }

    pub(crate) fn arg(mut self, value: impl Into<OsString>) -> Self {
        self.args.push(value.into());
        self
    }

    pub(crate) fn args<I>(mut self, values: I) -> Self
    where
        I: IntoIterator,
        I::Item: Into<OsString>,
    {
        self.args.extend(values.into_iter().map(Into::into));
        self
    }
}

#[derive(Debug, Clone)]
pub(crate) struct Output {
    /// `None` if the program ended by a signal or never started.
    pub(crate) code: Option<i32>,
    pub(crate) stdout: String,
    pub(crate) stderr: String,
}

impl Output {
    pub(crate) fn ok(&self) -> bool {
        self.code == Some(0)
    }

    /// The end of what the program said, for the error text.
    pub(crate) fn said(&self) -> String {
        let all = format!("exit {:?}: {}{}", self.code, self.stdout, self.stderr);
        let skip = all.chars().count().saturating_sub(600);
        all.chars().skip(skip).collect()
    }
}

/// Runs programs. Tests answer in place of the host.
pub(crate) trait Runner {
    fn run(&self, program: &Program) -> Output;
}

pub(crate) struct Host;

impl Runner for Host {
    #[expect(
        clippy::disallowed_methods,
        reason = "this is where the lab starts programs"
    )]
    fn run(&self, program: &Program) -> Output {
        // `timeout` ends the program at the deadline, also if this process is gone by then.
        let done = Command::new("/usr/bin/timeout")
            .arg("--kill-after=10")
            .arg(program.deadline_s.to_string())
            .arg(program.path)
            .args(&program.args)
            .env_clear()
            .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
            .env("LC_ALL", "C")
            .stdin(Stdio::null())
            .output();
        match done {
            Ok(done) => Output {
                code: done.status.code(),
                stdout: String::from_utf8_lossy(&done.stdout).into_owned(),
                stderr: String::from_utf8_lossy(&done.stderr).into_owned(),
            },
            Err(error) => Output {
                code: None,
                stdout: String::new(),
                stderr: error.to_string(),
            },
        }
    }
}
