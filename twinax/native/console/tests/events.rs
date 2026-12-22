//! The recorder never lets go of a device's console in silence (deploy1-fixes12: a container's shell ended 0.1 s after
//! its start and nothing said whether its terminal was closed from its side or taken from it). One journal line each for
//! a detach, a remove, a replacing attach (with the asking client's pid, SO_PEERCRED), a device connection that ends
//! (EOF, EIO, an errno; its age and the boot's bytes) and one this recorder drops for another.
use std::io::{BufRead, BufReader, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, RawFd};
use std::os::unix::net::UnixStream;
use std::process::{Child, Command};
use std::time::{Duration, Instant};

const LAB: &str = "00000000-1010-4000-8000-000000e0e115"; // hex only: the recorder takes real lab ids (L15-16)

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
    let dir = std::env::temp_dir().join(format!("twinax-events-{}-{}", name, std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let ctl = dir.join("ctl.sock").to_string_lossy().to_string();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_twinax-console"));
    cmd.env("TWINAX_CONSOLE_ROOT", dir.join("root")).env("TWINAX_CONSOLE_CTL", &ctl);
    for k in ["NOTIFY_SOCKET", "LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES", "TWINAX_CONSOLE_HOLD", "TWINAX_CONSOLE_WAKE_US"] {
        cmd.env_remove(k);
    }
    cmd.stderr(std::fs::File::create(dir.join("journal")).unwrap());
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

/// Waits for a journal line holding every one of `parts`; -> that line.
fn line_with(r: &Recorder, parts: &[&str]) -> String {
    let end = Instant::now() + Duration::from_secs(5);
    loop {
        let text = std::fs::read_to_string(r.dir.join("journal")).unwrap_or_default();
        if let Some(l) = text.lines().find(|l| parts.iter().all(|p| l.contains(p))) {
            return l.to_string();
        }
        assert!(Instant::now() < end, "no journal line with {:?} in:\n{}", parts, text);
        std::thread::sleep(Duration::from_millis(10));
    }
}

fn lines(r: &Recorder) -> usize {
    std::fs::read_to_string(r.dir.join("journal")).unwrap_or_default().lines().filter(|l| l.contains("twinax-console: 00000000/")).count()
}

fn attach(r: &Recorder, node: i64, sock: &std::path::Path, pty: bool) {
    let got = ask(r, &format!(r#"{{"op":"attach","lab":"{}","node":{},"upstream":{{"listen":"{}","pty":{}}},"boot":"new"}}"#, LAB, node, sock.display(), pty));
    assert_eq!(got["ok"], true, "{}", got);
}

/// A terminal as a container runtime makes one: its master side is handed over on the console socket (SCM_RIGHTS), its
/// slave side is the container's. -> the slave.
fn hand_over_a_terminal(sock: &std::path::Path) -> std::fs::File {
    unsafe {
        let m = libc::posix_openpt(libc::O_RDWR | libc::O_NOCTTY);
        assert!(m >= 0);
        assert_eq!(libc::grantpt(m), 0);
        assert_eq!(libc::unlockpt(m), 0);
        let mut name = [0 as libc::c_char; 128];
        assert_eq!(libc::ptsname_r(m, name.as_mut_ptr(), name.len()), 0);
        let s = libc::open(name.as_ptr(), libc::O_RDWR | libc::O_NOCTTY);
        assert!(s >= 0);
        let c = UnixStream::connect(sock).unwrap();
        let msg = b"/dev/pts/x";
        let mut iov = libc::iovec { iov_base: msg.as_ptr() as *mut libc::c_void, iov_len: msg.len() };
        let mut hdr: libc::msghdr = std::mem::zeroed();
        hdr.msg_iov = &mut iov;
        hdr.msg_iovlen = 1;
        let space = libc::CMSG_SPACE(std::mem::size_of::<RawFd>() as u32) as usize;
        let mut control = vec![0u8; space];
        hdr.msg_control = control.as_mut_ptr() as *mut libc::c_void;
        hdr.msg_controllen = space as _;
        let cm = libc::CMSG_FIRSTHDR(&hdr);
        (*cm).cmsg_level = libc::SOL_SOCKET;
        (*cm).cmsg_type = libc::SCM_RIGHTS;
        (*cm).cmsg_len = libc::CMSG_LEN(std::mem::size_of::<RawFd>() as u32) as _;
        std::ptr::copy_nonoverlapping(&m, libc::CMSG_DATA(cm) as *mut RawFd, 1);
        assert!(libc::sendmsg(c.as_raw_fd(), &hdr, 0) > 0);
        libc::close(m); // the recorder holds the master now, as it does crun's
        std::fs::File::from_raw_fd(s)
    }
}

#[test]
fn a_terminal_let_go_from_the_device_side_stays_up_until_detached_and_a_second_one_says_what_replaced_the_first() {
    let r = recorder("pty");
    let sock = r.dir.join("c1.sock");
    attach(&r, 19, &sock, true);
    let mut slave = hand_over_a_terminal(&sock);
    slave.write_all(b"/ # ").unwrap(); // the shell's prompt
    std::thread::sleep(Duration::from_millis(200));
    // no program inside holds it for a moment (a container's systemd at boot, cEOS 12-11): not the device's end, the
    // recorder holds the other side; the agent says the end (detach before a stop, its pass for one that ended alone)
    drop(slave);
    std::thread::sleep(Duration::from_millis(500));
    let text = std::fs::read_to_string(r.dir.join("journal")).unwrap_or_default();
    assert!(!text.contains("00000000/19: pty device connection ended"), "{}", text);
    assert_eq!(ask(&r, &format!(r#"{{"op":"detach","lab":"{}","node":19,"end":true}}"#, LAB))["ok"], true);
    line_with(&r, &["twinax-console: 00000000/19: let go (detach, boot closed)", "its pty device connection (up ", "4 bytes this boot"]);
    attach(&r, 19, &sock, true);

    // a terminal handed over while one is up replaces it, and says by whom
    let first = hand_over_a_terminal(&sock);
    std::thread::sleep(Duration::from_millis(200)); // taken in, before the next one comes
    let _second = hand_over_a_terminal(&sock);
    let me = format!("replaced by a terminal handed over by pid {} (", std::process::id());
    line_with(&r, &["twinax-console: 00000000/19: pty device connection dropped here (", &me]);
    drop(first);
}

#[test]
fn a_detach_a_remove_and_a_replacing_attach_say_who_asked_and_what_was_cut() {
    let r = recorder("ctl");
    let me = format!(" by pid {} (", std::process::id());
    let sock = r.dir.join("c2.sock");
    attach(&r, 2, &sock, false);
    let mut dev = UnixStream::connect(&sock).unwrap();
    dev.write_all(b"hello").unwrap();
    std::thread::sleep(Duration::from_millis(200));
    attach(&r, 2, &sock, false); // the same device again: the one before is let go, and said
    line_with(&r, &["twinax-console: 00000000/2: let go (a new attach of it, boot closed)", &me, "its unix device connection (up ", "0 client(s), 5 bytes this boot"]);
    let mut buf = [0u8; 8];
    assert_eq!(dev.read(&mut buf).unwrap(), 0, "the old connection was closed by the recorder");

    let mut dev = UnixStream::connect(&sock).unwrap();
    dev.write_all(b"ab").unwrap();
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(ask(&r, &format!(r#"{{"op":"detach","lab":"{}","node":2,"end":true}}"#, LAB))["ok"], true);
    line_with(&r, &["twinax-console: 00000000/2: let go (detach, boot closed)", &me, "its unix device connection (up ", "2 bytes this boot"]);
    drop(dev);

    // a device whose program ends: EOF, its age and its bytes
    attach(&r, 3, &r.dir.join("c3.sock"), false);
    let mut dev = UnixStream::connect(r.dir.join("c3.sock")).unwrap();
    dev.write_all(b"bye").unwrap();
    std::thread::sleep(Duration::from_millis(100));
    drop(dev);
    line_with(&r, &["twinax-console: 00000000/3: unix device connection ended (EOF) after ", "3 bytes this boot"]);
    assert_eq!(ask(&r, &format!(r#"{{"op":"remove","lab":"{}","node":3}}"#, LAB))["ok"], true);
    line_with(&r, &["twinax-console: 00000000/3: let go (remove, boot closed)", &me, "no device connection"]);
    // a detach of a device not attached here says nothing; nothing is said on the console's own path (typed or printed)
    let n = lines(&r);
    assert_eq!(ask(&r, &format!(r#"{{"op":"detach","lab":"{}","node":9}}"#, LAB))["ok"], true);
    std::thread::sleep(Duration::from_millis(100));
    assert_eq!(lines(&r), n);
}
