//! Power cuts in the middle of the work. `<program> during` runs in the machine and reports on its output what
//! it has made certain; at a random time the power is cut, and `<program> after reports` checks the machine
//! against the reports that reached the host. Several rounds use one machine.
//!
//! The seed gives the same waits again; the instant of the cut still depends on the machine.

use std::path::{Path, PathBuf};
use std::time::Duration;

use opstend_testkit::random::Seeded;

use crate::config::{Config, VmId};
use crate::error::{LabError, Outcome};
use crate::guest::Guest;
use crate::proxmox::{Action, Proxmox};
use crate::run::{Job, with_machine};
use crate::shell::program::{Runner, Running};
use crate::shell::{files, out};

/// The cut comes at most this long after the first report.
const WINDOW_MS: u64 = 10_000;
/// Waits of 100 ms for the first report.
const TRIES: u32 = 1200;

#[derive(Debug, Clone, Copy)]
pub(crate) struct Plan {
    pub(crate) seed: u64,
    pub(crate) rounds: u32,
}

/// The reports that arrived whole: a line the cut took apart is no report.
fn whole_lines(text: &str) -> &str {
    text.rfind('\n')
        .and_then(|end| text.get(..=end))
        .unwrap_or_default()
}

/// Waits until the program has reported something. Without a report a cut would prove nothing.
fn first_report(runner: &dyn Runner, work: &mut Box<dyn Running>, reports: &Path) -> Outcome<()> {
    for _ in 0..TRIES {
        let reported = !whole_lines(&files::read(reports)?).is_empty();
        if work.ended()? {
            return Err(LabError::Command {
                what: "during".to_owned(),
                detail: "ended before the power was cut".to_owned(),
            });
        }
        if reported {
            return Ok(());
        }
        runner.pause(Duration::from_millis(100));
    }
    Err(LabError::Timeout("a first report".to_owned()))
}

struct Round<'a, 'd> {
    door: &'a Proxmox<'d>,
    machine: Guest<'a>,
    vm: VmId,
    program: &'a Path,
}

impl Round<'_, '_> {
    fn play(&self, number: u32, wait: Duration) -> Outcome<()> {
        let folder = self.door.config.state_dir();
        let name = format!("reports.{}", self.vm.number());
        files::remove(folder, &name)?;
        let reports: PathBuf = folder.join(name);
        let runner = self.door.runner;
        let mut work = self
            .machine
            .start(self.program, files::append_to(&reports)?)?;
        first_report(runner, &mut work, &reports)?;
        runner.pause(wait);
        if work.ended()? {
            return Err(LabError::Command {
                what: "during".to_owned(),
                detail: "ended before the power was cut".to_owned(),
            });
        }
        self.door.act(self.vm, Action::PowerOff)?;
        work.finish()?;
        let text = files::read(&reports)?;
        let whole = whole_lines(&text);
        let last = whole.lines().last().unwrap_or_default();
        out::line(&format!(
            "round {number}: power cut {} ms after the first report, {} reports, last: {last}",
            wait.as_millis(),
            whole.lines().count()
        ));
        self.door.act(self.vm, Action::Start)?;
        self.machine.wait()?;
        // Only whole lines go to the check.
        files::cut_to(&reports, whole.len())?;
        self.machine.copy_as(&reports, "reports")?;
        out::line(&self.machine.execute(self.program, "after reports")?);
        Ok(())
    }
}

fn rounds(door: &Proxmox<'_>, vm: VmId, job: &Job, plan: Plan) -> Outcome<()> {
    let machine = Guest::new(door.runner, door.config, vm)?;
    out::line("waiting for SSH");
    machine.wait()?;
    let mut all: Vec<&Path> = job.files.iter().map(PathBuf::as_path).collect();
    all.push(&job.program);
    machine.copy(&all)?;
    out::line("running: before");
    out::line(&machine.execute(&job.program, "before")?);
    let round = Round {
        door,
        machine,
        vm,
        program: &job.program,
    };
    let mut random = Seeded::new(plan.seed);
    for number in 1..=plan.rounds {
        round.play(number, Duration::from_millis(random.below(WINDOW_MS)))?;
    }
    Ok(())
}

pub(crate) fn run(runner: &dyn Runner, config: &Config, job: &Job, plan: Plan) -> Outcome<()> {
    if plan.rounds == 0 {
        return Err(LabError::Config("at least one round".to_owned()));
    }
    out::line(&format!("seed {}, {} rounds", plan.seed, plan.rounds));
    with_machine(runner, config, job, |door, vm| rounds(door, vm, job, plan))
}

#[cfg(test)]
mod tests;
