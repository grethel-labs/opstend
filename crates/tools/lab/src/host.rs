//! Checks before a machine is made: memory, space, a free number and a free address.

use std::path::Path;

use crate::config::{Config, VmId};
use crate::error::{LabError, Outcome};
use crate::proxmox::{Presence, Proxmox};
use crate::shell::files;
use crate::shell::program::Program;

const MEMINFO: &str = "/proc/meminfo";

/// `MemAvailable` in MiB.
fn available_mib(meminfo: &str) -> Option<u64> {
    let line = meminfo
        .lines()
        .find_map(|l| l.strip_prefix("MemAvailable:"))?;
    match line.split_whitespace().next()?.parse::<u64>() {
        Ok(kib) => Some(kib / 1024),
        Err(_not_a_number) => None,
    }
}

/// Whether the load of the last minute is below the limit; `loadavg` as the kernel writes it.
pub(crate) fn calm(config: &Config, loadavg: &str) -> Outcome<()> {
    let first = loadavg.split(['.', ' ']).next().unwrap_or_default();
    let load: u32 = first.parse().map_err(|error: std::num::ParseIntError| {
        LabError::NotEnough(format!("knowledge of the load: {error}"))
    })?;
    if load >= config.max_load() {
        return Err(LabError::NotEnough(format!(
            "rest: load {load}, a machine is made below {}",
            config.max_load()
        )));
    }
    Ok(())
}

pub(crate) fn enough(config: &Config, meminfo: &str, storage_kib: u64) -> Outcome<()> {
    let needed = u64::from(config.memory_mib()) + u64::from(config.keep_free_mib());
    let available = available_mib(meminfo)
        .ok_or_else(|| LabError::NotEnough("knowledge: no MemAvailable".to_owned()))?;
    if available < needed {
        return Err(LabError::NotEnough(format!(
            "memory: {available} MiB available, {needed} MiB needed"
        )));
    }
    // Twice the disk: the image is imported beside what others still write.
    let space = u64::from(config.disk_gib()) * 2 * 1024 * 1024;
    if storage_kib < space {
        return Err(LabError::NotEnough(format!(
            "space: {storage_kib} KiB available, {space} KiB needed"
        )));
    }
    Ok(())
}

pub(crate) fn has_room(door: &Proxmox<'_>) -> Outcome<()> {
    calm(door.config, &files::read(Path::new("/proc/loadavg"))?)?;
    let meminfo = files::read(Path::new(MEMINFO))?;
    enough(door.config, &meminfo, door.storage_available_kib()?)
}

/// Whether something answers at the address or has answered lately.
fn address_answers(door: &Proxmox<'_>, vm: VmId) -> Outcome<bool> {
    let address = door.config.address(vm).to_string();
    let ping = Program::new("/usr/bin/ping", 20)
        .args(["-c", "2", "-W", "1", "-q"])
        .arg(&address);
    if door.runner.run(&ping).ok() {
        return Ok(true);
    }
    let neighbour = Program::new("/usr/sbin/ip", 20)
        .args(["-4", "neigh", "show"])
        .arg(&address);
    let output = door.runner.run(&neighbour);
    if !output.ok() {
        return Err(LabError::Command {
            what: "ip neigh".to_owned(),
            detail: output.said(),
        });
    }
    // The ping turns an old entry into DELAY or PROBE, so a machine that just left counts as taken for a
    // moment: the safe side.
    let live = ["REACHABLE", "PERMANENT", "DELAY", "PROBE"];
    Ok(live.iter().any(|state| output.stdout.contains(state)))
}

/// The first number of the range that has no machine, no disks and a free address.
pub(crate) fn free_place(door: &Proxmox<'_>) -> Outcome<VmId> {
    for vm in door.config.range() {
        let taken = door.look(vm)? != Presence::Absent
            || door.has_disks(vm)?
            || door.address_configured(vm)?
            || address_answers(door, vm)?;
        if !taken {
            return Ok(vm);
        }
    }
    Err(LabError::Occupied(
        "every number of the range is in use".to_owned(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::tests::example;

    #[test]
    fn a_host_without_enough_memory_or_space_gets_no_machine() {
        let config = example();
        let meminfo = |mib: u64| format!("MemTotal: 1 kB\nMemAvailable: {} kB\n", mib * 1024);
        let plenty = 100 * 1024 * 1024;
        assert!(enough(&config, &meminfo(2048 + 20480), plenty).is_ok());
        assert!(enough(&config, &meminfo(2048 + 20479), plenty).is_err());
        assert!(enough(&config, "MemTotal: 5 kB\n", plenty).is_err());
        assert!(enough(&config, &meminfo(90_000), 1024).is_err());
    }

    #[test]
    fn a_busy_host_gets_no_machine() {
        let config = example();
        assert!(calm(&config, "29.99 40.0 50.0 1/900 12\n").is_ok());
        assert!(calm(&config, "30.00 1.0 1.0 1/900 12\n").is_err());
        assert!(calm(&config, "").is_err());
    }
}
