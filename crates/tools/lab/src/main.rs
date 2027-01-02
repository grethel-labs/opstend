//! `opstend-lab`: throwaway virtual machines on a Proxmox host for tests of OpsTend.

mod config;
mod error;
mod guest;
mod host;
mod image;
mod proxmox;
mod run;
mod shell;

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::config::Config;
use crate::error::{LabError, Outcome};
use crate::shell::program::Host;
use crate::shell::{files, out};

const USAGE: &str = "usage: opstend-lab run <local file> <program> [file to copy]...
       opstend-lab sweep <local file>
       opstend-lab remove <local file> <number>
`run` makes a machine, runs `<program> before` in it, cuts the power, runs `<program> after` and deletes it.
`sweep` deletes what an earlier run left behind, `remove` one machine of this lab.";

enum Command {
    Run { config: PathBuf, job: run::Job },
    Sweep { config: PathBuf },
    Remove { config: PathBuf, number: u32 },
}

fn parse(mut words: impl Iterator<Item = OsString>) -> Option<Command> {
    let verb = words.next()?;
    let config = PathBuf::from(words.next()?);
    match verb.to_str()? {
        "run" => {
            let program = PathBuf::from(words.next()?);
            let files = words.map(PathBuf::from).collect();
            let job = run::Job { program, files };
            Some(Command::Run { config, job })
        }
        "sweep" => words.next().is_none().then_some(Command::Sweep { config }),
        "remove" => {
            let number = match words.next()?.to_str()?.parse() {
                Ok(number) => number,
                Err(_not_a_number) => return None,
            };
            let command = Command::Remove { config, number };
            words.next().is_none().then_some(command)
        }
        _ => None,
    }
}

fn load(path: &Path) -> Outcome<Config> {
    Config::parse(&files::read(path)?)
}

fn execute(command: &Command) -> Outcome<()> {
    let runner = Host;
    match command {
        Command::Run { config, job } => run::run(&runner, &load(config)?, job),
        Command::Sweep { config } => {
            let config = load(config)?;
            let _lock = files::lock(config.state_dir())?;
            run::sweep(&proxmox::Proxmox {
                runner: &runner,
                config: &config,
            })
        }
        Command::Remove { config, number } => {
            let config = load(config)?;
            let vm = config.vm(*number)?;
            let _lock = files::lock(config.state_dir())?;
            let door = proxmox::Proxmox {
                runner: &runner,
                config: &config,
            };
            run::remove(&door, vm)
        }
    }
}

fn main() -> ExitCode {
    let Some(command) = parse(std::env::args_os().skip(1)) else {
        out::error(USAGE);
        return ExitCode::from(2);
    };
    match execute(&command) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            out::error(&chain(&error));
            ExitCode::FAILURE
        }
    }
}

/// The error with its causes.
fn chain(error: &LabError) -> String {
    let mut text = error.to_string();
    let mut cause = std::error::Error::source(error);
    while let Some(next) = cause {
        text = format!("{text}: {next}");
        cause = next.source();
    }
    text
}
