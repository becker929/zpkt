//! Threads that take work in turn, and a bell that says when it is enough.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use zpkt_base::{Error, Result};

pub(crate) fn lock<T>(what: &Mutex<T>) -> MutexGuard<'_, T> {
    what.lock().unwrap_or_else(PoisonError::into_inner)
}

type Work = Box<dyn FnOnce() + Send>;

/// Do this. Where it fails in a way that nobody thought of, that is an error like any other, and it says what happened. The place in
/// the code is on standard error, which `keep.log` has.
pub fn caught<T>(work: impl FnOnce() -> Result<T>) -> Result<T> {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(work)).unwrap_or_else(|why| {
        let text = why.downcast_ref::<String>().cloned();
        let text = text.or_else(|| why.downcast_ref::<&str>().map(|text| (*text).to_owned()));
        Err(Error(format!("zpkt's own code failed: {}", text.unwrap_or_default())))
    })
}

/// So many threads at most. Dropped, it does what it was given and ends.
pub struct Pool {
    give: Mutex<Option<Sender<Work>>>,
    threads: Mutex<Vec<std::thread::JoinHandle<()>>>,
}

impl Pool {
    pub fn new(size: usize, name: &str) -> Pool {
        let (give, take) = channel::<Work>();
        let take = Arc::new(Mutex::new(take));
        let next = |take: &Mutex<Receiver<Work>>| lock(take).recv();
        let one = |_| {
            let take = take.clone();
            let work = move || {
                while let Ok(work) = next(&take) {
                    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(work)); // the next one is still made
                }
            };
            std::thread::Builder::new().name(name.to_owned()).spawn(work).ok()
        };
        let threads = (0..size.max(1)).filter_map(one).collect();
        Pool { give: Mutex::new(Some(give)), threads: Mutex::new(threads) }
    }

    pub fn submit(&self, work: impl FnOnce() + Send + 'static) {
        if let Some(give) = lock(&self.give).as_ref() {
            let _ = give.send(Box::new(work));
        }
    }

    /// Take nothing more, and wait until everything is done.
    pub fn close(&self) {
        lock(&self.give).take();
        let threads = std::mem::take(&mut *lock(&self.threads));
        threads.into_iter().for_each(|thread| drop(thread.join()));
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        self.close();
    }
}

/// Said once: it is enough.
#[derive(Default)]
pub struct Enough {
    said: Arc<AtomicBool>,
    held: Mutex<()>,
    bell: Condvar,
}

impl Enough {
    pub fn say(&self) {
        let _held = lock(&self.held);
        self.said.store(true, Ordering::SeqCst);
        self.bell.notify_all();
    }

    pub fn is_said(&self) -> bool {
        self.said.load(Ordering::SeqCst)
    }

    /// The same as a flag that others look at.
    pub fn flag(&self) -> Arc<AtomicBool> {
        self.said.clone()
    }

    /// Wait so long for it at most. Answers whether it is said.
    pub fn wait(&self, long: Duration) -> bool {
        let until = Instant::now() + long;
        let mut held = lock(&self.held);
        while !self.is_said() {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            held = self.bell.wait_timeout(held, left).unwrap_or_else(PoisonError::into_inner).0;
        }
        self.is_said()
    }
}

/// `work` of each item, so many at a time, answered in the items' order.
pub fn each<T: Send, R: Send>(size: usize, items: Vec<T>, work: impl Fn(T) -> R + Sync) -> Vec<R> {
    let count = items.len();
    let left = Mutex::new(items.into_iter().enumerate());
    let made = Mutex::new(Vec::with_capacity(count));
    std::thread::scope(|threads| {
        for _ in 0..size.clamp(1, count.max(1)) {
            threads.spawn(|| {
                loop {
                    let Some((k, item)) = lock(&left).next() else { return };
                    let answer = work(item);
                    lock(&made).push((k, answer));
                }
            });
        }
    });
    let mut made = made.into_inner().unwrap_or_else(PoisonError::into_inner);
    made.sort_by_key(|(k, _)| *k);
    made.into_iter().map(|(_, answer)| answer).collect()
}

/// A folder of its own that goes with it.
pub struct Scratch(pub std::path::PathBuf);

impl Scratch {
    pub fn new(name: &str) -> std::io::Result<Scratch> {
        static COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let one = COUNT.fetch_add(1, Ordering::Relaxed);
        let folder = std::env::temp_dir().join(format!("zpkt-{name}-{}-{one}", std::process::id()));
        std::fs::create_dir_all(&folder)?;
        Ok(Scratch(folder))
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answers_come_in_order_and_all_work_is_done() {
        assert_eq!(each(3, (0..50).collect(), |n: i32| n * n), (0..50).map(|n| n * n).collect::<Vec<_>>());
        assert_eq!(each(3, Vec::<i32>::new(), |n| n), Vec::<i32>::new());
        let count = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let pool = Pool::new(2, "test");
        for n in 0..20 {
            let count = count.clone();
            pool.submit(move || {
                assert!(n != 3, "one that fails does not keep the others from being done");
                count.fetch_add(1, Ordering::SeqCst);
            });
        }
        pool.close();
        assert_eq!(count.load(Ordering::SeqCst), 19);
    }

    #[test]
    fn what_nobody_thought_of_is_an_error_that_says_why() {
        assert_eq!(caught(|| Ok(1)).unwrap(), 1);
        let none: [i32; 0] = [];
        let why = caught(|| Ok(none[std::hint::black_box(3)])).unwrap_err().0;
        assert!(why.starts_with("zpkt's own code failed: index out of bounds"), "{why}");
    }

    #[test]
    fn who_waits_hears_that_it_is_enough() {
        let enough = Arc::new(Enough::default());
        assert!(!enough.wait(Duration::from_millis(1)));
        let other = enough.clone();
        let says = std::thread::spawn(move || other.say());
        assert!(enough.wait(Duration::from_secs(20)));
        says.join().unwrap();
    }
}
