//! What happens inside a machine, over SSH.

use std::fs::File;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::config::{Config, VmId};
use crate::error::{LabError, Outcome};
use crate::shell::clock::pause;
use crate::shell::files;
use crate::shell::program::{Program, Runner, Running};

pub(crate) const USER: &str = "lab";
const FOLDER: &str = "work";
/// Waits of three seconds until the first login.
const TRIES: u32 = 100;

pub(crate) struct Guest<'a> {
    runner: &'a dyn Runner,
    key: PathBuf,
    known: PathBuf,
    target: String,
}

/// A name that the shell on the other side cannot read as anything else.
pub(crate) fn file_name(path: &Path) -> Outcome<&str> {
    let name = path.file_name().and_then(|n| n.to_str());
    let plain = |n: &&str| {
        !n.starts_with(['-', '.'])
            && n.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
    };
    name.filter(plain).ok_or_else(|| {
        LabError::Config(format!(
            "{}: only letters, digits, . _ - in a name",
            path.display()
        ))
    })
}

/// The SSH key of the lab, made once.
pub(crate) fn key(runner: &dyn Runner, config: &Config) -> Outcome<PathBuf> {
    let key = config.state_dir().join("key");
    if !key.is_file() {
        let output = runner.run(
            &Program::new("/usr/bin/ssh-keygen", 60)
                .args(["-q", "-t", "ed25519", "-N", "", "-f"])
                .arg(&key),
        );
        if !output.ok() {
            return Err(LabError::Command {
                what: "ssh-keygen".to_owned(),
                detail: output.said(),
            });
        }
    }
    Ok(key)
}

impl<'a> Guest<'a> {
    pub(crate) fn new(runner: &'a dyn Runner, config: &Config, vm: VmId) -> Outcome<Self> {
        let known = format!("known_hosts.{}", vm.number());
        // A new machine has a new host key.
        files::remove(config.state_dir(), &known)?;
        Ok(Self {
            runner,
            key: config.state_dir().join("key"),
            known: config.state_dir().join(known),
            target: format!("{USER}@{}", config.address(vm)),
        })
    }

    fn client(&self, program: &'static str, deadline_s: u32) -> Program {
        let mut known = std::ffi::OsString::from("UserKnownHostsFile=");
        known.push(&self.known);
        Program::new(program, deadline_s)
            .arg("-i")
            .arg(&self.key)
            .args(["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"])
            .args(["-o", "StrictHostKeyChecking=accept-new", "-o"])
            .arg(known)
    }

    fn ssh(&self, command: &str, deadline_s: u32) -> Program {
        self.client("/usr/bin/ssh", deadline_s)
            .arg(&self.target)
            .arg(command)
    }

    fn must(&self, program: &Program, what: &str) -> Outcome<String> {
        let output = self.runner.run(program);
        if output.ok() {
            Ok(output.stdout)
        } else {
            Err(LabError::Command {
                what: what.to_owned(),
                detail: output.said(),
            })
        }
    }

    /// Waits until a login works and the first start is done.
    pub(crate) fn wait(&self) -> Outcome<()> {
        for _ in 0..TRIES {
            if self.runner.run(&self.ssh("true", 20)).ok() {
                // Exit 2 means: done, with a warning.
                let done = self.runner.run(&self.ssh("cloud-init status --wait", 600));
                return match done.code {
                    Some(0 | 2) => Ok(()),
                    Some(_) | None => Err(LabError::Command {
                        what: "cloud-init".to_owned(),
                        detail: done.said(),
                    }),
                };
            }
            pause(Duration::from_secs(3));
        }
        Err(LabError::Timeout("SSH in the machine".to_owned()))
    }

    pub(crate) fn copy(&self, files: &[&Path]) -> Outcome<()> {
        self.must(
            &self.ssh(&format!("mkdir -p {FOLDER}"), 60),
            "mkdir in the machine",
        )?;
        for file in files {
            file_name(file)?;
            let program = self
                .client("/usr/bin/scp", 900)
                .arg("--")
                .arg(file)
                .arg(format!("{}:{FOLDER}/", self.target));
            self.must(&program, "copy into the machine")?;
        }
        Ok(())
    }

    /// Starts `<program> during` and lets it run; what it prints goes into `reports`.
    pub(crate) fn start(&self, program: &Path, reports: File) -> Outcome<Box<dyn Running>> {
        let name = file_name(program)?;
        let command = format!("cd {FOLDER} && chmod +x {name} && exec sudo ./{name} during");
        // A machine without power does not close the connection; the silence does.
        let program = self
            .client("/usr/bin/ssh", 1800)
            .args(["-o", "ServerAliveInterval=2", "-o", "ServerAliveCountMax=2"])
            // The lost connection is expected; ssh need not say it.
            .args(["-o", "LogLevel=QUIET"])
            .arg(&self.target)
            .arg(command);
        self.runner.start(&program, reports)
    }

    /// Copies one file into the machine under another name.
    pub(crate) fn copy_as(&self, file: &Path, name: &str) -> Outcome<()> {
        let program = self
            .client("/usr/bin/scp", 900)
            .arg("--")
            .arg(file)
            .arg(format!("{}:{FOLDER}/{name}", self.target));
        self.must(&program, "copy into the machine")?;
        Ok(())
    }

    /// Runs a copied program as root with one word, and returns what it printed.
    pub(crate) fn execute(&self, program: &Path, stage: &str) -> Outcome<String> {
        let name = file_name(program)?;
        let command = format!("cd {FOLDER} && chmod +x {name} && sudo ./{name} {stage} 2>&1");
        self.must(&self.ssh(&command, 1800), &format!("{name} {stage}"))
    }
}
