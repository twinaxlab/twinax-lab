//! twinax-console (native): the console recorder of one machine (engine spec, section 5). Same job, same control protocol
//! and same files as agent/conrecd.py, which stays as the fallback where no binary exists for a machine.
//!
//! One attachment per device:
//!   upstream  {"connect": [host, port]}  the recorder dials it and keeps dialling
//!             {"listen": "/path.sock"}   the recorder listens and the device dials in
//!             {"exec": [argv...]}        the recorder runs a command and records what it prints ("{since}" = last byte's time)
//!             + "wake": "/path.sock"     optional: a key with no answer within a moment asks there once (wake.rs, IOL)
//!   serve     optional TCP port for any number of clients; "auto" = a local port of the recorder's own choice (`front`)
//! Control: JSON lines on a unix socket, one request per line, one answer per line (attach, detach, boot, import, read,
//! list, remove, ping, front, labs, remove_lab).
//!
//! What differs from the Python one, each taken from a tool that does it well (docs/research/2026-11-24-console-recorder-survey.md):
//!   - one thread on epoll for every byte; the record's file writes on a second thread (a slow disk never delays a key);
//!   - a client that does not read loses its own oldest bytes, never the device's, never the other clients';
//!   - every device connection, listener and open console is parked in the service manager's fd store: a restart or a
//!     crash of the recorder closes none of them, and what the device printed meanwhile is read from the socket buffer.
mod hold;
mod ready;
mod record;
mod wake;
mod wire;

use std::collections::{HashMap, VecDeque};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4, TcpListener, TcpStream, ToSocketAddrs};
use std::os::fd::{AsRawFd, FromRawFd, IntoRawFd, RawFd};
use std::os::unix::net::{UnixListener, UnixStream};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use record::{name_ok, Record, Writer};
use serde_json::{json, Value};
use wire::{b64_decode, notify, now, strip_iac, utc_text};

const REDIAL_FAST: Duration = Duration::from_millis(20); // while a device is starting: its first bytes find us connected
const REDIAL_IDLE: Duration = Duration::from_secs(1); // once it has been unreachable for a while
const FAST_TRIES: u32 = 1500;
// the system itself refused the dial (SELinux, a firewall rule): that does not clear in a moment, and each try writes
// one denial to the host's audit log (12-11: 1,522 in 52 s, an alert window per denial on the desktop)
const REDIAL_DENIED: Duration = Duration::from_secs(30);

/// How long after a dial that failed at once (`errno`) the next one goes.
fn dial_wait(tries: u32, errno: Option<i32>) -> Duration {
    match errno {
        Some(libc::EACCES) | Some(libc::EPERM) => REDIAL_DENIED,
        _ if tries < FAST_TRIES => REDIAL_FAST,
        _ => REDIAL_IDLE,
    }
}
// The writer thread is asked for the device's bytes this long after the first of them reached the pipe, not at every read:
// asked at every read, it was woken inside every keystroke's round (an mpsc send, a futex wake, its splice beside ours), and a
// key through the recorder took 22 us more than through a plain relay (work/rows/c-relay, 2026-11-28). The bytes wait in the
// pipe, which the fd store keeps: a crash loses none of them; a full pipe still asks at once (consume -> kick).
const DRAIN_DELAY: Duration = Duration::from_millis(2);
const QUEUE_MAX: usize = 1 << 20; // bytes waiting for one slow client before its oldest are dropped
// what was typed while the device's console was not connected (a device just started, or restarting): held and sent the
// moment it connects, only the last HELD for at most HELD_MAX bytes; an old keystroke never lands in a boot (a key can stop a
// boot loader). The same as agent/conrecd.py (the 12-02 "first command lost" fix; audit L15-1: this one dropped them).
const HELD: Duration = Duration::from_secs(5);
const HELD_MAX: usize = 4096;
const KEYS_MAX: usize = 64 << 10; // typed bytes waiting for a device that reads slowly: above this its clients are not read (see keys_gate)
const CTL_OUT_MAX: usize = 64 << 20; // answers waiting for a control client that does not read before it is let go
const FRONT_PORTS: (u16, u16) = (20000, 32767); // where an "auto" port is picked: below every console port
const TELNET_NOP: [u8; 2] = [255, 241]; // IAC NOP
const IAC_HELLO: [u8; 12] = [255, 251, 1, 255, 251, 3, 255, 251, 0, 255, 253, 0]; // WILL ECHO, WILL SGA, WILL BINARY, DO BINARY
const REPLAY: [u8; 5] = [255, 250, 82, 255, 240]; // a client that wants the current boot shown first says so

static STOP: AtomicBool = AtomicBool::new(false);
// an eventfd the main loop's epoll watches: a stop that lands after the loop's check of STOP, or on another of this process's
// threads (the kernel gives a process signal to any thread), would otherwise wait for the next console event (open-points A12)
static STOP_FD: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(-1);

extern "C" fn on_signal(_: libc::c_int) {
    STOP.store(true, Ordering::SeqCst);
    let fd = STOP_FD.load(Ordering::SeqCst);
    if fd >= 0 {
        unsafe {
            let errno = *libc::__errno_location(); // write() may change errno under the code this signal interrupted
            let one: u64 = 1;
            libc::write(fd, &one as *const u64 as *const libc::c_void, 8);
            *libc::__errno_location() = errno;
        }
    }
}

type Key = (String, i64);
const OWED: Duration = Duration::from_secs(5); // between two tries to attach again what a restarted recorder could not

enum Upstream {
    Connect(String, u16),
    Listen(String),
    Exec(Vec<String>),
}

enum Stream {
    Tcp(TcpStream),
    Unix(UnixStream),
    // the master side of a terminal a container runtime made for its container and handed to us, and its other side held
    // open here (pty_of): goes with it wherever the stream is dropped
    Pty(std::fs::File, #[allow(dead_code)] Option<std::fs::File>),
}

/// The stream of a terminal's master side, holding its other side open too. Without it the terminal reads EIO whenever no
/// program inside holds its console, which ended the connection: systemd as a container's first process lets go of the
/// console during every boot (cEOS, 12-11), and its console was gone for good. The device's real end is said by the
/// agent instead (detach before a stop, its pass for one that ended alone). None held when the kernel refuses (< 4.13).
fn pty_of(fd: RawFd) -> Stream {
    let peer = unsafe { libc::ioctl(fd, libc::TIOCGPTPEER, libc::O_RDWR | libc::O_NOCTTY | libc::O_CLOEXEC) };
    Stream::Pty(unsafe { std::fs::File::from_raw_fd(fd) }, (peer >= 0).then(|| unsafe { std::fs::File::from_raw_fd(peer) }))
}

impl Stream {
    fn fd(&self) -> RawFd {
        match self {
            Stream::Tcp(s) => s.as_raw_fd(),
            Stream::Unix(s) => s.as_raw_fd(),
            Stream::Pty(f, _) => f.as_raw_fd(),
        }
    }
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        match self {
            Stream::Tcp(s) => s.read(buf),
            Stream::Unix(s) => s.read(buf),
            // EIO (only when the kernel gave no other side to hold, pty_of): the last program on the terminal's other side
            // ended; the read loop ends it on any error and says which (dev_gone)
            Stream::Pty(f, _) => f.read(buf),
        }
    }
    fn kind(&self) -> &'static str {
        match self {
            Stream::Tcp(_) => "tcp",
            Stream::Unix(_) => "unix",
            Stream::Pty(..) => "pty",
        }
    }
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        match self {
            Stream::Tcp(s) => s.write(buf),
            Stream::Unix(s) => s.write(buf),
            Stream::Pty(f, _) => f.write(buf),
        }
    }
}

struct Client {
    key: Key,
    name: String, // its name in the service manager's fd store: one of a kind and the same for the client's whole life
    s: TcpStream,
    iac: Vec<u8>,
    out: Vec<u8>,
}

struct Att {
    upstream_json: Value,
    upstream: Upstream,
    serve: Option<u16>,
    front: bool,
    tag: Option<String>,
    ready_rx: Option<String>, // the device's readiness pattern, kept for a restart of the recorder
    rec: Record,
    addr: Option<SocketAddrV4>, // where a dialled console is, once known (a name is looked up rarely, never per dial)
    listen_ino: Option<u64>,    // the inode of our listen socket's path: it is unlinked only while it is still ours
    dev: Option<Stream>,
    dev_out: Vec<u8>,
    dev_iac: Vec<u8>,
    keys_held: bool, // more than KEYS_MAX typed bytes wait for the device: its clients are not read until it has taken them
    held: VecDeque<(Instant, Vec<u8>)>, // typed while no device connection was up (HELD, HELD_MAX)
    pty: bool,       // the device's console is a terminal its runtime hands over on the listen socket (upstream "pty": true)
    wake: Option<wake::Wake>, // a device that notices keys only at its own tick (IOL): where its runner takes a wake (upstream "wake")
    connecting: Option<RawFd>,
    dev_at: Option<Instant>, // when the device connection that is up now came (for the journal's lines: how long it lived)
    told: (Option<Instant>, u32), // the last "device connection ended" line and how many came since unsaid (one a second at most)
    unix_listener: Option<UnixListener>,
    serve_listener: Option<TcpListener>,
    clients: Vec<RawFd>,
    connected: bool,
    last_byte: Option<f64>,
    at: Instant,
    tries: u32,
    due: Option<Instant>,
    drain_at: Option<Instant>, // the writer is asked to take the pipe's bytes then: never inside a keystroke's round (DRAIN_DELAY)
    child: Option<Child>,
    child_out: Option<ChildStdout>,
    got: bool,
    pipe: Option<(RawFd, RawFd)>, // (read end, write end): where the device's bytes wait between its socket and its file
    ahead: usize,                 // bytes at the head of the device's socket already shown to the clients, not yet moved
    paused: bool,                 // the pipe is full (the disk is behind): the device's bytes wait in its socket
    no_splice: bool,
    links: u32,    // this boot: connections from the device so far (readiness: a second one means a stretch was not seen)
    refused: bool, // this boot: a dial found the console closed before the first connection (we were there before it opened)
    denied: bool,  // a dial was refused by the system and said once: said again only after a connection
}

#[derive(Clone)]
enum Role {
    Ctl,
    CtlConn,
    DevListen(Key),
    Dev(Key),
    Connecting(Key),
    Serve(Key),
    Client,
    ExecOut(Key),
    PtyHandoff(Key), // a container runtime connected to a device's socket: it sends the container's terminal next
    Wake,
    Stop, // STOP_FD: a stop signal's wake (on_signal); emptied when read, so a write without STOP set cannot make the loop spin
    KeyWake, // the timer of the keystroke wake (wake.rs)
    Waiting(String), // a device connection held for its device's next attach, by name: watched only for its end
    Hold, // our connection to the holder: watched only to learn that the holder went away
}

/// A control connection: requests in, answers out in the order asked, each sent when the peer reads (never waited for).
struct Ctl {
    s: UnixStream,
    id: u64,
    inbuf: Vec<u8>,
    out: Vec<u8>,
    slots: VecDeque<(u64, Option<Vec<u8>>)>, // (job token, answer once known): answers of slow requests keep their turn
    eof: bool,
    pid: i32, // who is on the other end (SO_PEERCRED, read once at accept; 0: not known): named in the journal's lines
}

/// A moved device's earlier console text, on its way into its record (the writer thread has it).
struct Merge {
    key: Key,
    id: String, // the move
    page: i64,  // its last page
    len: u64,
    cut: u64,     // bytes of it left out on the way
    end: Vec<u8>, // its last part, for the consoles that open next
    gone: bool,   // the record was deleted meanwhile: nothing is counted
    said: std::sync::Arc<std::sync::Mutex<record::Told>>, // the writer's answer, for the request that asked
}

struct Daemon {
    ep: RawFd,
    masks: std::cell::RefCell<HashMap<RawFd, u64>>, // what each watched fd is registered with now (events << 32 | generation)
    root: String,
    state: String,
    w: Writer,
    atts: HashMap<Key, Att>,
    roles: HashMap<RawFd, (u32, Role)>, // with a generation: an event for an fd closed and reused in one batch is not the new one's
    gen: u32,
    ctl: Option<UnixListener>,
    ctl_conns: HashMap<RawFd, Ctl>,
    jobs: HashMap<u64, (RawFd, u64)>, // a request answered by the writer thread -> (control fd, connection id)
    held: VecDeque<(u64, i32, Value)>, // requests that would wait for a flush, in their order: (job token, who asked, request)
    spare: RawFd,                     // kept open for the moment the process has no descriptor left (see `accept_or_shed`)
    resting: Vec<RawFd>,              // listeners not watched for a moment (no descriptor could be freed to refuse a connection)
    rest_until: Option<Instant>,
    clients: HashMap<RawFd, Client>,
    next_id: u64,
    imports: HashMap<Key, (String, i64, Vec<u8>, u64)>, // (move id, last page, text so far, bytes of it left out)
    later: Option<record::Job>,                          // the request just handled is answered by the writer thread
    imported: Vec<String>,
    merging: HashMap<u64, Merge>, // moved texts the writer thread is putting in front of their boots, by job token
    restoring: bool,              // the list of attached devices is read back: it is written again once, at the end (REC-N5)
    owed: Vec<(Key, Value)>, // what an earlier recorder had and could not be attached again yet (`again`)
    owed_at: Option<Instant>, // when it is tried again
    unsaved: std::cell::Cell<Option<Instant>>, // that list, or the labs not recorded, could not be written: when to try again
    off_changed: std::cell::Cell<bool>,        // the labs not recorded are not on the disk as they are here
    kept_state: std::cell::Cell<RawFd>, // both in memory, parked with the connections while the disk refuses them (-1: none)
    adopt: HashMap<String, RawFd>, // what the service manager handed back at start, by name
    waiting: HashMap<String, RawFd>, // a device connection whose re-attach at start failed: kept parked for its next attach
    born: u64,                     // when this process started (ns): with `serial`, a client name no other process of ours ever gave
    serial: u64,
    store: bool,
    hold_path: Option<String>,                  // the holder's socket, on a machine that has one (see hold.rs)
    hold: std::cell::Cell<RawFd>,               // our connection to it (-1: none now)
    hold_retry: std::cell::Cell<Option<Instant>>,
    hold_watched: RawFd,                        // the holder connection the loop watches now (-1: none)
    parked: std::cell::RefCell<Vec<(String, RawFd)>>, // everything parked now, by name: what a new holder is sent
    boot_max: u64,
    device_max: u64,
    seed: u64,
    wake_delay: wake::Delay, // TWINAX_CONSOLE_WAKE_US (wake.rs)
    wake_tries: usize,       // TWINAX_CONSOLE_WAKE_TRIES: asks per unanswered key (wake.rs TRY_AT)
    wake_timer: wake::Timer,
    wake_out: RawFd,
    drain_delay: Duration, // DRAIN_DELAY, or TWINAX_CONSOLE_DRAIN_MS (a test holds bytes in the pipe on purpose with it)
    asker: Option<i32>,    // the pid of the control client whose request is handled now (None: the recorder itself, at its start)
    off: std::collections::HashSet<String>, // labs whose consoles are not recorded here (CB-26), kept in <root>/off-labs.json
    agent_dir: String,                      // where the agent keeps master.json: who may open a console (CB-12)
    allowed: (Option<Instant>, Option<Vec<String>>), // read again each minute; None = not paired: every address
}

/// What an older version left readable becomes root-only too (CB-26: records hold what was typed). New files are made
/// so by the umask set at start.
fn private(root: &std::path::Path) {
    use std::os::unix::fs::PermissionsExt;
    let Ok(md) = std::fs::symlink_metadata(root) else { return };
    if md.file_type().is_symlink() {
        return;
    }
    if md.is_dir() {
        let _ = std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o700));
        if let Ok(rd) = std::fs::read_dir(root) {
            for e in rd.flatten() {
                private(&e.path());
            }
        }
    } else if md.is_file() && root.extension().is_some_and(|e| e == "tmp") {
        let _ = std::fs::remove_file(root); // a save cut half-way (by a kill or a power cut): nothing reads it (REC-N2)
    } else if md.is_file() {
        let _ = std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o600));
    }
}

/// This machine itself, or an address the paired server is known by (CB-12). None = every address.
fn peer_ok(addr: &std::net::IpAddr, allowed: &Option<Vec<String>>) -> bool {
    let Some(set) = allowed else { return true };
    let a = match addr {
        std::net::IpAddr::V6(v6) => v6.to_ipv4_mapped().map(std::net::IpAddr::V4).unwrap_or(*addr),
        v4 => *v4,
    };
    a.is_loopback() || set.iter().any(|s| s.parse::<std::net::IpAddr>().ok() == Some(a) || *s == a.to_string())
}

fn fdname(kind: char, key: &Key) -> String {
    format!("{}_{}_{}", kind, key.0, key.1)
}

fn set_nonblocking(fd: RawFd) {
    unsafe {
        let fl = libc::fcntl(fd, libc::F_GETFL);
        libc::fcntl(fd, libc::F_SETFL, fl | libc::O_NONBLOCK);
        libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC);
    }
}

fn tune_client(s: &TcpStream) {
    // no Nagle wait, and a dead peer is noticed (a firewall on the way never ages an open console out)
    let _ = s.set_nodelay(true);
    let fd = s.as_raw_fd();
    let set = |level: libc::c_int, name: libc::c_int, value: libc::c_int| unsafe {
        libc::setsockopt(fd, level, name, &value as *const _ as *const libc::c_void, std::mem::size_of::<libc::c_int>() as libc::socklen_t);
    };
    set(libc::SOL_SOCKET, libc::SO_KEEPALIVE, 1);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPIDLE, 60);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPINTVL, 10);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPCNT, 4);
}

/// 0xff is doubled toward a telnet peer: a data byte 0xff must never read as the start of a command (IAC).
fn escape_iac(data: &[u8], out: &mut Vec<u8>) {
    let mut rest = data;
    while let Some(p) = rest.iter().position(|b| *b == 255) {
        out.extend_from_slice(&rest[..=p]);
        out.push(255);
        rest = &rest[p + 1..];
    }
    out.extend_from_slice(rest);
}

/// A dial that reached nobody but itself. A console port sits inside the range the kernel picks source ports from, so a
/// client that keeps dialling a local port nobody listens on yet is, sooner or later, given that very port as its own and
/// "connects": to itself. It then holds the port, and the device that owns it cannot start ("console port in use": found
/// 2026-11-26, about one dial in 14 000; a recorder waiting for a slow device dials 50 times a second).
fn self_connected(fd: RawFd) -> bool {
    unsafe {
        let mut a: libc::sockaddr_in = std::mem::zeroed();
        let mut b: libc::sockaddr_in = std::mem::zeroed();
        let mut la = std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t;
        let mut lb = la;
        libc::getsockname(fd, &mut a as *mut _ as *mut libc::sockaddr, &mut la) == 0
            && libc::getpeername(fd, &mut b as *mut _ as *mut libc::sockaddr, &mut lb) == 0
            && a.sin_port == b.sin_port
            && a.sin_addr.s_addr == b.sin_addr.s_addr
    }
}

/// The inode of a path, if it exists.
/// Who is on the other end of a unix socket (SO_PEERCRED), 0 when not known. One call per connection, never per byte.
fn peer_pid(fd: RawFd) -> i32 {
    let mut c: libc::ucred = unsafe { std::mem::zeroed() };
    let mut len = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let r = unsafe { libc::getsockopt(fd, libc::SOL_SOCKET, libc::SO_PEERCRED, &mut c as *mut _ as *mut libc::c_void, &mut len) };
    if r == 0 { c.pid.max(0) } else { 0 }
}

/// "pid 1234 (twinax-agent)" for the journal: the name is read only when a line is written (it may be gone by then).
fn who(pid: Option<i32>) -> String {
    match pid {
        None => "the recorder itself".into(),
        Some(p) if p <= 0 => "an unknown peer".into(),
        Some(p) => match std::fs::read_to_string(format!("/proc/{}/comm", p)) {
            Ok(c) => format!("pid {} ({})", p, c.trim()),
            Err(_) => format!("pid {} (gone)", p),
        },
    }
}

/// An end of a device connection in a few words: EOF, EIO (a terminal whose last program ended or that was hung up), or
/// the error's number and text.
fn os_said(e: Option<i32>) -> String {
    match e {
        Some(libc::EIO) => "EIO".into(),
        Some(n) => format!("errno {} ({})", n, std::io::Error::from_raw_os_error(n)),
        None => "an error with no number".into(),
    }
}

/// A device as the journal names it: the first 8 characters of its lab id (as the agent's lines do), its node.
fn dev_name(key: &Key) -> String {
    format!("{}/{}", key.0.get(..8).unwrap_or(&key.0), key.1)
}

impl Att {
    /// Its device connection, its clients and its boot so far, for one line of the journal.
    fn said(&self) -> String {
        let dev = match &self.dev {
            Some(d) => format!("its {} device connection (up {} ms) closed here", d.kind(), self.dev_at.map(|t| t.elapsed().as_millis()).unwrap_or(0)),
            None => "no device connection".into(),
        };
        format!("{}, {} client(s), {} bytes this boot", dev, self.clients.len(), self.rec.total())
    }
}

fn inode(path: &str) -> Option<u64> {
    use std::os::unix::fs::MetadataExt;
    std::fs::symlink_metadata(path).ok().map(|m| m.ino())
}

impl Daemon {
    fn ep_ctl(&self, op: libc::c_int, fd: RawFd, events: u32) {
        let gen = self.roles.get(&fd).map(|r| r.0).unwrap_or(0);
        // a MOD that changes nothing is not asked: two of them came in every keystroke's round (one per side)
        let want = (events as u64) << 32 | gen as u64;
        {
            let mut m = self.masks.borrow_mut();
            if op == libc::EPOLL_CTL_DEL {
                m.remove(&fd);
            } else if op == libc::EPOLL_CTL_MOD && m.get(&fd) == Some(&want) {
                return;
            } else {
                m.insert(fd, want);
            }
        }
        let mut ev = libc::epoll_event { events, u64: (gen as u64) << 32 | fd as u32 as u64 };
        unsafe { libc::epoll_ctl(self.ep, op, fd, &mut ev) };
    }
    fn watch(&mut self, fd: RawFd, role: Role, events: i32) {
        self.gen = self.gen.wrapping_add(1);
        self.roles.insert(fd, (self.gen, role));
        self.ep_ctl(libc::EPOLL_CTL_ADD, fd, events as u32);
    }
    fn unwatch(&mut self, fd: RawFd) {
        self.roles.remove(&fd);
        self.ep_ctl(libc::EPOLL_CTL_DEL, fd, 0);
    }
    fn park(&self, name: &str, fd: RawFd) {
        if self.store {
            notify(&format!("FDSTORE=1\nFDNAME={}", name), &[fd]);
        }
        self.parked.borrow_mut().push((name.to_string(), fd));
        if self.hold.get() >= 0 && !hold::send(self.hold.get(), format!("P {}", name).as_bytes(), Some(fd)) {
            self.hold_lost();
        }
    }
    fn unpark(&self, name: &str) {
        if self.store {
            notify(&format!("FDSTOREREMOVE=1\nFDNAME={}", name), &[]);
        }
        self.parked.borrow_mut().retain(|(n, _)| n != name);
        if self.hold.get() >= 0 && !hold::send(self.hold.get(), format!("R {}", name).as_bytes(), None) {
            self.hold_lost();
        }
    }
    /// The holder does not answer: tried again in a moment, and then sent everything.
    fn hold_lost(&self) {
        if self.hold.get() >= 0 {
            unsafe { libc::close(self.hold.get()) };
            self.hold.set(-1);
        }
        self.hold_retry.set(Some(Instant::now() + Duration::from_secs(1)));
    }
    /// A holder that is new (or back) is given all that is parked now, in place of whatever it had.
    fn hold_sync(&self) {
        let Some(path) = &self.hold_path else { return };
        self.hold_retry.set(None);
        let Some(s) = hold::connect(path) else { return self.hold_lost() };
        self.hold.set(s);
        let all = self.parked.borrow().clone();
        if !hold::send(s, b"C", None) || !all.iter().all(|(n, fd)| hold::send(s, format!("P {}", n).as_bytes(), Some(*fd))) {
            self.hold_lost();
        }
    }

    /// Give an attached device its readiness pattern (None = none) and remember it for a restart of the recorder.
    fn set_ready(&mut self, key: &Key, pattern: Option<&str>) -> Option<String> {
        let a = self.atts.get_mut(key)?;
        let said = a.rec.set_ready(pattern);
        a.ready_rx = if said.is_none() { pattern.filter(|p| !p.is_empty()).map(|p| p.to_string()) } else { None };
        self.save_state();
        said
    }

    /// The list of attached devices (and the labs not recorded, when they changed), for a recorder that comes after this
    /// one. A power cut ends every device, and the server says a lab's switch again with each start, so neither waits for a
    /// flush (REC-N1). A disk that does not take them: they are kept in memory, parked with the connections the list names,
    /// so the next recorder finds them all the same, and tried again (REC-N4: the running devices the list lacked had their
    /// consoles closed at the next restart).
    fn save_state(&self) {
        if self.restoring {
            return;
        }
        let specs: Vec<Value> = self
            .atts
            .iter()
            .map(|(k, a)| json!({ "lab": k.0, "node": k.1, "upstream": a.upstream_json, "serve": a.serve, "tag": a.tag, "front": a.front, "ready": a.ready_rx }))
            .chain(self.owed.iter().map(|(_, s)| s.clone()))
            .collect();
        let mut off: Vec<&String> = self.off.iter().collect();
        off.sort();
        let put = |path: &str, v: Value| record::save_quick(format!("{}.tmp", path).as_ref(), path.as_ref(), &serde_json::to_vec(&v).unwrap_or_default());
        let mut done = std::fs::create_dir_all(&self.root).and_then(|_| put(&self.state, json!(specs)));
        if done.is_ok() && self.off_changed.get() {
            done = put(&self.off_path(), json!(off));
        }
        match done {
            Ok(()) => {
                self.off_changed.set(false);
                if self.unsaved.take().is_some() {
                    eprintln!("twinax-console: the list of attached consoles is saved again");
                }
                let fd = self.kept_state.replace(-1);
                if fd >= 0 {
                    self.unpark("STATE");
                    unsafe { libc::close(fd) };
                }
            }
            Err(e) => {
                if self.unsaved.replace(Some(Instant::now() + record::SAVE_AGAIN)).is_none() {
                    eprintln!("twinax-console: the list of attached consoles could not be saved ({}): kept in memory, tried again every {} s", e, record::SAVE_AGAIN.as_secs());
                }
                self.keep_state(&serde_json::to_vec(&json!({ "attached": specs, "off": off })).unwrap_or_default());
            }
        }
    }

    fn keep_state(&self, data: &[u8]) {
        use std::os::unix::fs::FileExt;
        let (mut fd, fresh) = (self.kept_state.get(), self.kept_state.get() < 0);
        if fresh {
            fd = unsafe { libc::memfd_create(c"twinax-console-state".as_ptr(), libc::MFD_CLOEXEC) };
            if fd < 0 {
                return;
            }
            self.kept_state.set(fd);
        }
        let f = std::mem::ManuallyDrop::new(unsafe { std::fs::File::from_raw_fd(fd) });
        let _ = f.write_all_at(data, 0).and_then(|_| f.set_len(data.len() as u64));
        if fresh {
            self.park("STATE", fd);
        }
    }

    /// What `keep_state` left for this recorder, if anything: newer than what the disk has.
    fn take_state(&mut self) -> Option<Vec<Value>> {
        let fd = self.adopt.remove("STATE")?;
        let mut text = Vec::new();
        let mut f = std::mem::ManuallyDrop::new(unsafe { std::fs::File::from_raw_fd(fd) });
        let _ = std::io::Seek::rewind(&mut *f).and_then(|_| f.read_to_end(&mut text));
        self.kept_state.set(fd);
        self.unsaved.set(Some(Instant::now()));
        let mut v: Value = serde_json::from_slice(&text).ok()?;
        if let Ok(off) = serde_json::from_value::<Vec<String>>(v["off"].take()) {
            self.off = off.into_iter().collect();
            self.off_changed.set(true);
        }
        v["attached"].as_array().cloned()
    }

    fn rand(&mut self) -> u64 {
        self.seed = self.seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        self.seed >> 33
    }

    // ---------------------------------------------------------------- attach and detach
    #[allow(clippy::too_many_arguments)]
    fn attach(&mut self, lab: &str, node: i64, upstream_json: &Value, serve_json: &Value, boot: &str, tag: Option<String>, front_flag: bool) -> Result<Key, String> {
        if !name_ok(lab) || !lab_id(lab) {
            // a lab id only (a UUID): fd-store names are "<kind>_<lab>_<node>" and two other names could meet (audit L15-16)
            return Err("bad lab id".into());
        }
        let key: Key = (lab.to_string(), node);
        let upstream = if let Some(c) = upstream_json.get("connect").and_then(|c| c.as_array()) {
            let host = c.first().and_then(|h| h.as_str()).ok_or("connect needs [host, port]")?.to_string();
            let port = c.get(1).and_then(|p| p.as_u64()).ok_or("connect needs [host, port]")? as u16;
            Upstream::Connect(host, port)
        } else if let Some(p) = upstream_json.get("listen").and_then(|p| p.as_str()) {
            Upstream::Listen(p.to_string())
        } else if let Some(a) = upstream_json.get("exec").and_then(|a| a.as_array()) {
            Upstream::Exec(a.iter().map(|x| x.as_str().unwrap_or("").to_string()).collect())
        } else {
            return Err("upstream needs connect, listen or exec".into());
        };
        if self.atts.contains_key(&key) {
            self.stop_att(&key, boot == "new", true, "a new attach of it"); // a new boot ends the one before it
        }
        // that console (or that socket path) now belongs to this device: whoever had it before is gone. (Two attachments on
        // one listen path would share one socket file: detaching either removed the other's.) One thing is never taken: a
        // socket path a device is connected on right now. That device was handed its console already connected and cannot
        // dial again by itself, so a second attach of its path (a caller's mistake) is refused instead of cutting it off;
        // an attachment nothing is connected to (left by a device that is gone) gives way.
        if let Upstream::Listen(p) = &upstream {
            if let Some((k, _)) = self.atts.iter().find(|(_, a)| matches!(&a.upstream, Upstream::Listen(p2) if p2 == p) && a.dev.is_some()) {
                return Err(format!("that console socket is in use by a running device ({}/{})", k.0, k.1));
            }
        }
        let same: Vec<Key> = self
            .atts
            .iter()
            .filter(|(_, a)| match (&a.upstream, &upstream) {
                (Upstream::Connect(h2, p2), Upstream::Connect(h, p)) => h2 == h && p2 == p,
                (Upstream::Listen(p2), Upstream::Listen(p)) => p2 == p,
                _ => false,
            })
            .map(|(k, _)| k.clone())
            .collect();
        for k in same {
            let why = format!("an attach of {} on its console", dev_name(&key));
            self.stop_att(&k, true, true, &why);
        }
        self.next_id += 1;
        let mut rec = Record::load(&self.root, lab, node, self.next_id);
        rec.set_bounds(self.boot_max, self.device_max);
        rec.set_keep(!self.off.contains(lab)); // the lab's switch, before its first byte (CB-26)
        // the pipe kept from before a restart: what waits in it was printed in the boot that was open then
        let mut pipe = match (self.adopt.remove(&fdname('P', &key)), self.adopt.remove(&fdname('Q', &key))) {
            (Some(r), Some(w)) => Some((r, w)),
            (r, w) => {
                for fd in [r, w].into_iter().flatten() {
                    unsafe { libc::close(fd) };
                }
                None
            }
        };
        if let (Some((r, _)), Some(_)) = (pipe, rec.current()) {
            rec.resume(&self.w, now(), Some(r)); // into the boot that was open then, before anything else
        }
        if boot == "new" {
            rec.new_boot(&self.w, now());
        } else {
            rec.resume(&self.w, now(), None);
        }
        if matches!(upstream, Upstream::Exec(_)) {
            if let Some((r, w)) = pipe.take() {
                unsafe {
                    libc::close(r);
                    libc::close(w);
                }
            }
        } else if pipe.is_none() {
            let mut fds = [0 as RawFd; 2];
            if unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_NONBLOCK | libc::O_CLOEXEC) } == 0 {
                for size in [8 << 20, 1 << 20] {
                    if unsafe { libc::fcntl(fds[1], libc::F_SETPIPE_SZ, size) } > 0 {
                        break; // room for what a device prints while the disk is slow
                    }
                }
                self.park(&fdname('P', &key), fds[0]);
                self.park(&fdname('Q', &key), fds[1]);
                pipe = Some((fds[0], fds[1]));
            }
        }
        if pipe.is_some() && matches!(upstream, Upstream::Connect(..)) {
            rec.set_raw(); // a dialled console is recorded as it speaks (telnet); its option bytes are taken out when read
        }
        let front = front_flag || serve_json.as_str() == Some("auto");
        let serve = serve_json.as_u64().map(|p| p as u16);
        let addr = match &upstream {
            Upstream::Connect(h, p) => h.parse::<Ipv4Addr>().ok().map(|ip| SocketAddrV4::new(ip, *p)),
            _ => None,
        };
        let mut att = Att {
            upstream_json: upstream_json.clone(),
            upstream,
            serve,
            front,
            tag,
            ready_rx: None,
            rec,
            addr,
            listen_ino: None,
            dev: None,
            dev_out: Vec::new(),
            dev_iac: Vec::new(),
            keys_held: false,
            held: VecDeque::new(),
            pty: upstream_json["pty"].as_bool().unwrap_or(false),
            wake: upstream_json["wake"].as_str().and_then(wake::Wake::new),
            connecting: None,
            dev_at: None,
            told: (None, 0),
            unix_listener: None,
            serve_listener: None,
            clients: Vec::new(),
            connected: false,
            last_byte: None,
            at: Instant::now(),
            tries: 0,
            due: None,
            drain_at: None,
            child: None,
            child_out: None,
            got: false,
            pipe,
            ahead: 0,
            paused: false,
            no_splice: false,
            links: 0,
            refused: false,
            denied: false,
        };
        // the device side
        if boot == "new" {
            self.drop_kept(&key); // the run before's: its text is not this boot's
        }
        let kept_dev = self.adopt.remove(&fdname('D', &key)).or_else(|| self.take_waiting(&fdname('D', &key)));
        if kept_dev.is_some() {
            att.links = 1; // the device's own connection, kept through a restart of the recorder: nothing was missed
        } else if boot != "new" && !matches!(att.upstream, Upstream::Exec(_)) {
            att.rec.late(&self.w, "gap"); // this boot went on without us (a restarted recorder, a moved device): what it printed meanwhile was not seen
        }
        match &att.upstream {
            Upstream::Listen(path) => {
                let l = match self.adopt.remove(&fdname('L', &key)) {
                    Some(fd) => unsafe { UnixListener::from_raw_fd(fd) },
                    None => {
                        if let Some(d) = std::path::Path::new(path).parent() {
                            let _ = std::fs::create_dir_all(d);
                        }
                        let _ = std::fs::remove_file(path);
                        let l = match UnixListener::bind(path) {
                            Ok(l) => l,
                            Err(e) => {
                                // nothing of this attach stays behind: its pipe, a kept device connection, its open boot
                                // (audit L15-5: they leaked, parked in the fd store)
                                if let Some((r, w)) = att.pipe.take() {
                                    self.unpark(&fdname('P', &key));
                                    self.unpark(&fdname('Q', &key));
                                    unsafe {
                                        libc::close(r);
                                        libc::close(w);
                                    }
                                }
                                if let Some(fd) = kept_dev {
                                    // a device handed its console already connected cannot dial again: its connection
                                    // stays parked and adoptable by the next attach (review 6 r4, item 3); in `waiting`,
                                    // where detach/remove drop it (restore() has already drained `adopt`: review 7, item 4)
                                    self.keep_waiting(fdname('D', &key), fd);
                                }
                                att.rec.end_boot(&self.w, now());
                                return Err(format!("cannot listen on {}: {}", path, e));
                            }
                        };
                        self.park(&fdname('L', &key), l.as_raw_fd());
                        l
                    }
                };
                att.listen_ino = inode(path);
                set_nonblocking(l.as_raw_fd());
                self.watch(l.as_raw_fd(), Role::DevListen(key.clone()), libc::EPOLLIN);
                att.unix_listener = Some(l);
                if let Some(fd) = kept_dev {
                    set_nonblocking(fd);
                    if att.pty {
                        att.dev = Some(self.hold_pty(&key, fd));
                        att.no_splice = true; // a terminal cannot be moved by the kernel: it is read the plain way
                    } else {
                        att.dev = Some(Stream::Unix(unsafe { UnixStream::from_raw_fd(fd) }));
                    }
                    att.connected = true;
                    att.dev_at = Some(Instant::now());
                    self.watch(fd, Role::Dev(key.clone()), libc::EPOLLIN);
                }
            }
            Upstream::Connect(..) => match kept_dev {
                Some(fd) => {
                    set_nonblocking(fd);
                    att.dev = Some(Stream::Tcp(unsafe { TcpStream::from_raw_fd(fd) }));
                    att.connected = true;
                    att.dev_at = Some(Instant::now());
                    self.watch(fd, Role::Dev(key.clone()), libc::EPOLLIN);
                }
                None => att.due = Some(Instant::now()),
            },
            Upstream::Exec(_) => {
                if let Some(fd) = kept_dev {
                    unsafe { libc::close(fd) };
                }
                att.due = Some(Instant::now());
            }
        }
        // the client side
        if att.front || att.serve.is_some() {
            let l = match self.adopt.remove(&fdname('S', &key)) {
                Some(fd) => Some(unsafe { TcpListener::from_raw_fd(fd) }),
                None => {
                    let mut tries: Vec<(Ipv4Addr, u16)> = Vec::new();
                    if att.front {
                        // the port kept from before a restart when it is still free (open consoles find it again), else a new one
                        if let Some(p) = att.serve {
                            tries.push((Ipv4Addr::LOCALHOST, p));
                        }
                        for _ in 0..64 {
                            let span = (FRONT_PORTS.1 - FRONT_PORTS.0) as u64 + 1;
                            tries.push((Ipv4Addr::LOCALHOST, FRONT_PORTS.0 + (self.rand() % span) as u16));
                        }
                    } else if let Some(p) = att.serve {
                        tries.push((Ipv4Addr::UNSPECIFIED, p));
                    }
                    let found = tries.into_iter().find_map(|(ip, p)| TcpListener::bind((ip, p)).ok());
                    if let Some(l) = &found {
                        self.park(&fdname('S', &key), l.as_raw_fd());
                    }
                    found
                }
            };
            match l {
                Some(l) => {
                    att.serve = l.local_addr().ok().map(|a| a.port());
                    set_nonblocking(l.as_raw_fd());
                    self.watch(l.as_raw_fd(), Role::Serve(key.clone()), libc::EPOLLIN);
                    att.serve_listener = Some(l);
                }
                None => {
                    self.atts.insert(key.clone(), att);
                    self.stop_att(&key, false, true, "its attach found no free port");
                    return Err("no free port to serve this console on".into());
                }
            }
        }
        // consoles that were open before a restart of the recorder: they go on
        let prefix = format!("C_{}_{}_", key.0, key.1);
        let mine: Vec<String> = self.adopt.keys().filter(|n| n.starts_with(&prefix)).cloned().collect();
        for name in mine {
            if let Some(fd) = self.adopt.remove(&name) {
                // it stays in the store under the name it has. (Renaming it after its new descriptor number, as before, could
                // take another client's entry out with it: after a restart the numbers are dealt again, so a new name could
                // equal a neighbour's old one, and removing by name removes every entry of that name. Found live 2026-11-24:
                // one of two open consoles closed at the kill after next.)
                set_nonblocking(fd);
                let s = unsafe { TcpStream::from_raw_fd(fd) };
                self.clients.insert(fd, Client { key: key.clone(), name, s, iac: Vec::new(), out: Vec::new() });
                att.clients.push(fd);
                self.watch(fd, Role::Client, libc::EPOLLIN);
            }
        }
        self.atts.insert(key.clone(), att);
        self.owed.retain(|(k, _)| *k != key);
        self.save_state();
        Ok(key)
    }

    /// The stream of a device's terminal, whose held other side is parked too, under its own name. Held by this process
    /// only, it ended with a restart of the recorder, and with nobody inside on the console at that moment the terminal hung
    /// up: the service manager drops such a descriptor, and the console was dead until the container's next start (final
    /// audit, Duet A-401).
    fn hold_pty(&mut self, key: &Key, fd: RawFd) -> Stream {
        let name = fdname('T', key);
        if let Some(peer) = self.adopt.remove(&name).or_else(|| self.take_waiting(&name)) {
            return Stream::Pty(unsafe { std::fs::File::from_raw_fd(fd) }, Some(unsafe { std::fs::File::from_raw_fd(peer) }));
        }
        let s = pty_of(fd);
        if let Stream::Pty(_, Some(peer)) = &s {
            self.park(&name, peer.as_raw_fd());
        }
        s
    }

    /// A kept connection of a device that is let go, or whose next boot begins: closed, a terminal's other side with it.
    fn drop_kept(&mut self, key: &Key) {
        self.drop_waiting(&fdname('D', key));
        self.drop_waiting(&fdname('T', key));
    }

    /// Let go of a device. `end` closes its boot; `forget` also takes its descriptors out of the fd store. Never in
    /// silence: one journal line says why, who asked (the control client's pid), and what was cut (a container's shell
    /// ends when its terminal is closed: deploy1-fixes12, c9692ef6/19).
    fn stop_att(&mut self, key: &Key, end: bool, forget: bool, why: &str) -> Option<Att> {
        let mut att = self.atts.remove(key)?;
        eprintln!("twinax-console: {}: let go ({}{}) by {}: {}", dev_name(key), why, if end { ", boot closed" } else { "" }, who(self.asker), att.said());
        if let Some(d) = att.dev.take() {
            self.unwatch(d.fd());
        }
        if let Some(fd) = att.connecting.take() {
            self.unwatch(fd);
            unsafe { libc::close(fd) };
        }
        if let Some(l) = att.unix_listener.take() {
            self.unwatch(l.as_raw_fd());
            if let Upstream::Listen(p) = &att.upstream {
                if att.listen_ino.is_some() && inode(p) == att.listen_ino {
                    let _ = std::fs::remove_file(p); // only while the path is still our socket, never someone else's
                }
            }
        }
        if let Some(l) = att.serve_listener.take() {
            self.unwatch(l.as_raw_fd());
        }
        for fd in std::mem::take(&mut att.clients) {
            self.unwatch(fd);
            if let Some(c) = self.clients.remove(&fd) {
                if forget {
                    self.unpark(&c.name);
                }
            }
        }
        if let Some(o) = att.child_out.take() {
            self.unwatch(o.as_raw_fd());
        }
        if let Some(mut c) = att.child.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
        if let Some((r, w)) = att.pipe.take() {
            att.rec.drain_now(&self.w, r, true); // nothing stays behind in the pipe
            unsafe {
                libc::close(r);
                libc::close(w);
            }
        }
        if forget {
            for k in ['D', 'T', 'L', 'S', 'P', 'Q'] {
                self.unpark(&fdname(k, key));
            }
        }
        if end {
            att.rec.end_boot(&self.w, now());
        } else {
            att.rec.checkpoint(&self.w);
        }
        Some(att)
    }

    // ---------------------------------------------------------------- the device side
    fn redial_later(&mut self, key: &Key) {
        if let Some(a) = self.atts.get_mut(key) {
            a.tries += 1;
            a.due = Some(Instant::now() + if a.tries < FAST_TRIES { REDIAL_FAST } else { REDIAL_IDLE });
        }
    }

    /// The device's console is connected (again). Its readiness time is a true one only when nothing it printed in this
    /// boot can have been missed: a dialled console must have been found closed at least once before (the recorder was
    /// there before it opened), and any connection after the first means a stretch in between was not seen.
    fn linked(&mut self, key: &Key) {
        let mut send = false;
        if let Some(a) = self.atts.get_mut(key) {
            a.links += 1;
            if a.links > 1 {
                a.rec.late(&self.w, "gap");
            } else if matches!(a.upstream, Upstream::Connect(..)) && !a.refused {
                a.rec.late(&self.w, "head");
            }
            if matches!(a.upstream, Upstream::Connect(..)) {
                // a dialled VPCS prints its banner and prompt only once its peer sends something: a telnet no-op wakes it
                // (never a key, so its time to ready stays a true one; QEMU's telnet ignores it)
                a.dev_out.extend_from_slice(&TELNET_NOP);
                send = true;
            }
            // what was typed while it was not connected, the last HELD of it, goes first
            let keys: Vec<u8> = a.held.drain(..).filter(|(t, _)| t.elapsed() <= HELD).flat_map(|(_, k)| k).collect();
            if !keys.is_empty() {
                a.rec.late(&self.w, "typed");
                if matches!(a.upstream, Upstream::Connect(..)) {
                    escape_iac(&keys, &mut a.dev_out);
                } else {
                    a.dev_out.extend_from_slice(&keys);
                }
                send = true;
            }
        }
        if send {
            self.flush_dev(key);
        }
    }

    fn dial_refused(&mut self, key: &Key) {
        if let Some(a) = self.atts.get_mut(key) {
            a.refused |= a.links == 0;
        }
    }

    fn dial(&mut self, key: &Key) {
        let Some(a) = self.atts.get(key) else { return };
        let Upstream::Connect(host, port) = &a.upstream else { return };
        let v4 = match a.addr {
            Some(v4) => v4,
            None if a.tries % 50 == 0 => {
                // a host name (the launcher gives addresses): looked up on this thread, so only now and then, never per dial
                let found: Option<SocketAddr> = (host.as_str(), *port).to_socket_addrs().ok().and_then(|mut i| i.find(|a| a.is_ipv4()));
                match found {
                    Some(SocketAddr::V4(v4)) => v4,
                    _ => return self.redial_later(key),
                }
            }
            None => return self.redial_later(key),
        };
        unsafe {
            let fd = libc::socket(libc::AF_INET, libc::SOCK_STREAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC, 0);
            if fd < 0 {
                return self.redial_later(key);
            }
            let sa = libc::sockaddr_in { sin_family: libc::AF_INET as libc::sa_family_t, sin_port: v4.port().to_be(), sin_addr: libc::in_addr { s_addr: u32::from(*v4.ip()).to_be() }, sin_zero: [0; 8] };
            let r = libc::connect(fd, &sa as *const _ as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_in>() as libc::socklen_t);
            let e = if r == 0 { None } else { std::io::Error::last_os_error().raw_os_error() };
            if r == 0 {
                self.connected(key, fd);
            } else if e == Some(libc::EINPROGRESS) {
                if let Some(a) = self.atts.get_mut(key) {
                    a.connecting = Some(fd);
                }
                self.watch(fd, Role::Connecting(key.clone()), libc::EPOLLOUT);
            } else {
                libc::close(fd);
                self.dial_refused(key);
                if let Some(a) = self.atts.get_mut(key) {
                    a.tries += 1;
                    a.due = Some(Instant::now() + dial_wait(a.tries, e));
                    if dial_wait(0, e) == REDIAL_DENIED && !a.denied {
                        a.denied = true;
                        eprintln!("twinax-console: {}: this machine refuses the dial to its console ({}): tried again every {} s",
                                  dev_name(key), std::io::Error::from_raw_os_error(e.unwrap_or(0)), REDIAL_DENIED.as_secs());
                    }
                }
            }
        }
    }

    fn connected(&mut self, key: &Key, fd: RawFd) {
        let s = unsafe { TcpStream::from_raw_fd(fd) };
        let _ = s.set_nodelay(true);
        self.park(&fdname('D', key), fd);
        if let Some(a) = self.atts.get_mut(key) {
            a.denied = false; // a later refusal is said again
            a.dev = Some(Stream::Tcp(s));
            a.connected = true;
            a.dev_at = Some(Instant::now());
            a.dev_iac.clear(); // `tries` is reset only by a connection that lived (dev_gone: audit L15-3)
            self.watch(fd, Role::Dev(key.clone()), libc::EPOLLIN);
        }
        self.linked(key);
    }

    /// The device connection is gone: `ended` it ended from the device's side (`why`: EOF, EIO, an errno), else this
    /// recorder dropped it (`why`: what replaced it). One journal line when there was one; nothing when there was none.
    fn dev_gone(&mut self, key: &Key, ended: bool, why: &str) {
        let Some(a) = self.atts.get_mut(key) else { return };
        if let Some(d) = &a.dev {
            // a console that a wrapper takes and closes again at once would say it 50 times a second: one such line a second,
            // with the count of those not said. A connection dropped here for another is always said (it names who)
            if ended && a.told.0.is_some_and(|t| t.elapsed() < Duration::from_secs(1)) {
                a.told.1 += 1;
            } else {
                let ms = a.dev_at.map(|t| t.elapsed().as_millis()).unwrap_or(0);
                let more = if a.told.1 > 0 { format!(" ({} more since the last line, not said)", a.told.1) } else { String::new() };
                eprintln!("twinax-console: {}: {} device connection {} ({}) after {} ms, {} client(s), {} bytes this boot{}", dev_name(key), d.kind(),
                          if ended { "ended" } else { "dropped here" }, why, ms, a.clients.len(), a.rec.total(), more);
                a.told = (Some(Instant::now()), 0);
            }
        }
        a.connected = false;
        let lived = a.dev_at.is_some_and(|t| t.elapsed() >= Duration::from_secs(1));
        a.dev_at = None;
        a.dev_out.clear();
        a.ahead = 0;
        a.paused = false;
        let d = a.dev.take();
        self.keys_gate(key);
        let Some(a) = self.atts.get_mut(key) else { return };
        let again = matches!(a.upstream, Upstream::Connect(..));
        if let Some(d) = d {
            self.unwatch(d.fd());
            self.unpark(&fdname('D', key));
            if matches!(d, Stream::Pty(..)) {
                self.unpark(&fdname('T', key));
            }
        }
        if again {
            if let Some(a) = self.atts.get_mut(key) {
                // a console that takes the dial and drops it at once is dialled slower and slower, never 50 times a
                // second for ever (audit L15-3)
                a.tries = if lived { 0 } else { a.tries + 1 };
                a.due = Some(Instant::now() + if a.tries < FAST_TRIES { REDIAL_FAST } else { REDIAL_IDLE });
            }
        }
    }

    fn run_exec(&mut self, key: &Key) {
        let Some(a) = self.atts.get_mut(key) else { return };
        let Upstream::Exec(argv) = &a.upstream else { return };
        let started = a.rec.boots.last().and_then(|b| b["started"].as_f64()).unwrap_or(0.0);
        let since = utc_text(a.last_byte.unwrap_or(started));
        let args: Vec<String> = argv.iter().map(|x| x.replace("{since}", &since)).collect();
        if args.is_empty() {
            return;
        }
        match Command::new(&args[0]).args(&args[1..]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn() {
            Ok(mut c) => {
                let out = c.stdout.take();
                a.child = Some(c);
                a.connected = true;
                a.got = false;
                if let Some(o) = out {
                    let fd = o.as_raw_fd();
                    set_nonblocking(fd);
                    a.child_out = Some(o);
                    self.watch(fd, Role::ExecOut(key.clone()), libc::EPOLLIN);
                }
            }
            Err(_) => a.due = Some(Instant::now() + REDIAL_IDLE),
        }
    }

    fn exec_ended(&mut self, key: &Key) {
        let Some(a) = self.atts.get_mut(key) else { return };
        a.connected = false;
        let o = a.child_out.take();
        if let Some(mut c) = a.child.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
        a.tries = if a.got { 0 } else { a.tries + 1 };
        a.due = Some(Instant::now() + if a.tries < 100 { Duration::from_millis(100) } else { REDIAL_IDLE });
        if let Some(o) = o {
            self.unwatch(o.as_raw_fd());
        }
    }

    fn fan_out(&mut self, key: &Key, data: &[u8]) {
        let Some(a) = self.atts.get_mut(key) else { return };
        a.last_byte = Some(now());
        a.got = true;
        let clients = a.clients.clone();
        for fd in clients {
            if let Some(c) = self.clients.get_mut(&fd) {
                escape_iac(data, &mut c.out); // the clients speak telnet: a 0xff of the device's is data, never a command
            }
            self.flush_client(fd);
        }
    }

    /// What a command printed (or a device the kernel cannot move bytes for): to every client first, then to the record
    /// through this process (its file write happens on the writer thread).
    fn device_said(&mut self, key: &Key, data: &[u8]) {
        self.fan_out(key, data);
        if let Some(a) = self.atts.get_mut(key) {
            a.rec.write(&self.w, data);
        }
    }

    /// The device has something to read. The clients get a copy that is only looked at (MSG_PEEK); the bytes themselves
    /// are then moved by the kernel from the socket into the device's pipe, and from there into the file by the writer
    /// thread. They are never only in this process, so killing it at any point loses none of them.
    fn dev_readable(&mut self, key: &Key) {
        let mut buf = [0u8; 65536];
        let Some(a) = self.atts.get_mut(key) else { return };
        let Some(fd) = a.dev.as_ref().map(|d| d.fd()) else { return };
        let telnet = matches!(a.upstream, Upstream::Connect(..));
        if a.pipe.is_none() || a.no_splice {
            let r = a.dev.as_mut().map(|d| d.read(&mut buf));
            match r {
                Some(Ok(0)) => self.dev_gone(key, true, "EOF"),
                Some(Ok(n)) => {
                    if let Some(at) = a.wake.as_mut().and_then(|w| w.answered()) {
                        self.wake_timer.arm(at);
                    }
                    let text = if telnet { strip_iac(&buf[..n], &mut a.dev_iac) } else { buf[..n].to_vec() };
                    if !text.is_empty() {
                        self.device_said(key, &text);
                    }
                }
                Some(Err(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted) => {}
                Some(Err(e)) => self.dev_gone(key, true, &os_said(e.raw_os_error())),
                None => {}
            }
            return;
        }
        let n = unsafe { libc::recv(fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len(), libc::MSG_PEEK | libc::MSG_DONTWAIT) };
        if n == 0 {
            return self.dev_gone(key, true, "EOF");
        }
        if n < 0 {
            let e = std::io::Error::last_os_error().raw_os_error();
            if e != Some(libc::EAGAIN) && e != Some(libc::EINTR) {
                self.dev_gone(key, true, &os_said(e));
            }
            return;
        }
        let n = n as usize;
        let shown = a.ahead.min(n);
        if n > shown {
            // the device is awake: the key typed to it has its answer (a later key may still wait for its own)
            if let Some(at) = a.wake.as_mut().and_then(|w| w.answered()) {
                self.wake_timer.arm(at);
            }
            let fresh = if telnet { strip_iac(&buf[shown..n], &mut a.dev_iac) } else { buf[shown..n].to_vec() };
            a.ahead = n;
            if !fresh.is_empty() {
                a.rec.seen(&fresh);
                self.fan_out(key, &fresh);
            }
        }
        self.consume(key);
    }

    /// Move what the clients have been shown from the device's socket into its pipe. A full pipe (the disk is behind)
    /// leaves the bytes in the socket and tries again a moment later: nothing is dropped to keep up.
    fn consume(&mut self, key: &Key) {
        let Some(a) = self.atts.get_mut(key) else { return };
        let (Some(fd), Some((pr, pw))) = (a.dev.as_ref().map(|d| d.fd()), a.pipe) else { return };
        let mut stuck = false;
        while a.ahead > 0 {
            let m = unsafe { libc::splice(fd, std::ptr::null_mut(), pw, std::ptr::null_mut(), a.ahead, libc::SPLICE_F_NONBLOCK | libc::SPLICE_F_MOVE) };
            if m > 0 {
                a.ahead -= m as usize;
                a.rec.counted(m as u64);
                let soon = Instant::now() + self.drain_delay;
                if a.drain_at.is_none_or(|d| d > soon) {
                    a.drain_at = Some(soon);
                }
                continue;
            }
            if m == 0 {
                break;
            }
            match std::io::Error::last_os_error().raw_os_error() {
                Some(libc::EINTR) => continue,
                Some(libc::EAGAIN) => {
                    stuck = true;
                    break;
                }
                _ => {
                    a.no_splice = true; // this kind of socket cannot be moved by the kernel: read it the plain way from here on
                    a.ahead = 0;
                    break;
                }
            }
        }
        if stuck != a.paused {
            a.paused = stuck;
            let out = if a.dev_out.is_empty() { 0 } else { libc::EPOLLOUT };
            self.ep_ctl(libc::EPOLL_CTL_MOD, fd, (if stuck { 0 } else { libc::EPOLLIN } | out) as u32);
        }
        if stuck {
            if let Some(a) = self.atts.get_mut(key) {
                a.rec.kick(&self.w, pr); // the writer is asked again: a full pipe never waits on a request that was not made
                a.due = Some(Instant::now() + Duration::from_millis(2));
            }
        }
    }

    fn flush_dev(&mut self, key: &Key) {
        let Some(a) = self.atts.get_mut(key) else { return };
        let Some(d) = a.dev.as_mut() else {
            a.dev_out.clear();
            return self.keys_gate(key);
        };
        let fd = d.fd();
        let (mut gone, mut wrote) = (None, false);
        while !a.dev_out.is_empty() {
            match d.write(&a.dev_out) {
                Ok(0) => break,
                Ok(n) => {
                    a.dev_out.drain(..n);
                    wrote = true;
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(e) => {
                    gone = Some(e.raw_os_error());
                    break;
                }
            }
        }
        if let (true, None, Some(w)) = (wrote, gone, a.wake.as_mut()) {
            // keys are in the device: if no answer comes within the delay, it is woken once (wake.rs)
            if w.keys_written(Instant::now(), self.wake_delay) {
                w.send(self.wake_out);
            }
            if let Some(due) = w.due {
                self.wake_timer.arm(due);
            }
        }
        let pending = !a.dev_out.is_empty();
        let reading = if a.paused { 0 } else { libc::EPOLLIN };
        if let Some(e) = gone {
            self.dev_gone(key, true, &format!("a write: {}", os_said(e)));
        } else {
            self.ep_ctl(libc::EPOLL_CTL_MOD, fd, (reading | if pending { libc::EPOLLOUT } else { 0 }) as u32);
            self.keys_gate(key);
        }
    }

    /// Typed bytes are never thrown away. A device that reads slower than it is typed to (a pasted configuration into a
    /// serial console) fills its queue; past KEYS_MAX its clients are simply not read any more, so the paste waits in the
    /// sender (the network's own flow control) and goes on when the device has taken what waits. (Cutting the queue at
    /// KEYS_MAX, as before, lost the end of a large paste without a word.)
    fn keys_gate(&mut self, key: &Key) {
        let Some(a) = self.atts.get_mut(key) else { return };
        let hold = a.dev.is_some() && a.dev_out.len() > KEYS_MAX;
        if hold == a.keys_held {
            return;
        }
        a.keys_held = hold;
        for fd in a.clients.clone() {
            let pending = self.clients.get(&fd).is_some_and(|c| !c.out.is_empty());
            self.ep_ctl(libc::EPOLL_CTL_MOD, fd, ((if hold { 0 } else { libc::EPOLLIN }) | if pending { libc::EPOLLOUT } else { 0 }) as u32);
        }
    }

    // ---------------------------------------------------------------- the client side
    fn flush_client(&mut self, fd: RawFd) {
        let Some(c) = self.clients.get_mut(&fd) else { return };
        let mut gone = false;
        while !c.out.is_empty() {
            match c.s.write(&c.out) {
                Ok(0) => {
                    gone = true;
                    break;
                }
                Ok(n) => {
                    c.out.drain(..n);
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => {
                    gone = true;
                    break;
                }
            }
        }
        if c.out.len() > QUEUE_MAX {
            let cut = c.out.len() - QUEUE_MAX / 2; // a client that does not read loses its own oldest bytes: the device is never slowed
            c.out.drain(..cut);
        }
        let pending = !c.out.is_empty();
        let held = self.atts.get(&c.key).is_some_and(|a| a.keys_held);
        if gone {
            self.drop_client(fd);
        } else {
            self.ep_ctl(libc::EPOLL_CTL_MOD, fd, ((if held { 0 } else { libc::EPOLLIN }) | if pending { libc::EPOLLOUT } else { 0 }) as u32);
        }
    }

    fn drop_client(&mut self, fd: RawFd) {
        if let Some(c) = self.clients.remove(&fd) {
            self.unwatch(fd);
            self.unpark(&c.name);
            if let Some(a) = self.atts.get_mut(&c.key) {
                a.clients.retain(|x| *x != fd);
            }
        }
    }

    fn client_said(&mut self, fd: RawFd, data: &[u8]) {
        let Some(c) = self.clients.get_mut(&fd) else { return };
        let key = c.key.clone();
        // the request may come cut by a read: looked for with what was held back from the read before
        let mut seen = c.iac.clone();
        seen.extend_from_slice(data);
        let wants_replay = seen.windows(REPLAY.len()).any(|w| w == REPLAY);
        let keys = strip_iac(data, &mut c.iac);
        if wants_replay {
            // the app's terminal: the boot so far, then the live console
            if let Some(a) = self.atts.get(&key) {
                let tail = a.rec.tail().to_vec();
                if let Some(c) = self.clients.get_mut(&fd) {
                    escape_iac(&tail, &mut c.out);
                }
            }
            self.flush_client(fd);
        }
        if !keys.is_empty() {
            if let Some(a) = self.atts.get_mut(&key) {
                if a.dev.is_some() {
                    a.rec.late(&self.w, "typed"); // a prompt seen after this may be the device's answer to it, not its own line
                    if matches!(a.upstream, Upstream::Connect(..)) {
                        escape_iac(&keys, &mut a.dev_out); // a dialled console speaks telnet too: a typed 0xff stays data
                    } else {
                        a.dev_out.extend_from_slice(&keys);
                    }
                } else {
                    // no device connection yet: held for it, never dropped (sent by `linked`)
                    a.held.push_back((Instant::now(), keys.clone()));
                    let mut size: usize = a.held.iter().map(|(_, k)| k.len()).sum();
                    while size > HELD_MAX {
                        size -= a.held.pop_front().map(|(_, k)| k.len()).unwrap_or(size);
                    }
                }
            }
            self.flush_dev(&key);
        }
    }

    // ---------------------------------------------------------------- control
    fn handle(&mut self, req: &Value) -> Value {
        // a moved text that is in its file is counted before its record is opened again, which reads that file: counted
        // after, it was there twice. (None is on its way then: `disk_free` waits for them)
        let done = self.w.finished();
        self.told(done);
        self.drains(None); // a read of a record never misses what still waits in a pipe
        let op = req["op"].as_str().unwrap_or("");
        let lab = req["lab"].as_str().unwrap_or("").to_string();
        let node = req["node"].as_i64().or_else(|| req["node"].as_str().and_then(|s| s.parse().ok()));
        let key: Option<Key> = node.map(|n| (lab.clone(), n));
        match op {
            "ping" => {
                // what is not on the disk yet, and what the disk refused (said in the journal too)
                let (unsaved, mut failed) = record::save_state();
                if self.unsaved.get().is_some() {
                    failed.push(self.state.clone());
                }
                json!({ "ok": true, "attached": self.atts.len(), "native": true, "unsaved": unsaved, "save_failed": failed })
            }
            "list" => {
                let mut devices: Vec<Value> = self
                    .atts
                    .iter()
                    .map(|(k, a)| {
                        json!({ "lab": k.0, "node": k.1, "upstream": a.upstream_json, "serve": a.serve, "tag": a.tag, "front": a.front, "connected": a.connected,
                                "clients": a.clients.len(), "boot": a.rec.current(), "bytes": a.rec.total(), "age": a.at.elapsed().as_secs(),
                                "ready": a.rec.ready(), "ready_pattern": a.rec.has_ready_pattern(), "ready_late": a.rec.ready_late() })
                    })
                    .collect();
                for d in devices.iter_mut() {
                    // the keystroke wakes sent to this device so far (wake.rs): none while nobody types
                    let k: Key = (d["lab"].as_str().unwrap_or("").to_string(), d["node"].as_i64().unwrap_or(0));
                    if let Some(w) = self.atts.get(&k).and_then(|a| a.wake.as_ref()) {
                        d["wakes"] = json!(w.sent);
                    }
                }
                // the wake mode in force (wake.rs), so a driver records it instead of guessing from the unit's environment
                // "held": devices whose connection waits here for their next attach: not recorded, no console. Not among the
                // devices, which the callers let go of by what they read there
                let mut held: Vec<(&str, i64)> = self.waiting.keys().filter_map(|n| n.strip_prefix("D_")?.rsplit_once('_')).filter_map(|(l, n)| Some((l, n.parse().ok()?))).collect();
                held.sort();
                let held: Vec<Value> = held.iter().map(|(l, n)| json!({ "lab": l, "node": n })).collect();
                let mut r = json!({ "ok": true, "devices": devices, "held": held, "wake": "off" });
                if let Some((us, tries)) = wake::mode(self.wake_delay, self.wake_tries) {
                    r["wake"] = json!(us);
                    r["wake_tries"] = json!(tries);
                }
                r
            }
            "labs" => {
                let mut labs: Vec<String> = std::fs::read_dir(&self.root)
                    .map(|d| d.filter_map(|e| e.ok()).filter(|e| e.path().is_dir()).filter_map(|e| e.file_name().into_string().ok()).filter(|n| lab_id(n)).collect())
                    .unwrap_or_default();
                labs.sort();
                json!({ "ok": true, "labs": labs })
            }
            "remove_lab" => {
                if !lab_id(&lab) {
                    return json!({ "ok": false, "error": "not a lab id" });
                }
                self.owed.retain(|(k, _)| k.0 != lab);
                let keys: Vec<Key> = self.atts.keys().filter(|k| k.0 == lab).cloned().collect();
                for k in keys {
                    self.stop_att(&k, true, true, "remove_lab");
                }
                let kept: Vec<String> = self.waiting.keys().filter(|n| n.starts_with(&format!("D_{}_", lab))).cloned().collect();
                for name in kept {
                    self.drop_waiting(&name);
                }
                self.save_state();
                self.w.barrier();
                self.forget_merges(&lab, None);
                let dir = std::path::Path::new(&self.root).join(&lab);
                record::save_forget(&dir);
                let _ = std::fs::remove_dir_all(&dir);
                json!({ "ok": true })
            }
            "front" => {
                let port = req["port"].as_u64().unwrap_or(0) as u16;
                let serve = self.atts.values().find(|a| a.front && a.serve.is_some() && matches!(&a.upstream, Upstream::Connect(_, p) if *p == port)).and_then(|a| a.serve);
                json!({ "ok": true, "serve": serve })
            }
            "record" => {
                // a lab's consoles recorded or not (D14); its attachments follow at once
                if !lab_id(&lab) {
                    return json!({ "ok": false, "error": "not a lab id" });
                }
                self.set_record(&lab, req["on"].as_bool().unwrap_or(true));
                json!({ "ok": true, "op": "record", "on": !self.off.contains(&lab) })
            }
            "clear" => {
                // a device's record deleted; a running console goes on (CB-26)
                let Some(k) = key else { return json!({ "ok": false, "error": "node is required" }) };
                if !name_ok(&k.0) {
                    return json!({ "ok": false, "error": "bad lab id" });
                }
                self.forget_merges(&k.0, Some(k.1));
                match self.atts.get_mut(&k) {
                    Some(a) => {
                        a.rec.clear(&self.w, now());
                        a.links = u32::from(a.dev.is_some());
                    }
                    None => {
                        self.next_id += 1;
                        Record::load(&self.root, &k.0, k.1, self.next_id).remove(&self.w, now());
                    }
                }
                json!({ "ok": true, "op": "clear" })
            }
            "attach" => {
                let Some(n) = node else { return json!({ "ok": false, "error": "node is required" }) };
                if let (Some(on), true) = (req["record"].as_bool(), lab_id(&lab)) {
                    self.set_record(&lab, on); // the server says the lab's switch with each start (CB-26)
                }
                let tag = req["tag"].as_str().map(|s| s.to_string());
                self.owed.retain(|(k, _)| k.0 != lab || k.1 != n); // a start of its own now: what was owed is over
                match self.attach(&lab, n, &req["upstream"], &req["serve"], req["boot"].as_str().unwrap_or("same"), tag, req["front"].as_bool().unwrap_or(false)) {
                    Ok(k) => {
                        // readiness (step 5c): the type's pattern, looked for in this boot. A pattern that cannot be
                        // used is said and the device is recorded without one: never refused, never "ready" by guess
                        let said = self.set_ready(&k, req["ready"].as_str());
                        let a = &self.atts[&k];
                        let mut r = json!({ "ok": true, "boot": a.rec.current(), "serve": a.serve });
                        if let Some(e) = said {
                            r["ready_error"] = json!(e);
                        }
                        r
                    }
                    Err(e) => json!({ "ok": false, "error": e }),
                }
            }
            "boot" => match key.and_then(|k| self.atts.get_mut(&k)) {
                Some(a) => {
                    // a new boot on a console that stays attached: the connection that is up now sees it from its first byte
                    let n = a.rec.new_boot(&self.w, now());
                    a.links = u32::from(a.dev.is_some());
                    a.refused = false;
                    json!({ "ok": true, "boot": n })
                }
                None => json!({ "ok": false, "error": "not attached" }),
            },
            "detach" => {
                if let Some(k) = &key {
                    self.drop_kept(k); // a kept connection of a device let go: closed now
                }
                if let Some(k) = key {
                    let owed = self.owed.len();
                    self.owed.retain(|(o, _)| *o != k);
                    if self.stop_att(&k, req["end"].as_bool().unwrap_or(true), true, "detach").is_some() || self.owed.len() != owed {
                        self.save_state();
                    }
                }
                json!({ "ok": true })
            }
            "import" => {
                let Some(k) = key else { return json!({ "ok": false, "error": "node is required" }) };
                let (mid, seq) = (req["id"].as_str().unwrap_or("").to_string(), req["seq"].as_i64().unwrap_or(0));
                if self.imported.contains(&mid) {
                    return json!({ "ok": true, "done": true });
                }
                if let Some(m) = self.merging.values().find(|m| m.id == mid) {
                    self.later = Some(merged(m)); // asked again while its text is being written: the same answer
                    return Value::Null;
                }
                let buf = self.imports.entry(k.clone()).or_insert_with(|| (mid.clone(), -1, Vec::new(), 0));
                if buf.0 != mid {
                    *buf = (mid.clone(), -1, Vec::new(), 0); // a newer move of the same device replaces an unfinished older one
                }
                if buf.1 < 0 && seq > 0 {
                    // the pages before it were confirmed by a recorder that is gone, so they never come again: the rest is
                    // taken and says so (waited for, it stood in the way of every later moved text of this machine)
                    eprintln!("twinax-console: {}: the first part of its earlier console text was lost in a restart of the recorder: the rest is recorded", dev_name(&k));
                    (buf.1, buf.2) = (seq - 1, record::CUT_OFF.to_vec());
                }
                if seq == buf.1 + 1 {
                    buf.2.extend_from_slice(&b64_decode(req["data"].as_str().unwrap_or("")));
                    buf.1 = seq;
                    let keep = self.boot_max as usize;
                    if buf.2.len() > keep * 2 {
                        // longer than a boot may be: its start and its newest bytes are kept, as the bound keeps them anyway
                        let cut = buf.2.len() - keep * 2;
                        buf.2.drain(keep..keep + cut);
                        buf.3 += cut as u64;
                    }
                }
                if !(req["last"].as_bool().unwrap_or(false) && seq == buf.1) {
                    return json!({ "ok": true, "done": false, "seq": buf.1 });
                }
                let (data, cut) = self.imports.remove(&k).map(|b| (b.2, b.3)).unwrap_or_default();
                if !name_ok(&k.0) {
                    return json!({ "ok": false, "error": "bad lab id" });
                }
                if data.is_empty() {
                    self.took(mid);
                    return json!({ "ok": true, "done": true });
                }
                self.serial += 1;
                let token = self.serial;
                let end = data[data.len().saturating_sub(record::RING)..].to_vec();
                let m = Merge { key: k.clone(), id: mid, page: seq, len: data.len() as u64, cut, end, gone: false, said: Default::default() };
                match self.atts.get(&k) {
                    Some(a) => a.rec.prepend(&self.w, data, m.id.clone(), token, m.said.clone()),
                    None => {
                        let mut rec = self.stored(&k);
                        if rec.current().is_none() {
                            rec.past_boot(now()); // nothing recorded here yet: the moved text is its first boot
                        }
                        rec.prepend(&self.w, data, m.id.clone(), token, m.said.clone());
                    }
                }
                self.later = Some(merged(&m)); // answered once its text is in the file, or could not be put there
                self.merging.insert(token, m);
                Value::Null
            }
            "read" | "remove" => {
                let Some(k) = key else { return json!({ "ok": false, "error": "node is required" }) };
                if !name_ok(&k.0) {
                    return json!({ "ok": false, "error": "bad lab id" });
                }
                if op == "remove" {
                    self.drop_kept(&k);
                    self.owed.retain(|(o, _)| *o != k); // (an owed one has no attachment: the list is saved below)
                    let mut rec = match self.stop_att(&k, true, true, "remove") {
                        Some(a) => {
                            self.save_state();
                            a.rec
                        }
                        None => {
                            self.save_state();
                            self.next_id += 1;
                            Record::load(&self.root, &k.0, k.1, self.next_id)
                        }
                    };
                    rec.remove(&self.w, now());
                    self.forget_merges(&k.0, Some(k.1));
                    return json!({ "ok": true });
                }
                let boot = req["boot"].as_u64();
                let offset = req["offset"].as_u64().unwrap_or(0);
                let limit = match req["limit"].as_u64() {
                    Some(0) | None => 1 << 20,
                    Some(l) => l,
                };
                // the file is read on the writer thread, after every byte queued before this request is in it: a large page or a
                // slow disk never holds up the consoles
                self.later = Some(match self.atts.get(&k) {
                    Some(a) => a.rec.read_job(boot, offset, limit),
                    None => {
                        self.next_id += 1;
                        Record::load(&self.root, &k.0, k.1, self.next_id).read_job(boot, offset, limit)
                    }
                });
                Value::Null
            }
            other => json!({ "ok": false, "error": format!("unknown op {:?}", other) }),
        }
    }

    /// The record of a device that is not attached.
    fn stored(&mut self, k: &Key) -> Record {
        self.next_id += 1;
        let mut rec = Record::load(&self.root, &k.0, k.1, self.next_id);
        rec.set_bounds(self.boot_max, self.device_max);
        rec
    }

    /// That move's text is in: a page of it that comes again is not put in front twice.
    fn took(&mut self, id: String) {
        self.imported.push(id);
        if self.imported.len() > 200 {
            self.imported.remove(0);
        }
    }

    /// The records of a lab (or of one device) are deleted: a moved text on its way there counts in no later boot, and what
    /// waits here of one (its first pages, or all of it given back by the disk) is let go and never asked for again.
    fn forget_merges(&mut self, lab: &str, node: Option<i64>) {
        let theirs = |k: &Key| k.0 == lab && node.is_none_or(|n| n == k.1);
        for m in self.merging.values_mut() {
            m.gone |= theirs(&m.key);
        }
        let waiting: Vec<Key> = self.imports.keys().filter(|k| theirs(k)).cloned().collect();
        for k in waiting {
            if let Some(b) = self.imports.remove(&k) {
                self.took(b.0);
            }
        }
    }

    /// The writer is done with a moved text: counted in its boot, or left out (it is then offered again by the mover).
    fn merge_done(&mut self, m: Merge, v: &Value) {
        if v["ok"].as_bool() != Some(true) {
            eprintln!("twinax-console: {}: {}", dev_name(&m.key), v["error"].as_str().unwrap_or("its earlier console text was not taken"));
            if m.gone {
                return self.took(m.id); // deleted: its last page, offered again, has nowhere to go
            }
            // only its last page is offered again: the rest is still here then, unless a newer move of it came meanwhile
            let back = m.said.lock().map(|mut s| std::mem::take(&mut s.back)).unwrap_or_default();
            self.imports.entry(m.key).or_insert((m.id, m.page, back, m.cut));
            return;
        }
        if v["before"].as_bool() == Some(true) {
            return self.took(m.id); // in the file already (taken just before a restart): nothing more is counted
        }
        let (n, len, dropped) = (v["boot"].as_u64().unwrap_or(0), m.len + m.cut, v["dropped"].as_u64().unwrap_or(0) + m.cut);
        match self.atts.get_mut(&m.key) {
            _ if m.gone => {}
            Some(a) => a.rec.prepended(n, len, dropped, &m.end),
            None => self.stored(&m.key).prepended(n, len, dropped, &m.end),
        }
        self.took(m.id);
    }

    fn ctl_readable(&mut self, fd: RawFd) {
        let mut chunk = [0u8; 65536];
        let mut lines: Vec<Vec<u8>> = Vec::new();
        let Some(c) = self.ctl_conns.get_mut(&fd) else { return };
        let (cid, pid) = (c.id, c.pid);
        loop {
            match c.s.read(&mut chunk) {
                Ok(0) => {
                    c.eof = true;
                    break;
                }
                Ok(n) => c.inbuf.extend_from_slice(&chunk[..n]),
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => return self.ctl_close(fd),
            }
        }
        while let Some(p) = c.inbuf.iter().position(|b| *b == b'\n') {
            lines.push(c.inbuf.drain(..=p).collect());
        }
        if c.inbuf.len() > (8 << 20) {
            return self.ctl_close(fd); // not a request of ours
        }
        for line in lines {
            self.asker = Some(pid);
            let req = serde_json::from_slice::<Value>(&line);
            let slot = if let Some(req) = req.as_ref().ok().filter(|r| self.must_wait(r, cid)) {
                self.serial += 1;
                self.jobs.insert(self.serial, (fd, cid));
                self.held.push_back((self.serial, pid, req.clone()));
                (self.serial, None)
            } else {
                let res = match &req {
                    Ok(req) => self.handle(req),
                    Err(e) => json!({ "ok": false, "error": e.to_string() }),
                };
                if self.held.is_empty() {
                    record::waited();
                }
                match self.later.take() {
                    Some(job) => {
                        self.serial += 1;
                        let token = self.serial;
                        self.jobs.insert(token, (fd, cid));
                        self.w.job(token, job);
                        (token, None)
                    }
                    None => {
                        let mut text = serde_json::to_vec(&res).unwrap_or_default();
                        text.push(b'\n');
                        (0, Some(text))
                    }
                }
            };
            if let Some(c) = self.ctl_conns.get_mut(&fd) {
                c.slots.push_back(slot);
            }
        }
        self.ctl_flush(fd);
    }

    /// The answers that are ready, in the order asked, as far as the peer reads them now; the rest waits for EPOLLOUT.
    fn ctl_flush(&mut self, fd: RawFd) {
        let Some(c) = self.ctl_conns.get_mut(&fd) else { return };
        while let Some((_, Some(_))) = c.slots.front() {
            if let Some((_, Some(text))) = c.slots.pop_front() {
                c.out.extend_from_slice(&text);
            }
        }
        while !c.out.is_empty() {
            match c.s.write(&c.out) {
                Ok(0) => return self.ctl_close(fd),
                Ok(n) => {
                    c.out.drain(..n);
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => return self.ctl_close(fd),
            }
        }
        if c.out.len() > CTL_OUT_MAX {
            return self.ctl_close(fd); // a control client that never reads is let go: it holds nothing up
        }
        if c.eof && c.out.is_empty() && c.slots.is_empty() {
            return self.ctl_close(fd);
        }
        let ev = (if c.eof { 0 } else { libc::EPOLLIN }) | if c.out.is_empty() { 0 } else { libc::EPOLLOUT };
        self.ep_ctl(libc::EPOLL_CTL_MOD, fd, ev as u32);
    }

    fn ctl_close(&mut self, fd: RawFd) {
        self.unwatch(fd);
        self.ctl_conns.remove(&fd);
    }

    /// Is nothing being flushed that this request would wait for? The ones that open, close or delete a record wait for the
    /// writer thread; the others never do. (After a yes it is handled at once, then `record::waited`.)
    fn disk_free(&self, req: &Value) -> bool {
        let lab = || std::path::Path::new(&self.root).join(req["lab"].as_str().unwrap_or(""));
        match req["op"].as_str().unwrap_or("") {
            "attach" | "boot" | "detach" => record::may_wait(None),
            "clear" | "remove" | "remove_lab" => record::may_wait(Some(&lab())),
            _ => true,
        }
    }

    /// A request kept for later, so that the consoles go on: the disk is not free for it, or others were kept before it and
    /// it may depend on them (one that opens, closes or deletes a record, or one of the same connection).
    fn must_wait(&self, req: &Value, cid: u64) -> bool {
        let same = self.held.iter().any(|h| self.jobs.get(&h.0).is_some_and(|j| j.1 == cid));
        let turns = matches!(req["op"].as_str().unwrap_or(""), "attach" | "boot" | "detach" | "clear" | "remove" | "remove_lab");
        same || (turns && !self.held.is_empty()) || !self.disk_free(req)
    }

    /// The requests that were kept, in their order, as far as the disk is free for them (`all`: the recorder ends, each is
    /// done now).
    fn run_held(&mut self, all: bool) {
        while let Some((token, pid, req)) = self.held.pop_front() {
            if !all && !self.disk_free(&req) {
                return self.held.push_front((token, pid, req)); // the writer or the saver says when to look again
            }
            // its caller gave up (conrecd.call: 5 s) and started the device without a recorder: the console port is the
            // device's now, and an attach done late took it (Duet A-403)
            let gone = self.jobs.get(&token).is_none_or(|(fd, cid)| self.ctl_conns.get(fd).is_none_or(|c| c.id != *cid || c.eof));
            if gone && req["op"] == "attach" {
                eprintln!("twinax-console: {} {}: attach not done, nobody waits for it any more", req["lab"], req["node"]);
                self.answer(token, &json!({ "ok": false, "error": "nobody waits for this any more" }));
                continue;
            }
            self.asker = Some(pid);
            let res = self.handle(&req);
            match self.later.take() {
                Some(job) => self.w.job(token, job),
                None => self.answer(token, &res),
            }
        }
        record::waited();
    }

    /// The answer to the request that waits under `token`.
    fn answer(&mut self, token: u64, v: &Value) {
        let Some((fd, cid)) = self.jobs.remove(&token) else { return };
        if let Some(c) = self.ctl_conns.get_mut(&fd).filter(|c| c.id == cid) {
            let mut text = serde_json::to_vec(v).unwrap_or_default();
            text.push(b'\n');
            if let Some(slot) = c.slots.iter_mut().find(|s| s.0 == token) {
                slot.1 = Some(text);
            }
            self.ctl_flush(fd);
        }
    }

    /// What the writer thread finished: a moved text is counted in its boot, a control request answered.
    fn told(&mut self, done: Vec<(u64, Value)>) {
        for (token, v) in done {
            match self.merging.remove(&token) {
                Some(m) => self.merge_done(m, &v),
                None => self.answer(token, &v),
            }
        }
    }

    /// The writer thread has news: answers to control requests, and counts the index must say (a trim, a loss).
    fn woken(&mut self) {
        let done = self.w.answers();
        self.told(done);
        for a in self.atts.values_mut() {
            a.rec.refresh(&self.w);
        }
        if !self.held.is_empty() {
            self.run_held(false);
        }
    }

    /// accept() that never spins: at the descriptor limit (EMFILE), the spare descriptor is given up for a moment, the
    /// waiting connection is taken and closed at once (it is refused, not left to wake this loop again and again), and the
    /// spare is taken back.
    fn accept_or_shed(&mut self, listener: RawFd) -> Option<RawFd> {
        loop {
            let fd = unsafe { libc::accept4(listener, std::ptr::null_mut(), std::ptr::null_mut(), libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC) };
            if fd >= 0 {
                return Some(fd);
            }
            match std::io::Error::last_os_error().raw_os_error() {
                Some(libc::EINTR) | Some(libc::ECONNABORTED) => continue,
                Some(libc::EMFILE) | Some(libc::ENFILE) => {
                    // (the kernel says EMFILE before it looks at the queue: there may be nobody waiting at all)
                    let (shed, err) = unsafe {
                        if self.spare >= 0 {
                            libc::close(self.spare);
                        }
                        let fd = libc::accept4(listener, std::ptr::null_mut(), std::ptr::null_mut(), libc::SOCK_CLOEXEC);
                        let err = std::io::Error::last_os_error().raw_os_error();
                        if fd >= 0 {
                            libc::close(fd);
                        }
                        self.spare = libc::open(c"/dev/null".as_ptr(), libc::O_RDONLY | libc::O_CLOEXEC);
                        (fd >= 0, err)
                    };
                    if self.spare < 0 || (!shed && err != Some(libc::EAGAIN)) {
                        // not even that (another thread took the descriptor): this listener rests a moment instead of waking
                        // the loop again and again
                        self.ep_ctl(libc::EPOLL_CTL_MOD, listener, 0);
                        self.resting.push(listener);
                        self.rest_until = Some(Instant::now() + Duration::from_millis(100));
                        return None;
                    }
                    if !shed {
                        return None; // nobody was waiting
                    }
                    eprintln!("twinax-console: out of file descriptors, a connection was refused");
                }
                _ => return None,
            }
        }
    }

    // ---------------------------------------------------------------- one event
    fn event(&mut self, data: u64, events: u32) {
        let fd = data as u32 as RawFd;
        // an event for a descriptor that was closed and dealt out again earlier in this batch is not the new one's
        let Some(role) = self.roles.get(&fd).filter(|r| r.0 == (data >> 32) as u32).map(|r| r.1.clone()) else { return };
        let mut buf = [0u8; 65536];
        match role {
            Role::Wake => self.woken(),
            Role::Stop => {
                // a write without our STOP: a child we forked, signalled before it ran its program, shares the handler and the fd
                let mut n = 0u64;
                unsafe { libc::read(fd, &mut n as *mut u64 as *mut libc::c_void, 8) };
            }
            Role::KeyWake => self.wake_fire(),
            Role::PtyHandoff(key) => {
                // the runtime's one message: the master side of the terminal it made for the container (as runc and crun do
                // for whoever listens on their --console-socket). From here on that terminal is the device.
                let got = hold::recv(fd);
                let from = peer_pid(fd);
                self.unwatch(fd);
                unsafe { libc::close(fd) };
                if let Some((_, Some(pfd))) = got {
                    set_nonblocking(pfd);
                    let size = libc::winsize { ws_row: 24, ws_col: 80, ws_xpixel: 0, ws_ypixel: 0 };
                    unsafe { libc::ioctl(pfd, libc::TIOCSWINSZ, &size) };
                    self.dev_gone(&key, false, &format!("replaced by a terminal handed over by {}", who(Some(from))));
                    self.park(&fdname('D', &key), pfd);
                    if self.atts.contains_key(&key) {
                        let s = self.hold_pty(&key, pfd);
                        let Some(a) = self.atts.get_mut(&key) else { return };
                        a.dev = Some(s);
                        a.no_splice = true;
                        a.connected = true;
                        a.dev_at = Some(Instant::now());
                        self.watch(pfd, Role::Dev(key.clone()), libc::EPOLLIN);
                        self.linked(&key);
                    } else {
                        unsafe { libc::close(pfd) };
                    }
                } else {
                    eprintln!("twinax-console: {}: a connection on its console socket from {} handed over no terminal", dev_name(&key), who(Some(from)));
                }
            }
            Role::Waiting(name) => {
                eprintln!("twinax-console: {}: the held connection ended, no attach claimed it", name);
                self.drop_waiting(&name);
            }
            Role::Hold => {
                if fd == self.hold.get() {
                    self.unwatch(fd);
                    self.hold_watched = -1;
                    self.hold_lost();
                }
            }
            Role::Ctl => {
                let Some(lfd) = self.ctl.as_ref().map(|l| l.as_raw_fd()) else { return };
                while let Some(cfd) = self.accept_or_shed(lfd) {
                    let s = unsafe { UnixStream::from_raw_fd(cfd) };
                    self.serial += 1;
                    self.ctl_conns.insert(cfd, Ctl { s, id: self.serial, inbuf: Vec::new(), out: Vec::new(), slots: VecDeque::new(), eof: false, pid: peer_pid(cfd) });
                    self.watch(cfd, Role::CtlConn, libc::EPOLLIN);
                }
            }
            Role::CtlConn => {
                if events & libc::EPOLLOUT as u32 != 0 {
                    self.ctl_flush(fd);
                }
                match self.ctl_conns.get(&fd).map(|c| c.eof) {
                    Some(false) if events & (libc::EPOLLIN | libc::EPOLLHUP | libc::EPOLLERR) as u32 != 0 => self.ctl_readable(fd),
                    // gone both ways while an answer is still being made: nobody can read it (and a hang-up, reported
                    // whatever is asked for, must not wake the loop until then)
                    Some(true) if events & (libc::EPOLLHUP | libc::EPOLLERR) as u32 != 0 => self.ctl_close(fd),
                    _ => {}
                }
            }
            Role::DevListen(key) => {
                let lfd = self.atts.get(&key).and_then(|a| a.unix_listener.as_ref()).map(|l| l.as_raw_fd());
                if let Some(sfd) = lfd.and_then(|l| self.accept_or_shed(l)) {
                    if self.atts.get(&key).is_some_and(|a| a.pty) {
                        // a container runtime: what it connects with is not the console, it carries the console's terminal
                        self.watch(sfd, Role::PtyHandoff(key), libc::EPOLLIN);
                        return;
                    }
                    let s = unsafe { UnixStream::from_raw_fd(sfd) };
                    let why = format!("replaced by a new dial-in from {}", who(Some(peer_pid(sfd))));
                    self.dev_gone(&key, false, &why); // one device per socket: a second dial-in replaces a dead first
                    self.park(&fdname('D', &key), sfd);
                    if let Some(a) = self.atts.get_mut(&key) {
                        a.dev = Some(Stream::Unix(s));
                        a.connected = true;
                        a.dev_at = Some(Instant::now());
                        self.watch(sfd, Role::Dev(key.clone()), libc::EPOLLIN);
                        self.linked(&key);
                    }
                }
            }
            Role::Connecting(key) => {
                let mut err: libc::c_int = 0;
                let mut len = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
                unsafe { libc::getsockopt(fd, libc::SOL_SOCKET, libc::SO_ERROR, &mut err as *mut _ as *mut libc::c_void, &mut len) };
                self.unwatch(fd);
                if let Some(a) = self.atts.get_mut(&key) {
                    a.connecting = None;
                }
                let itself = err == 0 && self_connected(fd);
                if itself {
                    // reset, not the polite close: closed politely, its two ends (both this port) wait each other out and
                    // the port stays unusable for a minute more
                    let l = libc::linger { l_onoff: 1, l_linger: 0 };
                    unsafe { libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_LINGER, &l as *const _ as *const libc::c_void, std::mem::size_of::<libc::linger>() as libc::socklen_t) };
                }
                if err == 0 && events & (libc::EPOLLERR | libc::EPOLLHUP) as u32 == 0 && !itself {
                    self.connected(&key, fd);
                } else {
                    unsafe { libc::close(fd) };
                    self.dial_refused(&key);
                    if let Some(a) = self.atts.get_mut(&key) {
                        a.tries += 1; // a refusal that comes back through SO_ERROR waits as one at connect() does
                        let e = if err == 0 { None } else { Some(err) };
                        a.due = Some(Instant::now() + dial_wait(a.tries, e));
                        if dial_wait(0, e) == REDIAL_DENIED && !a.denied {
                            a.denied = true;
                            eprintln!("twinax-console: {}: this machine refuses the dial to its console ({}): tried again every {} s",
                                      dev_name(&key), std::io::Error::from_raw_os_error(err), REDIAL_DENIED.as_secs());
                        }
                    }
                }
            }
            Role::Dev(key) => {
                if events & libc::EPOLLOUT as u32 != 0 {
                    self.flush_dev(&key);
                }
                if events & (libc::EPOLLIN | libc::EPOLLHUP | libc::EPOLLERR) as u32 == 0 {
                    return;
                }
                self.dev_readable(&key);
            }
            Role::ExecOut(key) => {
                let r = self.atts.get_mut(&key).and_then(|a| a.child_out.as_mut()).map(|o| o.read(&mut buf));
                match r {
                    Some(Ok(0)) => self.exec_ended(&key),
                    Some(Ok(n)) => self.device_said(&key, &buf[..n]),
                    Some(Err(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted) => {}
                    Some(Err(_)) => self.exec_ended(&key),
                    None => {}
                }
            }
            Role::Serve(key) => {
                let Some(lfd) = self.atts.get(&key).and_then(|a| a.serve_listener.as_ref()).map(|l| l.as_raw_fd()) else { return };
                while let Some(cfd) = self.accept_or_shed(lfd) {
                    let s = unsafe { TcpStream::from_raw_fd(cfd) };
                    let peer = s.peer_addr().ok().map(|a| a.ip());
                    if !peer.is_some_and(|ip| peer_ok(&ip, self.allowed_peers())) {
                        // CB-12: only this machine and its server open a console of its devices
                        eprintln!("twinax-console: a console connection from {} refused (not this machine's server)", peer.map(|p| p.to_string()).unwrap_or_else(|| "?".into()));
                        continue; // dropped: closed
                    }
                    tune_client(&s);
                    self.serial += 1;
                    let name = format!("C_{}_{}_{:x}-{:x}", key.0, key.1, self.born, self.serial);
                    self.park(&name, cfd);
                    self.clients.insert(cfd, Client { key: key.clone(), name, s, iac: Vec::new(), out: IAC_HELLO.to_vec() });
                    if let Some(a) = self.atts.get_mut(&key) {
                        a.clients.push(cfd);
                    }
                    self.watch(cfd, Role::Client, libc::EPOLLIN);
                    self.flush_client(cfd);
                }
            }
            Role::Client => {
                if events & libc::EPOLLOUT as u32 != 0 {
                    self.flush_client(fd);
                }
                if events & (libc::EPOLLIN | libc::EPOLLHUP | libc::EPOLLERR) as u32 == 0 {
                    return;
                }
                let r = self.clients.get_mut(&fd).map(|c| c.s.read(&mut buf));
                match r {
                    Some(Ok(0)) => self.drop_client(fd),
                    Some(Ok(n)) => self.client_said(fd, &buf[..n]),
                    Some(Err(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted) => {}
                    Some(Err(_)) => self.drop_client(fd),
                    None => {}
                }
            }
        }
    }

    /// The keystroke wake's timer went off: every device whose key is still unanswered is asked; the timer is set again
    /// only for a wait that is still running (a next ask of TRY_AT; none: it stays off).
    fn wake_fire(&mut self) {
        self.wake_timer.went_off();
        let (now, out) = (Instant::now(), self.wake_out);
        let mut next: Option<Instant> = None;
        for a in self.atts.values_mut() {
            let Some(w) = a.wake.as_mut() else { continue };
            if w.fire(now, self.wake_tries) && a.dev.is_some() {
                w.send(out);
            }
            if let Some(d) = w.due {
                next = Some(next.map_or(d, |n| n.min(d)));
            }
        }
        if let Some(d) = next {
            self.wake_timer.arm(d);
        }
    }

    fn timers(&mut self) {
        let t = Instant::now();
        if self.hold_retry.get().is_some_and(|r| r <= t) {
            self.hold_sync();
        }
        if self.unsaved.get().is_some_and(|r| r <= t) {
            self.save_state();
        }
        if self.owed_at.is_some_and(|r| r <= t) {
            self.again();
        }
        let h = self.hold.get();
        if h != self.hold_watched {
            // a holder that dies while nothing is being parked would go unnoticed, and its successor would stay empty:
            // its hang-up is watched for, and the new one is then sent everything
            if self.hold_watched >= 0 {
                self.roles.remove(&self.hold_watched);
            }
            if h >= 0 {
                self.watch(h, Role::Hold, libc::EPOLLRDHUP);
            }
            self.hold_watched = h;
        }
        if self.rest_until.is_some_and(|r| r <= t) {
            self.rest_until = None;
            for fd in std::mem::take(&mut self.resting) {
                if self.roles.contains_key(&fd) {
                    self.ep_ctl(libc::EPOLL_CTL_MOD, fd, libc::EPOLLIN as u32);
                }
            }
        }
        self.drains(Some(t));
        let due: Vec<Key> = self.atts.iter().filter(|(_, a)| a.due.is_some_and(|d| d <= t)).map(|(k, _)| k.clone()).collect();
        for k in due {
            let (exec, paused) = match self.atts.get_mut(&k) {
                Some(a) => {
                    a.due = None;
                    (matches!(a.upstream, Upstream::Exec(_)), a.paused)
                }
                None => continue,
            };
            if paused {
                self.consume(&k); // the pipe had no room a moment ago
            } else if exec {
                self.run_exec(&k);
            } else {
                self.dial(&k);
            }
        }
    }

    /// Ask the writer for every pipe whose drain is due (`at`), or for all that wait (None: before anything reads a record).
    fn drains(&mut self, at: Option<Instant>) {
        for a in self.atts.values_mut() {
            if a.drain_at.is_some_and(|d| at.is_none_or(|t| d <= t)) {
                a.drain_at = None;
                if let Some((pr, _)) = a.pipe.filter(|p| record::pipe_len(p.0) > 0) {
                    // looked at once more later: a full disk leaves the bytes in the pipe, and a device that then waits at a
                    // prompt never asked for them again (Duet A-402)
                    a.drain_at = Some(Instant::now() + record::SAVE_AGAIN);
                    a.rec.moved(&self.w, 0, pr);
                }
            }
        }
    }

    fn off_path(&self) -> String {
        format!("{}/off-labs.json", self.root)
    }

    fn set_record(&mut self, lab: &str, on: bool) {
        let changed = if on { self.off.remove(lab) } else { self.off.insert(lab.to_string()) };
        if changed {
            self.off_changed.set(true);
            self.save_state();
        }
        for (k, a) in self.atts.iter_mut() {
            if k.0 == lab {
                a.rec.set_keep(on);
            }
        }
    }

    /// The paired server's addresses (master.json, or its .bak), read again each minute. None = not paired.
    fn allowed_peers(&mut self) -> &Option<Vec<String>> {
        if self.allowed.0.is_none_or(|t| t.elapsed() >= Duration::from_secs(60)) {
            let mut got = None;
            for f in ["master.json", "master.json.bak"] {
                let v: Option<Value> = std::fs::read(format!("{}/{}", self.agent_dir, f)).ok().and_then(|b| serde_json::from_slice(&b).ok());
                if let Some(m) = v.as_ref().and_then(|v| v["m"].as_str().map(|s| s.to_string())) {
                    let mut set = vec![m];
                    if let Some(old) = v.as_ref().and_then(|v| v["old"].as_array()) {
                        set.extend(old.iter().filter_map(|x| x.as_str().map(|s| s.to_string())));
                    }
                    got = Some(set);
                    break;
                }
            }
            // this machine IS the server (its own agent is paired to itself): served as a master's always were (round 2, item 3)
            if got.as_ref().is_some_and(|set| set.iter().any(|a| a.parse::<std::net::IpAddr>().is_ok_and(|ip| TcpListener::bind((ip, 0)).is_ok()))) {
                got = None;
            }
            self.allowed = (Some(Instant::now()), got);
        }
        &self.allowed.1
    }

    /// A device connection held for its device's next attach. Its end is watched for, so it goes with its device; not a
    /// terminal's, which reads as ended whenever no program inside holds it (pty_of).
    fn keep_waiting(&mut self, name: String, fd: RawFd) {
        if unsafe { libc::isatty(fd) } == 0 {
            self.watch(fd, Role::Waiting(name.clone()), libc::EPOLLRDHUP);
        }
        self.waiting.insert(name, fd);
    }

    fn take_waiting(&mut self, name: &str) -> Option<RawFd> {
        let fd = self.waiting.remove(name)?;
        if self.roles.contains_key(&fd) {
            self.unwatch(fd);
        }
        Some(fd)
    }

    fn drop_waiting(&mut self, name: &str) {
        if let Some(fd) = self.take_waiting(name) {
            self.unpark(name);
            unsafe { libc::close(fd) };
        }
    }

    /// Attach what is still owed from before a restart. One that fails again waits for the next try; one whose console is
    /// another device's by now is over.
    fn again(&mut self) {
        self.owed_at = None;
        if !self.held.is_empty() || !record::may_wait(None) {
            if self.held.is_empty() {
                record::waited();
            }
            self.owed_at = Some(Instant::now() + OWED); // the disk is not free: the consoles go on, this waits
            return;
        }
        self.restoring = true;
        let mut left = Vec::new();
        for (k, s) in std::mem::take(&mut self.owed) {
            let same = |a: &Att| ["connect", "listen"].iter().any(|f| !s["upstream"][f].is_null() && s["upstream"][f] == a.upstream_json[f]);
            if self.atts.values().any(same) {
                continue;
            }
            match self.attach(&k.0, k.1, &s["upstream"], &s["serve"], "same", s["tag"].as_str().map(String::from), s["front"].as_bool().unwrap_or(false)) {
                Ok(k) => {
                    self.set_ready(&k, s["ready"].as_str());
                }
                Err(_) => left.push((k, s)),
            }
        }
        record::waited();
        self.restoring = false;
        if !left.is_empty() {
            self.owed_at = Some(Instant::now() + OWED);
        }
        self.owed = left;
        self.save_state();
    }

    fn restore(&mut self) {
        let kept = self.take_state();
        let specs: Vec<Value> = kept.or_else(|| std::fs::read(&self.state).ok().and_then(|b| serde_json::from_slice(&b).ok())).unwrap_or_default();
        let listed = !specs.is_empty() || self.unsaved.get().is_some();
        self.restoring = true; // a recorder that dies half-way leaves the whole list to the next one
        let mut failed: Vec<String> = Vec::new();
        for s in specs {
            let (lab, node) = (s["lab"].as_str().unwrap_or("").to_string(), s["node"].as_i64().unwrap_or(0));
            let tag = s["tag"].as_str().map(|t| t.to_string());
            match self.attach(&lab, node, &s["upstream"], &s["serve"], "same", tag, s["front"].as_bool().unwrap_or(false)) {
                Ok(k) => {
                    self.set_ready(&k, s["ready"].as_str()); // found again in what the boot has printed so far
                }
                Err(e) => {
                    eprintln!("could not re-attach {}/{}, tried again: {}", lab, node, e);
                    failed.push(fdname('D', &(lab.clone(), node)));
                    if name_ok(&lab) && lab_id(&lab) {
                        self.owed.push(((lab, node), s)); // its port busy for a moment: never forgotten for it
                        self.owed_at = Some(Instant::now() + OWED);
                    }
                }
            }
        }
        // what nobody claimed: its device is no longer attached. A device connection whose re-attach failed stays parked
        // for its next attach (a device handed its console already connected cannot dial again: review 6 r4 item 3, r5),
        // and so does one the list does not name: a device that is let go has it taken out of the store first (REC-N4)
        let left = std::mem::take(&mut self.adopt);
        let with_dev: Vec<bool> = left.keys().map(|n| n.starts_with("T_") && left.contains_key(&n.replacen('T', "D", 1))).collect();
        for ((name, fd), with_dev) in left.into_iter().zip(with_dev) {
            if with_dev {
                self.keep_waiting(name, fd); // the other side of a terminal kept below: neither goes without the other
            } else if name.starts_with("D_") {
                if !failed.contains(&name) {
                    eprintln!("twinax-console: {}: a kept connection the list of attached consoles does not name: held for its next attach", name);
                }
                self.keep_waiting(name, fd);
            } else if name != "CTL" {
                self.unpark(&name);
                unsafe { libc::close(fd) };
            }
        }
        self.restoring = false;
        if listed {
            self.save_state();
        }
    }
}

/// The answer to the import whose text the writer thread has before this job: what it said of it.
fn merged(m: &Merge) -> record::Job {
    let (said, cut) = (m.said.clone(), m.cut);
    Box::new(move || {
        let v = said.lock().map(|s| s.answer.clone()).unwrap_or_default();
        if v["ok"].as_bool() != Some(true) {
            return json!({ "ok": false, "error": v["error"] });
        }
        if cut > 0 {
            return json!({ "ok": true, "done": true, "truncated": cut });
        }
        json!({ "ok": true, "done": true })
    })
}

/// `twinax-console exec-with <unix socket> -- <command> [args with {fd}]`: connect to the recorder's socket for a device, then
/// become the device itself with that connection already open ("{fd}" in its arguments is the descriptor's number). The
/// device is wired to its recorder before it exists (no first byte can be missed), it may print megabytes while the
/// recorder is away, and the recorder is not its parent.
fn exec_with(args: &[String]) -> ! {
    use std::os::unix::process::CommandExt;
    let sep = args.iter().position(|a| a == "--");
    let (Some(path), Some(sep)) = (args.first(), sep) else {
        eprintln!("usage: twinax-console exec-with <unix socket> [--stdio] -- <command> [args, {{fd}} = the connection]");
        std::process::exit(2);
    };
    // --stdio: the connection becomes the command's own terminal side (0, 1, 2), for a device that prints its console on
    // standard output and reads its keys from standard input (IOL): then nothing stands between the device and the recorder.
    let stdio = args[1..sep].iter().any(|a| a == "--stdio");
    let cmd = &args[sep + 1..];
    if cmd.is_empty() {
        std::process::exit(2);
    }
    let deadline = Instant::now() + Duration::from_secs(5);
    let s = loop {
        match UnixStream::connect(path) {
            Ok(s) => break s,
            Err(e) if Instant::now() >= deadline => {
                eprintln!("twinax-console: no recorder on {}: {}", path, e);
                std::process::exit(111);
            }
            Err(_) => std::thread::sleep(Duration::from_millis(20)),
        }
    };
    let fd = s.into_raw_fd();
    unsafe {
        let size: libc::c_int = 4 << 20; // what the device may print with nobody reading before it is slowed
        if libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_SNDBUFFORCE, &size as *const _ as *const libc::c_void, 4) != 0 {
            libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_SNDBUF, &size as *const _ as *const libc::c_void, 4);
        }
        libc::fcntl(fd, libc::F_SETFD, 0); // it stays open in the device
        if stdio {
            for std_fd in 0..3 {
                libc::dup2(fd, std_fd);
            }
            if fd > 2 {
                libc::close(fd);
            }
        }
    }
    let argv: Vec<String> = cmd.iter().map(|a| a.replace("{fd}", &fd.to_string())).collect();
    let err = Command::new(&argv[0]).args(&argv[1..]).exec();
    eprintln!("twinax-console: cannot run {}: {}", argv[0], err);
    std::process::exit(126);
}

fn lab_id(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() == 36 && b.iter().enumerate().all(|(i, c)| if matches!(i, 8 | 13 | 18 | 23) { *c == b'-' } else { c.is_ascii_hexdigit() })
}

fn main() {
    if std::env::args().any(|a| a == "--check") {
        // asked by the launcher before it hands the unit over: a binary that cannot run on this machine never gets this far
        println!("twinax-console {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(|s| s.as_str()) == Some("exec-with") {
        exec_with(&args[2..]);
    }
    if args.get(1).map(|s| s.as_str()) == Some("hold") {
        hold::serve(&std::env::var("TWINAX_CONSOLE_HOLD").unwrap_or_else(|_| hold::DEFAULT.into()));
    }
    let root = std::env::var("TWINAX_CONSOLE_ROOT").unwrap_or_else(|_| "/var/lib/twinax-console".into());
    unsafe { libc::umask(0o077) }; // records hold what was typed: root only (CB-26)
    private(std::path::Path::new(&root));
    let ctl_path = std::env::var("TWINAX_CONSOLE_CTL").unwrap_or_else(|_| "/run/twinax/console.sock".into());
    let env_u64 = |k: &str, d: u64| std::env::var(k).ok().and_then(|v| v.parse().ok()).unwrap_or(d);
    unsafe {
        STOP_FD.store(libc::eventfd(0, libc::EFD_NONBLOCK | libc::EFD_CLOEXEC), Ordering::SeqCst); // before the handler
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::signal(libc::SIGTERM, on_signal as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, on_signal as *const () as libc::sighandler_t);
    }
    unsafe {
        // every recorded device holds about five descriptors and every open console one more: the soft limit (often 1024)
        // would cap a host at about 200 devices, so it is raised to what the hard limit allows
        let mut lim = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut lim) == 0 && lim.rlim_cur < lim.rlim_max {
            lim.rlim_cur = lim.rlim_max;
            libc::setrlimit(libc::RLIMIT_NOFILE, &lim);
        }
    }
    let mut adopt: HashMap<String, RawFd> = HashMap::new();
    for (name, fd) in wire::listen_fds() {
        if let Some(old) = adopt.insert(name, fd) {
            unsafe { libc::close(old) }; // two under one name: only one can be told apart, the other must not stay open unseen
        }
    }
    let store = std::env::var("NOTIFY_SOCKET").map(|s| !s.is_empty()).unwrap_or(false);
    // a machine whose service manager drops a stopped unit's descriptors has a holder beside the recorder: nothing handed
    // back at start means we were stopped (not restarted), and what the holder kept is taken as if it had been handed back
    let hold_path = std::env::var("TWINAX_CONSOLE_HOLD").ok().filter(|p| !p.is_empty());
    let mut from_holder = false;
    if let (true, Some(path)) = (adopt.is_empty(), &hold_path) {
        if let Some(kept) = hold::connect(path).and_then(|s| {
            let got = hold::fetch(s);
            unsafe { libc::close(s) };
            got
        }) {
            from_holder = !kept.is_empty();
            for (name, fd) in kept {
                if let Some(old) = adopt.insert(name, fd) {
                    unsafe { libc::close(old) };
                }
            }
        }
    }
    let parked: Vec<(String, RawFd)> = adopt.iter().map(|(n, fd)| (n.clone(), *fd)).collect();
    if from_holder && store {
        for (name, fd) in &parked {
            notify(&format!("FDSTORE=1\nFDNAME={}", name), &[*fd]); // the service manager's own store was emptied by the stop
        }
        eprintln!("twinax-console: started after a stop: {} descriptors taken back from the holder, every console goes on", parked.len());
    }
    // the keystroke wake's settings: a value that cannot be read is said here, once, with what is done instead
    let (wake_delay, said) = wake::delay_from(std::env::var_os("TWINAX_CONSOLE_WAKE_US").as_deref());
    let (wake_tries, said2) = wake::tries_from(std::env::var_os("TWINAX_CONSOLE_WAKE_TRIES").as_deref());
    for line in [said, said2].into_iter().flatten() {
        eprintln!("{}", line);
    }
    let mut d = Daemon {
        ep: unsafe { libc::epoll_create1(libc::EPOLL_CLOEXEC) },
        masks: std::cell::RefCell::new(HashMap::new()),
        state: format!("{}/attached.json", root),
        root,
        w: Writer::start(),
        atts: HashMap::new(),
        roles: HashMap::new(),
        gen: 0,
        ctl: None,
        ctl_conns: HashMap::new(),
        jobs: HashMap::new(),
        held: VecDeque::new(),
        resting: Vec::new(),
        rest_until: None,
        spare: unsafe { libc::open(c"/dev/null".as_ptr(), libc::O_RDONLY | libc::O_CLOEXEC) },
        clients: HashMap::new(),
        next_id: 0,
        imports: HashMap::new(),
        later: None,
        imported: Vec::new(),
        merging: HashMap::new(),
        restoring: false,
        owed: Vec::new(),
        owed_at: None,
        unsaved: std::cell::Cell::new(None),
        off_changed: std::cell::Cell::new(false),
        kept_state: std::cell::Cell::new(-1),
        adopt,
        waiting: HashMap::new(),
        born: (wire::now() * 1e9) as u64,
        serial: 0,
        store,
        hold: std::cell::Cell::new(-1),
        hold_retry: std::cell::Cell::new(hold_path.as_ref().map(|_| Instant::now())),
        hold_watched: -1,
        hold_path,
        parked: std::cell::RefCell::new(parked),
        boot_max: env_u64("TWINAX_CONSOLE_BOOT_MAX", record::BOOT_MAX),
        device_max: env_u64("TWINAX_CONSOLE_DEVICE_MAX", record::DEVICE_MAX),
        seed: std::process::id() as u64 ^ (now() * 1e6) as u64,
        wake_delay,
        wake_tries,
        wake_timer: wake::Timer::new(),
        wake_out: wake::sender(),
        drain_delay: Duration::from_millis(env_u64("TWINAX_CONSOLE_DRAIN_MS", DRAIN_DELAY.as_millis() as u64)),
        asker: None,
        off: std::collections::HashSet::new(),
        agent_dir: std::env::var("TWINAX_AGENT_DIR").unwrap_or_else(|_| "/var/lib/twinax-agent".into()),
        allowed: (None, None),
    };
    d.off = std::fs::read(d.off_path()).ok().and_then(|b| serde_json::from_slice::<Vec<String>>(&b).ok()).unwrap_or_default().into_iter().collect();
    if d.wake_timer.fd >= 0 {
        let t = d.wake_timer.fd;
        d.watch(t, Role::KeyWake, libc::EPOLLIN);
    }
    // the control socket: kept across a restart too, so a request made meanwhile waits instead of failing
    let ctl = match d.adopt.remove("CTL") {
        Some(fd) => unsafe { UnixListener::from_raw_fd(fd) },
        None => {
            if let Some(dir) = std::path::Path::new(&ctl_path).parent() {
                let _ = std::fs::create_dir_all(dir);
            }
            let _ = std::fs::remove_file(&ctl_path);
            let l = UnixListener::bind(&ctl_path).unwrap_or_else(|e| {
                eprintln!("cannot listen on {}: {}", ctl_path, e);
                std::process::exit(1)
            });
            unsafe {
                let c = std::ffi::CString::new(ctl_path.clone()).unwrap();
                libc::chmod(c.as_ptr(), 0o600);
            }
            d.park("CTL", l.as_raw_fd());
            l
        }
    };
    set_nonblocking(ctl.as_raw_fd());
    d.watch(ctl.as_raw_fd(), Role::Ctl, libc::EPOLLIN);
    let wake = d.w.wake;
    d.watch(wake, Role::Wake, libc::EPOLLIN);
    let stop_fd = STOP_FD.load(Ordering::SeqCst);
    if stop_fd >= 0 {
        d.watch(stop_fd, Role::Stop, libc::EPOLLIN);
    }
    d.ctl = Some(ctl);
    d.restore();
    notify("READY=1", &[]);
    let mut evs = [libc::epoll_event { events: 0, u64: 0 }; 64];
    while !STOP.load(Ordering::SeqCst) {
        let wait = d.atts.values().filter_map(|a| a.due).chain(d.atts.values().filter_map(|a| a.drain_at)).chain(d.rest_until).chain(d.hold_retry.get()).chain(d.unsaved.get()).chain(d.owed_at).min().map(|t| t.saturating_duration_since(Instant::now()).as_millis() as i32 + 1).unwrap_or(-1);
        let n = unsafe { libc::epoll_wait(d.ep, evs.as_mut_ptr(), evs.len() as i32, wait) };
        for ev in evs.iter().take(n.max(0) as usize) {
            let (data, events) = (ev.u64, ev.events);
            d.event(data, events);
        }
        d.timers();
    }
    d.run_held(true);
    d.drains(None); // what waits in a pipe goes to its file first (the pipe itself stays in the fd store too)
    // the devices go on running: their boots stay open for the next recorder, and every descriptor stays in the fd store
    for a in d.atts.values_mut() {
        a.rec.checkpoint(&d.w);
    }
    // what was asked before the end is done and answered: a moved text that is in its file but was not confirmed would be
    // offered again to the next recorder, and recorded twice
    d.w.barrier();
    d.woken();
    record::save_flush(Duration::from_secs(20)); // within what the service manager gives a stop
    for (_, a) in d.atts.drain() {
        // not closed by us: the copies the service manager holds keep every connection open
        if let Some(l) = a.unix_listener {
            let _ = l.into_raw_fd();
        }
        if let Some(mut c) = a.child {
            let _ = c.kill();
        }
    }
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_dial_the_system_refuses_waits_long_and_a_closed_console_is_dialled_fast_then_idle() {
        assert_eq!(dial_wait(0, Some(libc::EACCES)), REDIAL_DENIED); // SELinux: never 50 tries a second (12-11)
        assert_eq!(dial_wait(FAST_TRIES + 5, Some(libc::EPERM)), REDIAL_DENIED);
        assert_eq!(dial_wait(3, Some(libc::ECONNREFUSED)), REDIAL_FAST); // a device still starting: found at once
        assert_eq!(dial_wait(FAST_TRIES, Some(libc::ECONNREFUSED)), REDIAL_IDLE);
        assert!(REDIAL_DENIED >= Duration::from_secs(30));
    }

    #[test]
    fn a_terminal_whose_programs_let_go_of_it_is_not_its_devices_end() {
        // as a container's systemd does at boot (cEOS, 12-11): the program on the other side closes it, opens it again later
        let m = unsafe { libc::posix_openpt(libc::O_RDWR | libc::O_NOCTTY) };
        assert!(m >= 0);
        unsafe { libc::grantpt(m); libc::unlockpt(m) };
        let name = unsafe { std::ffi::CStr::from_ptr(libc::ptsname(m)) }.to_owned();
        let s = unsafe { libc::open(name.as_ptr(), libc::O_RDWR | libc::O_NOCTTY) };
        assert!(s >= 0);
        set_nonblocking(m);
        let mut st = pty_of(m);
        assert!(matches!(st, Stream::Pty(_, Some(_))), "the other side is held");
        unsafe { libc::close(s) };                                   // nothing inside holds it now
        let mut buf = [0u8; 64];
        let e = st.read(&mut buf).unwrap_err();
        assert_eq!(e.kind(), std::io::ErrorKind::WouldBlock, "no EIO: {e}");
        let s2 = unsafe { libc::open(name.as_ptr(), libc::O_RDWR | libc::O_NOCTTY) };   // it comes back and writes
        assert_eq!(unsafe { libc::write(s2, b"ok\n".as_ptr().cast(), 3) }, 3);
        std::thread::sleep(Duration::from_millis(50));
        let n = st.read(&mut buf).unwrap();
        assert!(buf[..n].starts_with(b"ok"));
        unsafe { libc::close(s2) };
    }
}
