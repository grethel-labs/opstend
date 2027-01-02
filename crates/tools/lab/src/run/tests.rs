use super::{remove, sweep};
use crate::config::tests::example;
use crate::proxmox::Proxmox;
use crate::proxmox::fake::Fake;

const MARK: &str = "opstend-lab-mark-demo";

#[test]
fn a_sweep_removes_own_leftovers_and_leaves_foreign_machines() {
    let config = example();
    let fake = Fake::with_guest(9000, "opstend-next-demo-9000", MARK);
    {
        let mut world = fake.0.borrow_mut();
        let mut foreign = world.guests[&9000].clone();
        foreign.name = "somebody-else".into();
        world.guests.insert(9001, foreign);
        // Broken off in the middle of the import: running and still locked.
        let left = world.guests.get_mut(&9000).unwrap();
        left.running = true;
        left.locked = true;
    }
    sweep(&Proxmox {
        runner: &fake,
        config: &config,
    })
    .unwrap();
    assert!(fake.guest(9000).is_none());
    assert!(fake.guest(9001).is_some());
    assert!(
        fake.changes()
            .iter()
            .all(|c| c.split(' ').nth(2) == Some("9000"))
    );
}

#[test]
fn a_machine_whose_disks_stay_is_reported() {
    let config = example();
    let fake = Fake::with_guest(9000, "opstend-next-demo-9000", MARK);
    fake.0.borrow_mut().fail = Some("qm destroy");
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    assert!(remove(&door, config.vm(9000).unwrap()).is_err());
    assert!(fake.guest(9000).is_some());
}

#[test]
fn disks_without_a_machine_count_as_not_deleted() {
    let config = example();
    let fake = Fake::default();
    fake.0.borrow_mut().orphans.insert(9000);
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    let error = remove(&door, config.vm(9000).unwrap()).unwrap_err();
    assert!(error.to_string().contains("disks"), "{error}");
    assert_eq!(fake.changes(), Vec::<String>::new());
}

#[test]
fn removing_a_foreign_machine_is_refused() {
    let config = example();
    let fake = Fake::with_guest(9000, "somebody-else", MARK);
    let door = Proxmox {
        runner: &fake,
        config: &config,
    };
    assert!(remove(&door, config.vm(9000).unwrap()).is_err());
    assert_eq!(fake.changes(), Vec::<String>::new());
    assert!(fake.guest(9000).is_some());
}
