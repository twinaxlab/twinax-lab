//! rrelay: the Rust candidate of the omnitrix relay bench (engine spec, section 16; same job and same arguments as
//! tools/crec/crelay.c): the device dials a unix socket, clients connect to a TCP port on this machine, bytes go both
//! ways and everything the device prints is appended to a file.   rrelay <unix socket> <tcp port> <file>
use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::net::{UnixListener, UnixStream};

fn add(ep: RawFd, fd: RawFd) {
    let mut ev = libc::epoll_event { events: libc::EPOLLIN as u32, u64: fd as u64 };
    unsafe { libc::epoll_ctl(ep, libc::EPOLL_CTL_ADD, fd, &mut ev) };
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() != 4 {
        eprintln!("usage: rrelay <unix socket> <tcp port> <file>");
        std::process::exit(2);
    }
    unsafe { libc::signal(libc::SIGPIPE, libc::SIG_IGN) };
    let _ = std::fs::remove_file(&a[1]);
    let ul = UnixListener::bind(&a[1]).expect("unix socket");
    let tl = TcpListener::bind((Ipv4Addr::LOCALHOST, a[2].parse::<u16>().expect("port"))).expect("tcp port");
    let mut out = OpenOptions::new().create(true).append(true).open(&a[3]).expect("file");
    let ep = unsafe { libc::epoll_create1(0) };
    add(ep, ul.as_raw_fd());
    add(ep, tl.as_raw_fd());
    let mut dev: Option<UnixStream> = None;
    let mut clients: Vec<TcpStream> = Vec::new();
    let mut buf = [0u8; 65536];
    let mut evs = [libc::epoll_event { events: 0, u64: 0 }; 16];
    loop {
        let n = unsafe { libc::epoll_wait(ep, evs.as_mut_ptr(), 16, -1) };
        if n < 0 {
            continue;
        }
        for ev in &evs[..n as usize] {
            let fd = ev.u64 as RawFd;
            if fd == ul.as_raw_fd() {
                if let Ok((s, _)) = ul.accept() {
                    add(ep, s.as_raw_fd());
                    dev = Some(s); // a second dial-in replaces the first (its fd closes with the old value)
                }
            } else if fd == tl.as_raw_fd() {
                if let Ok((s, _)) = tl.accept() {
                    let _ = s.set_nodelay(true);
                    add(ep, s.as_raw_fd());
                    clients.push(s);
                }
            } else if dev.as_ref().map(|d| d.as_raw_fd()) == Some(fd) {
                match dev.as_mut().unwrap().read(&mut buf) {
                    Ok(r) if r > 0 => {
                        let _ = out.write_all(&buf[..r]);
                        for c in clients.iter_mut() {
                            let _ = c.write_all(&buf[..r]);
                        }
                    }
                    _ => dev = None,
                }
            } else if let Some(i) = clients.iter().position(|c| c.as_raw_fd() == fd) {
                match clients[i].read(&mut buf) {
                    Ok(r) if r > 0 => {
                        if let Some(d) = dev.as_mut() {
                            let _ = d.write_all(&buf[..r]);
                        }
                    }
                    _ => {
                        clients.swap_remove(i);
                    }
                }
            }
        }
    }
}
