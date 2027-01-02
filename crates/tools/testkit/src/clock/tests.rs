use std::future::Future;
use std::pin::pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::task::{Context, Poll, Wake, Waker};
use std::time::Duration;

use opstend_contracts::time::Time;
use opstend_sys::clock::{Clock, within};

use super::FakeClock;

struct Woken(AtomicU32);

impl Wake for Woken {
    fn wake(self: Arc<Self>) {
        self.0.fetch_add(1, Ordering::Relaxed);
    }
}

fn clock() -> FakeClock {
    FakeClock::starting_at(Time::from_unix(1000).unwrap())
}

#[test]
fn time_stands_still_until_the_test_moves_it() {
    let clock = clock();
    let start = clock.moment();
    assert_eq!(clock.unix_ms(), 1_000_000);
    clock.clone().advance(Duration::from_millis(2500));
    assert_eq!(clock.unix_ms(), 1_002_500);
    assert_eq!(clock.now().unix(), 1002);
    assert_eq!(clock.moment().since(start), Duration::from_millis(2500));
}

#[test]
fn a_sleeper_wakes_when_its_time_has_come_and_not_before() {
    let clock = clock();
    let woken = Arc::new(Woken(AtomicU32::new(0)));
    let waker = Waker::from(Arc::clone(&woken));
    let mut context = Context::from_waker(&waker);
    let mut sleep = clock.sleep(Duration::from_secs(10));
    assert!(sleep.as_mut().poll(&mut context).is_pending());
    clock.advance(Duration::from_secs(9));
    assert_eq!(woken.0.load(Ordering::Relaxed), 0);
    clock.advance(Duration::from_secs(1));
    assert_eq!(woken.0.load(Ordering::Relaxed), 1);
    assert!(sleep.as_mut().poll(&mut context).is_ready());
}

#[test]
fn a_limit_ends_work_when_the_test_moves_the_clock_past_it() {
    let clock = clock();
    let mut context = Context::from_waker(Waker::noop());
    let never = std::future::pending::<()>();
    let mut limited = pin!(within(&clock, Duration::from_secs(5), never));
    assert!(limited.as_mut().poll(&mut context).is_pending());
    clock.advance(Duration::from_secs(5));
    assert_eq!(limited.as_mut().poll(&mut context), Poll::Ready(None));
}
