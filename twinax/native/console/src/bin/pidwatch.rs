//! pidwatch: the native candidate of the crash watcher's hot path (engine spec, section 16). Process ids come in on stdin,
//! one per line; when one of them ends, its id and the moment (CLOCK_MONOTONIC, ns) go out on stdout. One thread, epoll on
//! pidfds: the same mechanism as scopes.py, without the interpreter between the kernel's wake-up and the notice.
//! A pid that cannot be watched for another reason than having ended (no descriptor left, no permission) is said as
//! "<pid> error <errno>": never as an end that did not happen.
use std::collections::HashMap;
use std::io::Write;
use std::os::fd::RawFd;

#[allow(clippy::unnecessary_cast)] // timespec's fields are not i64 on every target
fn now_ns() -> u128 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as u128 * 1_000_000_000 + ts.tv_nsec as u128
}

fn main() {
    let ep = unsafe { libc::epoll_create1(libc::EPOLL_CLOEXEC) };
    let mut ev = libc::epoll_event { events: libc::EPOLLIN as u32, u64: 0 };
    unsafe { libc::epoll_ctl(ep, libc::EPOLL_CTL_ADD, 0, &mut ev) };
    let mut pids: HashMap<RawFd, i32> = HashMap::new();
    let mut out = std::io::stdout();
    let mut evs = [libc::epoll_event { events: 0, u64: 0 }; 64];
    let mut inbuf: Vec<u8> = Vec::new();
    loop {
        let n = unsafe { libc::epoll_wait(ep, evs.as_mut_ptr(), 64, -1) };
        for e in evs.iter().take(n.max(0) as usize) {
            let fd = e.u64 as RawFd;
            if fd == 0 {
                // one read takes what is there; every whole line in it is a pid (several may come in one write)
                let mut chunk = [0u8; 4096];
                let r = unsafe { libc::read(0, chunk.as_mut_ptr() as *mut libc::c_void, chunk.len()) };
                if r == 0 || (r < 0 && std::io::Error::last_os_error().raw_os_error() != Some(libc::EINTR)) {
                    return;
                }
                inbuf.extend_from_slice(&chunk[..r.max(0) as usize]);
                while let Some(p) = inbuf.iter().position(|b| *b == b'\n') {
                    let line: Vec<u8> = inbuf.drain(..=p).collect();
                    let Some(pid) = std::str::from_utf8(&line).ok().and_then(|l| l.trim().parse::<i32>().ok()) else { continue };
                    let pfd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) } as RawFd;
                    if pfd < 0 {
                        let err = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                        let _ = if err == libc::ESRCH { writeln!(out, "{} {}", pid, now_ns()) } else { writeln!(out, "{} error {}", pid, err) };
                        let _ = out.flush();
                        continue;
                    }
                    let mut ev = libc::epoll_event { events: libc::EPOLLIN as u32, u64: pfd as u64 };
                    unsafe { libc::epoll_ctl(ep, libc::EPOLL_CTL_ADD, pfd, &mut ev) };
                    pids.insert(pfd, pid);
                }
                if inbuf.len() > 4096 {
                    inbuf.clear(); // no line is that long
                }
            } else if let Some(pid) = pids.remove(&fd) {
                let t = now_ns();
                unsafe { libc::close(fd) };
                let _ = writeln!(out, "{} {}", pid, t);
                let _ = out.flush();
            }
        }
    }
}
