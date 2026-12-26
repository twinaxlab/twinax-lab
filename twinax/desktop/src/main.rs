//! twinax lab on the desktop: a window to a twinax lab server. The server's own web app is the interface, so the two are
//! always of one version. This program adds what a browser cannot do: it remembers the servers, opens telnet, VNC, RDP
//! and SPICE links in the programs of this computer and a live capture in Wireshark, and keeps console windows its own.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod server;
mod update;

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Mutex;
use tauri::menu::{MenuBuilder, SubmenuBuilder};
use tauri::webview::{DownloadEvent, NewWindowResponse, PageLoadEvent, WebviewWindow, WebviewWindowBuilder};
use tauri::{AppHandle, Manager, Url, WebviewUrl};

/// The origin of the server on screen ("http://server-1"), "" on the connect page.
struct Current(Mutex<String>);
static WINDOWS: AtomicU32 = AtomicU32::new(0);
/// Does the page on screen draw the window's buttons itself? Pages before 0.5.8 and a page that did not load do not.
static OWN: AtomicBool = AtomicBool::new(false);
static PAGES: AtomicU32 = AtomicU32::new(0);
/// The connect page's own address: WebView2 has no schemes of an app's own.
#[cfg(not(windows))]
const HOME: &str = "tauri://localhost/index.html";
#[cfg(windows)]
const HOME: &str = "http://tauri.localhost/index.html";
const HELPED: [&str; 5] = ["telnet", "vnc", "spice", "rdp", "capture"];

/// The newer release on offer, and the card the page shows for it ("" = none).
static FOUND: Mutex<Option<update::Found>> = Mutex::new(None);
static CARD: Mutex<String> = Mutex::new(String::new());
static UPDATING: AtomicBool = AtomicBool::new(false);

fn say(text: &str) {
    eprintln!("twinax lab: {text}");
    #[cfg(target_os = "linux")]
    let _ = std::process::Command::new("notify-send").args(["-a", "twinax lab", "twinax lab", text]).spawn().map(reap);
    #[cfg(windows)]
    {
        let app = std::env::current_exe().unwrap_or_default();
        let _ = quiet("powershell.exe").args(["-NoProfile", "-Command", include_str!("notify.ps1")])
            .env("TWINAX_SAY", text).env("TWINAX_DIR", app.parent().unwrap_or(&app)).spawn().map(reap);
    }
}

/// A program started by the app; on Windows without a black console window of its own.
fn quiet(program: &str) -> std::process::Command {
    #[allow(unused_mut)]
    let mut c = std::process::Command::new(program);
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut c, 0x0800_0000);       // CREATE_NO_WINDOW
    c
}

/// A child is waited for on a thread of its own: none is left as a zombie while the app runs.
fn reap(mut child: std::process::Child) {
    std::thread::spawn(move || child.wait());
}

fn run(program: &str, args: &[&str], server: &str) {
    match quiet(program).args(args).env("TWINAX_SERVER", server).spawn() {
        Ok(c) => reap(c),
        Err(e) => say(&format!("{program} did not start: {e}")),
    }
}

fn open_outside(url: &Url) {
    #[cfg(not(windows))]
    run("xdg-open", &[url.as_str()], "");
    #[cfg(windows)]
    run("rundll32.exe", &["url.dll,FileProtocolHandler", url.as_str()], "");
}

/// The system's title bar and the menu: only for a page without buttons of its own, which could not be closed otherwise.
fn bars(w: &WebviewWindow, on: bool) {
    let _ = w.set_decorations(on);
    let _ = if on { w.show_menu() } else { w.hide_menu() };
}

/// The page's large button shows which of the two it does now.
fn tell_size(w: &WebviewWindow) {
    let large = w.is_maximized().unwrap_or(false);
    let _ = w.eval(format!("document.documentElement.toggleAttribute('data-max', {large})"));
}

/// The update card on the main window's page, whichever page that is; no text takes it away.
fn card(app: &AppHandle, text: &str, buttons: &[[&str; 2]]) {
    *CARD.lock().unwrap() = if text.is_empty() { String::new() } else { serde_json::json!({ "text": text, "buttons": buttons }).to_string() };
    if let Some(w) = app.get_webview_window("main") {
        draw_card(&w);
    }
}

fn draw_card(w: &WebviewWindow) {
    let card = CARD.lock().unwrap().clone();
    let _ = w.eval(format!("{}({})", include_str!("update.js").trim_end(), if card.is_empty() { "null" } else { &card }));
}

fn update_dir(app: &AppHandle) -> std::path::PathBuf {
    app.path().app_cache_dir().unwrap_or_else(|_| std::env::temp_dir().join("twinax-desktop")).join("update")
}

/// Looks for a newer release soon after the start and once a day; a look that fails is quiet (no Internet is no fault here).
fn watch(app: AppHandle) {
    update::tidy(&update_dir(&app));
    let mut told = String::new();
    loop {
        std::thread::sleep(std::time::Duration::from_secs(8));
        match update::look(&update_dir(&app)) {
            Ok(Some(f)) if f.version != told && !UPDATING.load(Ordering::Relaxed) => {
                told = f.version.clone();
                *FOUND.lock().unwrap() = Some(f);
                card(&app, &format!("twinax lab {told} is available."), &[["Update", "update"], ["Later", "later"]]);
            }
            Ok(_) => {}
            Err(e) => eprintln!("twinax lab: no news of updates: {e}"),
        }
        std::thread::sleep(std::time::Duration::from_secs(24 * 3600));
    }
}

/// The card's Update: fetched, checked, installed, and the app opened again in the new version.
fn update_now(app: AppHandle) {
    let Some(f) = FOUND.lock().unwrap().clone() else { return };
    if UPDATING.swap(true, Ordering::Relaxed) {
        return;                                                     // two clicks: one update
    }
    card(&app, &format!("Getting twinax lab {}. The app opens again by itself.", f.version), &[]);
    match update::get(&update_dir(&app), &f).and_then(|file| update::install(&file)) {
        Ok(()) => app.exit(0),
        Err(e) => {
            card(&app, &format!("twinax lab {} was not installed: {e}", f.version), &[["Try again", "update"], ["Later", "later"]]);
            UPDATING.store(false, Ordering::Relaxed);
        }
    }
}

/// What the main window's page asks of its window (app/src/lib/desktop.js): twinax-window:<what>.
fn asked(app: &AppHandle, what: &str) {
    let Some(w) = app.get_webview_window("main") else { return };
    let _ = match what {
        "own" => {
            OWN.store(true, Ordering::Relaxed);          // (on the main thread, like the look that would bring the bars back)
            bars(&w, false);
            tell_size(&w);
            Ok(())
        }
        "min" => w.minimize(),
        "max" if w.is_maximized().unwrap_or(false) => w.unmaximize(),
        "max" => w.maximize(),
        "drag" => w.start_dragging(),
        "close" => w.close(),
        "servers" => {
            home(app);
            Ok(())
        }
        "update" => {
            let app = app.clone();
            std::thread::spawn(move || update_now(app));
            Ok(())
        }
        "later" => {
            card(app, "", &[]);
            Ok(())
        }
        _ => Ok(()),
    };
}

/// May this window go to `url`? The server on screen and the app's own page, yes; a device link opens in this computer's
/// program, any other web address in the browser.
fn follow(app: &AppHandle, url: &Url) -> bool {
    let here = app.state::<Current>().0.lock().unwrap().clone();
    match url.scheme() {
        "tauri" | "about" | "blob" | "data" => true,
        s if HELPED.contains(&s) => {
            let host = here.split_once("://").map(|x| x.1).unwrap_or("");
            #[cfg(not(windows))]
            run(&server::helper(), &[url.as_str()], host);
            #[cfg(windows)]
            run("powershell.exe", &["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", &server::helper(), url.as_str()], host);
            false
        }
        "http" | "https" => {
            let at = server::origin(url);
            let ours = at == here || HOME.strip_suffix("/index.html") == Some(&at);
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
        // __TWINAX_WINDOW__: this window has no bar of the system, the page draws the buttons (not a console's own window)
        .initialization_script(format!("window.__TWINAX_DESKTOP__=\"{}\"{}", env!("CARGO_PKG_VERSION"), if main { ";window.__TWINAX_WINDOW__=1" } else { "" }))
        .on_navigation(move |u| {
            if u.scheme() == "twinax-window" {
                if main {
                    // after this answer: a window is not changed from inside its page's own question
                    let (app, what) = (nav.clone(), u.path().to_string());
                    std::thread::spawn(move || app.clone().run_on_main_thread(move || asked(&app, &what)));
                }
                return false;
            }
            follow(&nav, u)
        })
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
        b = b.decorations(false).on_page_load(|w, p| {
            // looked at from its start: a page that stops half-way never finishes, and has no buttons either
            if matches!(p.event(), PageLoadEvent::Started) {
                OWN.store(false, Ordering::Relaxed);
                PAGES.fetch_add(1, Ordering::Relaxed);
            } else if !CARD.lock().unwrap().is_empty() {
                draw_card(&w);
            }
            let page = PAGES.load(Ordering::Relaxed);
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs(3));
                let _ = w.clone().run_on_main_thread(move || {
                    if !OWN.load(Ordering::Relaxed) && page == PAGES.load(Ordering::Relaxed) {
                        bars(&w, true);
                    }
                });
            });
        });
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
        None => {
            // its size when it is not maximized: never past the edge of a small screen (Windows does not hold it back)
            let screen = app.primary_monitor().ok().flatten().map(|m| m.size().to_logical::<f64>(m.scale_factor()));
            let (w, h) = screen.map_or((1440.0, 900.0), |s| (f64::min(1440.0, s.width * 0.9), f64::min(900.0, s.height * 0.85)));
            b.inner_size(w, h).min_inner_size(f64::min(900.0, w), f64::min(600.0, h)).center().maximized(true)
        }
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
        let _ = w.navigate(HOME.parse().unwrap());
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
            w.hide_menu()?;
            // the page's own process ended: its buttons are gone with it, the menu's Reload brings them back
            #[cfg(target_os = "linux")]
            {
                use webkit2gtk::WebViewExt;
                let win = w.clone();
                w.with_webview(move |v| {
                    v.inner().connect_web_process_terminated(move |_, _| {
                        OWN.store(false, Ordering::Relaxed);
                        bars(&win, true);
                    });
                })?;
            }
            #[cfg(windows)]
            {
                use webview2_com::{Microsoft::Web::WebView2::Win32::*, ProcessFailedEventHandler};
                let win = w.clone();
                w.with_webview(move |v| unsafe {
                    let ended = ProcessFailedEventHandler::create(Box::new(move |_, e| {
                        let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED;
                        if let Some(e) = e {
                            e.ProcessFailedKind(&mut kind)?;
                        }
                        // (its helpers, the graphics one for example, come back by themselves)
                        if kind == COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED || kind == COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED {
                            OWN.store(false, Ordering::Relaxed);
                            bars(&win, true);
                        }
                        Ok(())
                    }));
                    if let Ok(page) = v.controller().CoreWebView2() {
                        let _ = page.add_ProcessFailed(&ended, &mut 0);
                    }
                })?;
            }
            let news = h.clone();
            std::thread::spawn(move || watch(news));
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
            if w.label() == "main" && matches!(e, tauri::WindowEvent::Resized(_)) {
                if let Some(w) = w.app_handle().get_webview_window("main") {
                    tell_size(&w);
                }
            }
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
