//! Real programs: what they get, what comes back, and that nothing of them stays.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use opstend_contracts::kind::ErrorKind;
use opstend_contracts::secret::Secret;

use super::{Ended, Executable, Program, Programs, table};
use crate::clock::{Clock, Moment, Pending, SystemClock, within};
use crate::error::SysError;
use crate::ids::SystemIds;
use crate::lanes::Limits;
use crate::pool::Pool;

const SHELL: Executable = Executable::any("/bin/sh");
const SHORT: Duration = Duration::from_millis(300);
const LONG: Duration = Duration::from_secs(5);

const HOUR: Duration = Duration::from_secs(3600);

/// A clock on which an hour is over as soon as a file is there, so that no slow computer misses the deadline.
struct OverWhenReady {
    clock: SystemClock,
    ready: PathBuf,
}

impl Clock for OverWhenReady {
    fn unix_ms(&self) -> u64 {
        self.clock.unix_ms()
    }

    fn moment(&self) -> Moment {
        self.clock.moment()
    }

    fn sleep_until(&self, end: Moment) -> Pending<'_, ()> {
        if end.since(self.moment()) < HOUR / 2 {
            return self.clock.sleep_until(end);
        }
        Box::pin(async {
            while !self.ready.exists() {
                self.clock.sleep(Duration::from_millis(5)).await;
            }
        })
    }
}

fn programs() -> Programs {
    let clock = Arc::new(SystemClock::start());
    Programs::new(clock.clone(), Arc::new(SystemIds::new(clock)))
}

fn script(text: &str) -> Program {
    Program::new(SHELL).arg("-c").arg(text)
}

/// Starts three processes in three different relations to the script, writes their numbers to `folder`, and
/// lets none of them end when asked.
fn stubborn(folder: &Path, then: &str) -> Program {
    let child = |name: &str| {
        let file = folder.join(name);
        let file = file.display();
        format!(
            "trap \"\" TERM; echo $$ > {file}.new; mv {file}.new {file}; while :; do sleep 1; done"
        )
    };
    script(&format!(
        "trap '' TERM
         sh -c '{}' &
         setsid sh -c '{}' &
         (setsid sh -c '{}' > /dev/null 2>&1 < /dev/null &)
         while [ ! -e {dir}/group ] || [ ! -e {dir}/session ] || [ ! -e {dir}/orphan ]; do sleep 0.01; done
         touch {dir}/ready
         {then}",
        child("group"),
        child("session"),
        child("orphan"),
        dir = folder.display(),
    ))
}

fn left(folder: &Path) -> Vec<&'static str> {
    let runs = |name: &&str| {
        let number = std::fs::read_to_string(folder.join(name)).unwrap();
        let entry = table::entry(number.trim().parse().unwrap()).unwrap();
        entry.is_some_and(|e| !e.ended)
    };
    ["group", "session", "orphan"]
        .into_iter()
        .filter(runs)
        .collect()
}

#[tokio::test]
async fn input_outputs_and_code_arrive() {
    let program = script("cat; echo no >&2; exit 3").input("yes");
    let finished = programs().run(program).await.unwrap();
    assert_eq!(finished.ended, Ended::Code(3));
    assert_eq!(
        (finished.out, finished.err),
        (b"yes".into(), b"no\n".into())
    );
}

#[tokio::test]
async fn a_secret_arrives_through_the_standard_input_only() {
    let program = script("cat; cat /proc/$$/environ /proc/$$/cmdline >&2");
    let program = program.secret_input(Secret::new("hunter-2".into()));
    let finished = programs().run(program).await.unwrap();
    assert_eq!(finished.out, b"hunter-2");
    assert!(!String::from_utf8_lossy(&finished.err).contains("hunter-2"));
}

/// `busy` would say that nothing was done, but the program has run.
#[tokio::test]
async fn a_full_pool_changes_no_result_and_leaves_no_process() {
    let folder = tempfile::tempdir().unwrap();
    let mut programs = programs();
    programs.looks = Pool::new(Limits {
        running: 0,
        waiting: 0,
    });
    let program = stubborn(folder.path(), "echo done").grace(SHORT);
    let finished = programs.run(program).await.unwrap();
    assert_eq!(finished.out, b"done\n");
    assert!(left(folder.path()).is_empty());
}

#[tokio::test]
async fn a_program_sees_nothing_of_our_environment() {
    let program = Program::new(Executable::any("/usr/bin/env"));
    let finished = programs().run(program).await.unwrap();
    let text = String::from_utf8(finished.out).unwrap();
    let mut names: Vec<&str> = text.lines().filter_map(|l| l.split('=').next()).collect();
    names.sort_unstable();
    assert_eq!(names, ["LC_ALL", "OPSTEND_PROCESS", "PATH"]);
}

#[tokio::test]
async fn a_program_may_ignore_its_input() {
    let program = script("exit 0").input(vec![b'x'; 1024 * 1024]);
    let finished = programs().run(program).await.unwrap();
    assert_eq!(finished.ended, Ended::Code(0));
}

#[tokio::test]
async fn a_signal_is_not_read_as_a_code() {
    let finished = programs().run(script("kill -9 $$")).await.unwrap();
    assert_eq!(finished.ended, Ended::Signal(9));
}

#[tokio::test]
async fn a_program_that_is_not_there_is_unsupported() {
    let program = Program::new(Executable::any("/usr/bin/no-such-program"));
    let error = programs().run(program).await.unwrap_err();
    assert_eq!(error.kind(), ErrorKind::Unsupported);
}

#[tokio::test]
async fn output_over_the_maximum_ends_the_program() {
    let exact = script("printf 1234").output_max(4);
    assert_eq!(programs().run(exact).await.unwrap().out, b"1234");
    let endless = script("while :; do echo 1234; done").output_max(4);
    let error = programs().run(endless).await.unwrap_err();
    assert!(
        matches!(error, SysError::TooMuchOutput { max: 4, .. }),
        "{error}"
    );
}

#[tokio::test]
async fn after_the_deadline_nothing_runs_also_what_ignores_the_request_to_end() {
    let folder = tempfile::tempdir().unwrap();
    let program = stubborn(folder.path(), "while :; do sleep 1; done");
    let clock = Arc::new(OverWhenReady {
        clock: SystemClock::start(),
        ready: folder.path().join("ready"),
    });
    let programs = Programs::new(clock.clone(), Arc::new(SystemIds::new(clock)));
    let error = programs.run(program.deadline(HOUR).grace(SHORT)).await;
    let error = error.unwrap_err();
    assert_eq!(error.kind(), ErrorKind::Timeout);
    assert_eq!(left(folder.path()), Vec::<&str>::new());
}

#[tokio::test]
async fn what_a_program_leaves_running_ends_with_it_also_if_that_was_meant() {
    let folder = tempfile::tempdir().unwrap();
    let finished = programs().run(stubborn(folder.path(), "echo done")).await;
    assert_eq!(finished.unwrap().out, b"done\n");
    assert_eq!(left(folder.path()), Vec::<&str>::new());
}

#[tokio::test]
async fn dropping_the_future_ends_everything() {
    let (folder, clock) = (tempfile::tempdir().unwrap(), SystemClock::start());
    let programs = programs();
    let run = programs.run(stubborn(folder.path(), "while :; do sleep 1; done").deadline(LONG));
    let ready = async {
        while !folder.path().join("ready").exists() {
            clock.sleep(Duration::from_millis(5)).await;
        }
    };
    // cancel safe: dropping `run` is what is tested
    tokio::select! {
        _ = run => panic!("the program does not end by itself"),
        () = ready => {}
    }
    let gone = async {
        while !left(folder.path()).is_empty() {
            clock.sleep(Duration::from_millis(5)).await;
        }
    };
    assert!(within(&clock, LONG, gone).await.is_some());
}

#[tokio::test]
async fn a_program_is_asked_to_end_and_may_still_write_before_it_is_killed() {
    let folder = tempfile::tempdir().unwrap();
    let file = folder.path().join("asked");
    let program = script(&format!(
        "trap 'head -c 200000 /dev/zero; touch {}; exit 0' TERM; while :; do sleep 0.01; done",
        file.display()
    ));
    let error = programs().run(program.deadline(SHORT).grace(LONG)).await;
    assert_eq!(error.unwrap_err().kind(), ErrorKind::Timeout);
    assert!(file.exists());
}
