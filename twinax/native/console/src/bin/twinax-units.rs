//! twinax-units: the supervisor loop's look at what runs, natively (engine spec, section 16).
//!     twinax-units <slice folder> [prefix]
//! One line per device unit that has a process: "<lab8> <node> <memory bytes or -> <cpu usec or -> <start, seconds>".
//! The same reading as agent/launcher.py cgroup_units, benched against it and against `systemctl show`
//! (tools/bench-units.py, reports/engine-gate/raw-step5a/units-bench-*.txt): the Python reading is faster up to about ten
//! devices (no program to start), this one from there on (3.7 ms against 11 ms at 150 devices); the agent uses each where it wins.
use std::fs;
use std::io::Write;
use std::os::unix::fs::MetadataExt;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let dir = args.get(1).map(String::as_str).unwrap_or("/sys/fs/cgroup/system.slice");
    let prefix = args.get(2).map(String::as_str).unwrap_or("twinax-");
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("twinax-units: {dir}: {e}");
            std::process::exit(2); // "could not look" is never an empty answer
        }
    };
    let mut out = Vec::with_capacity(4096);
    for ent in rd.flatten() {
        let name = ent.file_name();
        let Some(name) = name.to_str() else { continue };
        let Some(rest) = name.strip_prefix(prefix).and_then(|r| r.strip_suffix(".service")) else { continue };
        let Some((lab, node)) = rest.split_once('-') else { continue };
        if lab.len() != 8 || !lab.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()) || node.is_empty() || !node.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let p = ent.path();
        match fs::read_to_string(p.join("cgroup.events")) {
            Ok(ev) if ev.contains("populated 1") => {}
            _ => continue,
        }
        let since = match ent.metadata() {
            Ok(m) => m.mtime(),
            Err(_) => continue,
        };
        let mem = fs::read_to_string(p.join("memory.current")).ok().map(|s| s.trim().to_string()).unwrap_or_else(|| "-".into());
        let cpu = fs::read_to_string(p.join("cpu.stat"))
            .ok()
            .and_then(|s| s.lines().find_map(|l| l.strip_prefix("usage_usec ").map(|v| v.trim().to_string())))
            .unwrap_or_else(|| "-".into());
        let _ = writeln!(out, "{lab} {node} {mem} {cpu} {since}");
    }
    let _ = std::io::stdout().write_all(&out);
}
