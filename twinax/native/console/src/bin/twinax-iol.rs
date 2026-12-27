//! twinax-iol: runs one IOL device and carries its Ethernet frames (engine step 5b). Written from the public description of
//! IOU's NETMAP file and of its 8-byte frame header; nothing of any other tool's code.
//!
//!     twinax-iol run --id <IOL id> --bridge <our id> [--netio <dir>] [--port <bay>/<unit>=<tap | fd:n>]... [--wake <socket>] -- <IOL binary> [its arguments]
//!     twinax-iol --check
//!
//! IOL prints its console on standard output and reads keys on standard input: this process leaves both alone, so whoever
//! started us with the console recorder's connection as 0/1/2 (`twinax-console exec-with --stdio`) has put the device straight
//! on the recorder, with nothing in between. What is left for this process is the per-packet path:
//!
//!   - IOL talks Ethernet over unix datagram sockets, one per program, named by a number in one folder (`--netio`, default
//!     /tmp/netio<uid>). A file NETMAP in its working directory says which of its ports goes to which number and port.
//!   - Each datagram is 8 bytes of header + the frame: destination number, source number (16 bits each, big-endian),
//!     destination port, source port (one byte each: bay + unit * 16), then 0x01 0x00.
//!   - We are the other end of every port: number `--bridge`. A frame from IOL's port goes out on that port's tap; a frame
//!     read from a tap goes to IOL with that port in the header.
//!
//! One thread, epoll, no allocation per packet: the frame is read behind 8 spare bytes and the header is written in front
//! of it (tap -> IOL), or the datagram is written to the tap from its 9th byte on (IOL -> tap).
//!
//! The keystroke wake (`--wake`): IOL sleeps in poll() on its packet socket and its console with a 4 ms timeout, and a key it
//! took in a quick look while busy is echoed only when that sleep ends. Any datagram on the wake socket (the console
//! recorder sends one when a key got no answer in time, see console/src/wake.rs) makes us send the device one frame
//! header with no frame on its lowest port: its sleep ends at once. That is the datagram measured live on 2026-11-27 (lane
//! A, Job 4: 1400 keys, the device answered throughout), byte for byte, sent from our own socket like every frame.
//!
//! Nothing of ours owns the device (a native helper is never a device's parent, and its crash never takes a device with
//! it). This process sets the sockets and taps up, leaves a keeper beside itself and then BECOMES the device (exec): the
//! device is what the caller started, with its own exit status and its own signals. The keeper holds the descriptors and
//! runs the packet path in a child (the worker). If the worker dies, another is started on the same sockets and taps: the
//! device loses the frames of that moment, as a wire would, and keeps its running config. If the keeper dies too, the
//! device runs on with its console and without its links.
use std::collections::HashMap;
use std::ffi::CString;
use std::os::fd::RawFd;

const HDR: usize = 8;
const BUF: usize = HDR + 65536;
const BURST: usize = 64;

fn die(msg: &str) -> ! {
    eprintln!("twinax-iol: {}", msg);
    std::process::exit(2);
}

fn again() -> bool {
    let e = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
    e == libc::EAGAIN || e == libc::EWOULDBLOCK || e == libc::EINTR
}

/// The port byte of bay/unit ("0/1" -> 16).
fn port_byte(text: &str) -> Option<u8> {
    let (bay, unit) = text.split_once('/')?;
    let (bay, unit) = (bay.parse::<u8>().ok()?, unit.parse::<u8>().ok()?);
    if bay > 15 || unit > 15 {
        return None;
    }
    Some(bay + unit * 16)
}

fn open_tap(name: &str) -> RawFd {
    #[repr(C)]
    struct IfReq {
        name: [u8; 16],
        flags: libc::c_short,
        pad: [u8; 22],
    }
    const TUNSETIFF: libc::c_ulong = 0x4004_54ca;
    const IFF_TAP: libc::c_short = 0x0002;
    const IFF_NO_PI: libc::c_short = 0x1000;
    if name.len() > 15 {
        die(&format!("interface name too long: {}", name));
    }
    let fd = unsafe { libc::open(c"/dev/net/tun".as_ptr(), libc::O_RDWR | libc::O_NONBLOCK | libc::O_CLOEXEC) };
    if fd < 0 {
        die(&format!("cannot open /dev/net/tun: {}", std::io::Error::last_os_error()));
    }
    let mut req = IfReq { name: [0; 16], flags: IFF_TAP | IFF_NO_PI, pad: [0; 22] };
    req.name[..name.len()].copy_from_slice(name.as_bytes());
    if unsafe { libc::ioctl(fd, TUNSETIFF as _, &req) } != 0 {
        die(&format!("cannot attach to {}: {}", name, std::io::Error::last_os_error()));
    }
    fd
}

fn unix_addr(path: &str) -> (libc::sockaddr_un, libc::socklen_t) {
    let mut a: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    a.sun_family = libc::AF_UNIX as libc::sa_family_t;
    let b = path.as_bytes();
    if b.len() >= a.sun_path.len() {
        die(&format!("socket path too long: {}", path));
    }
    for (i, c) in b.iter().enumerate() {
        a.sun_path[i] = *c as libc::c_char;
    }
    (a, (std::mem::size_of::<libc::sa_family_t>() + b.len() + 1) as libc::socklen_t)
}

static mut TERM_AT: i64 = 0;

#[allow(clippy::unnecessary_cast)] // timespec's fields are not i64 on every target
fn now_ms() -> i64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as i64 * 1000 + ts.tv_nsec as i64 / 1_000_000
}

extern "C" fn on_term(_: libc::c_int) {
    unsafe {
        if TERM_AT == 0 {
            TERM_AT = now_ms();
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(|a| a == "--check").unwrap_or(false) {
        println!("twinax-iol {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    let sep = args.iter().position(|a| a == "--");
    if args.first().map(|a| a.as_str()) != Some("run") || sep.is_none() {
        die("usage: twinax-iol run --id <n> --bridge <n> [--netio <dir>] [--port <bay>/<unit>=<tap>]... [--wake <socket>] -- <IOL binary> [args]");
    }
    let (opts, cmd) = (&args[1..sep.unwrap()], &args[sep.unwrap() + 1..]);
    if cmd.is_empty() {
        die("no IOL binary given");
    }
    let (mut id, mut bridge, mut netio, mut ports) = (0u16, 0u16, format!("/tmp/netio{}", unsafe { libc::getuid() }), Vec::<(u8, String, String)>::new());
    let mut wake_path: Option<String> = None;
    let mut i = 0;
    while i + 1 < opts.len() {
        let v = &opts[i + 1];
        match opts[i].as_str() {
            "--id" => id = v.parse().unwrap_or(0),
            "--bridge" => bridge = v.parse().unwrap_or(0),
            "--netio" => netio = v.clone(),
            "--wake" => wake_path = Some(v.clone()),
            "--port" => match v.split_once('=').and_then(|(p, tap)| port_byte(p).map(|b| (b, p.to_string(), tap.to_string()))) {
                Some(x) => ports.push(x),
                None => die(&format!("bad --port {}", v)),
            },
            other => die(&format!("unknown option {}", other)),
        }
        i += 2;
    }
    if id == 0 || bridge == 0 || id == bridge || id > 1023 {
        die("--id (1..1023) and a different --bridge are needed");
    }
    // NETMAP: each of the device's ports against the same port of our number
    let map: String = ports.iter().map(|(_, p, _)| format!("{}:{} {}:{}\n", id, p, bridge, p)).collect();
    if let Err(e) = std::fs::write("NETMAP", map) {
        die(&format!("cannot write NETMAP: {}", e));
    }
    if let Err(e) = std::fs::create_dir_all(&netio) {
        die(&format!("cannot make {}: {}", netio, e));
    }
    {
        // the folder where the device's packet sockets are bound: never one another user made first (/tmp is shared)
        use std::os::unix::fs::MetadataExt;
        match std::fs::symlink_metadata(&netio) {
            Ok(m) if m.is_dir() && m.uid() == unsafe { libc::getuid() } => {}
            _ => die(&format!("{} is not a folder of ours (another user made it?)", netio)),
        }
    }
    let ours = format!("{}/{}", netio, bridge);
    let _ = std::fs::remove_file(&ours);
    let sock = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_DGRAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC, 0) };
    let (addr, len) = unix_addr(&ours);
    if sock < 0 || unsafe { libc::bind(sock, &addr as *const _ as *const libc::sockaddr, len) } != 0 {
        die(&format!("cannot bind {}: {}", ours, std::io::Error::last_os_error()));
    }
    unsafe {
        let big: libc::c_int = 4 << 20; // a burst from the device waits here, not in a full queue that makes it drop
        libc::setsockopt(sock, libc::SOL_SOCKET, libc::SO_RCVBUF, &big as *const _ as *const libc::c_void, 4);
        libc::setsockopt(sock, libc::SOL_SOCKET, libc::SO_SNDBUF, &big as *const _ as *const libc::c_void, 4);
    }
    let (dev_addr, dev_len) = unix_addr(&format!("{}/{}", netio, id));
    let mut taps: Vec<(RawFd, u8)> = Vec::new();
    let mut by_port: HashMap<u8, RawFd> = HashMap::new();
    for (byte, _, tap) in &ports {
        // "fd:<n>" = an interface the caller opened and handed down (anything that carries one frame per read and write)
        let fd = match tap.strip_prefix("fd:").and_then(|n| n.parse::<RawFd>().ok()) {
            Some(fd) => unsafe {
                libc::fcntl(fd, libc::F_SETFL, libc::fcntl(fd, libc::F_GETFL) | libc::O_NONBLOCK);
                libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC);
                fd
            },
            None => open_tap(tap),
        };
        taps.push((fd, *byte));
        by_port.insert(*byte, fd);
    }
    // the wake socket, after everything that can fail (nothing of it is left by a start that ends here): outside the unit's
    // own /tmp (the recorder must reach it), only ours to write to. It only speeds keys up: one that cannot be made is
    // said, and the device runs without it
    let wake = match wake_path.as_deref().map(bind_wake) {
        Some(Ok(fd)) => fd,
        Some(Err(e)) => {
            eprintln!("twinax-iol: no keystroke wake: {}", e);
            wake_path = None;
            -1
        }
        None => -1,
    };
    // The device IS this process from here on (exec below): its own standard streams, its working directory, none of our
    // descriptors (all close-on-exec), and nothing of ours as its parent (a native helper never owns a device). What
    // carries its frames lives beside it: the keeper, which the system adopts (the process that made it leaves at once),
    // holds the sockets and the taps, starts the worker again when it dies, and ends when the device has ended.
    let argv: Vec<CString> = cmd.iter().map(|a| CString::new(a.as_str()).unwrap_or_default()).collect();
    let mut ptrs: Vec<*const libc::c_char> = argv.iter().map(|a| a.as_ptr()).collect();
    ptrs.push(std::ptr::null());
    let device = unsafe { libc::getpid() };
    let dev_fd = pid_fd(device); // taken before the keeper exists: it can never watch another process that got this number
    let mid = unsafe { libc::fork() };
    if mid < 0 {
        die("cannot fork");
    }
    if mid == 0 {
        let k = unsafe { libc::fork() };
        if k != 0 {
            unsafe { libc::_exit(if k > 0 { 0 } else { 1 }) };
        }
        let path = Path { sock, taps: &taps, by_port: &by_port, id, bridge, dev_addr, dev_len, wake, wake_frame: wake_frame(id, bridge, wake_port(&taps)) };
        keep(device, dev_fd, &path, &ours, wake_path.as_deref());
    }
    let mut st: libc::c_int = 0;
    unsafe { libc::waitpid(mid, &mut st, 0) };
    if !(libc::WIFEXITED(st) && libc::WEXITSTATUS(st) == 0) {
        let _ = std::fs::remove_file(&ours);
        if let Some(p) = &wake_path {
            let _ = std::fs::remove_file(p);
        }
        die("cannot start the packet path");
    }
    unsafe {
        libc::execv(ptrs[0], ptrs.as_ptr());
        let msg = format!("twinax-iol: cannot run {}: {}\n", cmd[0], std::io::Error::last_os_error());
        libc::write(2, msg.as_ptr() as *const libc::c_void, msg.len());
        libc::_exit(126); // the keeper sees this process end and cleans up
    }
}

/// The keeper: beside the device, never above it. It waits for the device to end (then removes our socket and ends), and
/// keeps one worker carrying the frames. Killed, it takes the device's links with it and nothing else: the device runs on
/// with its console.
fn keep(device: libc::pid_t, dev_fd: RawFd, path: &Path, ours: &str, wake_path: Option<&str>) -> ! {
    unsafe {
        // the device's console is not ours: we read none of its keys and hold none of its output (our few words go to 2)
        let null = libc::open(c"/dev/null".as_ptr(), libc::O_RDWR);
        if null >= 0 {
            libc::dup2(null, 0);
            libc::dup2(null, 1);
            if null > 2 {
                libc::close(null);
            }
        }
        // a stop of the unit signals every process in it: the device ends by itself, we end when it has
        libc::signal(libc::SIGTERM, on_term as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, on_term as *const () as libc::sighandler_t);
        libc::signal(libc::SIGHUP, libc::SIG_IGN);
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
    }
    let ep = unsafe { libc::epoll_create1(libc::EPOLL_CLOEXEC) };
    let watch = |fd: RawFd, tag: u64| {
        let mut ev = libc::epoll_event { events: libc::EPOLLIN as u32, u64: tag };
        unsafe { libc::epoll_ctl(ep, libc::EPOLL_CTL_ADD, fd, &mut ev) };
    };
    // tags: 1 = the device ended, 3 = the worker ended (the packets are the worker's, see `packets`)
    if dev_fd >= 0 {
        watch(dev_fd, 1);
    }
    let mut worker = start_worker(path, ep);
    let mut wfd = pid_fd(worker);
    if wfd >= 0 {
        watch(wfd, 3);
    }
    let mut starts: Vec<i64> = vec![now_ms()];
    let mut evs = [libc::epoll_event { events: 0, u64: 0 }; 8];
    loop {
        let polling = dev_fd < 0 || wfd < 0 || worker <= 0;
        let wait = if polling { 200 } else { -1 };
        let n = unsafe { libc::epoll_wait(ep, evs.as_mut_ptr(), evs.len() as libc::c_int, wait) };
        // no descriptor for it (an old kernel): asked now and then whether it is still there
        let mut ended = dev_fd < 0 && unsafe { libc::kill(device, 0) } != 0;
        let mut worker_gone = worker > 0 && wfd < 0 && unsafe { libc::waitpid(worker, std::ptr::null_mut(), libc::WNOHANG) } == worker;
        for e in evs.iter().take(n.max(0) as usize) {
            match e.u64 {
                1 => ended = true,
                3 => {
                    unsafe { libc::waitpid(worker, std::ptr::null_mut(), 0) };
                    worker_gone = true;
                }
                _ => {}
            }
        }
        if ended {
            break;
        }
        if worker_gone {
            if unsafe { TERM_AT } == 0 {
                eprintln!("twinax-iol: the packet path ended, starting it again (the device runs on)"); // not said of a stop, which ends it too
            }
            if wfd >= 0 {
                unsafe {
                    libc::epoll_ctl(ep, libc::EPOLL_CTL_DEL, wfd, std::ptr::null_mut());
                    libc::close(wfd);
                }
                wfd = -1;
            }
            worker = 0;
        }
        if worker == 0 && unsafe { TERM_AT } == 0 {
            // one that keeps dying is started again at most every second, never in a busy loop
            let t = now_ms();
            starts.retain(|s| t - s < 10_000);
            if starts.len() < 5 || t - starts.last().copied().unwrap_or(0) >= 1000 {
                starts.push(t);
                worker = start_worker(path, ep);
                wfd = pid_fd(worker);
                if wfd >= 0 {
                    watch(wfd, 3);
                }
            }
        }
        if n < 0 && !again() {
            break;
        }
    }
    if worker > 0 {
        unsafe {
            libc::kill(worker, libc::SIGKILL);
            libc::waitpid(worker, std::ptr::null_mut(), 0);
        }
    }
    let _ = std::fs::remove_file(ours);
    if let Some(p) = wake_path {
        let _ = std::fs::remove_file(p);
    }
    std::process::exit(0);
}

/// What the packet path needs; all of it is open in this process, so a new worker finds it as the last one left it.
struct Path<'a> {
    sock: RawFd,
    taps: &'a [(RawFd, u8)],
    by_port: &'a HashMap<u8, RawFd>,
    id: u16,
    bridge: u16,
    dev_addr: libc::sockaddr_un,
    dev_len: libc::socklen_t,
    wake: RawFd, // -1: no wake socket
    wake_frame: [u8; HDR],
}

/// The wake socket at `path`: a datagram socket only we may write to. -> its descriptor, or why not.
fn bind_wake(path: &str) -> Result<RawFd, String> {
    let _ = std::fs::remove_file(path);
    let b = path.as_bytes();
    let mut a: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if b.is_empty() || b.len() >= a.sun_path.len() {
        return Err(format!("socket path too long: {}", path));
    }
    a.sun_family = libc::AF_UNIX as libc::sa_family_t;
    for (i, c) in b.iter().enumerate() {
        a.sun_path[i] = *c as libc::c_char;
    }
    let len = (std::mem::size_of::<libc::sa_family_t>() + b.len() + 1) as libc::socklen_t;
    let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_DGRAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 || unsafe { libc::bind(fd, &a as *const _ as *const libc::sockaddr, len) } != 0 {
        let e = format!("cannot bind {}: {}", path, std::io::Error::last_os_error());
        if fd >= 0 {
            unsafe { libc::close(fd) };
        }
        return Err(e);
    }
    if let Ok(c) = CString::new(path) {
        unsafe { libc::chmod(c.as_ptr(), 0o600) };
    }
    Ok(fd)
}

/// The wake: a frame header with no frame, to the device from our side of `port` (destination, source, ports, 0x01 0x00).
fn wake_frame(id: u16, bridge: u16, port: u8) -> [u8; HDR] {
    let (i, b) = (id.to_be_bytes(), bridge.to_be_bytes());
    [i[0], i[1], b[0], b[1], port, port, 1, 0]
}

/// The port the wake comes "from": the lowest one the device has (0/0 when it has it, as measured), else 0/0.
fn wake_port(taps: &[(RawFd, u8)]) -> u8 {
    taps.iter().map(|t| t.1).min().unwrap_or(0)
}

fn pid_fd(pid: libc::pid_t) -> RawFd {
    if pid <= 0 {
        return -1;
    }
    unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) as RawFd }
}

/// The worker: a child of the keeper that carries the frames until it is killed (it never outlives the keeper).
fn start_worker(p: &Path, supervisor_ep: RawFd) -> libc::pid_t {
    let parent = unsafe { libc::getpid() };
    let w = unsafe { libc::fork() };
    if w != 0 {
        return w.max(0); // -1: none now, tried again on the next turn
    }
    unsafe {
        libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
        if libc::getppid() != parent {
            libc::_exit(0);
        }
        libc::signal(libc::SIGTERM, libc::SIG_DFL);
        libc::signal(libc::SIGINT, libc::SIG_DFL);
        libc::close(supervisor_ep);
    }
    packets(p);
    unsafe { libc::_exit(1) }
}

/// One thread, epoll, no allocation per packet (see the top of this file).
fn packets(p: &Path) {
    let ep = unsafe { libc::epoll_create1(libc::EPOLL_CLOEXEC) };
    let watch = |fd: RawFd, tag: u64| {
        let mut ev = libc::epoll_event { events: libc::EPOLLIN as u32, u64: tag };
        unsafe { libc::epoll_ctl(ep, libc::EPOLL_CTL_ADD, fd, &mut ev) };
    };
    // tags: 0 = the device's socket side, 1 = the wake socket, 2 + n = tap n
    watch(p.sock, 0);
    if p.wake >= 0 {
        watch(p.wake, 1);
    }
    for (i, (fd, _)) in p.taps.iter().enumerate() {
        watch(*fd, 2 + i as u64);
    }
    let mut buf = vec![0u8; BUF];
    let mut evs = [libc::epoll_event { events: 0, u64: 0 }; 32];
    loop {
        let n = unsafe { libc::epoll_wait(ep, evs.as_mut_ptr(), evs.len() as libc::c_int, -1) };
        if n < 0 && !again() {
            return;
        }
        for e in evs.iter().take(n.max(0) as usize) {
            match e.u64 {
                0 => for _ in 0..BURST {
                    // the device -> its tap: what waits, one datagram = one frame. At most BURST in a row: a flood in one
                    // direction must never keep the other one waiting (level-triggered: the rest is next turn's)
                    let r = unsafe { libc::recv(p.sock, buf.as_mut_ptr() as *mut libc::c_void, BUF, 0) };
                    if r < 0 {
                        break;
                    }
                    let r = r as usize;
                    // to us, and from our device: a frame any other local process writes to the socket is not carried
                    if r <= HDR || u16::from_be_bytes([buf[0], buf[1]]) != p.bridge || u16::from_be_bytes([buf[2], buf[3]]) != p.id {
                        continue;
                    }
                    if let Some(tap) = p.by_port.get(&buf[4]) {
                        unsafe { libc::write(*tap, buf[HDR..].as_ptr() as *const libc::c_void, r - HDR) };
                    }
                },
                1 => {
                    // every request waiting now is one wake: the device is woken once however many came
                    let mut any = false;
                    for _ in 0..BURST {
                        if unsafe { libc::recv(p.wake, buf.as_mut_ptr() as *mut libc::c_void, 16, 0) } < 0 {
                            break;
                        }
                        any = true;
                    }
                    if any {
                        unsafe { libc::sendto(p.sock, p.wake_frame.as_ptr() as *const libc::c_void, HDR, libc::MSG_DONTWAIT, &p.dev_addr as *const _ as *const libc::sockaddr, p.dev_len) };
                    }
                }
                t => {
                    let Some(&(tap, byte)) = p.taps.get((t - 2) as usize) else { continue };
                    for _ in 0..BURST {
                        // a tap -> the device: the frame is read behind room for the header, sent as one datagram
                        let r = unsafe { libc::read(tap, buf[HDR..].as_mut_ptr() as *mut libc::c_void, BUF - HDR) };
                        if r <= 0 {
                            break;
                        }
                        buf[0..2].copy_from_slice(&p.id.to_be_bytes());
                        buf[2..4].copy_from_slice(&p.bridge.to_be_bytes());
                        buf[4] = byte;
                        buf[5] = byte;
                        buf[6] = 1;
                        buf[7] = 0;
                        // the device not there yet, or its queue full: the frame is dropped, as a wire would
                        unsafe { libc::sendto(p.sock, buf.as_ptr() as *const libc::c_void, HDR + r as usize, libc::MSG_DONTWAIT, &p.dev_addr as *const _ as *const libc::sockaddr, p.dev_len) };
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_wake_frame_is_the_measured_datagram_byte_for_byte() {
        // lane A, Job 4: struct.pack(">HHBBBB", 777, 778, 0, 0, 1, 0), sent to the device with nothing after it
        assert_eq!(wake_frame(777, 778, 0), [0x03, 0x09, 0x03, 0x0a, 0, 0, 1, 0]);
        // twinax's numbers: device 7, our side 1023, from port 1/0
        assert_eq!(wake_frame(7, 1023, 1), [0, 7, 0x03, 0xff, 1, 1, 1, 0]);
    }

    #[test]
    fn the_wake_comes_from_the_lowest_port_the_device_has() {
        assert_eq!(wake_port(&[(5, 16), (6, 0), (7, 1)]), 0);
        assert_eq!(wake_port(&[(5, 32), (6, 1)]), 1);
        assert_eq!(wake_port(&[]), 0);
    }
}

#[cfg(test)]
mod bind_tests {
    use super::*;

    #[test]
    fn a_wake_socket_that_cannot_be_made_is_an_error_not_an_end() {
        assert!(bind_wake("/nonexistent-dir-for-twinax-iol/wake.sock").is_err());
        assert!(bind_wake(&"x".repeat(200)).is_err());
    }
}
