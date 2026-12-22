//! The keystroke wake (IOL). Some devices notice a typed key only at their own next timer tick: IOL sleeps in
//! `poll([its packet socket, stdin], 4 ms)`, and a key it took in a quick look while busy is echoed only after that sleep
//! (2 % of keys 4.3-4.6 ms late, measured 2026-11-27, docs/briefs/lane-a-REPORT.md Job 4). One datagram on its packet
//! socket ends that sleep at once. The recorder sees both sides of the console, so it is the one that knows a key got no
//! answer: when a key was written to such a device and nothing came back within WAKE_DELAY, it asks once, with one
//! datagram to the socket the device's runner gave (twinax-iol `--wake`), and the runner sends the device its wake frame.
//!
//! No timer runs while nobody types: the timer is armed by a key written and is one-shot.
//!
//! ON by default since the live proof (2026-11-28, docs/briefs/iolwake-live-REPORT.md): at one frame per key the IOL L2
//! and L3 images count nothing on the port (no input, runt or error), learn no MAC, change no topology and lose no ping.
//! `TWINAX_CONSOLE_WAKE_US=off` turns it off, `N` sets another delay, `TWINAX_CONSOLE_WAKE_TRIES=N` how often one key is
//! asked about. A value that cannot be read is said once on stderr at the start, and `list` says the mode in force.
use std::ffi::OsStr;
use std::os::fd::RawFd;
use std::time::{Duration, Instant};

/// The delay when no number is given: far below IOL's 4 ms tick, so a key that would wait the whole tick waits about this
/// much instead. Chosen live against 300 us and 0 (2026-11-28, 7 rounds of 200 keys, iolwake-live-REPORT.md). On the
/// server: the p99 below 300's in both passes (0.539 / 0.599 ms against 0.683 / 0.863) and the median below 0's in
/// every pass (0.273 / 0.280 against 0.319-0.351), with about 25-1000 times fewer frames than 0 (a wake for 2.3-4.3 % of
/// keys on the server, 0.1-0.2 % on a member; 0 sends one with every key). On a node where the device answers later than
/// 150 us more often, more keys get a wake: at worst every key, which is 0, and step 1 proved one frame per key harmless
/// to the device (no counter, MAC, topology change or lost ping on the L2 and L3 images).
pub const WAKE_DELAY: Duration = Duration::from_micros(150);

/// When one unanswered key is asked about: at these multiples of the delay after the key (150, 450 and 1050 us at the
/// default), until an answer comes. A wake IOL reads while it is busy, before it takes the key, ends no sleep: the key then
/// waits out the next 4 ms tick. A second ask ends that sleep. At most WAKE_TRIES frames per key, never a stream.
pub const TRY_AT: [u32; 3] = [1, 3, 7];
pub const WAKE_TRIES: usize = TRY_AT.len();
/// The asks per key when TWINAX_CONSOLE_WAKE_TRIES is not set. 1 = the one frame per key that 0.7.2 proved live; the lead
/// sets it from the trace of the slow keys (docs/briefs/wake2-REPORT.md item 1).
// one ask per key: the live trace (2026-11-28, 4 runs, 28 slow keys on the server) found 0 a second ask would end: IOL
// got the wake and stayed busy. The 3-ask plan stays reachable by TWINAX_CONSOLE_WAKE_TRIES for a later A/B.
pub const DEFAULT_TRIES: usize = 1;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Delay {
    Off,             // never (TWINAX_CONSOLE_WAKE_US=off): the "before" of a measurement
    Now,             // at once with every key written (=0)
    After(Duration), // when the key got no answer within this long
}

/// TWINAX_CONSOLE_WAKE_US: unset, empty or "on" = WAKE_DELAY (the default since the live proof), "off" = never, a number =
/// that many microseconds (0 = with every key). Anything else = never: an unreadable setting is a request to change it,
/// so -> also the one line to say at the start (the value named, "the wake is off"). Read as the environment holds it: a
/// value that is not UTF-8 is unreadable, never unset (unset would be on).
pub fn delay_from(v: Option<&OsStr>) -> (Delay, Option<String>) {
    let Some(raw) = v else { return (Delay::After(WAKE_DELAY), None) };
    let bad = || (Delay::Off, Some(format!("twinax-console: TWINAX_CONSOLE_WAKE_US={:?} is not off, on or a number of microseconds: the wake is off", raw.to_string_lossy())));
    match raw.to_str().map(|s| s.trim()) {
        Some("off") => (Delay::Off, None),
        Some("") | Some("on") => (Delay::After(WAKE_DELAY), None),
        Some(s) => match s.parse::<u64>() {
            Ok(0) => (Delay::Now, None),
            Ok(us) => (Delay::After(Duration::from_micros(us.min(1_000_000))), None),
            Err(_) => bad(),
        },
        None => bad(),
    }
}

/// TWINAX_CONSOLE_WAKE_TRIES: unset or empty = DEFAULT_TRIES, 1..=WAKE_TRIES = that many asks per key (1 = the one frame per
/// key of 0.7.2, kept for the A/B). Anything else = 1, the behaviour proven live, with the line to say at the start.
pub fn tries_from(v: Option<&OsStr>) -> (usize, Option<String>) {
    let Some(raw) = v else { return (DEFAULT_TRIES, None) };
    match raw.to_str().map(|s| s.trim()) {
        Some("") => (DEFAULT_TRIES, None),
        Some(s) => match s.parse::<usize>() {
            Ok(n) if (1..=WAKE_TRIES).contains(&n) => (n, None),
            _ => (1, Some(format!("twinax-console: TWINAX_CONSOLE_WAKE_TRIES={:?} is not a number from 1 to {}: each key is asked about once", raw.to_string_lossy(), WAKE_TRIES))),
        },
        None => (1, Some(format!("twinax-console: TWINAX_CONSOLE_WAKE_TRIES={:?} is not a number from 1 to {}: each key is asked about once", raw.to_string_lossy(), WAKE_TRIES))),
    }
}

/// The mode in force, as `list` says it: None = off, else (the delay in us, 0 = with every key; the asks per key).
pub fn mode(delay: Delay, tries: usize) -> Option<(u64, usize)> {
    match delay {
        Delay::Off => None,
        Delay::Now => Some((0, 1)), // with every key written: one frame per write, no timer
        Delay::After(d) => Some((d.as_micros() as u64, tries)),
    }
}

/// One device's wake: where to ask, and whether a key is waiting for its answer.
pub struct Wake {
    to: libc::sockaddr_un,
    len: libc::socklen_t,
    pub due: Option<Instant>,
    pub sent: u64,
    began: Option<Instant>,    // when the running wait began
    last_key: Option<Instant>, // the last key written during it
    wait: Duration,
    tried: usize, // asks already made in the running wait
}

impl Wake {
    pub fn new(path: &str) -> Option<Wake> {
        let mut to: libc::sockaddr_un = unsafe { std::mem::zeroed() };
        to.sun_family = libc::AF_UNIX as libc::sa_family_t;
        let b = path.as_bytes();
        if b.is_empty() || b.len() >= to.sun_path.len() {
            return None;
        }
        for (i, c) in b.iter().enumerate() {
            to.sun_path[i] = *c as libc::c_char;
        }
        let len = (std::mem::size_of::<libc::sa_family_t>() + b.len() + 1) as libc::socklen_t;
        Some(Wake { to, len, due: None, sent: 0, began: None, last_key: None, wait: Duration::ZERO, tried: 0 })
    }

    /// Keys were just written to the device. -> true: ask now (Delay::Now). Otherwise a wait starts, unless one already
    /// runs (an earlier key still waits: its moment stays, a stream of keys never pushes the wake away).
    pub fn keys_written(&mut self, now: Instant, delay: Delay) -> bool {
        match delay {
            Delay::Off => false,
            Delay::Now => true,
            Delay::After(d) => {
                if self.due.is_none() {
                    self.due = Some(now + d);
                    self.began = Some(now);
                    self.wait = d;
                    self.tried = 0;
                }
                self.last_key = Some(now);
                false
            }
        }
    }

    /// The device said something: it is awake. -> the new moment to arm when a later key is still waiting: an answer to the
    /// first of two keys 100 us apart must not cancel the second one's wake (review 1, item 5).
    pub fn answered(&mut self) -> Option<Instant> {
        let later = match (self.due, self.began, self.last_key) {
            (Some(_), Some(b), Some(k)) if k > b => Some(k + self.wait),
            _ => None,
        };
        self.due = later;
        self.began = later.map(|_| self.last_key.unwrap_or_else(Instant::now));
        self.tried = 0;
        later
    }

    /// The timer went off. -> true when this device is to be asked now. The wait goes on to the next moment of TRY_AT
    /// (skipping one that passed while the loop was late: no two frames back to back) until `tries` asks were made; an
    /// answer ends it sooner (answered), and the next key starts a new wait.
    pub fn fire(&mut self, now: Instant, tries: usize) -> bool {
        let Some(d) = self.due else { return false };
        if d > now {
            return false;
        }
        let (began, last) = (self.began.unwrap_or(d), tries.clamp(1, WAKE_TRIES));
        self.tried += 1;
        while self.tried < last && began + self.wait * TRY_AT[self.tried] <= now {
            self.tried += 1;
        }
        if self.tried < last {
            self.due = Some(began + self.wait * TRY_AT[self.tried]);
        } else {
            self.due = None;
            self.began = None;
        }
        true
    }

    /// One datagram to the runner, never waited for: a runner that is not there yet, or a queue that is full (wakes
    /// already wait there), loses nothing that matters.
    pub fn send(&mut self, fd: RawFd) {
        let r = unsafe { libc::sendto(fd, b"w".as_ptr() as *const libc::c_void, 1, libc::MSG_DONTWAIT, &self.to as *const _ as *const libc::sockaddr, self.len) };
        if r == 1 {
            self.sent += 1;
        }
    }
}

/// A socket to send the wakes from (any datagram socket: the runner reads only that one came).
pub fn sender() -> RawFd {
    unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_DGRAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC, 0) }
}

/// One-shot timer for the earliest wait (sub-millisecond: the loop's own wait is in whole milliseconds).
pub struct Timer {
    pub fd: RawFd,
    armed: Option<Instant>,
}

impl Timer {
    #[allow(clippy::new_without_default)]
    pub fn new() -> Timer {
        Timer { fd: unsafe { libc::timerfd_create(libc::CLOCK_MONOTONIC, libc::TFD_NONBLOCK | libc::TFD_CLOEXEC) }, armed: None }
    }

    /// Go off at `at`, unless already set to go off sooner.
    pub fn arm(&mut self, at: Instant) {
        if self.armed.is_some_and(|t| t <= at) || self.fd < 0 {
            return;
        }
        // relative: an Instant has no clock value to give the kernel. Never zero (zero would disarm it)
        let left = at.saturating_duration_since(Instant::now()).max(Duration::from_micros(1));
        let spec = libc::itimerspec {
            it_interval: libc::timespec { tv_sec: 0, tv_nsec: 0 },
            it_value: libc::timespec { tv_sec: left.as_secs() as _, tv_nsec: left.subsec_nanos() as _ },
        };
        unsafe { libc::timerfd_settime(self.fd, 0, &spec, std::ptr::null_mut()) };
        self.armed = Some(at);
    }

    /// It went off: taken note of (its count read), not armed until the next wait.
    pub fn went_off(&mut self) {
        let mut n = 0u64;
        unsafe { libc::read(self.fd, &mut n as *mut u64 as *mut libc::c_void, 8) };
        self.armed = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn os(s: &str) -> Option<&OsStr> {
        Some(OsStr::new(s))
    }

    #[test]
    fn the_delay_comes_from_the_environment() {
        assert_eq!(delay_from(None), (Delay::After(WAKE_DELAY), None), "on since the live proof");
        assert_eq!(WAKE_DELAY, Duration::from_micros(150));
        assert_eq!(delay_from(os("")).0, Delay::After(WAKE_DELAY));
        assert_eq!(delay_from(os("off")), (Delay::Off, None));
        assert_eq!(delay_from(os("on")).0, Delay::After(WAKE_DELAY));
        assert_eq!(delay_from(os("0")), (Delay::Now, None));
        assert_eq!(delay_from(os(" 150 ")), (Delay::After(Duration::from_micros(150)), None));
        assert_eq!(delay_from(os("nonsense")).0, Delay::Off);
    }

    #[test]
    fn an_unreadable_delay_is_off_and_said_with_its_value() {
        let (d, said) = delay_from(os("15O"));
        assert_eq!(d, Delay::Off);
        let said = said.expect("an unreadable value is said");
        assert!(said.contains("TWINAX_CONSOLE_WAKE_US=\"15O\"") && said.contains("the wake is off"), "{}", said);
        for ok in ["", "on", "off", "0", "300"] {
            assert_eq!(delay_from(os(ok)).1, None, "{:?} is readable: nothing to say", ok);
        }
        assert_eq!(delay_from(None).1, None);
    }

    #[test]
    fn a_delay_that_is_not_utf8_is_unreadable_not_unset() {
        use std::os::unix::ffi::OsStrExt;
        let (d, said) = delay_from(Some(OsStr::from_bytes(b"15\xff")));
        assert_eq!(d, Delay::Off, "unset would be on: a value that is there but unreadable is off");
        assert!(said.is_some_and(|l| l.contains("the wake is off")));
    }

    #[test]
    fn the_asks_per_key_come_from_the_environment() {
        assert_eq!(tries_from(None), (DEFAULT_TRIES, None));
        assert_eq!((WAKE_TRIES, DEFAULT_TRIES), (3, 1), "three asks available, one by default (the live trace)");
        assert_eq!(tries_from(os("")), (DEFAULT_TRIES, None));
        assert_eq!(tries_from(os("1")), (1, None), "the one frame per key of 0.7.2, for the A/B");
        assert_eq!(tries_from(os("3")), (3, None));
        for bad in ["0", "4", "x"] {
            let (n, said) = tries_from(os(bad));
            assert_eq!(n, 1, "{:?}", bad);
            assert!(said.is_some_and(|l| l.contains(&format!("TWINAX_CONSOLE_WAKE_TRIES={:?}", bad)) && l.contains("asked about once")));
        }
        use std::os::unix::ffi::OsStrExt;
        assert_eq!(tries_from(Some(OsStr::from_bytes(b"\xff"))).0, 1);
    }

    #[test]
    fn the_mode_in_force_is_off_or_the_microseconds() {
        assert_eq!(mode(Delay::Off, 3), None);
        assert_eq!(mode(Delay::Now, 3), Some((0, 1)));
        assert_eq!(mode(Delay::After(Duration::from_micros(150)), 3), Some((150, 3)));
        assert_eq!(mode(delay_from(os("bad")).0, WAKE_TRIES), None, "an unreadable delay is listed as off");
    }

    #[test]
    fn an_unanswered_key_is_asked_again_at_three_and_seven_times_the_delay_then_left() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        let us = Duration::from_micros;
        let d = Delay::After(us(150));
        w.keys_written(t0, d);
        assert!(w.fire(t0 + us(150), WAKE_TRIES));
        assert_eq!(w.due, Some(t0 + us(450)), "the second ask");
        assert!(!w.fire(t0 + us(449), WAKE_TRIES));
        assert!(w.fire(t0 + us(450), WAKE_TRIES));
        assert_eq!(w.due, Some(t0 + us(1050)), "the third ask");
        assert!(w.fire(t0 + us(1050), WAKE_TRIES));
        assert_eq!(w.due, None, "three asks, then the key is left to the device");
        assert!(!w.fire(t0 + us(5000), WAKE_TRIES));
    }

    #[test]
    fn an_answer_ends_the_asking() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        let d = Delay::After(Duration::from_micros(150));
        w.keys_written(t0, d);
        assert!(w.fire(t0 + Duration::from_micros(150), WAKE_TRIES));
        assert_eq!(w.answered(), None);
        assert_eq!(w.due, None);
        assert!(!w.fire(t0 + Duration::from_micros(450), WAKE_TRIES));
        // the next key starts its own wait with all its asks
        let t1 = t0 + Duration::from_millis(2);
        w.keys_written(t1, d);
        assert!(w.fire(t1 + Duration::from_micros(150), WAKE_TRIES));
        assert_eq!(w.due, Some(t1 + Duration::from_micros(450)));
    }

    #[test]
    fn one_try_is_the_one_frame_per_key() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        w.keys_written(t0, Delay::After(Duration::from_micros(150)));
        assert!(w.fire(t0 + Duration::from_micros(150), 1));
        assert_eq!(w.due, None, "TWINAX_CONSOLE_WAKE_TRIES=1: asked once");
    }

    #[test]
    fn a_late_timer_skips_the_asks_it_missed_instead_of_sending_them_back_to_back() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        w.keys_written(t0, Delay::After(Duration::from_micros(150)));
        assert!(w.fire(t0 + Duration::from_micros(500), WAKE_TRIES), "late past the second moment");
        assert_eq!(w.due, Some(t0 + Duration::from_micros(1050)), "the next ask still to come, not one at once");
        assert!(w.fire(t0 + Duration::from_micros(1050), WAKE_TRIES));
        assert_eq!(w.due, None);
        let t1 = t0 + Duration::from_millis(3);
        w.keys_written(t1, Delay::After(Duration::from_micros(150)));
        assert!(w.fire(t1 + Duration::from_millis(2), WAKE_TRIES), "late past every moment: one ask");
        assert_eq!(w.due, None);
    }

    #[test]
    fn a_key_with_no_answer_is_woken_once_at_its_own_moment() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        let d = Delay::After(Duration::from_micros(300));
        assert!(!w.keys_written(t0, d));
        assert_eq!(w.due, Some(t0 + Duration::from_micros(300)));
        // a second key 100 us later does not push the moment away
        assert!(!w.keys_written(t0 + Duration::from_micros(100), d));
        assert_eq!(w.due, Some(t0 + Duration::from_micros(300)));
        assert!(!w.fire(t0 + Duration::from_micros(299), 1));
        assert!(w.fire(t0 + Duration::from_micros(300), 1));
        assert!(!w.fire(t0 + Duration::from_micros(900), 1), "once (one try), not again");
        assert_eq!(w.due, None);
    }

    #[test]
    fn an_answer_in_time_means_no_wake() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        w.keys_written(t0, Delay::After(Duration::from_micros(300)));
        assert_eq!(w.answered(), None);
        assert!(!w.fire(t0 + Duration::from_millis(5), WAKE_TRIES));
    }

    #[test]
    fn an_answer_to_the_first_of_two_keys_leaves_the_second_its_wake() {
        let mut w = Wake::new("/tmp/x").unwrap();
        let t0 = Instant::now();
        let d = Delay::After(Duration::from_micros(300));
        w.keys_written(t0, d);
        let t1 = t0 + Duration::from_micros(100);
        w.keys_written(t1, d);
        w.answered(); // the first key's echo
        assert_eq!(w.due, Some(t1 + Duration::from_micros(300)), "the second key keeps a wait of its own");
        assert!(!w.fire(t1 + Duration::from_micros(299), 1));
        assert!(w.fire(t1 + Duration::from_micros(300), 1), "the second key is woken");
        // its answer then ends it: nothing written after it (one ask: with more, a key written while the second key's
        // wait still runs keeps a wait of its own, as the second key did)
        w.keys_written(t1 + Duration::from_millis(1), d);
        w.answered();
        assert_eq!(w.due, None);
    }

    #[test]
    fn off_never_waits_and_now_asks_at_once() {
        let mut w = Wake::new("/tmp/x").unwrap();
        assert!(!w.keys_written(Instant::now(), Delay::Off));
        assert_eq!(w.due, None);
        assert!(w.keys_written(Instant::now(), Delay::Now));
        assert_eq!(w.due, None, "no timer for at-once");
    }

    #[test]
    fn a_path_too_long_for_a_socket_is_no_wake() {
        assert!(Wake::new(&"x".repeat(200)).is_none());
        assert!(Wake::new("").is_none());
    }

    #[test]
    fn the_timer_goes_off_after_a_fraction_of_a_millisecond_and_only_once() {
        let mut t = Timer::new();
        let t0 = Instant::now();
        t.arm(t0 + Duration::from_micros(200));
        t.arm(t0 + Duration::from_millis(50)); // later than the armed one: no change
        let mut p = libc::pollfd { fd: t.fd, events: libc::POLLIN, revents: 0 };
        assert_eq!(unsafe { libc::poll(&mut p, 1, 100) }, 1);
        let took = t0.elapsed();
        assert!(took >= Duration::from_micros(200) && took < Duration::from_millis(40), "{:?}", took);
        t.went_off();
        p.revents = 0;
        assert_eq!(unsafe { libc::poll(&mut p, 1, 20) }, 0, "one-shot: nothing runs afterwards");
    }
}
