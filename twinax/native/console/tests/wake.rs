//! The keystroke wake, end to end through the real recorder: a fake device that, like IOL, answers a key only when it is
//! woken (a datagram on its wake socket) or at its own 4 ms tick. The recorder is started as its own process with its
//! files in a scratch folder.
use std::ffi::{OsStr, OsString};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::os::fd::AsRawFd;
use std::os::unix::net::{UnixDatagram, UnixStream};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

const TICK: Duration = Duration::from_millis(4); // IOL's own poll timeout
const LAB: &str = "00000000-1010-4000-8000-00000000a4e0"; // hex only: the recorder takes real lab ids (L15-16)

struct Recorder {
    child: Child,
    dir: std::path::PathBuf,
    ctl: String,
}

impl Drop for Recorder {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn recorder(name: &str, wake_us: Option<&str>) -> Recorder {
    let env: Vec<(&str, OsString)> = wake_us.map(|v| ("TWINAX_CONSOLE_WAKE_US", OsString::from(v))).into_iter().collect();
    recorder_with(name, &env, false)
}

/// A recorder with these wake settings; `said`: its stderr kept to be read (said()).
fn recorder_with(name: &str, env: &[(&str, OsString)], said: bool) -> Recorder {
    let dir = std::env::temp_dir().join(format!("twinax-wake-{}-{}", name, std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let ctl = dir.join("ctl.sock").to_string_lossy().to_string();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_twinax-console"));
    cmd.env("TWINAX_CONSOLE_ROOT", dir.join("root")).env("TWINAX_CONSOLE_CTL", &ctl);
    for k in ["NOTIFY_SOCKET", "LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES", "TWINAX_CONSOLE_HOLD", "TWINAX_CONSOLE_WAKE_US", "TWINAX_CONSOLE_WAKE_TRIES"] {
        cmd.env_remove(k);
    }
    for (k, v) in env {
        cmd.env(k, v);
    }
    if said {
        cmd.stderr(Stdio::piped());
    }
    let child = cmd.spawn().unwrap();
    let end = Instant::now() + Duration::from_secs(5);
    while UnixStream::connect(&ctl).is_err() {
        assert!(Instant::now() < end, "the recorder did not start");
        std::thread::sleep(Duration::from_millis(10));
    }
    Recorder { child, dir, ctl }
}

/// What the recorder wrote on stderr up to now (it is stopped to read it).
fn said(r: &mut Recorder) -> String {
    let _ = r.child.kill();
    let _ = r.child.wait();
    let mut s = String::new();
    if let Some(mut e) = r.child.stderr.take() {
        let _ = e.read_to_string(&mut s);
    }
    s
}

fn ask(r: &Recorder, req: &str) -> serde_json::Value {
    let mut s = UnixStream::connect(&r.ctl).unwrap();
    s.write_all(req.as_bytes()).unwrap();
    s.write_all(b"\n").unwrap();
    let mut line = String::new();
    BufReader::new(s).read_line(&mut line).unwrap();
    serde_json::from_str(&line).unwrap()
}

/// The fake device. `answers_at_once`: it echoes every key at once (a device that needs no wake). `swallow`: the first
/// that many wakes for a key end nothing (IOL read them while busy, before it took the key) and only the next one does.
struct Device {
    stop: Arc<AtomicBool>,
    wakes: Arc<AtomicU64>,  // wake datagrams it received
    woken: Arc<AtomicU64>,  // keys it answered because of one
    thread: Option<std::thread::JoinHandle<()>>,
}

impl Drop for Device {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

fn device(r: &Recorder, answers_at_once: bool) -> (Device, u16) {
    device_with(r, answers_at_once, 0)
}

fn device_with(r: &Recorder, answers_at_once: bool, swallow: u64) -> (Device, u16) {
    let (sock, wake) = (r.dir.join("console.sock"), r.dir.join("wake.sock"));
    let got = ask(r, &format!(
        r#"{{"op":"attach","lab":"{}","node":1,"upstream":{{"listen":"{}","wake":"{}"}},"serve":"auto","boot":"new"}}"#,
        LAB, sock.display(), wake.display()
    ));
    assert_eq!(got["ok"], true, "{}", got);
    let port = got["serve"].as_u64().unwrap() as u16;
    let w = UnixDatagram::bind(&wake).unwrap();
    let mut con = UnixStream::connect(&sock).unwrap();
    let (stop, wakes, woken) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicU64::new(0)), Arc::new(AtomicU64::new(0)));
    let (s2, k2, n2) = (stop.clone(), wakes.clone(), woken.clone());
    let thread = std::thread::spawn(move || {
        let mut pending: Option<Instant> = None;
        let mut spent = 0u64; // wakes for the pending key that ended nothing
        let mut buf = [0u8; 4096];
        con.set_nonblocking(true).unwrap();
        w.set_nonblocking(true).unwrap();
        while !s2.load(Ordering::SeqCst) {
            let wait = match pending {
                Some(t) => TICK.saturating_sub(t.elapsed()).as_micros().div_ceil(1000) as i32,
                None => 50,
            };
            let mut p = [
                libc::pollfd { fd: con.as_raw_fd(), events: libc::POLLIN, revents: 0 },
                libc::pollfd { fd: w.as_raw_fd(), events: libc::POLLIN, revents: 0 },
            ];
            unsafe { libc::poll(p.as_mut_ptr(), 2, wait) };
            let mut answer = false;
            if p[0].revents != 0 {
                match con.read(&mut buf) {
                    Ok(0) => return,
                    Ok(_) => {
                        if pending.is_none() {
                            spent = 0;
                        }
                        pending = pending.or(Some(Instant::now()));
                        answer = answers_at_once;
                    }
                    Err(_) => {}
                }
            }
            while w.recv(&mut buf).is_ok() {
                k2.fetch_add(1, Ordering::SeqCst);
                if pending.is_some() && !answer {
                    if spent < swallow {
                        spent += 1;
                        continue;
                    }
                    n2.fetch_add(1, Ordering::SeqCst);
                    answer = true;
                }
            }
            if pending.is_some_and(|t| t.elapsed() >= TICK) {
                answer = true; // its own tick
            }
            if answer && pending.take().is_some() {
                let _ = con.write_all(b"\r\nR1#");
            }
        }
    });
    (Device { stop, wakes, woken, thread: Some(thread) }, port)
}

/// ms from a key to the end of its answer, for `n` keys typed one after another.
fn type_keys(port: u16, n: usize) -> Vec<f64> {
    let mut c = TcpStream::connect(("127.0.0.1", port)).unwrap();
    c.set_nodelay(true).unwrap();
    c.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    let mut hello = [0u8; 12];
    c.read_exact(&mut hello).unwrap(); // the recorder's telnet options
    let mut out = Vec::new();
    let mut buf = [0u8; 256];
    for _ in 0..n {
        let t0 = Instant::now();
        c.write_all(b"\r").unwrap();
        let mut seen = Vec::new();
        while !seen.ends_with(b"#") {
            let k = c.read(&mut buf).unwrap();
            assert!(k > 0, "the console closed");
            seen.extend_from_slice(&buf[..k]);
        }
        out.push(t0.elapsed().as_secs_f64() * 1000.0);
        std::thread::sleep(Duration::from_millis(2));
    }
    out
}

fn pct(xs: &[f64], q: f64) -> f64 {
    let mut v = xs.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    v[((v.len() as f64 * q) as usize).min(v.len() - 1)]
}

fn wakes_listed(r: &Recorder) -> u64 {
    let l = ask(r, r#"{"op":"list"}"#);
    l["devices"][0]["wakes"].as_u64().unwrap_or(u64::MAX)
}

/// Voluntary context switches of the recorder's main thread: how often it woke.
fn main_thread_wakeups(r: &Recorder) -> u64 {
    let pid = r.child.id();
    let s = std::fs::read_to_string(format!("/proc/{}/task/{}/status", pid, pid)).unwrap();
    s.lines().find_map(|l| l.strip_prefix("voluntary_ctxt_switches:")).unwrap().trim().parse().unwrap()
}

#[test]
fn a_key_with_no_answer_is_woken_at_once_instead_of_at_the_devices_tick() {
    let r = recorder("on", Some("300"));
    let (d, port) = device(&r, false);
    let ms = type_keys(port, 100);
    let (p50, p99, worst) = (pct(&ms, 0.5), pct(&ms, 0.99), pct(&ms, 1.0));
    let (wakes, woken) = (d.wakes.load(Ordering::SeqCst), d.woken.load(Ordering::SeqCst));
    eprintln!("woken: p50 {:.3} ms  p99 {:.3} ms  worst {:.3} ms  wakes {}", p50, p99, worst, wakes);
    // a stall of this test machine longer than the fake's 4 ms tick makes it answer by itself: a few such keys are allowed
    assert!(woken >= 95, "keys answered because they were woken, not at the tick: {}", woken);
    // one ask per key by default (wake.rs DEFAULT_TRIES = 1, the live trace of 2026-11-28): never more than one per key
    assert!(wakes <= 100 && wakes >= woken, "at most once per key: {} wakes", wakes);
    assert!(p50 < 2.0, "p50 {:.3} ms", p50);
    assert_eq!(wakes_listed(&r), wakes);
}

#[test]
fn a_key_whose_first_wake_ends_nothing_is_asked_again_and_answered_under_2_ms() {
    let env = [("TWINAX_CONSOLE_WAKE_US", OsString::from("150")), ("TWINAX_CONSOLE_WAKE_TRIES", OsString::from("3"))];
    let r = recorder_with("again", &env, false);
    let (d, port) = device_with(&r, false, 1);
    let ms = type_keys(port, 100);
    let (p50, p99, worst) = (pct(&ms, 0.5), pct(&ms, 0.99), pct(&ms, 1.0));
    let (wakes, woken) = (d.wakes.load(Ordering::SeqCst), d.woken.load(Ordering::SeqCst));
    eprintln!("first wake spent: p50 {:.3} ms  p99 {:.3} ms  worst {:.3} ms  wakes {}  woken {}", p50, p99, worst, wakes, woken);
    assert!(woken >= 95, "keys answered by the second ask, not at the 4 ms tick: {}", woken);
    assert!(p50 < 2.0 && pct(&ms, 0.95) < 2.0, "p50 {:.3} ms, p95 {:.3} ms", p50, pct(&ms, 0.95));
    assert!(wakes <= 3 * 100, "at most three asks per key: {}", wakes);
    assert_eq!(wakes_listed(&r), wakes);
}

#[test]
fn one_try_is_still_reachable_for_the_a_b() {
    let env = [("TWINAX_CONSOLE_WAKE_US", OsString::from("150")), ("TWINAX_CONSOLE_WAKE_TRIES", OsString::from("1"))];
    let r = recorder_with("once", &env, false);
    let (d, port) = device_with(&r, false, 1);
    let ms = type_keys(port, 20);
    assert_eq!(d.woken.load(Ordering::SeqCst), 0, "one ask, and it ends nothing: every key waits for the tick");
    assert!(pct(&ms, 0.5) >= 3.9, "{:?}", ms);
    assert!(d.wakes.load(Ordering::SeqCst) <= 20);
    let l = ask(&r, r#"{"op":"list"}"#);
    assert_eq!((l["wake"].as_u64(), l["wake_tries"].as_u64()), (Some(150), Some(1)), "{}", l);
}

#[test]
fn list_says_the_mode_in_force() {
    // unset: 150 us and DEFAULT_TRIES (wake.rs) asks
    for (v, wake, tries) in [(None, serde_json::json!(150), serde_json::json!(1)), (Some("off"), serde_json::json!("off"), serde_json::Value::Null),
                             (Some("0"), serde_json::json!(0), serde_json::json!(1)), (Some("300"), serde_json::json!(300), serde_json::json!(1))] {
        let r = recorder(&format!("mode{}", v.unwrap_or("unset")), v);
        let l = ask(&r, r#"{"op":"list"}"#);
        assert_eq!((&l["wake"], &l["wake_tries"]), (&wake, &tries), "TWINAX_CONSOLE_WAKE_US={:?}: {}", v, l);
    }
}

#[test]
fn an_unreadable_setting_is_said_once_at_the_start_and_listed_as_off() {
    use std::os::unix::ffi::OsStrExt;
    for (name, v) in [("nonsense", OsString::from("15O")), ("notutf8", OsStr::from_bytes(b"15\xff").to_os_string())] {
        let mut r = recorder_with(name, &[("TWINAX_CONSOLE_WAKE_US", v)], true);
        let (d, port) = device(&r, false);
        assert_eq!(ask(&r, r#"{"op":"list"}"#)["wake"], "off", "{}: listed as off", name);
        type_keys(port, 3);
        assert_eq!(d.wakes.load(Ordering::SeqCst), 0, "{}: off means no wake", name);
        drop(d);
        let text = said(&mut r);
        let lines: Vec<&str> = text.lines().filter(|l| l.contains("TWINAX_CONSOLE_WAKE_US")).collect();
        assert_eq!(lines.len(), 1, "{}: one line at the start: {:?}", name, text);
        assert!(lines[0].contains("the wake is off") && lines[0].contains("15"), "{}: {}", name, lines[0]);
    }
    let mut r = recorder_with("tries", &[("TWINAX_CONSOLE_WAKE_TRIES", OsString::from("nine"))], true);
    assert_eq!(ask(&r, r#"{"op":"list"}"#)["wake_tries"], 1);
    assert!(said(&mut r).lines().any(|l| l.contains("TWINAX_CONSOLE_WAKE_TRIES=\"nine\"") && l.contains("asked about once")));
    let mut r = recorder_with("fine", &[("TWINAX_CONSOLE_WAKE_US", OsString::from("150"))], true);
    ask(&r, r#"{"op":"list"}"#);
    assert!(!said(&mut r).contains("TWINAX_CONSOLE_WAKE"), "a readable setting says nothing");
}

#[test]
fn the_wake_is_on_unless_it_is_turned_off() {
    let r = recorder("default", None); // on since the live proof (2026-11-28)
    let (d, port) = device(&r, false);
    let ms = type_keys(port, 10);
    assert!(d.woken.load(Ordering::SeqCst) >= 9, "unset = the default delay: every key of a device that needs it is woken");
    assert!(pct(&ms, 0.5) < 2.0);
}

#[test]
fn off_is_the_devices_own_tick() {
    let r = recorder("off", Some("off"));
    let (d, port) = device(&r, false);
    let ms = type_keys(port, 20);
    assert_eq!(d.wakes.load(Ordering::SeqCst), 0);
    assert!(pct(&ms, 0.0) >= 3.9, "without the wake every key waits for the tick: {:?}", ms);
}

#[test]
fn a_device_that_answers_in_time_is_never_woken() {
    let r = recorder("answered", Some("20000")); // 20 ms: an answer always comes sooner, even on a busy machine
    let (d, port) = device(&r, true);
    type_keys(port, 50);
    std::thread::sleep(Duration::from_millis(40));
    assert_eq!(d.wakes.load(Ordering::SeqCst), 0);
}

#[test]
fn a_delay_of_zero_wakes_with_every_key_written() {
    let r = recorder("now", Some("0"));
    let (d, port) = device(&r, false);
    let ms = type_keys(port, 30);
    assert!(d.woken.load(Ordering::SeqCst) >= 28);
    assert!(pct(&ms, 0.5) < 2.0);
}

#[test]
fn nothing_runs_while_nobody_types() {
    let r = recorder("idle", Some("300"));
    let (d, port) = device(&r, false);
    let c = TcpStream::connect(("127.0.0.1", port)).unwrap(); // a console open, nobody typing
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(d.wakes.load(Ordering::SeqCst), 0);
    type_keys(port, 5); // some typing, then quiet again: the timer is one-shot, nothing keeps running
    std::thread::sleep(Duration::from_millis(200));
    let before = main_thread_wakeups(&r);
    std::thread::sleep(Duration::from_millis(500));
    assert_eq!(main_thread_wakeups(&r), before, "the recorder woke while nobody typed");
    assert!((1..=5).contains(&d.wakes.load(Ordering::SeqCst)));
    drop(c);
}

/// Not a check: the round of a key through the recorder for each delay, on this machine (cargo test --release --test wake
/// -- --ignored --nocapture). "answers" = a device that never needs a wake (the path itself); "answers-armed" = the same
/// with the wake on: the common key, one timer set per key and a timer that still goes off 300 us later.
#[test]
#[ignore]
fn bench_the_delays() {
    for (name, wake_us, at_once) in [("answers", Some("off"), true), ("answers-armed", Some("300"), true), ("off", Some("off"), false), ("300", Some("300"), false), ("150", Some("150"), false), ("100", Some("100"), false), ("0", Some("0"), false)] {
        let r = recorder(&format!("bench{}", name), wake_us);
        let (d, port) = device(&r, at_once);
        let ms = type_keys(port, 400);
        eprintln!("{:>8}: p50 {:.3}  p99 {:.3}  worst {:.3} ms  wakes {}", name, pct(&ms, 0.5), pct(&ms, 0.99), pct(&ms, 1.0), d.wakes.load(Ordering::SeqCst));
    }
}
