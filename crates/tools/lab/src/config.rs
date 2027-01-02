//! The local file: which numbers, addresses and places the lab may use. It lies outside the repository.
//! `lab.example.toml` shows its form.

use std::net::Ipv4Addr;
use std::path::PathBuf;

use serde::Deserialize;

use crate::error::{LabError, Outcome};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct LocalFile {
    owner: String,
    first_vmid: u32,
    count: u32,
    first_address: Ipv4Addr,
    prefix_len: u8,
    gateway: Ipv4Addr,
    nameserver: Ipv4Addr,
    bridge: String,
    storage: String,
    state_dir: PathBuf,
    memory_mib: u32,
    cores: u32,
    disk_gib: u32,
    keep_free_mib: u32,
    #[serde(default = "default_max_load")]
    max_load: u32,
}

fn default_max_load() -> u32 {
    30
}

/// A number inside the allowed range. Only [`Config::vm`] makes one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct VmId(u32);

impl VmId {
    pub(crate) fn number(self) -> u32 {
        self.0
    }
}

#[derive(Debug)]
pub(crate) struct Config {
    file: LocalFile,
}

/// Lowercase letters, digits and `-`: safe in a name, a description and an argument.
fn plain(text: &str, max: usize) -> bool {
    !text.is_empty()
        && text.len() <= max
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

impl Config {
    pub(crate) fn parse(text: &str) -> Outcome<Self> {
        let file: LocalFile = toml::from_str(text).map_err(|e| LabError::Config(e.to_string()))?;
        let bad = |why: &str| Err(LabError::Config(why.to_owned()));
        if !plain(&file.owner, 16) {
            return bad("owner: at most 16 of a-z, 0-9, -");
        }
        if !plain(&file.storage, 40) || !plain(&file.bridge, 15) {
            return bad("storage and bridge: a-z, 0-9, -");
        }
        if file.first_vmid < 100 || file.count == 0 || file.count > 100 {
            return bad("first_vmid from 100, count from 1 to 100");
        }
        if !(8..=30).contains(&file.prefix_len) {
            return bad("prefix_len from 8 to 30");
        }
        let last = u32::from(file.first_address).checked_add(file.count - 1);
        if last.is_none() || file.first_vmid.checked_add(file.count - 1).is_none() {
            return bad("the range does not fit");
        }
        Ok(Self { file })
    }

    pub(crate) fn vm(&self, number: u32) -> Outcome<VmId> {
        let offset = number.checked_sub(self.file.first_vmid);
        match offset {
            Some(o) if o < self.file.count => Ok(VmId(number)),
            Some(_) | None => Err(LabError::OutOfRange { vm: number }),
        }
    }

    pub(crate) fn range(&self) -> impl Iterator<Item = VmId> + use<> {
        let first = self.file.first_vmid;
        (0..self.file.count).filter_map(move |i| first.checked_add(i).map(VmId))
    }

    pub(crate) fn address(&self, vm: VmId) -> Ipv4Addr {
        let offset = vm.0.saturating_sub(self.file.first_vmid);
        Ipv4Addr::from(u32::from(self.file.first_address).saturating_add(offset))
    }

    pub(crate) fn name(&self, vm: VmId) -> String {
        format!("opstend-next-{}-{}", self.file.owner, vm.0)
    }

    /// The mark that says this lab made the machine.
    pub(crate) fn mark(&self) -> String {
        format!("opstend-lab-mark-{}", self.file.owner)
    }

    pub(crate) fn state_dir(&self) -> &std::path::Path {
        &self.file.state_dir
    }

    pub(crate) fn storage(&self) -> &str {
        &self.file.storage
    }

    pub(crate) fn bridge(&self) -> &str {
        &self.file.bridge
    }

    pub(crate) fn network(&self, vm: VmId) -> String {
        format!(
            "ip={}/{},gw={}",
            self.address(vm),
            self.file.prefix_len,
            self.file.gateway
        )
    }

    pub(crate) fn nameserver(&self) -> Ipv4Addr {
        self.file.nameserver
    }

    pub(crate) fn memory_mib(&self) -> u32 {
        self.file.memory_mib
    }

    pub(crate) fn cores(&self) -> u32 {
        self.file.cores
    }

    pub(crate) fn disk_gib(&self) -> u32 {
        self.file.disk_gib
    }

    pub(crate) fn keep_free_mib(&self) -> u32 {
        self.file.keep_free_mib
    }

    /// The lab makes no machine while the load of the host is this high.
    pub(crate) fn max_load(&self) -> u32 {
        self.file.max_load
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) const EXAMPLE: &str = include_str!("../lab.example.toml");

    pub(crate) fn example() -> Config {
        Config::parse(EXAMPLE).unwrap()
    }

    #[test]
    fn numbers_outside_the_range_are_refused() {
        let config = example();
        assert!(config.vm(9000).is_ok());
        assert!(config.vm(9009).is_ok());
        for number in [0, 100, 8999, 9010, u32::MAX] {
            assert!(
                matches!(config.vm(number), Err(LabError::OutOfRange { .. })),
                "{number}"
            );
        }
    }

    #[test]
    fn each_number_has_its_own_address() {
        let config = example();
        let vm = config.vm(9003).unwrap();
        assert_eq!(config.address(vm), Ipv4Addr::new(192, 0, 2, 13));
        assert_eq!(config.name(vm), "opstend-next-demo-9003");
    }

    #[test]
    fn a_local_file_with_unknown_or_unsafe_values_is_refused() {
        let unknown = format!("{EXAMPLE}\nforce = true\n");
        let unsafe_owner = EXAMPLE.replace("\"demo\"", "\"a b; rm\"");
        let huge = EXAMPLE.replace("count = 10", "count = 100000");
        for text in [unknown, unsafe_owner, huge] {
            assert!(Config::parse(&text).is_err(), "{text}");
        }
    }
}
