//! twinax lab on the desktop: a window to a twinax lab server. The server's own web app is the interface, so the two are
//! always of one version. This program adds what a browser cannot do: it remembers the servers, opens telnet, VNC, RDP
//! and SPICE links in the programs of this computer and a live capture in Wireshark, and keeps console windows its own.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod server;

use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::Mutex;
use tauri::menu::{MenuBuilder, SubmenuBuilder};
use tauri::webview::{DownloadEvent, NewWindowResponse, WebviewWindow, WebviewWindowBuilder};
use tauri::{AppHandle, Manager, Url, WebviewUrl};

/// The origin of the server on screen ("http://server-1"), "" on the connect page.
struct Current(Mutex<String>);
static WINDOWS: AtomicU32 = AtomicU32::new(0);
const HELPED: [&str; 5] = ["telnet", "vnc", "spice", "rdp", "capture"];

fn say(text: &str) {
    eprintln!("twinax lab: {text}");
    #[cfg(target_os = "linux")]
    let _ = std::process::Command::new("notify-send").args(["-a", "twinax lab", "twinax lab", text]).spawn().map(reap);
}

/// A child is waited for on a thread of its own: none is left as a zombie while the app runs.
fn reap(mut child: std::process::Child) {
    std::thread::spawn(move || child.wait());
}

fn run(program: &str, args: &[&str], server: &str) {
    match std::process::Command::new(program).args(args).env("TWINAX_SERVER", server).spawn() {
        Ok(c) => reap(c),
        Err(e) => say(&format!("{program} did not start: {e}")),
    }
}

fn open_outside(url: &Url) {
    run("xdg-open", &[url.as_str()], "");
}

/// May this window go to `url`? The server on screen and the app's own page, yes; a device link opens in this computer's
/// program, any other web address in the browser.
fn follow(app: &AppHandle, url: &Url) -> bool {
    let here = app.state::<Current>().0.lock().unwrap().clone();
    match url.scheme() {
        "tauri" | "about" | "blob" | "data" => true,
        s if HELPED.contains(&s) => {
            let host = here.split_once("://").map(|x| x.1).unwrap_or("");
            run(&server::helper(), &[url.as_str()], host);
            false
        }
        "http" | "https" => {
            let ours = server::origin(url) == here;
            if !ours {
                open_outside(url);
            }
            ours
        }
        _ => false,
    }
}

fn free_name(dir: &std::path::Path, name: &str) -> std::path::PathBuf {
    let (stem, ext) = match name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() => (s.to_string(), format!(".{e}")),
        _ => (name.to_string(), String::new()),
    };
    let mut p = dir.join(name);
    let mut n = 1;
    while p.exists() {
        p = dir.join(format!("{stem} ({n}){ext}"));
        n += 1;
    }
    p
}

/// A window with the app's rules; `opened` = made for a window.open of a page (its features tie it to that page).
fn window(app: &AppHandle, opened: Option<tauri::webview::NewWindowFeatures>) -> tauri::Result<WebviewWindow> {
    let (label, url) = match opened {
        None => ("main".to_string(), WebviewUrl::App("index.html".into())),
        Some(_) => (format!("w{}", WINDOWS.fetch_add(1, Ordering::Relaxed)), WebviewUrl::External("about:blank".parse().unwrap())),
    };
    let main = opened.is_none();
    let (nav, new) = (app.clone(), app.clone());
    let mut b = WebviewWindowBuilder::new(app, label, url)
        .title("twinax lab")
        .disable_drag_drop_handler()                    // the page has its own: devices and files dropped on it
        .initialization_script(concat!("window.__TWINAX_DESKTOP__=\"", env!("CARGO_PKG_VERSION"), "\""))
        .on_navigation(move |u| follow(&nav, u))
        .on_new_window(move |u, features| {
            if !follow(&new, &u) {
                return NewWindowResponse::Deny;
            }
            match window(&new, Some(features)) {
                Ok(window) => NewWindowResponse::Create { window },
                Err(e) => {
                    say(&format!("The window did not open: {e}"));
                    NewWindowResponse::Deny
                }
            }
        })
        .on_document_title_changed(|w, t| {
            let _ = w.set_title(if t.is_empty() { "twinax lab" } else { &t });
        });
    // the windows share one download list: one handler, or each window would tell of every download
    if main {
        b = b.on_download(|w, e| {
            match e {
                DownloadEvent::Requested { url, destination } => {
                    let name = destination.file_name().map(|n| n.to_string_lossy().into_owned())
                        .or_else(|| url.path_segments().and_then(|mut s| s.next_back()).map(str::to_string))
                        .filter(|n| !n.is_empty()).unwrap_or_else(|| "download".into());
                    let dir = w.path().download_dir().or_else(|_| w.path().home_dir());
                    if let Ok(dir) = dir {
                        let _ = std::fs::create_dir_all(&dir);
                        *destination = free_name(&dir, &name);
                    }
                }
                DownloadEvent::Finished { path, success, .. } => match (success, path) {
                    (true, Some(p)) => say(&format!("Saved {}", p.display())),
                    (true, None) => say("The download is saved."),
                    (false, _) => say("The download failed."),
                },
                _ => {}
            }
            true
        });
    }
    b = match opened {
        Some(f) => b.window_features(f),
        None => b.inner_size(1440.0, 900.0).min_inner_size(900.0, 600.0).maximized(true),
    };
    b.build()
}

fn go(app: &AppHandle, origin: &str) -> Result<(), String> {
    let url: Url = origin.parse().map_err(|_| "This is not an address.".to_string())?;
    *app.state::<Current>().0.lock().unwrap() = origin.to_string();
    server::remember(app, origin);
    app.get_webview_window("main").ok_or("no window")?.navigate(url).map_err(|e| e.to_string())
}

#[tauri::command]
fn servers(app: AppHandle) -> Vec<String> {
    server::saved(&app)
}

#[tauri::command]
fn forget(app: AppHandle, origin: String) {
    server::forget(&app, &origin)
}

/// The page's Connect: the address made whole, asked whether twinax answers there, then shown.
#[tauri::command]
async fn connect(app: AppHandle, address: String) -> Result<(), String> {
    let origin = server::clean(&address)?;
    server::answers(&origin, 5)?;
    go(&app, &origin)
}

fn home(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        // the console windows are the old server's
        for (label, other) in app.webview_windows() {
            if label != "main" {
                let _ = other.close();
            }
        }
        app.state::<Current>().0.lock().unwrap().clear();
        let _ = w.navigate("tauri://localhost/index.html".parse().unwrap());
        let _ = w.set_focus();
    }
}

fn main() {
    // WebKitGTK's faster drawing path gives an empty window on NVIDIA's own driver
    #[cfg(target_os = "linux")]
    if std::path::Path::new("/proc/driver/nvidia/version").exists() && std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    tauri::Builder::default()
        .manage(Current(Mutex::new(String::new())))
        .invoke_handler(tauri::generate_handler![servers, connect, forget])
        .setup(|app| {
            let h = app.handle().clone();
            let w = window(&h, None)?;
            let m = SubmenuBuilder::new(app, "Server").text("home", "Change server").text("reload", "Reload").separator().text("quit", "Quit").build()?;
            w.set_menu(MenuBuilder::new(app).item(&m).build()?)?;
            // the server of last time, else the one on this computer (all in one): opened by itself when it answers
            std::thread::spawn(move || {
                let first = server::saved(&h).into_iter().next().unwrap_or_else(|| "http://localhost".into());
                if server::answers(&first, 2).is_ok() && h.state::<Current>().0.lock().unwrap().is_empty() {
                    let _ = go(&h, &first);
                }
            });
            Ok(())
        })
        .on_menu_event(|app, e| match e.id().as_ref() {
            "home" => home(app),
            "reload" => {
                if let Some(w) = app.get_webview_window("main") {
                    let _ = w.reload();
                }
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_window_event(|w, e| {
            if w.label() == "main" && matches!(e, tauri::WindowEvent::Destroyed) {
                w.app_handle().exit(0);                 // the main window closed: its console windows go with it
            }
        })
        .run(tauri::generate_context!())
        .expect("twinax lab did not start");
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_download_never_replaces_a_file() {
        let d = std::env::temp_dir().join(format!("twinax-desktop-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        for want in ["a.tar.gz", "a.tar (1).gz", "a.tar (2).gz"] {
            let p = super::free_name(&d, "a.tar.gz");
            assert_eq!(p.file_name().unwrap(), want);
            std::fs::write(p, "").unwrap();
        }
        std::fs::remove_dir_all(&d).unwrap();
    }
}
