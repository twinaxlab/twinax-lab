//! The servers this computer knows: the address typed, whether twinax answers there, the list kept.
use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, Url};

const KEPT: usize = 12;

/// The program that opens a telnet, VNC, SPICE, RDP or capture link (generated from the server's own helper pack).
pub fn helper() -> String {
    #[cfg(not(windows))]
    let own = "/usr/lib/twinax-desktop/open-link".to_string();
    #[cfg(windows)]                     // beside the program, wherever it was installed
    let own = std::env::current_exe().unwrap_or_default().with_file_name("open-link.ps1").to_string_lossy().into_owned();
    std::env::var("TWINAX_DESKTOP_HELPER").unwrap_or(own)
}

/// scheme://host[:port], the port only when it is not the scheme's own.
pub fn origin(url: &Url) -> String {
    url.origin().ascii_serialization()
}

/// What was typed ("server-1", "10.0.0.5:8080", a pasted page address) -> the server's origin.
pub fn clean(typed: &str) -> Result<String, String> {
    let t = typed.trim();
    let full = if t.contains("://") { t.to_string() } else { format!("http://{t}") };
    let url: Url = full.parse().map_err(|_| "This is not an address.".to_string())?;
    if t.is_empty() || !matches!(url.scheme(), "http" | "https") || url.host_str().unwrap_or("").is_empty() {
        return Err("Type the server's name or address, for example 192.168.1.20.".into());
    }
    Ok(origin(&url))
}

/// Does twinax answer at `origin`? Of an https one only that the machine answers: the window checks its certificate itself.
pub fn answers(origin: &str, seconds: u64) -> Result<(), String> {
    let url: Url = origin.parse().map_err(|_| "This is not an address.".to_string())?;
    let host = url.host_str().unwrap_or("").to_string();
    let port = url.port_or_known_default().unwrap_or(80);
    let bare = host.trim_start_matches('[').trim_end_matches(']').to_string();
    let end = Instant::now() + Duration::from_secs(seconds);
    let addrs: Vec<_> = (bare.as_str(), port).to_socket_addrs().map_err(|_| format!("No machine named {host} is known on this network."))?.collect();
    let mut stream = None;
    for a in &addrs {
        let left = end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break;
        }
        if let Ok(s) = TcpStream::connect_timeout(a, left) {
            stream = Some(s);
            break;
        }
    }
    let mut s = stream.ok_or_else(|| format!("{host} does not answer on port {port}."))?;
    if url.scheme() == "https" {
        return if own_certificate(origin, end.saturating_duration_since(Instant::now())) {
            Err(format!("The certificate of {host} is one this computer does not trust. Use http://{host}, or give the server a certificate this computer trusts."))
        } else { Ok(()) };
    }
    let _ = s.set_read_timeout(Some(Duration::from_secs(1)));
    let _ = s.set_write_timeout(Some(Duration::from_secs(1)));
    let _ = s.write_all(format!("GET /api/twinax/status HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n").as_bytes());
    let (mut got, mut buf) = (Vec::new(), [0u8; 4096]);
    while Instant::now() < end && got.len() < 65536 && !is_twinax(&got) {
        match s.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => got.extend_from_slice(&buf[..n]),
            Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
            Err(_) => break,
        }
    }
    if is_twinax(&got) { Ok(()) } else { Err(format!("{host} answers, but it is not a twinax lab server.")) }
}

/// On Linux the window shows an error page for a certificate this computer does not trust, with no way on (curl's exit 60 is that).
fn own_certificate(origin: &str, left: Duration) -> bool {
    cfg!(target_os = "linux")
        && std::process::Command::new("curl").args(["-s", "-o", "/dev/null", "--max-time", &left.as_secs().max(1).to_string(), origin])
            .status().is_ok_and(|s| s.code() == Some(60))
}

/// Its API's answer to somebody not signed in, or its status.
fn is_twinax(answer: &[u8]) -> bool {
    let t = String::from_utf8_lossy(answer);
    t.starts_with("HTTP/1.") && t.split_once("\r\n\r\n").is_some_and(|(_, b)| b.contains("\"status\"") && (b.contains("not signed in") || b.contains("\"data\"")))
}

fn file(app: &AppHandle) -> Option<std::path::PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join("servers.json"))
}

/// The servers used, the last one first.
pub fn saved(app: &AppHandle) -> Vec<String> {
    let text = file(app).and_then(|f| std::fs::read_to_string(f).ok()).unwrap_or_default();
    let all: Vec<String> = serde_json::from_str(&text).unwrap_or_default();
    all.into_iter().filter(|s| clean(s).as_deref() == Ok(s)).collect()
}

fn write(app: &AppHandle, all: &[String]) {
    let Some(f) = file(app) else { return };
    let _ = f.parent().map(std::fs::create_dir_all);
    let part = f.with_extension("part");
    if std::fs::write(&part, serde_json::to_string_pretty(all).unwrap_or_default()).is_ok() {
        let _ = std::fs::rename(part, f);              // the whole list or the one before
    }
}

pub fn remember(app: &AppHandle, origin: &str) {
    let mut all = saved(app);
    all.retain(|s| s != origin);
    all.insert(0, origin.to_string());
    all.truncate(KEPT);
    write(app, &all);
}

pub fn forget(app: &AppHandle, origin: &str) {
    let mut all = saved(app);
    all.retain(|s| s != origin);
    write(app, &all);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_typed_becomes_the_servers_origin() {
        for (typed, want) in [("lab-server", "http://lab-server"), (" 10.0.0.5:8080 ", "http://10.0.0.5:8080"), ("http://lab/lab/x?y=1#z", "http://lab"),
                              ("https://lab.example/", "https://lab.example"), ("http://lab:80/", "http://lab"), ("[fd00::1]:81", "http://[fd00::1]:81")] {
            assert_eq!(clean(typed).as_deref(), Ok(want), "{typed}");
        }
        for typed in ["", "  ", "file:///etc/passwd", "javascript://x", "http://", "a b"] {
            assert!(clean(typed).is_err(), "{typed:?}");
        }
    }

    fn serve(answer: &'static str) -> String {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let at = format!("http://{}", l.local_addr().unwrap());
        std::thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            let _ = s.read(&mut [0u8; 2048]);
            let _ = s.write_all(answer.as_bytes());
            std::thread::sleep(Duration::from_millis(300));
        });
        at
    }

    #[test]
    fn only_twinax_is_a_server() {
        assert_eq!(answers(&serve("HTTP/1.1 401 x\r\n\r\n{\"status\": \"fail\", \"message\": \"not signed in\"}"), 3), Ok(()));
        let other = answers(&serve("HTTP/1.1 200 OK\r\n\r\n<html>a router</html>"), 3).unwrap_err();
        assert!(other.contains("not a twinax lab server"), "{other}");
        let free = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
        assert!(answers(&format!("http://127.0.0.1:{free}"), 2).unwrap_err().contains("does not answer"));
        assert!(answers(&format!("https://127.0.0.1:{free}"), 2).unwrap_err().contains("does not answer"));
        let t = Instant::now();                                   // one that takes the call and never speaks
        let mute = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        assert!(answers(&format!("http://{}", mute.local_addr().unwrap()), 2).is_err());
        assert!(t.elapsed() < Duration::from_secs(5));
    }
}
