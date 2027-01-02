use std::path::Path;

use super::fake::Fake;
use super::{Action, Presence, Proxmox};
use crate::config::tests::example;
use crate::error::LabError;

const NAME: &str = "opstend-next-demo-9000";
const MARK: &str = "opstend-lab-mark-demo";

fn actions() -> [Action<'static>; 7] {
    let file = Path::new("/var/tmp/x");
    [
        Action::ImportDisk { image: file },
        Action::CloudInit {
            key: file,
            user: "lab",
        },
        Action::Resize,
        Action::Start,
        Action::PowerOff,
        Action::Unlock,
        Action::Destroy,
    ]
}

#[test]
fn a_foreign_machine_on_a_number_of_the_lab_is_never_changed() {
    let config = example();
    let foreign = [
        Fake::with_guest(9000, "somebody-else", MARK),
        Fake::with_guest(9000, NAME, "their own note"),
        Fake::with_guest(9000, NAME, "opstend-lab-mark-demo-two"),
        Fake::with_guest(9000, "opstend-next-demo-9001", MARK),
    ];
    for fake in foreign {
        let door = Proxmox {
            runner: &fake,
            config: &config,
        };
        let vm = config.vm(9000).unwrap();
        for action in actions() {
            assert!(
                matches!(door.act(vm, action), Err(LabError::Foreign { .. })),
                "{action:?}"
            );
        }
        assert!(matches!(
            door.act(vm, Action::Create),
            Err(LabError::Occupied(_))
        ));
        assert_eq!(fake.changes(), Vec::<String>::new());
        assert!(fake.guest(9000).is_some());
    }
}

#[test]
fn the_name_of_a_foreign_machine_is_not_repeated() {
    let config = example();
    let fake = Fake::with_guest(9000, "private-name", "private note");
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    let vm = config.vm(9000).unwrap();
    let error = door.act(vm, Action::Destroy).unwrap_err().to_string();
    assert!(!error.contains("private"), "{error}");
}

#[test]
fn doubt_stops_every_change() {
    let config = example();
    let fake = Fake::with_guest(9000, NAME, MARK);
    fake.0.borrow_mut().fail = Some("qm config");
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    let vm = config.vm(9000).unwrap();
    assert!(door.look(vm).is_err());
    for action in actions() {
        assert!(door.act(vm, action).is_err(), "{action:?}");
    }
    assert_eq!(fake.changes(), Vec::<String>::new());
}

#[test]
fn an_own_machine_is_created_started_and_destroyed() {
    let config = example();
    let fake = Fake::default();
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    let vm = config.vm(9000).unwrap();
    assert_eq!(door.look(vm).unwrap(), Presence::Absent);
    door.act(vm, Action::Create).unwrap();
    assert_eq!(door.look(vm).unwrap(), Presence::Ours);
    door.act(vm, Action::Start).unwrap();
    assert!(fake.guest(9000).unwrap().running);
    door.act(vm, Action::PowerOff).unwrap();
    door.act(vm, Action::Destroy).unwrap();
    assert_eq!(door.look(vm).unwrap(), Presence::Absent);
}

#[test]
fn the_search_for_an_address_asks_for_names_of_files_only() {
    let config = example();
    let fake = Fake::default();
    fake.0.borrow_mut().configured.insert("192.0.2.11".into());
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    assert!(door.address_configured(config.vm(9001).unwrap()).unwrap());
    assert!(!door.address_configured(config.vm(9002).unwrap()).unwrap());
    let calls = fake.0.borrow().calls.clone();
    assert_eq!(calls[0], "grep -rlwF -- ip=192.0.2.11 /etc/pve/nodes");
}

#[test]
fn storage_space_and_disks_are_read() {
    let config = example();
    let fake = Fake::with_guest(9000, NAME, MARK);
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    assert_eq!(door.storage_available_kib().unwrap(), 800_000_000);
    assert!(door.has_disks(config.vm(9000).unwrap()).unwrap());
    assert!(!door.has_disks(config.vm(9001).unwrap()).unwrap());
}
