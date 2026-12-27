//! twinax-term: the browser terminal's byte path, native (engine spec, section 16: the console front-end is a per-keystroke
//! path). twinax's service checks who may open a console, answers the WebSocket upgrade and opens the device side; then it
//! hands both ends to this process and is out of the way of every key and every byte after that.
//!
//!     twinax-term <ws fd> <device fd> [telnet] [pty] [ctl=<fd>]
//!     twinax-term --check
//!
//! ws fd      the owner's WebSocket, upgrade already answered (RFC 6455 frames from here on)
//! device fd  a connected telnet console (`telnet`: negotiation is stripped, 0xff is doubled on the way in) or the
//!            master side of a pseudo-terminal (`pty`: a text frame {"resize": [cols, rows]} sets its size)
//! ctl        a SOCK_SEQPACKET pair with the service, one JSON object per packet:
//!              in   {"add": id, "write": bool}  + the viewer's WebSocket as a passed descriptor (a shared console)
//!              in   {"drop": id}
//!              out  {"gone": id}                the viewer left or was dropped
//!            when the service goes away the viewers are let go (nobody is left to say when a share ends); the owner stays.
//!
//! One process per open terminal and one thread: a crash ends one terminal and nothing else. The owner is never held up by
//! a viewer: a viewer that does not read is dropped once 1 MiB waits for it. When the owner does not read, the device side
//! is not read either, so nothing is lost and the wait is the recorder's (it keeps its own bounded queue per client).
#[path = "../wire.rs"]
#[allow(dead_code)]
mod wire;

use std::os::fd::RawFd;

const TAIL: usize = 16 * 1024; // a viewer who joins late first sees the recent screen
const VIEWER_MAX: usize = 1 << 20;
const OWNER_HOLD: usize = 1 << 20;
const FRAME_MAX: usize = 4 << 20;
const PING_MS: i64 = 30_000;
const KEYS_MAX: usize = 64 << 10; // typed bytes waiting for a device that reads slowly: above this the owner is not read (never cut)

struct Ws {
    fd: RawFd,
    id: String, // "" = the owner
    write: bool,
    inbuf: Vec<u8>,
    out: Vec<u8>,
    frag: u8, // opcode of a message still arriving in pieces
    msg: Vec<u8>,
    dead: bool,
}

impl Ws {
    fn new(fd: RawFd, id: &str, write: bool) -> Ws {
        set_nonblock(fd);
        Ws { fd, id: id.to_string(), write, inbuf: Vec::new(), out: Vec::new(), frag: 0, msg: Vec::new(), dead: false }
    }

    /// Queue one frame and push as much as the socket takes now.
    fn send(&mut self, opcode: u8, data: &[u8]) {
        if self.dead {
            return;
        }
        let n = data.len();
        let mut head = [0u8; 10];
        head[0] = 0x80 | opcode;
        let hl = if n < 126 {
            head[1] = n as u8;
            2
        } else if n < 65536 {
            head[1] = 126;
            head[2..4].copy_from_slice(&(n as u16).to_be_bytes());
            4
        } else {
            head[1] = 127;
            head[2..10].copy_from_slice(&(n as u64).to_be_bytes());
            10
        };
        if self.out.is_empty() {
            // the common case: nothing waits, one writev puts the frame on the wire with no copy
            let iov = [
                libc::iovec { iov_base: head.as_ptr() as *mut libc::c_void, iov_len: hl },
                libc::iovec { iov_base: data.as_ptr() as *mut libc::c_void, iov_len: n },
            ];
            let w = unsafe { libc::writev(self.fd, iov.as_ptr(), 2) };
            if w < 0 {
                if !again() {
                    self.dead = true;
                    return;
                }
                self.out.extend_from_slice(&head[..hl]);
                self.out.extend_from_slice(data);
            } else if (w as usize) < hl + n {
                let w = w as usize;
                if w < hl {
                    self.out.extend_from_slice(&head[w..hl]);
                    self.out.extend_from_slice(data);
                } else {
                    self.out.extend_from_slice(&data[w - hl..]);
                }
            }
        } else {
            self.out.extend_from_slice(&head[..hl]);
            self.out.extend_from_slice(data);
        }
    }

    fn flush(&mut self) {
        while !self.out.is_empty() && !self.dead {
            let w = unsafe { libc::write(self.fd, self.out.as_ptr() as *const libc::c_void, self.out.len()) };
            if w < 0 {
                if !again() {
                    self.dead = true;
                }
                return;
            }
            self.out.drain(..w as usize);
        }
    }

    /// Read what is there; returns the complete messages as (opcode, payload). Sets `dead` at end of stream or on a bad frame.
    fn read(&mut self) -> Vec<(u8, Vec<u8>)> {
        let mut got = Vec::new();
        let mut buf = [0u8; 65536];
        loop {
            let n = unsafe { libc::read(self.fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len()) };
            if n > 0 {
                self.inbuf.extend_from_slice(&buf[..n as usize]);
                if (n as usize) < buf.len() {
                    break;
                }
            } else {
                if n == 0 || !again() {
                    self.dead = true;
                }
                break;
            }
        }
        let mut at = 0;
        loop {
            let b = &self.inbuf[at..];
            if b.len() < 2 {
                break;
            }
            let (fin, op, masked) = (b[0] & 0x80 != 0, b[0] & 0x0f, b[1] & 0x80 != 0);
            let (mut n, mut off) = ((b[1] & 0x7f) as usize, 2usize);
            if !masked || (op >= 8 && (n > 125 || !fin)) {
                // RFC 6455 5.1 and 5.5: a client's frames are masked; a control frame is whole and at most 125 bytes
                self.dead = true;
                break;
            }
            if n == 126 {
                if b.len() < 4 {
                    break;
                }
                n = u16::from_be_bytes([b[2], b[3]]) as usize;
                off = 4;
            } else if n == 127 {
                if b.len() < 10 {
                    break;
                }
                let mut x = [0u8; 8];
                x.copy_from_slice(&b[2..10]);
                n = u64::from_be_bytes(x).min(usize::MAX as u64) as usize;
                off = 10;
            }
            if n > FRAME_MAX {
                self.dead = true;
                break;
            }
            let need = off + if masked { 4 } else { 0 } + n;
            if b.len() < need {
                break;
            }
            let mut data = b[need - n..need].to_vec();
            if masked {
                let mask = [b[off], b[off + 1], b[off + 2], b[off + 3]];
                for (i, x) in data.iter_mut().enumerate() {
                    *x ^= mask[i & 3];
                }
            }
            at += need;
            if op >= 8 {
                got.push((op, data)); // control frames are never split and may sit between the pieces of a message
            } else {
                if op != 0 {
                    self.frag = op;
                    self.msg.clear();
                }
                if self.msg.len() + data.len() > FRAME_MAX {
                    self.dead = true;
                    break;
                }
                if fin && self.msg.is_empty() {
                    got.push((self.frag, data));
                } else {
                    self.msg.extend_from_slice(&data);
                    if fin {
                        got.push((self.frag, std::mem::take(&mut self.msg)));
                    }
                }
            }
        }
        self.inbuf.drain(..at);
        got
    }
}

fn again() -> bool {
    let e = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
    e == libc::EAGAIN || e == libc::EWOULDBLOCK || e == libc::EINTR
}

fn set_nonblock(fd: RawFd) {
    unsafe {
        let fl = libc::fcntl(fd, libc::F_GETFL);
        libc::fcntl(fd, libc::F_SETFL, fl | libc::O_NONBLOCK);
    }
}

#[allow(clippy::unnecessary_cast)] // timespec's fields are not i64 on every target
fn now_ms() -> i64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as i64 * 1000 + ts.tv_nsec as i64 / 1_000_000
}

/// One packet from the service and the descriptor that came with it, if any. None at end of stream.
fn ctl_recv(fd: RawFd) -> Option<(Vec<u8>, RawFd)> {
    let mut buf = [0u8; 4096];
    let mut cbuf = [0u8; 64];
    let mut iov = libc::iovec { iov_base: buf.as_mut_ptr() as *mut libc::c_void, iov_len: buf.len() };
    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf.as_mut_ptr() as *mut libc::c_void;
    msg.msg_controllen = cbuf.len() as _;
    let n = unsafe { libc::recvmsg(fd, &mut msg, libc::MSG_CMSG_CLOEXEC) };
    if n < 0 && again() {
        return Some((Vec::new(), -1));
    }
    if n <= 0 {
        return None;
    }
    let mut passed = -1;
    unsafe {
        let mut c = libc::CMSG_FIRSTHDR(&msg);
        while !c.is_null() {
            if (*c).cmsg_level == libc::SOL_SOCKET && (*c).cmsg_type == libc::SCM_RIGHTS {
                let count = ((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / std::mem::size_of::<RawFd>();
                let p = libc::CMSG_DATA(c) as *const RawFd;
                for i in 0..count {
                    let f = std::ptr::read_unaligned(p.add(i));
                    if passed < 0 {
                        passed = f;
                    } else {
                        libc::close(f);
                    }
                }
            }
            c = libc::CMSG_NXTHDR(&msg, c);
        }
    }
    Some((buf[..n as usize].to_vec(), passed))
}

fn ctl_say(fd: RawFd, text: &str) {
    if fd >= 0 {
        unsafe { libc::send(fd, text.as_ptr() as *const libc::c_void, text.len(), libc::MSG_NOSIGNAL | libc::MSG_DONTWAIT) };
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(|a| a == "--check").unwrap_or(false) {
        println!("twinax-term {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    let num = |i: usize| args.get(i).and_then(|a| a.parse::<RawFd>().ok());
    let (Some(wfd), Some(dev)) = (num(0), num(1)) else {
        eprintln!("usage: twinax-term <ws fd> <device fd> [telnet] [pty] [ctl=<fd>]");
        std::process::exit(2);
    };
    let telnet = args.iter().any(|a| a == "telnet");
    let pty = args.iter().any(|a| a == "pty");
    let mut ctl: RawFd = args.iter().find_map(|a| a.strip_prefix("ctl=").and_then(|v| v.parse().ok())).unwrap_or(-1);
    unsafe { libc::signal(libc::SIGPIPE, libc::SIG_IGN) };
    set_nonblock(dev);
    if ctl >= 0 {
        set_nonblock(ctl);
    }
    if !pty {
        let one: libc::c_int = 1; // a key is one small packet: never wait to fill a segment
        unsafe {
            libc::setsockopt(dev, libc::IPPROTO_TCP, libc::TCP_NODELAY, &one as *const _ as *const libc::c_void, 4);
            libc::setsockopt(wfd, libc::IPPROTO_TCP, libc::TCP_NODELAY, &one as *const _ as *const libc::c_void, 4);
        }
    }
    let mut owner = Ws::new(wfd, "", true);
    let mut viewers: Vec<Ws> = Vec::new();
    let mut tail: Vec<u8> = Vec::new();
    let mut iac: Vec<u8> = Vec::new();
    let mut to_dev: Vec<u8> = Vec::new();
    let mut last = now_ms();
    let mut buf = vec![0u8; 65536];
    let mut ended = false;
    let mut left = false; // the owner closed: nothing more is sent to it
    let mut dev_hup = false; // the device side hung up (or failed) while the owner was not reading
    while !ended {
        let hold = owner.out.len() > OWNER_HOLD; // the owner does not read: leave the device's bytes where they are
        let mut fds: Vec<libc::pollfd> = Vec::with_capacity(3 + viewers.len());
        // typed bytes are never thrown away: while more than KEYS_MAX wait for the device, the owner is not read, so a large
        // paste waits in the browser's connection and goes on when the device has taken what waits
        let keys_held = to_dev.len() > KEYS_MAX;
        fds.push(libc::pollfd { fd: owner.fd, events: (if keys_held { 0 } else { libc::POLLIN }) | if owner.out.is_empty() { 0 } else { libc::POLLOUT }, revents: 0 });
        fds.push(libc::pollfd {
            // a hang-up is reported whatever is asked for: while holding, the device is not polled at all (else poll returns
            // at once, again and again); its last bytes and its end are read once the owner reads again
            fd: if hold && dev_hup { -1 } else { dev },
            events: (if hold { 0 } else { libc::POLLIN }) | if to_dev.is_empty() { 0 } else { libc::POLLOUT },
            revents: 0,
        });
        fds.push(libc::pollfd { fd: ctl, events: libc::POLLIN, revents: 0 }); // a negative fd is skipped by poll
        for v in &viewers {
            fds.push(libc::pollfd { fd: v.fd, events: libc::POLLIN | if v.out.is_empty() { 0 } else { libc::POLLOUT }, revents: 0 });
        }
        let wait = (last + PING_MS - now_ms()).clamp(0, PING_MS) as libc::c_int;
        let n = unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, wait) };
        if n < 0 {
            if again() {
                continue;
            }
            break;
        }
        if n == 0 {
            owner.send(9, b""); // keeps proxies from closing an idle console
            for v in viewers.iter_mut() {
                v.send(9, b"");
            }
            last = now_ms();
        } else {
            last = now_ms();
        }
        let mut keys: Vec<u8> = Vec::new();
        // the device side first: its bytes are what every screen waits for
        if hold && fds[1].revents & (libc::POLLHUP | libc::POLLERR) != 0 {
            dev_hup = true;
        }
        if fds[1].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 && !hold {
            let r = unsafe { libc::read(dev, buf.as_mut_ptr() as *mut libc::c_void, buf.len()) };
            if r > 0 {
                let data = if telnet { wire::strip_iac(&buf[..r as usize], &mut iac) } else { buf[..r as usize].to_vec() };
                if !data.is_empty() {
                    owner.send(2, &data);
                    for v in viewers.iter_mut() {
                        v.send(2, &data);
                    }
                    tail.extend_from_slice(&data);
                    if tail.len() > TAIL {
                        let cut = tail.len() - TAIL;
                        tail.drain(..cut);
                    }
                }
            } else if r == 0 || !again() {
                ended = true; // the device closed its console (it stopped), or a pty's program ended
            }
        }
        if fds[0].revents != 0 {
            if fds[0].revents & libc::POLLOUT != 0 {
                owner.flush();
            }
            if fds[0].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 && (!keys_held || fds[0].revents & libc::POLLIN == 0) {
                for (op, data) in owner.read() {
                    match op {
                        8 => {
                            ended = true;
                            left = true;
                        }
                        9 => owner.send(10, &data),
                        1 if pty => resize(dev, &data),
                        2 => keys.extend_from_slice(&data),
                        _ => {}
                    }
                }
            }
            if owner.dead {
                ended = true;
            }
        }
        for (i, v) in viewers.iter_mut().enumerate() {
            let re = fds[3 + i].revents;
            if re & libc::POLLOUT != 0 {
                v.flush();
            }
            if re & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 {
                for (op, data) in v.read() {
                    match op {
                        8 => v.dead = true,
                        9 => v.send(10, &data),
                        2 if v.write => keys.extend_from_slice(&data), // a read-only viewer's keys stop here, whatever its browser sends
                        _ => {}
                    }
                }
            }
            if v.out.len() > VIEWER_MAX {
                v.dead = true;
            }
        }
        if !keys.is_empty() {
            if telnet {
                for b in keys {
                    to_dev.push(b);
                    if b == 255 {
                        to_dev.push(255);
                    }
                }
            } else {
                to_dev.extend_from_slice(&keys);
            }
        }
        if !to_dev.is_empty() {
            let w = unsafe { libc::write(dev, to_dev.as_ptr() as *const libc::c_void, to_dev.len()) };
            if w > 0 {
                to_dev.drain(..w as usize);
            } else if w < 0 && !again() {
                ended = true;
            }
        }
        if fds[2].revents != 0 && ctl >= 0 {
            loop {
                match ctl_recv(ctl) {
                    None => {
                        // the service is gone: nobody can end a share any more, so the shares end here; the owner goes on
                        for v in viewers.iter_mut() {
                            v.dead = true;
                        }
                        unsafe { libc::close(ctl) };
                        ctl = -1;
                        break;
                    }
                    Some((data, passed)) => {
                        if data.is_empty() {
                            break;
                        }
                        let m: serde_json::Value = serde_json::from_slice(&data).unwrap_or(serde_json::Value::Null);
                        if let Some(id) = m.get("add").and_then(|v| v.as_str()) {
                            if passed >= 0 {
                                let mut v = Ws::new(passed, id, m.get("write").and_then(|w| w.as_bool()).unwrap_or(false));
                                if !tail.is_empty() {
                                    v.send(2, &tail);
                                }
                                viewers.push(v);
                            }
                        } else {
                            if passed >= 0 {
                                unsafe { libc::close(passed) };
                            }
                            if let Some(id) = m.get("drop").and_then(|v| v.as_str()) {
                                for v in viewers.iter_mut().filter(|v| v.id == id) {
                                    v.dead = true;
                                }
                            }
                        }
                    }
                }
            }
        }
        viewers.retain_mut(|v| {
            if v.dead {
                bye(v);
                ctl_say(ctl, &serde_json::json!({"gone": v.id}).to_string());
            }
            !v.dead
        });
    }
    unsafe { libc::close(dev) };
    if !left {
        finish(&mut owner);
    }
    for v in viewers.iter_mut() {
        bye(v);
        ctl_say(ctl, &serde_json::json!({"gone": v.id}).to_string());
    }
    bye(&mut owner);
}

/// The device's side ended: what its last output still waits for goes out before the goodbye, over a slow link too (Duet
/// A-404). Given up when the browser takes nothing for 5 s, or after a minute.
fn finish(w: &mut Ws) {
    let (end, mut moved) = (now_ms() + 60_000, now_ms());
    while !w.out.is_empty() && !w.dead && now_ms() < end && now_ms() - moved < 5_000 {
        let mut p = libc::pollfd { fd: w.fd, events: libc::POLLIN | libc::POLLOUT, revents: 0 };
        if unsafe { libc::poll(&mut p, 1, 500) } < 0 && !again() {
            return;
        }
        if p.revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 && w.read().iter().any(|(op, _)| *op == 8) {
            return; // the browser closed it; keys typed now have no device to go to
        }
        let before = w.out.len();
        w.flush();
        if w.out.len() < before {
            moved = now_ms();
        }
    }
}

/// A close frame if the socket still takes it, then our copy of the socket goes.
fn bye(w: &mut Ws) {
    let frame = [0x88u8, 0];
    if w.out.is_empty() {
        unsafe { libc::send(w.fd, frame.as_ptr() as *const libc::c_void, 2, libc::MSG_NOSIGNAL | libc::MSG_DONTWAIT) };
    }
    unsafe { libc::shutdown(w.fd, libc::SHUT_RDWR) };
    unsafe { libc::close(w.fd) };
}

/// {"resize": [cols, rows]}: the kernel tells the terminal's foreground program itself (SIGWINCH) when the size changes.
fn resize(fd: RawFd, data: &[u8]) {
    let m: serde_json::Value = serde_json::from_slice(data).unwrap_or(serde_json::Value::Null);
    let dim = |i: usize| m.get("resize").and_then(|r| r.get(i)).and_then(|v| v.as_u64()).filter(|v| (1..=1000).contains(v));
    if let (Some(cols), Some(rows)) = (dim(0), dim(1)) {
        let ws = libc::winsize { ws_row: rows as u16, ws_col: cols as u16, ws_xpixel: 0, ws_ypixel: 0 };
        unsafe { libc::ioctl(fd, libc::TIOCSWINSZ, &ws) };
    }
}
