//! Other programs, started without a shell (R-24).
//!
//! A program gets an absolute path, a list of arguments, an empty environment, a deadline and a maximum of output.
//! When it has ended, when its deadline passes, or when the future is dropped, everything it started ends too.
//!
//! That holds also for what is meant to stay: a container of `podman run --detach` or a machine of `qm start`
//! would be killed. Such things are started by the service manager or through an API, never by [`Programs::run`].
//!
//! What escapes: a process that leaves its group, loses its parent **and** clears its environment. Against that
//! the service manager or a container holds the line, not this module.

mod permitted;
mod table;
mod tree;

use std::convert::Infallible;
use std::io::{self, ErrorKind};
use std::os::unix::process::ExitStatusExt;
use std::process::{ExitStatus, Stdio};
use std::sync::Arc;
use std::time::Duration;

use futures_util::future::{join, try_join4};
use opstend_contracts::id::Uuid;
use opstend_contracts::secret::Secret;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWriteExt};
use tokio::process::{Child, ChildStderr, ChildStdin, ChildStdout, Command};

pub use self::permitted::{ALL, Executable, NFT};
use self::tree::{MARK, Tree};
use crate::clock::{Clock, within};
use crate::error::SysError;
use crate::ids::Ids;
use crate::lanes::Limits;
use crate::pool::Pool;

const DEADLINE: Duration = Duration::from_secs(10);
const GRACE: Duration = Duration::from_secs(5);
const OUTPUT_MAX: usize = 1024 * 1024;
const LOOKS: Limits = Limits {
    running: 4,
    waiting: 1000,
};
const PATH: &str = "/usr/sbin:/usr/bin:/sbin:/bin";

enum Input {
    Nothing,
    Bytes(Vec<u8>),
    Secret(Secret),
}

/// A program with everything it is started with.
pub struct Program {
    executable: Executable,
    args: Vec<String>,
    input: Input,
    deadline: Duration,
    grace: Duration,
    output_max: usize,
}

impl Program {
    /// Ten seconds of time, five to end when asked, and 1 MB for each of the two outputs.
    #[must_use]
    pub fn new(executable: Executable) -> Self {
        Self {
            executable,
            args: Vec::new(),
            input: Input::Nothing,
            deadline: DEADLINE,
            grace: GRACE,
            output_max: OUTPUT_MAX,
        }
    }

    /// Adds an argument. Every user of this computer can read it, so it never holds a secret.
    #[must_use]
    pub fn arg(mut self, arg: impl Into<String>) -> Self {
        self.args.push(arg.into());
        self
    }

    /// What the program reads from its standard input.
    #[must_use]
    pub fn input(mut self, bytes: impl Into<Vec<u8>>) -> Self {
        self.input = Input::Bytes(bytes.into());
        self
    }

    /// A secret the program reads from its standard input.
    #[must_use]
    pub fn secret_input(mut self, secret: Secret) -> Self {
        self.input = Input::Secret(secret);
        self
    }

    #[must_use]
    pub fn deadline(mut self, deadline: Duration) -> Self {
        self.deadline = deadline;
        self
    }

    /// How long the program may take to end after it was asked to. Then it is killed.
    #[must_use]
    pub fn grace(mut self, grace: Duration) -> Self {
        self.grace = grace;
        self
    }

    /// The most bytes of each output. A program that writes more is ended.
    #[must_use]
    pub fn output_max(mut self, bytes: usize) -> Self {
        self.output_max = bytes;
        self
    }

    fn broken(&self, source: io::Error) -> SysError {
        let program = self.executable.path();
        SysError::Pipe { program, source }
    }

    #[expect(
        clippy::disallowed_methods,
        reason = "the one place that starts programs"
    )]
    fn start(&self, mark: Uuid) -> Result<Child, SysError> {
        let program = self.executable.path();
        let mut command = Command::new(program);
        command
            .args(&self.args)
            .env_clear()
            .env("LC_ALL", "C")
            .env("PATH", PATH)
            .env(MARK, mark.to_string())
            .current_dir("/")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0)
            .kill_on_drop(true);
        command.spawn().map_err(|source| {
            if source.kind() == ErrorKind::NotFound {
                SysError::ProgramMissing { program }
            } else {
                SysError::Start { program, source }
            }
        })
    }
}

/// How a program ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ended {
    /// By itself, with this code. Zero means success.
    Code(i32),
    /// By this signal.
    Signal(i32),
}

impl From<ExitStatus> for Ended {
    fn from(status: ExitStatus) -> Self {
        // A process ends by a code or by a signal; there is no third way.
        match status.code() {
            Some(code) => Self::Code(code),
            None => Self::Signal(status.signal().unwrap_or_default()),
        }
    }
}

/// What a program left behind.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Finished {
    pub ended: Ended,
    pub out: Vec<u8>,
    pub err: Vec<u8>,
}

/// Starts programs.
#[derive(Clone)]
pub struct Programs {
    clock: Arc<dyn Clock>,
    ids: Arc<dyn Ids>,
    /// For looking through the processes. If it is full, the program is killed from the thread of the caller.
    looks: Pool,
}

impl Programs {
    #[must_use]
    pub fn new(clock: Arc<dyn Clock>, ids: Arc<dyn Ids>) -> Self {
        let looks = Pool::new(LOOKS);
        Self { clock, ids, looks }
    }

    /// Runs the program to its end. When this returns, nothing of it runs any more.
    ///
    /// A code other than zero is no error here: what it means, only the caller knows.
    pub async fn run(&self, program: Program) -> Result<Finished, SysError> {
        let (path, clock) = (program.executable.path(), &*self.clock);
        let mark = self.ids.uuid()?;
        let mut child = program.start(mark)?;
        let leader = child.id().map(i32::try_from);
        let Some(Ok(leader)) = leader else {
            let source = io::Error::from(ErrorKind::InvalidData);
            return Err(SysError::Processes { source });
        };
        let mut tree = Tree::of(path, leader, mark, self.looks.clone())?;
        let mut outputs = (child.stdout.take(), child.stderr.take());
        let work = talk(&mut child, &mut outputs, &mut tree, clock, &program);
        let result = within(clock, program.deadline, work).await;
        let done = result.unwrap_or(Err(SysError::Deadline { program: path }));
        if done.is_err() {
            // A program that says goodbye must not hit a closed or full output.
            // cancel safe: what the outputs still say is thrown away
            tokio::select! {
                ended = tree.end(clock, program.grace) => ended?,
                never = discard(&mut outputs) => match never {},
            }
        }
        done
    }
}

type Outputs = (Option<ChildStdout>, Option<ChildStderr>);

/// Reads both outputs and never returns.
async fn discard((out, err): &mut Outputs) -> Infallible {
    async fn read(pipe: &mut Option<impl AsyncRead + Unpin>) {
        if let Some(pipe) = pipe
            && let Err(error) = tokio::io::copy(pipe, &mut tokio::io::sink()).await
        {
            tracing::debug!(%error, "the last output was not read");
        }
    }
    join(read(out), read(err)).await;
    std::future::pending().await
}

/// Gives the input, collects both outputs and waits for the end.
async fn talk(
    child: &mut Child,
    (out, err): &mut Outputs,
    tree: &mut Tree,
    clock: &dyn Clock,
    program: &Program,
) -> Result<Finished, SysError> {
    let input = child.stdin.take();
    let wait = async {
        let status = child.wait().await.map_err(|e| program.broken(e))?;
        // What it left running would keep the outputs open.
        tree.end(clock, Duration::ZERO).await?;
        Ok(status)
    };
    let feed = async {
        feed(input, &program.input)
            .await
            .map_err(|e| program.broken(e))
    };
    let (out, err) = (collect(out, program), collect(err, program));
    let (status, (), out, err) = try_join4(wait, feed, out, err).await?;
    let ended = status.into();
    Ok(Finished { ended, out, err })
}

async fn feed(pipe: Option<ChildStdin>, input: &Input) -> io::Result<()> {
    let bytes = match input {
        Input::Nothing => return Ok(()),
        Input::Bytes(bytes) => bytes.as_slice(),
        Input::Secret(secret) => secret.expose().as_bytes(),
    };
    let Some(mut pipe) = pipe else {
        return Ok(());
    };
    match pipe.write_all(bytes).await {
        // A program need not read its whole input.
        Err(error) if error.kind() == ErrorKind::BrokenPipe => Ok(()),
        written => written,
    }
}

/// An output until its end, or an error as soon as it is over the maximum.
async fn collect(
    pipe: &mut Option<impl AsyncRead + Unpin>,
    program: &Program,
) -> Result<Vec<u8>, SysError> {
    let max = program.output_max;
    let mut bytes = Vec::new();
    if let Some(pipe) = pipe {
        let limit = u64::try_from(max).map_err(|e| program.broken(io::Error::other(e)))?;
        let mut limited = pipe.take(limit.saturating_add(1));
        let read = limited.read_to_end(&mut bytes).await;
        read.map_err(|e| program.broken(e))?;
    }
    if bytes.len() > max {
        let program = program.executable.path();
        return Err(SysError::TooMuchOutput { program, max });
    }
    Ok(bytes)
}

#[cfg(test)]
mod tests;
