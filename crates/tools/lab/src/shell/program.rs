//! The one place that starts programs: by absolute path, with an argument list, without a shell and with a
//! deadline (R-24, R-19).

use std::ffi::OsString;
use std::fs::File;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use crate::error::{Outcome, io};
use crate::shell::clock;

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

/// A program that was started and not waited for.
pub(crate) trait Running {
    /// Whether it has ended by itself.
    fn ended(&mut self) -> Outcome<bool>;
    fn finish(self: Box<Self>) -> Outcome<()>;
}

/// Runs programs. Tests answer in place of the host.
pub(crate) trait Runner {
    fn run(&self, program: &Program) -> Output;

    /// Starts a program whose output goes into `output` as it comes.
    fn start(&self, program: &Program, output: File) -> Outcome<Box<dyn Running>>;

    fn pause(&self, time: Duration);
}

pub(crate) struct Host;

/// The program under `timeout`, which ends it at the deadline, also if this process is gone by then.
#[expect(
    clippy::disallowed_methods,
    reason = "this is where the lab starts programs"
)]
fn command(program: &Program) -> Command {
    let mut command = Command::new("/usr/bin/timeout");
    command
        .arg("--kill-after=10")
        .arg(program.deadline_s.to_string())
        .arg(program.path)
        .args(&program.args)
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
        .env("LC_ALL", "C")
        .stdin(Stdio::null());
    command
}

struct Started(Child);

impl Running for Started {
    fn ended(&mut self) -> Outcome<bool> {
        let status = self.0.try_wait().map_err(io(Path::new("child process")))?;
        Ok(status.is_some())
    }

    fn finish(mut self: Box<Self>) -> Outcome<()> {
        self.0.wait().map_err(io(Path::new("child process")))?;
        Ok(())
    }
}

impl Runner for Host {
    fn run(&self, program: &Program) -> Output {
        match command(program).output() {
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

    fn start(&self, program: &Program, output: File) -> Outcome<Box<dyn Running>> {
        let child = command(program)
            .stdout(output)
            .spawn()
            .map_err(io(Path::new(program.path)))?;
        Ok(Box::new(Started(child)))
    }

    fn pause(&self, time: Duration) {
        clock::pause(time);
    }
}
