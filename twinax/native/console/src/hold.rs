//! The holder: a second place for the recorder's parked descriptors, for machines whose service manager cannot keep a
//! unit's descriptor store across a stop of that unit (systemd before 254 has no FileDescriptorStorePreserve=).
//!
//! `twinax-console hold` runs in a unit of its own (twinax-console-hold). Every descriptor the recorder parks with the
//! service manager it also hands to the holder, under the same name; a recorder that starts with nothing handed back
//! (it was stopped, not restarted) asks the holder and goes on exactly as after a restart: every device connection,
//! listener, pipe and open console is still there. The holder parks what it holds in its own unit's store, so its own
//! restart or crash loses nothing either; and while the recorder runs it re-sends everything to a holder that is new.
//!
//! One seqpacket socket, one message each way per request, at most one descriptor per message:
//!     P <name> + descriptor   keep it (a second one under the same name is kept beside the first, as the manager does)
//!     R <name>                let go of every descriptor of that name
//!     C                       let go of everything (the recorder then sends all it has)
//!     G                       -> "F <name>" + descriptor for each, then "E <count>"
use std::os::fd::RawFd;

use crate::wire::{listen_fds, notify};

pub const DEFAULT: &str = "/run/twinax/hold.sock";

fn addr(path: &str) -> (libc::sockaddr_un, libc::socklen_t) {
    let mut a: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    a.sun_family = libc::AF_UNIX as libc::sa_family_t;
    let b = path.as_bytes();
    let n = b.len().min(a.sun_path.len() - 1);
    for (i, c) in b[..n].iter().enumerate() {
        a.sun_path[i] = *c as libc::c_char;
    }
    (a, (std::mem::size_of::<libc::sa_family_t>() + n + 1) as libc::socklen_t)
}

fn timeouts(s: RawFd, ms: i64) {
    let tv = libc::timeval { tv_sec: ms / 1000, tv_usec: (ms % 1000) * 1000 };
    for opt in [libc::SO_SNDTIMEO, libc::SO_RCVTIMEO] {
        unsafe { libc::setsockopt(s, libc::SOL_SOCKET, opt, &tv as *const _ as *const libc::c_void, std::mem::size_of::<libc::timeval>() as libc::socklen_t) };
    }
}

/// One message, with a descriptor when there is one. false = the peer is gone or does not take it in time.
pub fn send(s: RawFd, msg: &[u8], fd: Option<RawFd>) -> bool {
    unsafe {
        let mut iov = libc::iovec { iov_base: msg.as_ptr() as *mut libc::c_void, iov_len: msg.len() };
        let mut hdr: libc::msghdr = std::mem::zeroed();
        hdr.msg_iov = &mut iov;
        hdr.msg_iovlen = 1;
        let space = libc::CMSG_SPACE(std::mem::size_of::<RawFd>() as u32) as usize;
        let mut control = vec![0u8; space];
        if let Some(fd) = fd {
            hdr.msg_control = control.as_mut_ptr() as *mut libc::c_void;
            hdr.msg_controllen = space as _;
            let c = libc::CMSG_FIRSTHDR(&hdr);
            (*c).cmsg_level = libc::SOL_SOCKET;
            (*c).cmsg_type = libc::SCM_RIGHTS;
            (*c).cmsg_len = libc::CMSG_LEN(std::mem::size_of::<RawFd>() as u32) as _;
            std::ptr::copy_nonoverlapping(&fd, libc::CMSG_DATA(c) as *mut RawFd, 1);
        }
        loop {
            let r = libc::sendmsg(s, &hdr, libc::MSG_NOSIGNAL);
            if r >= 0 {
                return true;
            }
            if std::io::Error::last_os_error().raw_os_error() != Some(libc::EINTR) {
                return false;
            }
        }
    }
}

/// One message and the descriptor that came with it. None = the peer is gone (or said nothing in time).
pub fn recv(s: RawFd) -> Option<(Vec<u8>, Option<RawFd>)> {
    unsafe {
        let mut buf = vec![0u8; 512];
        let mut iov = libc::iovec { iov_base: buf.as_mut_ptr() as *mut libc::c_void, iov_len: buf.len() };
        let mut hdr: libc::msghdr = std::mem::zeroed();
        hdr.msg_iov = &mut iov;
        hdr.msg_iovlen = 1;
        let space = libc::CMSG_SPACE((4 * std::mem::size_of::<RawFd>()) as u32) as usize;
        let mut control = vec![0u8; space];
        hdr.msg_control = control.as_mut_ptr() as *mut libc::c_void;
        hdr.msg_controllen = space as _;
        let r = loop {
            let r = libc::recvmsg(s, &mut hdr, libc::MSG_CMSG_CLOEXEC);
            if r >= 0 || std::io::Error::last_os_error().raw_os_error() != Some(libc::EINTR) {
                break r;
            }
        };
        if r <= 0 {
            return None;
        }
        buf.truncate(r as usize);
        let mut got: Option<RawFd> = None;
        let mut c = libc::CMSG_FIRSTHDR(&hdr);
        while !c.is_null() {
            if (*c).cmsg_level == libc::SOL_SOCKET && (*c).cmsg_type == libc::SCM_RIGHTS {
                let n = ((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / std::mem::size_of::<RawFd>();
                for i in 0..n {
                    let fd = *(libc::CMSG_DATA(c) as *const RawFd).add(i);
                    if got.is_none() {
                        got = Some(fd);
                    } else {
                        libc::close(fd); // one per message is all we ever send: more is not ours to keep open
                    }
                }
            }
            c = libc::CMSG_NXTHDR(&hdr, c);
        }
        Some((buf, got))
    }
}

/// The recorder's side: a connection to the holder, or None when there is none to reach.
pub fn connect(path: &str) -> Option<RawFd> {
    unsafe {
        let s = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        if s < 0 {
            return None;
        }
        let (a, len) = addr(path);
        if libc::connect(s, &a as *const _ as *const libc::sockaddr, len) != 0 {
            libc::close(s);
            return None;
        }
        timeouts(s, 500); // a holder that does not answer never holds the consoles up for longer than this
        Some(s)
    }
}

/// Everything the holder keeps: [(name, descriptor)]. None = it did not answer whole.
pub fn fetch(s: RawFd) -> Option<Vec<(String, RawFd)>> {
    if !send(s, b"G", None) {
        return None;
    }
    let mut out: Vec<(String, RawFd)> = Vec::new();
    loop {
        let Some((msg, fd)) = recv(s) else {
            for (_, fd) in out {
                unsafe { libc::close(fd) };
            }
            return None;
        };
        match (msg.first(), fd) {
            (Some(b'F'), Some(fd)) => out.push((String::from_utf8_lossy(&msg[2.min(msg.len())..]).into_owned(), fd)),
            (Some(b'E'), _) => return Some(out),
            (_, Some(fd)) => unsafe {
                libc::close(fd);
            },
            _ => {}
        }
    }
}

fn gone(name: &str) {
    notify(&format!("FDSTOREREMOVE=1\nFDNAME={}", name), &[]);
}

/// `twinax-console hold`: keep what the recorder hands over, give it back when asked. Never returns.
pub fn serve(path: &str) -> ! {
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        let mut lim = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut lim) == 0 && lim.rlim_cur < lim.rlim_max {
            lim.rlim_cur = lim.rlim_max;
            libc::setrlimit(libc::RLIMIT_NOFILE, &lim);
        }
    }
    let mut kept: Vec<(String, RawFd)> = listen_fds(); // what this unit's own store held across our restart
    let listener = unsafe {
        let l = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        if let Some(dir) = std::path::Path::new(path).parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let _ = std::fs::remove_file(path);
        let (a, len) = addr(path);
        let old = libc::umask(0o177); // ours alone from the first instant
        let r = libc::bind(l, &a as *const _ as *const libc::sockaddr, len);
        libc::umask(old);
        if l < 0 || r != 0 || libc::listen(l, 8) != 0 {
            eprintln!("twinax-console hold: cannot listen on {}: {}", path, std::io::Error::last_os_error());
            std::process::exit(1);
        }
        l
    };
    notify("READY=1", &[]);
    let mut peers: Vec<RawFd> = Vec::new();
    loop {
        let mut fds: Vec<libc::pollfd> = vec![libc::pollfd { fd: listener, events: libc::POLLIN, revents: 0 }];
        fds.extend(peers.iter().map(|p| libc::pollfd { fd: *p, events: libc::POLLIN, revents: 0 }));
        if unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, -1) } < 0 {
            continue;
        }
        if fds[0].revents & libc::POLLIN != 0 {
            let p = unsafe { libc::accept4(listener, std::ptr::null_mut(), std::ptr::null_mut(), libc::SOCK_CLOEXEC) };
            if p >= 0 {
                timeouts(p, 2000);
                peers.push(p);
            }
        }
        for f in &fds[1..] {
            if f.revents == 0 {
                continue;
            }
            let p = f.fd;
            let Some((msg, fd)) = recv(p) else {
                unsafe { libc::close(p) };
                peers.retain(|x| *x != p);
                continue;
            };
            let name = String::from_utf8_lossy(&msg[2.min(msg.len())..]).into_owned();
            match (msg.first(), fd) {
                (Some(b'P'), Some(fd)) => {
                    notify(&format!("FDSTORE=1\nFDNAME={}", name), &[fd]);
                    kept.push((name, fd));
                }
                (Some(b'R'), _) => {
                    for (_, fd) in kept.iter().filter(|(n, _)| *n == name) {
                        unsafe { libc::close(*fd) };
                    }
                    kept.retain(|(n, _)| *n != name);
                    gone(&name);
                }
                (Some(b'C'), _) => {
                    for (n, fd) in kept.drain(..) {
                        unsafe { libc::close(fd) };
                        gone(&n);
                    }
                }
                (Some(b'G'), _) => {
                    let whole = kept.iter().all(|(n, fd)| send(p, format!("F {}", n).as_bytes(), Some(*fd))) && send(p, format!("E {}", kept.len()).as_bytes(), None);
                    if !whole {
                        unsafe { libc::close(p) };
                        peers.retain(|x| *x != p);
                    }
                }
                (_, Some(fd)) => unsafe {
                    libc::close(fd);
                },
                _ => {}
            }
        }
    }
}
