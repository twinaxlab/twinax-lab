//! The app's own update, from the project's GitHub releases: this system's file of the newest release, named in the release's
//! signed list (SHA256SUMS and its Ed25519 signature, tools/l6g-release.py sums). Looked for at the start and once a day; nothing
//! is fetched or installed before the person says so. The server and its agents have their own (twinax/l6g_update.py).
use sha2::{Digest, Sha256};
use std::io::Read;
use std::path::{Path, PathBuf};

const FROM: &str = "https://github.com/twinaxlab/twinax-lab/releases/latest/download";
#[cfg(windows)]
const FILE: (&str, &str) = ("twinax-lab-setup-", ".exe");
#[cfg(not(windows))]
const FILE: (&str, &str) = ("twinax-lab-desktop-", ".run");

#[derive(Clone, Debug, PartialEq)]
pub struct Found {
    pub version: String,
    name: String,
    sum: String,
}

fn numbers(version: &str) -> Option<Vec<u32>> {
    let mut all: Vec<u32> = version.split('.').map(|n| n.parse().ok()).collect::<Option<_>>()?;
    while all.last() == Some(&0) {
        all.pop();                                      // 1.0 is 1.0.0
    }
    Some(all)
}

/// This system's file in the list, when its version is newer than `mine`.
fn newer(list: &str, mine: &str) -> Option<Found> {
    let mine = numbers(mine)?;
    list.lines().filter_map(|l| {
        let (sum, name) = l.split_once("  ")?;
        let version = name.strip_prefix(FILE.0)?.strip_suffix(FILE.1)?;
        let n = numbers(version)?;
        (n > mine && sum.len() == 64).then(|| (n, Found { version: version.into(), name: name.into(), sum: sum.into() }))
    }).max_by(|a, b| a.0.cmp(&b.0)).map(|x| x.1)
}

/// By any of the release keys ("<hex>,<hex>"): a new key can come before the old one goes.
fn signed(keys: &str, list: &[u8], signature: &[u8]) -> bool {
    keys.split(',').any(|k| signed_by(k, list, signature))
}

fn hex(s: &str) -> Option<Vec<u8>> {
    (0..s.len()).step_by(2).map(|i| s.get(i..i + 2).and_then(|b| u8::from_str_radix(b, 16).ok())).collect()
}

fn signed_by(key: &str, list: &[u8], signature: &[u8]) -> bool {
    let (Some(Ok(key)), Ok(signature)) = (hex(key).map(<[u8; 32]>::try_from), <[u8; 64]>::try_from(signature)) else { return false };
    ed25519_dalek::VerifyingKey::from_bytes(&key).is_ok_and(|k| k.verify_strict(list, &ed25519_dalek::Signature::from_bytes(&signature)).is_ok())
}

/// The system's curl (Windows has it since 2018, the Linux packages ask for it): no second TLS inside the app.
fn fetch(name: &str, to: &Path, seconds: u32) -> Result<(), String> {
    let from = std::env::var("TWINAX_UPDATES_FROM").unwrap_or_else(|_| FROM.into());      // (what it gives must be signed all the same)
    let out = crate::quiet("curl").args(["-fsSL", "--proto-redir", "=https", "--connect-timeout", "15", "--max-time", &seconds.to_string(), "-o"])
        .arg(to).arg(format!("{from}/{name}")).output().map_err(|e| format!("curl did not start: {e}"))?;
    if out.status.success() { Ok(()) } else { Err(String::from_utf8_lossy(&out.stderr).trim().to_string()) }
}

/// Is there a newer release? An unsigned or altered list is none.
pub fn look(dir: &Path) -> Result<Option<Found>, String> {
    let Some(key) = option_env!("TWINAX_RELEASE_KEY") else { return Ok(None) };           // a build without the key never updates itself
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let (list, sig) = (dir.join("SHA256SUMS"), dir.join("SHA256SUMS.sig"));
    fetch("SHA256SUMS", &list, 60)?;
    fetch("SHA256SUMS.sig", &sig, 60)?;
    let (list, sig) = (std::fs::read(list).map_err(|e| e.to_string())?, std::fs::read(sig).map_err(|e| e.to_string())?);
    if !signed(key, &list, &sig) {
        return Err("the release's list is not signed by twinax lab".into());
    }
    Ok(newer(&String::from_utf8_lossy(&list), env!("CARGO_PKG_VERSION")))
}

fn sum(file: &Path) -> std::io::Result<String> {
    let (mut f, mut h, mut buf) = (std::fs::File::open(file)?, Sha256::new(), vec![0u8; 1 << 16]);
    loop {
        match f.read(&mut buf)? {
            0 => return Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect()),
            n => h.update(&buf[..n]),
        }
    }
}

/// The new version's file, whole and the one the signed list names; anything else is deleted.
pub fn get(dir: &Path, found: &Found) -> Result<PathBuf, String> {
    let to = dir.join(&found.name);
    if !sum(&to).is_ok_and(|s| s == found.sum) {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        // under a name of its own until it is checked: another copy of the app can be fetching the same file
        let part = dir.join(format!("{}.{}", std::process::id(), found.name));
        let got = fetch(&found.name, &part, 1800).and_then(|_| match sum(&part) {
            Ok(s) if s == found.sum => std::fs::rename(&part, &to).map_err(|e| e.to_string()),
            _ => Err("the file that arrived is not the release's".into()),
        });
        if got.is_err() {
            let _ = std::fs::remove_file(&part);
        }
        got?;
    }
    Ok(to)
}

/// Files of earlier updates; one of today can be in use by another copy of the app or by the installer.
pub fn tidy(dir: &Path) {
    for f in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        let old = f.metadata().and_then(|m| m.modified()).is_ok_and(|t| t.elapsed().is_ok_and(|a| a.as_secs() > 24 * 3600));
        if old {
            let _ = std::fs::remove_file(f.path());
        }
    }
}

/// Install it. Ok = this app must end now: the new one is opened by the installer (Windows) or was started here (Linux).
pub fn install(file: &Path) -> Result<(), String> {
    #[cfg(windows)]
    return std::process::Command::new(file).args(["/S", "/UPDATE"]).spawn().map(|_| ()).map_err(|e| e.to_string());
    #[cfg(not(windows))]
    {
        let done = crate::quiet("pkexec").args(["/bin/sh".as_ref(), file.as_os_str()]).status()
            .map_err(|_| format!("Install it in a terminal: sudo sh '{}'", file.display()))?;
        match done.code() {
            Some(0) => std::process::Command::new("/usr/bin/twinax-desktop").spawn().map(|_| ()).map_err(|e| e.to_string()),
            Some(126) => Err("it was not allowed".into()),                // the password window was closed
            _ => Err(format!("the installer stopped. Install it in a terminal: sudo sh '{}'", file.display())),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_this_systems_newer_file_is_an_update() {
        let s = "a".repeat(64);
        let list = |v: &str| format!("{s}  twinax-1.release\n{s}  {}{v}{}\n{s}  twinax-lab-desktop-member-9.9.run\n{s}  twinax-lab-all-in-one-9.9.run\n", FILE.0, FILE.1);
        assert_eq!(newer(&list("0.10.0"), "0.9.1").unwrap().version, "0.10.0");
        for (theirs, mine) in [("1.0", "1.0.0"), ("0.5.8", "0.5.8"), ("0.5.7", "0.5.8"), ("0.9", "1.0.0"), ("../x", "0.1.0"), ("2.0-rc1", "1.0.0")] {
            assert_eq!(newer(&list(theirs), mine), None, "{theirs} for {mine}");
        }
    }

    #[test]
    fn a_list_counts_only_with_the_keys_signature() {
        // made by twinax/l6g_sign.py with the secret 32 x 07
        let key = "ea4a6c63e29c520abef5507b132ec5f9954776aebebe7b92421eea691446d22c";
        let sig = &hex("8a40951ad2ba6f99a74b6e53f98d4a6d388add26f7e74d72ffa75dd546d8c0fd\
                        8678fa7e328bbba44d5da4c378cb4fcdab04495bbdc80a3d5771c7ca2fef700a").unwrap()[..];
        assert!(signed(key, b"list\n", sig));
        assert!(signed(&format!("{},{key}", "00".repeat(32)), b"list\n", sig));
        assert!(!signed(key, b"list!\n", sig));
        assert!(!signed(&"00".repeat(32), b"list\n", sig) && !signed("", b"list\n", sig) && !signed(key, b"list\n", b"short"));
    }

    #[test]
    fn a_wrong_file_is_deleted_and_a_right_one_kept() {
        let d = std::env::temp_dir().join(format!("twinax-update-{}", std::process::id()));
        std::fs::create_dir_all(d.join("from")).unwrap();
        let from = d.join("from").to_string_lossy().replace('\\', "/");
        std::env::set_var("TWINAX_UPDATES_FROM", format!("file://{}{from}", if from.starts_with('/') { "" } else { "/" }));
        std::fs::write(d.join("from/f"), "new").unwrap();
        let right = Found { version: "9".into(), name: "f".into(), sum: "11507a0e2f5e69d5dfa40a62a1bd7b6ee57e6bcd85c67c9b8431b36fff21c437".into() };
        assert!(get(&d, &Found { sum: "0".repeat(64), ..right.clone() }).is_err());
        assert_eq!(std::fs::read_dir(&d).unwrap().count(), 1);                  // only from/: nothing half-fetched stays
        assert!(get(&d.join("not/there"), &right).is_ok());
        assert!(get(&d, &right).is_ok() && d.join("f").exists());
        assert!(get(&d, &Found { name: "none".into(), ..right }).is_err());
        std::fs::remove_dir_all(&d).unwrap();
    }
}
