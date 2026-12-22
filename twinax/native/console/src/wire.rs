//! Small pieces shared by the recorder: base64, UTC time text, telnet option stripping, the systemd notify socket.
use std::os::fd::RawFd;

const B64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

pub fn b64_encode(data: &[u8]) -> String {
    let mut out = Vec::with_capacity(data.len().div_ceil(3) * 4);
    for c in data.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        out.push(B64[(n >> 18) as usize & 63]);
        out.push(B64[(n >> 12) as usize & 63]);
        out.push(if c.len() > 1 { B64[(n >> 6) as usize & 63] } else { b'=' });
        out.push(if c.len() > 2 { B64[n as usize & 63] } else { b'=' });
    }
    String::from_utf8(out).unwrap()
}

pub fn b64_decode(text: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len() / 4 * 3);
    let (mut acc, mut bits) = (0u32, 0u32);
    for b in text.bytes() {
        let v = match b {
            b'A'..=b'Z' => b - b'A',
            b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52,
            b'+' | b'-' => 62,
            b'/' | b'_' => 63,
            _ => continue, // padding and white space
        };
        acc = acc << 6 | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
            acc &= (1 << bits) - 1;
        }
    }
    out
}

/// Seconds since the epoch, as the Python recorder writes them.
pub fn now() -> f64 {
    let d = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    d.as_secs() as f64 + d.subsec_nanos() as f64 / 1e9
}

/// "2026-11-24T19:15:03.123456Z" for a moment given as seconds since the epoch (what `docker logs --since` takes).
pub fn utc_text(t: f64) -> String {
    let secs = t.floor() as i64;
    let micros = ((t - t.floor()) * 1e6) as i64;
    let (days, rem) = (secs.div_euclid(86400), secs.rem_euclid(86400));
    // civil date from days since 1970-01-01 (Howard Hinnant's algorithm)
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let doe = z.rem_euclid(146097);
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (d, m) = (doy - (153 * mp + 2) / 5 + 1, if mp < 10 { mp + 3 } else { mp - 9 });
    let y = yoe + era * 400 + if m <= 2 { 1 } else { 0 };
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:06}Z", y, m, d, rem / 3600, rem % 3600 / 60, rem % 60, micros)
}

/// Longest subnegotiation body taken as one (real ones are a few bytes: a window size, a terminal type). A lone IAC SB
/// with no IAC SE within this many bytes is not a subnegotiation: only its two bytes are dropped and the text after it is
/// shown. So `state` never holds more than this, and nothing is searched twice beyond it (no stray 0xff 0xfa can swallow
/// a console or cost more than linear time). The same bound is in agent/conrec.py, so both recorders read alike.
pub const SB_MAX: usize = 1024;

/// Remove telnet negotiation from a byte stream. `state` carries an unfinished sequence from one chunk to the next.
pub fn strip_iac(data: &[u8], state: &mut Vec<u8>) -> Vec<u8> {
    let mut buf = std::mem::take(state);
    buf.extend_from_slice(data);
    let mut out = Vec::with_capacity(buf.len());
    let mut i = 0;
    while i < buf.len() {
        let b = buf[i];
        if b != 255 {
            out.push(b);
            i += 1;
            continue;
        }
        if i + 1 >= buf.len() {
            break;
        }
        let c = buf[i + 1];
        if c == 255 {
            out.push(255);
            i += 2;
        } else if (251..=254).contains(&c) {
            if i + 2 >= buf.len() {
                break;
            }
            i += 3;
        } else if c == 250 {
            // subnegotiation: up to IAC SE, if that comes within SB_MAX bytes of its body
            let end = buf.len().min(i + 2 + SB_MAX + 2);
            match buf[i + 2..end].windows(2).position(|w| w == [255, 240]) {
                Some(p) => i = i + 2 + p + 2,
                None if end == i + 2 + SB_MAX + 2 => i += 2, // too long to be one: only the IAC SB goes
                None => break,
            }
        } else {
            i += 2;
        }
    }
    *state = buf[i..].to_vec();
    out
}

/// The file descriptors systemd hands back at start (its fd store and socket units): [(name, fd)].
pub fn listen_fds() -> Vec<(String, RawFd)> {
    let pid_ok = std::env::var("LISTEN_PID").ok().and_then(|p| p.parse::<u32>().ok()) == Some(std::process::id());
    let n = std::env::var("LISTEN_FDS").ok().and_then(|n| n.parse::<i32>().ok()).unwrap_or(0);
    if !pid_ok || n <= 0 {
        return Vec::new();
    }
    let names: Vec<String> = std::env::var("LISTEN_FDNAMES").unwrap_or_default().split(':').map(|s| s.to_string()).collect();
    (0..n)
        .map(|i| {
            let fd = 3 + i;
            unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) };
            (names.get(i as usize).cloned().unwrap_or_default(), fd)
        })
        .collect()
}

/// One message to the service manager, with file descriptors when it is about them (FDSTORE=1). No manager = nothing happens.
pub fn notify(msg: &str, fds: &[RawFd]) -> bool {
    let Ok(path) = std::env::var("NOTIFY_SOCKET") else { return false };
    if path.is_empty() {
        return false;
    }
    unsafe {
        let s = libc::socket(libc::AF_UNIX, libc::SOCK_DGRAM | libc::SOCK_CLOEXEC, 0);
        if s < 0 {
            return false;
        }
        let mut addr: libc::sockaddr_un = std::mem::zeroed();
        addr.sun_family = libc::AF_UNIX as libc::sa_family_t;
        let bytes = path.as_bytes();
        let n = bytes.len().min(addr.sun_path.len() - 1);
        for (i, b) in bytes[..n].iter().enumerate() {
            addr.sun_path[i] = *b as libc::c_char;
        }
        if bytes[0] == b'@' {
            addr.sun_path[0] = 0; // abstract socket
        }
        let alen = (std::mem::size_of::<libc::sa_family_t>() + n) as libc::socklen_t;
        let mut iov = libc::iovec { iov_base: msg.as_ptr() as *mut libc::c_void, iov_len: msg.len() };
        let mut hdr: libc::msghdr = std::mem::zeroed();
        hdr.msg_name = &mut addr as *mut _ as *mut libc::c_void;
        hdr.msg_namelen = alen;
        hdr.msg_iov = &mut iov;
        hdr.msg_iovlen = 1;
        let space = libc::CMSG_SPACE(std::mem::size_of_val(fds) as u32) as usize;
        let mut control = vec![0u8; space];
        if !fds.is_empty() {
            hdr.msg_control = control.as_mut_ptr() as *mut libc::c_void;
            hdr.msg_controllen = space as _;
            let c = libc::CMSG_FIRSTHDR(&hdr);
            (*c).cmsg_level = libc::SOL_SOCKET;
            (*c).cmsg_type = libc::SCM_RIGHTS;
            (*c).cmsg_len = libc::CMSG_LEN(std::mem::size_of_val(fds) as u32) as _;
            std::ptr::copy_nonoverlapping(fds.as_ptr(), libc::CMSG_DATA(c) as *mut RawFd, fds.len());
        }
        let r = libc::sendmsg(s, &hdr, libc::MSG_NOSIGNAL);
        libc::close(s);
        r >= 0
    }
}
