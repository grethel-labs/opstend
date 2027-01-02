//! One run: a machine is made, used, cut off from power, used again and deleted. What a broken run left
//! behind is removed first.

use std::path::{Path, PathBuf};

use crate::config::{Config, VmId};
use crate::error::{LabError, Outcome};
use crate::guest::{self, Guest};
use crate::image;
use crate::proxmox::{Action, Presence, Proxmox};
use crate::shell::program::Runner;
use crate::shell::{files, out};

/// Deletes a machine of this lab and proves that nothing of it is left.
pub(crate) fn remove(door: &Proxmox<'_>, vm: VmId) -> Outcome<()> {
    if let Presence::Foreign(why) = door.look(vm)? {
        let why = why.to_owned();
        return Err(LabError::Foreign {
            vm: vm.number(),
            why,
        });
    }
    if door.look(vm)? == Presence::Ours {
        // A run that was broken off may have left a lock behind.
        if door.act(vm, Action::PowerOff).is_err() {
            door.act(vm, Action::Unlock)?;
            door.act(vm, Action::PowerOff)?;
        }
        door.act(vm, Action::Destroy)?;
    }
    if door.look(vm)? != Presence::Absent {
        return Err(LabError::NotGone(format!("machine {}", vm.number())));
    }
    if door.has_disks(vm)? {
        return Err(LabError::NotGone(format!("disks of {}", vm.number())));
    }
    files::remove(
        door.config.state_dir(),
        &format!("known_hosts.{}", vm.number()),
    )
}

/// Removes every machine that carries the mark of this lab. Others are left alone.
pub(crate) fn sweep(door: &Proxmox<'_>) -> Outcome<()> {
    for vm in door.config.range() {
        match door.look(vm)? {
            Presence::Ours => {
                out::line(&format!("removing {} from an earlier run", vm.number()));
                remove(door, vm)?;
            }
            Presence::Foreign(why) => {
                out::line(&format!(
                    "{} is not of this lab ({why}): left alone",
                    vm.number()
                ));
            }
            Presence::Absent => {}
        }
    }
    Ok(())
}

pub(crate) struct Job {
    /// Run in the machine with `before`, and after the power cut with `after`.
    pub(crate) program: PathBuf,
    pub(crate) files: Vec<PathBuf>,
}

fn create(door: &Proxmox<'_>, vm: VmId, image: &Path, key: &Path) -> Outcome<()> {
    let public = key.with_extension("pub");
    door.act(vm, Action::Create)?;
    door.act(vm, Action::ImportDisk { image })?;
    door.act(
        vm,
        Action::CloudInit {
            key: &public,
            user: guest::USER,
        },
    )?;
    door.act(vm, Action::Resize)?;
    door.act(vm, Action::Start)
}

fn use_machine(door: &Proxmox<'_>, runner: &dyn Runner, vm: VmId, job: &Job) -> Outcome<()> {
    let machine = Guest::new(runner, door.config, vm)?;
    out::line("waiting for SSH");
    machine.wait()?;
    let mut all: Vec<&Path> = job.files.iter().map(PathBuf::as_path).collect();
    all.push(&job.program);
    machine.copy(&all)?;
    out::line("running: before");
    out::line(&machine.execute(&job.program, "before")?);
    out::line("cutting the power");
    door.act(vm, Action::PowerOff)?;
    door.act(vm, Action::Start)?;
    machine.wait()?;
    out::line("running: after");
    out::line(&machine.execute(&job.program, "after")?);
    Ok(())
}

/// Checks the files, removes what is left over, makes one machine, lets `use_it` work with it and deletes
/// it, whatever happened.
pub(crate) fn with_machine(
    runner: &dyn Runner,
    config: &Config,
    job: &Job,
    use_it: impl FnOnce(&Proxmox<'_>, VmId) -> Outcome<()>,
) -> Outcome<()> {
    for file in job.files.iter().chain([&job.program]) {
        guest::file_name(file)?;
        if !file.is_file() {
            return Err(LabError::Config(format!(
                "{}: no such file",
                file.display()
            )));
        }
    }
    let _lock = files::lock(config.state_dir())?;
    let door = Proxmox { runner, config };
    sweep(&door)?;
    let image = image::fetch(runner, &image::pin()?, config.state_dir())?;
    let key = guest::key(runner, config)?;
    crate::host::has_room(&door)?;
    let vm = crate::host::free_place(&door)?;
    out::line(&format!("making machine {}", vm.number()));
    let used = create(&door, vm, &image, &key).and_then(|()| use_it(&door, vm));
    out::line("deleting the machine");
    let removed = remove(&door, vm);
    if let (Err(first), Err(second)) = (&used, &removed) {
        out::error(&format!("also: {first}"));
        out::error(&format!("cleanup failed, run `sweep`: {second}"));
    }
    removed.and(used)?;
    out::line("machine and disks are gone");
    Ok(())
}

pub(crate) fn run(runner: &dyn Runner, config: &Config, job: &Job) -> Outcome<()> {
    with_machine(runner, config, job, |door, vm| {
        use_machine(door, runner, vm, job)
    })
}

#[cfg(test)]
mod tests;
