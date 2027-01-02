//! The one door to `sudo`. Other guests run on the same host, so the list of calls is fixed, every number is
//! a [`VmId`] of the range, and every `qm` call on an existing machine first proves that this lab made it.

use std::path::Path;

use crate::config::{Config, VmId};
use crate::error::{LabError, Outcome};
use crate::shell::program::{Output, Program, Runner};

const SUDO: &str = "/usr/bin/sudo";
const QM: &str = "/usr/sbin/qm";
const PVESM: &str = "/usr/sbin/pvesm";
const GREP: &str = "/usr/bin/grep";
const CONFIGS: &str = "/etc/pve/nodes";

/// What lab may ask `qm` to do. There is no free text.
#[derive(Debug, Clone, Copy)]
pub(crate) enum Action<'a> {
    Create,
    ImportDisk { image: &'a Path },
    CloudInit { key: &'a Path, user: &'a str },
    Resize,
    Start,
    PowerOff,
    Unlock,
    Destroy,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Presence {
    Absent,
    Ours,
    /// Why it is not ours. Never holds its name.
    Foreign(&'static str),
}

pub(crate) struct Proxmox<'a> {
    pub(crate) runner: &'a dyn Runner,
    pub(crate) config: &'a Config,
}

fn sudo(program: &str, deadline_s: u32) -> Program {
    Program::new(SUDO, deadline_s).arg("-n").arg(program)
}

fn failed(what: &str, output: &Output) -> LabError {
    LabError::Command {
        what: what.to_owned(),
        detail: output.said(),
    }
}

/// The value of a key that stands exactly once in the output of `qm config`.
fn single<'t>(text: &'t str, key: &str) -> Option<&'t str> {
    let mut values = text
        .lines()
        .filter_map(|l| l.strip_prefix(key)?.strip_prefix(": "));
    let value = values.next()?;
    values.next().is_none().then_some(value.trim())
}

impl Proxmox<'_> {
    /// Reads the configuration of a machine and says whose it is. Doubt is an error.
    pub(crate) fn look(&self, vm: VmId) -> Outcome<Presence> {
        let program = sudo(QM, 60).arg("config").arg(vm.number().to_string());
        let output = self.runner.run(&program);
        if !output.ok() {
            let gone = output.stderr.contains("does not exist");
            return if gone && output.code.is_some() {
                Ok(Presence::Absent)
            } else {
                Err(failed("qm config", &output))
            };
        }
        let name = single(&output.stdout, "name");
        if name != Some(self.config.name(vm).as_str()) {
            return Ok(Presence::Foreign("another name"));
        }
        // Proxmox stores the description with a trailing line break, shown as %0A.
        let description = single(&output.stdout, "description");
        let mark = description.map(|d| d.trim_end_matches("%0A"));
        if mark != Some(self.config.mark().as_str()) {
            return Ok(Presence::Foreign("no mark of this lab"));
        }
        Ok(Presence::Ours)
    }

    /// The only function that changes a machine.
    pub(crate) fn act(&self, vm: VmId, action: Action<'_>) -> Outcome<()> {
        let presence = self.look(vm)?;
        let refused = |why: &str| LabError::Foreign {
            vm: vm.number(),
            why: why.to_owned(),
        };
        match (action, presence) {
            (Action::Create, Presence::Absent) => {}
            (Action::Create, Presence::Ours | Presence::Foreign(_)) => {
                return Err(LabError::Occupied(format!(
                    "number {} is taken",
                    vm.number()
                )));
            }
            (_, Presence::Ours) => {}
            (_, Presence::Foreign(why)) => return Err(refused(why)),
            (_, Presence::Absent) => return Err(refused("it does not exist")),
        }
        let (verb, deadline_s, options) = self.command(vm, action);
        let program = sudo(QM, deadline_s)
            .arg(verb)
            .arg(vm.number().to_string())
            .args(options);
        let output = self.runner.run(&program);
        if output.ok() {
            Ok(())
        } else {
            Err(failed(&format!("qm {verb} {}", vm.number()), &output))
        }
    }

    fn command(&self, vm: VmId, action: Action<'_>) -> (&'static str, u32, Vec<String>) {
        let config = self.config;
        let storage = config.storage();
        let words = |list: &[&str]| list.iter().map(|w| (*w).to_owned()).collect();
        match action {
            Action::Create => (
                "create",
                120,
                words(&[
                    "--name",
                    &config.name(vm),
                    "--description",
                    &config.mark(),
                    "--memory",
                    &config.memory_mib().to_string(),
                    "--balloon",
                    "0",
                    "--cores",
                    &config.cores().to_string(),
                    "--cpu",
                    "host",
                    "--ostype",
                    "l26",
                    "--net0",
                    &format!("virtio,bridge={}", config.bridge()),
                    "--scsihw",
                    "virtio-scsi-single",
                    "--serial0",
                    "socket",
                    "--onboot",
                    "0",
                ]),
            ),
            Action::ImportDisk { image } => (
                "set",
                600,
                words(&[
                    "--scsi0",
                    &format!("{storage}:0,import-from={},discard=on", image.display()),
                    "--boot",
                    "order=scsi0",
                ]),
            ),
            Action::CloudInit { key, user } => (
                "set",
                120,
                words(&[
                    "--ide2",
                    &format!("{storage}:cloudinit"),
                    "--ciuser",
                    user,
                    "--sshkeys",
                    &key.display().to_string(),
                    "--ipconfig0",
                    &config.network(vm),
                    "--nameserver",
                    &config.nameserver().to_string(),
                    "--ciupgrade",
                    "0",
                ]),
            ),
            Action::Resize => (
                "resize",
                120,
                words(&["scsi0", &format!("{}G", config.disk_gib())]),
            ),
            Action::Start => ("start", 180, Vec::new()),
            // `stop` cuts the power: the guest is not asked.
            Action::PowerOff => ("stop", 120, Vec::new()),
            Action::Unlock => ("unlock", 60, Vec::new()),
            Action::Destroy => (
                "destroy",
                300,
                words(&["--destroy-unreferenced-disks", "1"]),
            ),
        }
    }

    /// Free space of the storage in KiB.
    pub(crate) fn storage_available_kib(&self) -> Outcome<u64> {
        let output = self.runner.run(&sudo(PVESM, 60).arg("status"));
        if !output.ok() {
            return Err(LabError::Command {
                what: "pvesm status".to_owned(),
                detail: format!("exit {:?}", output.code),
            });
        }
        let row = output.stdout.lines().find_map(|line| {
            let mut words = line.split_whitespace();
            (words.next() == Some(self.config.storage())).then(|| words.nth(4))
        });
        let missing = || LabError::Config(format!("storage {} has no size", self.config.storage()));
        row.flatten()
            .ok_or_else(missing)?
            .parse()
            .map_err(|error: std::num::ParseIntError| {
                LabError::Config(format!("storage size: {error}"))
            })
    }

    /// Whether the storage still holds a disk of this number.
    pub(crate) fn has_disks(&self, vm: VmId) -> Outcome<bool> {
        let program = sudo(PVESM, 60)
            .arg("list")
            .arg(self.config.storage())
            .arg("--vmid")
            .arg(vm.number().to_string());
        let output = self.runner.run(&program);
        if !output.ok() {
            return Err(failed("pvesm list", &output));
        }
        // The first line is the head of the table.
        Ok(output.stdout.lines().skip(1).any(|l| !l.trim().is_empty()))
    }

    /// Whether any guest configuration on this host, running or not, names the address of this number.
    pub(crate) fn address_configured(&self, vm: VmId) -> Outcome<bool> {
        // -w: `ip=<address>` followed by `/`, `,` or the end of the line, but not by another digit.
        let program = sudo(GREP, 60)
            .arg("-rlwF")
            .arg("--")
            .arg(format!("ip={}", self.config.address(vm)))
            .arg(CONFIGS);
        let output = self.runner.run(&program);
        match output.code {
            Some(0) => Ok(true),
            Some(1) => Ok(false),
            // The output names files of foreign guests, so it is not repeated.
            Some(_) | None => Err(LabError::Command {
                what: "search of the guest configurations".to_owned(),
                detail: format!("exit {:?}", output.code),
            }),
        }
    }
}

#[cfg(test)]
pub(crate) mod fake;
#[cfg(test)]
mod tests;
