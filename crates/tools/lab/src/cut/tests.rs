use std::cell::RefCell;
use std::io::Write as _;
use std::path::Path;
use std::time::Duration;

use super::{Round, whole_lines};
use crate::config::Config;
use crate::config::tests::EXAMPLE;
use crate::error::Outcome;
use crate::guest::Guest;
use crate::proxmox::Proxmox;
use crate::proxmox::fake::Fake;
use crate::shell::program::{Output, Program, Runner, Running};

/// The host of [`Fake`] plus a machine that answers over SSH.
struct Machine {
    host: Fake,
    /// What `during` prints, and whether it then ends by itself.
    says: &'static str,
    ends: bool,
    /// What reached the machine as reports.
    got: RefCell<String>,
}

struct During(bool);

impl Running for During {
    fn ended(&mut self) -> Outcome<bool> {
        Ok(self.0)
    }

    fn finish(self: Box<Self>) -> Outcome<()> {
        Ok(())
    }
}

impl Runner for Machine {
    fn run(&self, program: &Program) -> Output {
        if program.path == "/usr/bin/sudo" {
            return self.host.run(program);
        }
        let last = program.args.last().map(|a| a.to_string_lossy());
        if last.is_some_and(|to| to.ends_with("/reports")) {
            let from = program.args.iter().rev().nth(1).unwrap();
            *self.got.borrow_mut() = std::fs::read_to_string(from).unwrap();
        }
        Output {
            code: Some(0),
            stdout: String::new(),
            stderr: String::new(),
        }
    }

    fn start(&self, _program: &Program, mut output: std::fs::File) -> Outcome<Box<dyn Running>> {
        output.write_all(self.says.as_bytes()).unwrap();
        Ok(Box::new(During(self.ends)))
    }

    fn pause(&self, _time: Duration) {}
}

fn play(says: &'static str, ends: bool) -> (Machine, Outcome<()>) {
    let folder = tempfile::tempdir().unwrap();
    let text = EXAMPLE.replace("/var/tmp/opstend-lab", folder.path().to_str().unwrap());
    let config = Config::parse(&text).unwrap();
    let machine = Machine {
        host: Fake::with_guest(9000, "opstend-next-demo-9000", "opstend-lab-mark-demo"),
        says,
        ends,
        got: RefCell::default(),
    };
    let vm = config.vm(9000).unwrap();
    let door = Proxmox {
        runner: &machine,
        config: &config,
    };
    let round = Round {
        door: &door,
        machine: Guest::new(&machine, &config, vm).unwrap(),
        vm,
        program: Path::new("writer"),
    };
    let played = round.play(1, Duration::from_millis(5));
    (machine, played)
}

#[test]
fn a_report_the_cut_took_apart_is_not_one() {
    assert_eq!(whole_lines("1\n2\n3"), "1\n2\n");
    assert_eq!(whole_lines("12"), "");
}

#[test]
fn a_round_cuts_the_power_and_hands_over_the_whole_reports() {
    let (machine, played) = play("1\n2\n3", false);
    played.unwrap();
    assert_eq!(*machine.got.borrow(), "1\n2\n");
    assert_eq!(machine.host.changes(), ["qm stop 9000", "qm start 9000"]);
}

#[test]
fn a_program_that_ends_by_itself_proves_nothing_and_the_power_stays_on() {
    let (machine, played) = play("1\n", true);
    assert!(played.is_err());
    assert_eq!(machine.host.changes(), Vec::<String>::new());
}

#[test]
fn without_a_report_the_power_is_not_cut() {
    let (machine, played) = play("", false);
    assert!(played.is_err());
    assert_eq!(machine.host.changes(), Vec::<String>::new());
}
