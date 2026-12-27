//! The record is written by the writer thread a moment after the bytes reach the device's pipe, not inside every
//! keystroke's round (main.rs DRAIN_DELAY), and nothing is lost by that: a record read at once has every byte.
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::os::unix::net::UnixStream;
use std::process::{Child, Command};
use std::time::{Duration, Instant};

const LAB: &str = "00000000-1010-4000-8000-0000000d0a10"; // hex only: the recorder takes real lab ids (L15-16)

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

fn recorder(name: &str) -> Recorder {
    recorder_with(name, &[])
}

fn recorder_with(name: &str, env: &[(&str, &str)]) -> Recorder {
    let dir = std::env::temp_dir().join(format!("twinax-drain-{}-{}", name, std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let ctl = dir.join("ctl.sock").to_string_lossy().to_string();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_twinax-console"));
    cmd.env("TWINAX_CONSOLE_ROOT", dir.join("root")).env("TWINAX_CONSOLE_CTL", &ctl);
    for k in ["NOTIFY_SOCKET", "LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES", "TWINAX_CONSOLE_HOLD", "TWINAX_CONSOLE_WAKE_US"] {
        cmd.env_remove(k);
    }
    cmd.envs(env.iter().copied());
    let child = cmd.spawn().unwrap();
    let end = Instant::now() + Duration::from_secs(5);
    while UnixStream::connect(&ctl).is_err() {
        assert!(Instant::now() < end, "the recorder did not start");
        std::thread::sleep(Duration::from_millis(10));
    }
    Recorder { child, dir, ctl }
}

fn ask(r: &Recorder, req: &str) -> serde_json::Value {
    let mut s = UnixStream::connect(&r.ctl).unwrap();
    s.write_all(req.as_bytes()).unwrap();
    s.write_all(b"\n").unwrap();
    let mut line = String::new();
    BufReader::new(s).read_line(&mut line).unwrap();
    serde_json::from_str(&line).unwrap()
}

/// An echoing device on the recorder's listen socket (what `exec-with` hands IOL), and the console port.
fn device(r: &Recorder) -> (std::thread::JoinHandle<()>, u16) {
    let sock = r.dir.join("console.sock");
    let got = ask(r, &format!(r#"{{"op":"attach","lab":"{}","node":1,"upstream":{{"listen":"{}"}},"serve":"auto","boot":"new"}}"#, LAB, sock.display()));
    assert_eq!(got["ok"], true, "{}", got);
    let port = got["serve"].as_u64().unwrap() as u16;
    let mut con = UnixStream::connect(&sock).unwrap();
    let t = std::thread::spawn(move || {
        let mut buf = [0u8; 4096];
        loop {
            match con.read(&mut buf) {
                Ok(0) | Err(_) => return,
                Ok(n) => {
                    if con.write_all(&buf[..n]).is_err() {
                        return;
                    }
                }
            }
        }
    });
    (t, port)
}

fn type_keys(port: u16, n: usize) {
    let mut c = TcpStream::connect(("127.0.0.1", port)).unwrap();
    c.set_nodelay(true).unwrap();
    c.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
    let mut hello = [0u8; 12];
    c.read_exact(&mut hello).unwrap();
    let mut b = [0u8; 16];
    for _ in 0..n {
        c.write_all(b"x").unwrap();
        assert_eq!(c.read(&mut b).unwrap(), 1);
    }
}

/// Voluntary context switches of the recorder's other threads (the writer): how often it was woken.
fn writer_wakeups(r: &Recorder) -> u64 {
    let pid = r.child.id();
    std::fs::read_dir(format!("/proc/{}/task", pid))
        .unwrap()
        .filter_map(|e| e.ok())
        .filter(|e| e.file_name().to_string_lossy() != pid.to_string())
        .map(|e| {
            let s = std::fs::read_to_string(e.path().join("status")).unwrap();
            s.lines().find_map(|l| l.strip_prefix("voluntary_ctxt_switches:")).unwrap().trim().parse::<u64>().unwrap()
        })
        .sum()
}

fn recorded(r: &Recorder) -> Vec<u8> {
    let got = ask(r, &format!(r#"{{"op":"read","lab":"{}","node":1,"offset":0,"limit":1048576}}"#, LAB));
    let data = got["data"].as_str().unwrap_or("");
    decode(data)
}

fn decode(s: &str) -> Vec<u8> {
    let val = |c: u8| match c {
        b'A'..=b'Z' => c - b'A',
        b'a'..=b'z' => c - b'a' + 26,
        b'0'..=b'9' => c - b'0' + 52,
        b'+' => 62,
        _ => 63,
    };
    let (mut out, mut acc, mut bits) = (Vec::new(), 0u32, 0);
    for c in s.bytes().filter(|c| *c != b'=') {
        acc = acc << 6 | val(c) as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    out
}

#[test]
fn the_writer_is_not_woken_for_every_keystroke() {
    let r = recorder("wakes");
    let (_d, port) = device(&r);
    type_keys(port, 20); // the boot's files are opened
    std::thread::sleep(Duration::from_millis(50));
    let before = writer_wakeups(&r);
    let t0 = Instant::now();
    type_keys(port, 400);
    let woke = writer_wakeups(&r) - before;
    // one drain per DRAIN_DELAY (2 ms) at most while keys come back to back, on a fast or a slow machine alike: the bound
    // is the time the keys took, not a count (before: one wake per key, about 400 whatever the time)
    let most = (t0.elapsed().as_secs_f64() / 0.002).ceil() as u64 + 3;
    assert!(woke <= most, "the writer woke {} times for 400 keys in {:?} (at most {})", woke, t0.elapsed(), most);
}

#[test]
fn a_record_read_at_once_has_every_byte() {
    let r = recorder("whole");
    let (_d, port) = device(&r);
    type_keys(port, 300);
    let got = recorded(&r); // asked the moment the last echo came back: before the drain timer went off
    assert_eq!(got.iter().filter(|b| **b == b'x').count(), 300, "{} bytes recorded", got.len());
}


/// A recorder killed with bytes of a silent device still in its pipe (not yet asked of the writer): the next recorder
/// takes the pipe back (here from the holder, as on a machine whose service manager drops a stopped unit's descriptors)
/// and the bytes reach the record without the device printing again (record.rs `resume` drains a kept pipe).
#[test]
fn bytes_left_in_the_pipe_by_a_killed_recorder_are_recorded_by_the_next_one() {
    let dir = std::env::temp_dir().join(format!("twinax-drain-kill-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let hold = dir.join("hold.sock").to_string_lossy().to_string();
    let ctl = dir.join("ctl.sock").to_string_lossy().to_string();
    let clean = |c: &mut Command| {
        for k in ["NOTIFY_SOCKET", "LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES", "TWINAX_CONSOLE_WAKE_US"] {
            c.env_remove(k);
        }
    };
    let mut h = Command::new(env!("CARGO_BIN_EXE_twinax-console"));
    h.arg("hold").env("TWINAX_CONSOLE_HOLD", &hold);
    clean(&mut h);
    let mut holder = h.spawn().unwrap();
    let start = || {
        let mut c = Command::new(env!("CARGO_BIN_EXE_twinax-console"));
        c.env("TWINAX_CONSOLE_ROOT", dir.join("root")).env("TWINAX_CONSOLE_CTL", &ctl).env("TWINAX_CONSOLE_HOLD", &hold)
            .env("TWINAX_CONSOLE_DRAIN_MS", "600000"); // nothing is asked of the writer before the kill
        clean(&mut c);
        let child = c.spawn().unwrap();
        let end = Instant::now() + Duration::from_secs(5);
        while UnixStream::connect(&ctl).is_err() {
            assert!(Instant::now() < end, "the recorder did not start");
            std::thread::sleep(Duration::from_millis(10));
        }
        child
    };
    let end = Instant::now() + Duration::from_secs(5);
    while !std::path::Path::new(&hold).exists() {             // a seqpacket socket: its file is the sign it listens
        assert!(Instant::now() < end, "the holder did not start");
        std::thread::sleep(Duration::from_millis(10));
    }
    let mut first = start();
    let r = Recorder { child: Command::new("true").spawn().unwrap(), dir: dir.clone(), ctl: ctl.clone() };
    let sock = dir.join("console.sock");
    let got = ask(&r, &format!(r#"{{"op":"attach","lab":"{}","node":1,"upstream":{{"listen":"{}"}},"boot":"new"}}"#, LAB, sock.display()));
    assert_eq!(got["ok"], true, "{}", got);
    let mut dev = UnixStream::connect(&sock).unwrap();
    std::thread::sleep(Duration::from_millis(200));
    dev.write_all(b"printed-before-the-kill\r\n").unwrap();
    std::thread::sleep(Duration::from_millis(300)); // spliced into the pipe; the writer is not asked for 600 s
    let _ = first.kill(); // SIGKILL: no exit drain
    let _ = first.wait();
    let mut second = start();
    let end = Instant::now() + Duration::from_secs(5);
    let mut text = Vec::new();
    while Instant::now() < end {
        text = recorded(&r);
        if text.windows(23).any(|w| w == b"printed-before-the-kill") {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let _ = second.kill();
    let _ = second.wait();
    let _ = holder.kill();
    let _ = holder.wait();
    drop(dev);
    assert!(text.windows(23).any(|w| w == b"printed-before-the-kill"), "not recorded: {:?}", String::from_utf8_lossy(&text));
}

/// An attach kept while the disk is busy whose caller gave up (conrecd.call: 5 s) is not done later: the device was
/// started without a recorder and the console port is its own (final audit, Duet A-403).
#[test]
fn an_attach_nobody_waits_for_never_takes_the_console_port() {
    let dir = std::env::temp_dir().join(format!("twinax-slow-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let (c, so) = (dir.join("slow.c"), dir.join("slow.so"));
    std::fs::write(&c, "#define _GNU_SOURCE\n#include <unistd.h>\n#include <sys/syscall.h>\nint fdatasync(int fd){ sleep(4); return syscall(SYS_fdatasync, fd); }\n").unwrap();
    let made = Command::new("cc").args(["-shared", "-fPIC", "-o"]).arg(&so).arg(&c).status();
    assert!(made.is_ok_and(|s| s.success()), "cc is what links this crate: it is here");
    let r = recorder_with("gone", &[("LD_PRELOAD", so.to_str().unwrap())]);
    let _ = std::fs::remove_dir_all(&dir);
    let sock = r.dir.join("one.sock");
    let got = ask(&r, &format!(r#"{{"op":"attach","lab":"{}","node":1,"upstream":{{"listen":"{}"}},"serve":"auto","boot":"new"}}"#, LAB, sock.display()));
    let mut dev = UnixStream::connect(&sock).unwrap();
    let mut screen = TcpStream::connect(("127.0.0.1", got["serve"].as_u64().unwrap() as u16)).unwrap();
    std::thread::spawn(move || std::io::copy(&mut screen, &mut std::io::sink()));
    dev.write_all(&b"yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy\r\n".repeat(90000)).unwrap(); // past the boot's bound: rewritten and flushed
    std::thread::sleep(Duration::from_millis(700));
    let port = std::net::TcpListener::bind("0.0.0.0:0").unwrap().local_addr().unwrap().port();
    let mut s = UnixStream::connect(&r.ctl).unwrap();
    s.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
    writeln!(s, r#"{{"op":"attach","lab":"{}","node":2,"upstream":{{"listen":"{}"}},"serve":{},"boot":"new"}}"#, LAB, r.dir.join("two.sock").display(), port).unwrap();
    assert!(s.read(&mut [0u8; 64]).is_err(), "the disk was not busy: this test proves nothing");
    drop(s);
    let got = ask(&r, &format!(r#"{{"op":"clear","lab":"{}","node":3}}"#, LAB)); // kept after it: answered once the flush is over
    assert!(got.is_object());
    std::net::TcpListener::bind(("0.0.0.0", port)).expect("the device's own console server can listen there");
    assert_eq!(ask(&r, r#"{"op":"list"}"#)["devices"].as_array().unwrap().len(), 1);
}
