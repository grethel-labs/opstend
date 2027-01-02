//! A Proxmox host in memory. Every program it is asked to run must be on the fixed list.

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};

use crate::error::Outcome;
use crate::shell::program::{Output, Program, Runner, Running};

#[derive(Debug, Clone, Default)]
pub(crate) struct Guest {
    pub(crate) name: String,
    pub(crate) description: String,
    pub(crate) running: bool,
    pub(crate) locked: bool,
    pub(crate) disks: bool,
}

#[derive(Debug, Default)]
pub(crate) struct World {
    pub(crate) guests: BTreeMap<u32, Guest>,
    /// Addresses that stand in some guest configuration.
    pub(crate) configured: BTreeSet<String>,
    /// Every call that reached the host, as one line.
    pub(crate) calls: Vec<String>,
    pub(crate) fail: Option<&'static str>,
    /// Numbers with disks that belong to no machine.
    pub(crate) orphans: BTreeSet<u32>,
}

#[derive(Debug, Default)]
pub(crate) struct Fake(pub(crate) RefCell<World>);

fn answer(code: i32, stdout: &str, stderr: &str) -> Output {
    Output {
        code: Some(code),
        stdout: stdout.to_owned(),
        stderr: stderr.to_owned(),
    }
}

impl Fake {
    fn create(world: &mut World, number: u32, options: &[&str]) -> Output {
        if world.guests.contains_key(&number) {
            return answer(255, "", "already exists");
        }
        let value = |key: &str| {
            let at = options.iter().position(|w| *w == key);
            at.and_then(|i| options.get(i + 1))
                .copied()
                .unwrap_or_default()
        };
        let guest = Guest {
            name: value("--name").to_owned(),
            description: value("--description").to_owned(),
            ..Guest::default()
        };
        world.guests.insert(number, guest);
        answer(0, "", "")
    }

    pub(crate) fn with_guest(number: u32, name: &str, description: &str) -> Self {
        let fake = Self::default();
        fake.0.borrow_mut().guests.insert(
            number,
            Guest {
                name: name.to_owned(),
                description: description.to_owned(),
                disks: true,
                ..Guest::default()
            },
        );
        fake
    }

    pub(crate) fn guest(&self, number: u32) -> Option<Guest> {
        self.0.borrow().guests.get(&number).cloned()
    }

    /// The calls that change something.
    pub(crate) fn changes(&self) -> Vec<String> {
        let world = self.0.borrow();
        let read = ["qm config", "pvesm status", "pvesm list", "grep"];
        world
            .calls
            .iter()
            .filter(|c| !read.iter().any(|r| c.starts_with(r)))
            .cloned()
            .collect()
    }

    fn qm(world: &mut World, words: &[&str]) -> Output {
        let [verb, number, rest @ ..] = words else {
            return answer(255, "", "usage");
        };
        let number = match number.parse::<u32>() {
            Ok(number) => number,
            Err(error) => return answer(255, "", &error.to_string()),
        };
        if *verb == "create" {
            return Self::create(world, number, rest);
        }
        let missing = format!("Configuration file 'qemu-server/{number}.conf' does not exist\n");
        let Some(guest) = world.guests.get_mut(&number) else {
            return answer(2, "", &missing);
        };
        let lock = |guest: &Guest| guest.locked.then(|| answer(255, "", "VM is locked"));
        match *verb {
            "config" => answer(
                0,
                &format!(
                    "name: {}\ndescription: {}%0A\n",
                    guest.name, guest.description
                ),
                "",
            ),
            "set" => {
                guest.disks = true;
                answer(0, "", "")
            }
            "resize" => answer(0, "", ""),
            "start" => {
                guest.running = true;
                answer(0, "", "")
            }
            "stop" => lock(guest).unwrap_or_else(|| {
                guest.running = false;
                answer(0, "", "")
            }),
            "unlock" => {
                guest.locked = false;
                answer(0, "", "")
            }
            "destroy" => {
                if let Some(refused) = lock(guest) {
                    return refused;
                }
                if guest.running {
                    return answer(255, "", "VM is running");
                }
                world.guests.remove(&number);
                answer(0, "", "")
            }
            _ => answer(255, "", "unknown command"),
        }
    }
}

impl Runner for Fake {
    fn start(&self, _program: &Program, _output: std::fs::File) -> Outcome<Box<dyn Running>> {
        panic!("only the door uses this fake")
    }

    fn pause(&self, _time: std::time::Duration) {}

    fn run(&self, program: &Program) -> Output {
        let args: Vec<String> = program
            .args
            .iter()
            .map(|a| a.to_string_lossy().into_owned())
            .collect();
        let words: Vec<&str> = args.iter().map(String::as_str).collect();
        assert_eq!(
            program.path, "/usr/bin/sudo",
            "only the door uses this fake"
        );
        let ["-n", tool, rest @ ..] = words.as_slice() else {
            panic!("sudo without -n: {words:?}");
        };
        let mut world = self.0.borrow_mut();
        let short = tool.rsplit('/').next().unwrap_or_default();
        let line = format!("{short} {}", rest.join(" "));
        world.calls.push(line.clone());
        if world.fail.is_some_and(|f| line.starts_with(f)) {
            return answer(255, "", "made to fail");
        }
        match (*tool, rest) {
            ("/usr/sbin/qm", rest) => {
                let allowed = [
                    "config", "create", "set", "resize", "start", "stop", "unlock", "destroy",
                ];
                assert!(rest.first().is_some_and(|v| allowed.contains(v)), "{line}");
                Self::qm(&mut world, rest)
            }
            ("/usr/sbin/pvesm", ["status"]) => answer(
                0,
                "Name Type Status Total Used Available %\nlocal-lvm lvmthin active 900 100 800000000 1%\n",
                "",
            ),
            ("/usr/sbin/pvesm", ["list", "local-lvm", "--vmid", number]) => {
                let number: u32 = number.parse().expect("a number");
                let guest = world.guests.get(&number);
                let orphan = world.orphans.contains(&number);
                let row = if orphan || guest.is_some_and(|g| g.disks) {
                    "local-lvm:vm-disk-0 raw images 1 1\n"
                } else {
                    ""
                };
                answer(0, &format!("Volid Format Type Size VMID\n{row}"), "")
            }
            ("/usr/bin/grep", ["-rlwF", "--", pattern, "/etc/pve/nodes"]) => {
                let found = pattern
                    .strip_prefix("ip=")
                    .is_some_and(|a| world.configured.contains(a));
                answer(if found { 0 } else { 1 }, "", "")
            }
            _ => panic!("not on the list: {line}"),
        }
    }
}
