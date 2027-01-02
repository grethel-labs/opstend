use std::pin::pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::task::{Context, Wake, Waker};
use std::time::Duration;

use opstend_contracts::time::Time;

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
    assert_eq!(clock.now().unix(), 1000);
    clock.clone().advance(Duration::from_millis(2500));
    assert_eq!(clock.now().unix(), 1002);
    assert_eq!(clock.monotonic(), Duration::from_millis(2500));
}

#[test]
fn a_sleeper_wakes_when_its_time_has_come_and_not_before() {
    let clock = clock();
    let woken = Arc::new(Woken(AtomicU32::new(0)));
    let waker = Waker::from(Arc::clone(&woken));
    let mut context = Context::from_waker(&waker);
    let mut sleep = pin!(clock.sleep(Duration::from_secs(10)));
    assert!(sleep.as_mut().poll_once(&mut context).is_pending());
    clock.advance(Duration::from_secs(9));
    assert_eq!(woken.0.load(Ordering::Relaxed), 0);
    clock.advance(Duration::from_secs(1));
    assert_eq!(woken.0.load(Ordering::Relaxed), 1);
    assert!(sleep.as_mut().poll_once(&mut context).is_ready());
}

trait PollOnce: std::future::Future + Unpin {
    fn poll_once(&mut self, context: &mut Context<'_>) -> std::task::Poll<Self::Output> {
        std::pin::Pin::new(self).poll(context)
    }
}

impl<F: std::future::Future + Unpin> PollOnce for F {}
