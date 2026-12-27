//! The console record of one device (same files and index as agent/conrec.py, so either recorder reads the other's):
//! <root>/<lab>/<node>/boot-<n>.log plus index.json. Appends go through a writer thread: a slow disk never delays a key.
//!
//! The bytes of a device that is dialled or dials in never pass through this process on their way to the file: they are
//! moved inside the kernel, socket -> pipe (the main thread) -> file (the writer thread). At every instant a byte is in
//! exactly one of the three, and the service manager holds the socket and the pipe, so killing the recorder loses none.
//!
//! The writer thread alone knows how long a file really is, so it alone keeps the size bound: before bytes go in, it
//! makes room by the file's real length (never by a count the main thread made earlier), and bytes that would only be
//! dropped by the bound are never written at all. A file that cannot be written (disk full, read-only, quota) never holds
//! the device up: its bytes are let go, counted, and when writing works again a line in the file says how many are missing
//! there. The main thread is told through an eventfd when the index has news (a trim, a loss) or an answer is ready.
use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::fd::{AsRawFd, RawFd};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, Sender, SyncSender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

pub const BOOT_MAX: u64 = 4 << 20; // bytes kept per boot
pub const DEVICE_MAX: u64 = 16 << 20; // bytes kept per device, all boots together
pub const HEAD_KEEP: u64 = 1 << 20; // of a boot that outgrows BOOT_MAX: this much of its start is never dropped
pub const RING: usize = 256 << 10; // bytes of the current boot held in memory for live readers
pub const QUEUE_MAX: u64 = 8 << 20; // bytes of one device waiting for the writer in memory (what a command printed)
pub const SAVE_AGAIN: Duration = Duration::from_secs(5); // a state file that could not be written is tried again this often
pub const GAP: &[u8] = b"\r\n[... console record: middle of this boot dropped (size bound) ...]\r\n";
/// Put before a moved device's earlier text whose first pages were lost on the way (the same text as agent/conrec.py).
pub const CUT_OFF: &[u8] = b"[... console record: the first part of this boot, recorded on another machine, was lost on its way here ...]\r\n";

/// The line put where bytes could not be written (the same text as agent/conrec.py writes).
pub fn lost_mark(n: u64) -> Vec<u8> {
    format!("\r\n[... console record: {} bytes not recorded here (the record could not be written) ...]\r\n", n).into_bytes()
}

/// What the writer thread knows of an open boot and the index must say: shared with the main thread.
#[derive(Default)]
pub struct Stats {
    pub dropped: AtomicU64, // bytes dropped by the size bound
    pub lost: AtomicU64,    // bytes that could not be written
    pub changed: AtomicBool,
    queued: AtomicU64,   // bytes waiting in the writer's queue (QUEUE_MAX)
    kicked: AtomicBool,  // a "the pipe is full" request waits there already
    pub off: AtomicBool, // this lab is not recorded (audit CB-26, D14): its bytes are let go, never written
}

/// What the writer thread says of a moved text: its answer, and the text itself when it could not be put in the file.
#[derive(Default)]
pub struct Told {
    pub answer: Value,
    pub back: Vec<u8>,
}

/// Work done on the writer thread for the main thread, answered later (a control request's reply).
pub type Job = Box<dyn FnOnce() -> Value + Send>;

/// The main thread carries every console, so it never waits while a file is flushed (REC-N3, REC-N1). Before it waits for
/// the writer thread it says so (WAITED) and looks whether a flush is under way (SLOW): then the request waits its turn and
/// the consoles go on. While WAITED stands, the writer and the saver begin no flush, so a wait is as short as what is
/// queued, and a device that prints without end never keeps a request waiting for ever. Each side says its own first and
/// then looks at the other's: one of them always sees the other.
static WAITED: AtomicBool = AtomicBool::new(false);
static SLOW: AtomicU64 = AtomicU64::new(0); // flushes the writer is in, and moved texts queued for it
static NEWS: AtomicI32 = AtomicI32::new(-1); // the writer's eventfd

/// May the main thread wait for the writer now, and (a delete) for the saver to be done with the files under `dir`? false =
/// not yet: the eventfd says when to ask again. Either way no new flush begins before `waited`.
pub fn may_wait(dir: Option<&Path>) -> bool {
    WAITED.store(true, Ordering::SeqCst);
    SLOW.load(Ordering::SeqCst) == 0 && dir.is_none_or(|d| !saves().0.busy.as_ref().is_some_and(|b| b.0.starts_with(d)))
}

/// The main thread waits for nothing any more.
pub fn waited() {
    if WAITED.load(Ordering::SeqCst) {
        let (_s, c) = saves();
        WAITED.store(false, Ordering::SeqCst);
        c.notify_all();
    }
}

/// A trim is about to be flushed. false = not now: the main thread waits.
fn flush_begins() -> bool {
    SLOW.fetch_add(1, Ordering::SeqCst);
    if WAITED.load(Ordering::SeqCst) {
        SLOW.fetch_sub(1, Ordering::SeqCst);
        return false;
    }
    true
}

fn flush_ends() {
    SLOW.fetch_sub(1, Ordering::SeqCst);
    tell_waiting();
}

fn tell_waiting() {
    if WAITED.load(Ordering::SeqCst) {
        eventfd_ping(NEWS.load(Ordering::SeqCst));
    }
}

/// A file system that has nothing to sync says one of these: the file is whole all the same (as agent/durable.py).
fn synced(r: std::io::Result<()>) -> std::io::Result<()> {
    match r {
        Err(e) if matches!(e.raw_os_error(), Some(libc::EINVAL | libc::EROFS | libc::ENOTSUP | libc::EBADF)) => Ok(()),
        r => r,
    }
}

/// On a boot's file: the id of the moved text put in front of it (the same as agent/conrec.py). It goes on the new file before
/// that file takes the old one's place, so a file that has it has the text, whatever was refused or killed half-way. A copy
/// without it, or a file system that keeps none, only makes the text come twice if its "done" was lost: never go missing.
const MOVED: &[u8] = b"user.twinax.moved\0";

/// The id of the moved text in this boot file, empty = none.
fn moved_in(f: &File) -> Vec<u8> {
    let mut id = vec![0u8; 256];
    let n = unsafe { libc::fgetxattr(f.as_raw_fd(), MOVED.as_ptr().cast(), id.as_mut_ptr().cast(), id.len()) };
    id.truncate(n.max(0) as usize);
    id
}

/// The same for a new file (empty = none: one left half-made by a kill may carry an id).
fn set_moved_in(f: &File, mid: &[u8]) {
    unsafe {
        if mid.is_empty() {
            libc::fremovexattr(f.as_raw_fd(), MOVED.as_ptr().cast());
        } else {
            libc::fsetxattr(f.as_raw_fd(), MOVED.as_ptr().cast(), mid.as_ptr().cast(), mid.len(), 0);
        }
    }
}

fn replace(tmp: &Path, dst: &Path, data: &[u8], sync: bool, moved: Option<&str>) -> std::io::Result<()> {
    let put = || {
        let mut f = File::create(tmp)?;
        if let Some(mid) = moved {
            set_moved_in(&f, mid.as_bytes());
        }
        f.write_all(data)?;
        if sync {
            synced(f.sync_data())?;
        }
        drop(f);
        fs::rename(tmp, dst)
    };
    if let Err(e) = put() {
        let _ = fs::remove_file(tmp); // a half file never stays behind
        return Err(e);
    }
    if sync {
        if let Some(d) = dst.parent().and_then(|d| File::open(d).ok()) {
            let _ = d.sync_all();
        }
    }
    Ok(())
}

/// A file replaced so that a power cut leaves the old one or the new one, never an empty one (on XFS a rename that reached
/// the disk before its data leaves the name empty: an empty index read as "no boots", LF-12 review ar19). It waits for the
/// disk twice: never called on the main thread, which carries every console (REC-N1). See `save_later`.
pub fn save_durable(tmp: &Path, dst: &Path, data: &[u8]) -> std::io::Result<()> {
    replace(tmp, dst, data, true, None)
}

/// The same without waiting for the disk: whole after a kill of the recorder, possibly empty after a power cut. For what
/// a power cut makes worthless anyway (the list of attached devices: the cut ended them all).
pub fn save_quick(tmp: &Path, dst: &Path, data: &[u8]) -> std::io::Result<()> {
    replace(tmp, dst, data, false, None)
}

/// A state file waiting for the saver thread: only its newest bytes.
struct Slot {
    turn: u64, // the oldest goes first; newer bytes keep the place
    after: Option<Instant>, // it could not be written: not again before this
    data: Vec<u8>,
}

#[derive(Default)]
struct Saves {
    slots: BTreeMap<PathBuf, Slot>,
    busy: Option<(PathBuf, Vec<u8>)>, // being written now
    failed: BTreeMap<PathBuf, String>,
    turn: u64,
}

/// The records' index files are written by a thread of their own, so neither a console nor a control request ever waits
/// for the disk to flush one (REC-N1). One copy of each file waits at most, however long the disk takes. The index on
/// disk may then be a moment behind its boot files, as after a kill: `Record::load` sees what waits, and a boot file
/// newer than the index.
fn saver() -> &'static (Mutex<Saves>, Condvar) {
    static SAVER: OnceLock<(Mutex<Saves>, Condvar)> = OnceLock::new();
    static STARTED: OnceLock<()> = OnceLock::new();
    let s = SAVER.get_or_init(Default::default);
    STARTED.get_or_init(|| {
        std::thread::spawn(move || save_loop(s));
    });
    s
}

fn saves() -> (MutexGuard<'static, Saves>, &'static Condvar) {
    let (m, c) = saver();
    (m.lock().unwrap_or_else(|e| e.into_inner()), c)
}

fn save_loop((m, c): &'static (Mutex<Saves>, Condvar)) {
    let mut s = m.lock().unwrap_or_else(|e| e.into_inner());
    loop {
        if WAITED.load(Ordering::SeqCst) {
            s = c.wait(s).unwrap_or_else(|e| e.into_inner());
            continue;
        }
        let now = Instant::now();
        let next = s.slots.iter().filter(|(_, v)| v.after.is_none_or(|t| t <= now)).min_by_key(|(_, v)| v.turn).map(|(p, _)| p.clone());
        let Some(dst) = next else {
            let first = s.slots.values().filter_map(|v| v.after).min();
            s = match first {
                Some(t) => c.wait_timeout(s, t.saturating_duration_since(now)).map(|g| g.0).unwrap_or_else(|e| e.into_inner().0),
                None => c.wait(s).unwrap_or_else(|e| e.into_inner()),
            };
            continue;
        };
        let Some(slot) = s.slots.remove(&dst) else { continue };
        s.busy = Some((dst.clone(), slot.data.clone()));
        drop(s);
        let done = dst.parent().map_or(Ok(()), fs::create_dir_all).and_then(|_| save_durable(&temp_of(&dst), &dst, &slot.data));
        s = m.lock().unwrap_or_else(|e| e.into_inner());
        s.busy = None;
        match done {
            Ok(()) => {
                if s.failed.remove(&dst).is_some() && s.failed.is_empty() {
                    eprintln!("twinax-console: the index of every console record is saved again");
                }
            }
            Err(e) => {
                if s.failed.is_empty() {
                    eprintln!("twinax-console: the index of a console record could not be saved ({}: {}): tried again every {} s", dst.display(), e, SAVE_AGAIN.as_secs());
                }
                s.failed.insert(dst.clone(), e.to_string());
                let again = Some(Instant::now() + SAVE_AGAIN);
                s.slots.entry(dst).and_modify(|v| v.after = again).or_insert(Slot { turn: slot.turn, after: again, data: slot.data });
            }
        }
        c.notify_all();
        tell_waiting();
    }
}

/// <folder>/index.json -> <folder>/.index.tmp
fn temp_of(dst: &Path) -> PathBuf {
    dst.with_file_name(format!(".{}.tmp", dst.file_stem().and_then(|s| s.to_str()).unwrap_or("state")))
}

pub fn save_later(dst: PathBuf, data: Vec<u8>) {
    let (mut s, c) = saves();
    s.turn += 1;
    let turn = s.turn;
    s.slots.entry(dst).and_modify(|v| v.data = data.clone()).or_insert(Slot { turn, after: None, data });
    c.notify_all();
}

/// What `dst` will hold once the saver is done with it, or None: what is on disk is the newest.
fn save_pending(dst: &Path) -> Option<Vec<u8>> {
    let (s, _) = saves();
    s.slots.get(dst).map(|v| v.data.clone()).or_else(|| s.busy.as_ref().filter(|b| b.0 == dst).map(|b| b.1.clone()))
}

/// Nothing under `dir` is written any more when this returns: it is about to be deleted, and a save that still waited
/// would make it again (CB-26).
pub fn save_forget(dir: &Path) {
    let (mut s, c) = saves();
    loop {
        s.slots.retain(|p, _| !p.starts_with(dir));
        s.failed.retain(|p, _| !p.starts_with(dir));
        if !s.busy.as_ref().is_some_and(|b| b.0.starts_with(dir)) {
            return;
        }
        s = c.wait(s).unwrap_or_else(|e| e.into_inner());
    }
}

/// Before the recorder ends: what waits is written, for `limit` at most (a file that fails is not waited for).
pub fn save_flush(limit: Duration) {
    let end = Instant::now() + limit;
    let (mut s, c) = saves();
    for v in s.slots.values_mut() {
        v.after = None; // tried once more now: the disk may take it again (one that fails again is not waited for)
    }
    c.notify_all();
    while (s.busy.is_some() || s.slots.values().any(|v| v.after.is_none())) && Instant::now() < end {
        s = c.wait_timeout(s, end.saturating_duration_since(Instant::now())).map(|g| g.0).unwrap_or_else(|e| e.into_inner().0);
    }
}

/// (files waiting to be written, the ones that could not be)
pub fn save_state() -> (usize, Vec<String>) {
    let (s, _) = saves();
    (s.slots.len() + usize::from(s.busy.is_some()), s.failed.keys().map(|p| p.display().to_string()).collect())
}

enum Cmd {
    Open { id: u64, path: PathBuf, boot_max: u64, head_keep: u64, gapped: bool, stats: Arc<Stats> },
    Append { id: u64, data: Vec<u8> },
    Lost { id: u64, n: u64 }, // bytes never queued (QUEUE_MAX): said in the file where they would be
    // a moved device's earlier text in front of the boot's file; `boot` is the file when no boot is open under `id`
    Prepend { id: u64, boot: Box<Open>, data: Vec<u8>, mid: String, said: Arc<Mutex<Told>>, n: u64, token: u64 },
    // last: the pipe is closed next, nothing may wait in it. full: the pipe took no more of the device's bytes
    Drain { id: u64, pipe: RawFd, last: bool, full: bool },
    Forget { id: u64 },
    Job { token: u64, job: Job },
    Barrier(SyncSender<()>),
}

/// The thread that owns the record files while they are appended to.
#[derive(Clone)]
pub struct Writer {
    tx: Sender<Cmd>,
    pub wake: RawFd, // an eventfd: readable when the writer has news for the main thread
    done: Arc<Mutex<Vec<(u64, Value)>>>,
}

/// One open boot file, as the writer thread sees it.
struct Open {
    path: PathBuf,
    f: Option<File>,
    size: u64, // the file's real length (fstat when opened, then counted by what went in)
    gapped: bool,
    pending_lost: u64, // let go since the last write that worked: said in the file once writing works again
    last: bool,        // draining a pipe that is about to close: what cannot be written is let go (and counted) now
    full: bool,        // the pipe is full (the device's next bytes did not fit): the same, or the device would stand still
    boot_max: u64,
    head_keep: u64,
    stats: Arc<Stats>,
}

/// Where bytes come from: a device's pipe (moved by the kernel) or bytes in memory (what a command printed).
enum Src<'a> {
    Pipe(RawFd),
    Bytes(&'a [u8]),
}

pub fn pipe_len(fd: RawFd) -> u64 {
    let mut n: libc::c_int = 0;
    if unsafe { libc::ioctl(fd, libc::FIONREAD, &mut n) } != 0 {
        return 0;
    }
    n.max(0) as u64
}

impl Src<'_> {
    /// Up to `n` bytes into `f`. -> how many went in, and whether the file failed.
    fn put(&mut self, f: &mut File, n: u64) -> (u64, bool) {
        match self {
            Src::Bytes(b) => {
                let take = (n as usize).min(b.len());
                let mut done = 0;
                while done < take {
                    match f.write(&b[done..take]) {
                        Ok(0) => break,
                        Ok(k) => done += k,
                        Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                        Err(_) => {
                            *b = &b[done..];
                            return (done as u64, true);
                        }
                    }
                }
                *b = &b[done..];
                (done as u64, done < take)
            }
            Src::Pipe(p) => {
                let mut done = 0u64;
                while done < n {
                    // moved by the kernel: what leaves the pipe is in the file, whatever happens to this process
                    let k = unsafe { libc::splice(*p, std::ptr::null_mut(), f.as_raw_fd(), std::ptr::null_mut(), (n - done).min(1 << 20) as usize, libc::SPLICE_F_NONBLOCK | libc::SPLICE_F_MOVE) };
                    if k > 0 {
                        done += k as u64;
                        continue;
                    }
                    if k < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EINTR) {
                        continue;
                    }
                    // the pipe is empty (EAGAIN), or the file refused (ENOSPC, EIO, ...)
                    let empty = k < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EAGAIN);
                    return (done, !empty);
                }
                (done, false)
            }
        }
    }

    /// Let `n` bytes go without writing them.
    fn discard(&mut self, n: u64, null: &File) {
        match self {
            Src::Bytes(b) => *b = &b[(n as usize).min(b.len())..],
            Src::Pipe(p) => {
                let mut left = n;
                let mut scratch = [0u8; 65536];
                while left > 0 {
                    let k = unsafe { libc::splice(*p, std::ptr::null_mut(), null.as_raw_fd(), std::ptr::null_mut(), left.min(1 << 20) as usize, libc::SPLICE_F_NONBLOCK | libc::SPLICE_F_MOVE) };
                    let k = if k < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EINVAL) {
                        unsafe { libc::read(*p, scratch.as_mut_ptr() as *mut libc::c_void, (left as usize).min(scratch.len())) } // no splice into /dev/null here
                    } else {
                        k
                    };
                    if k > 0 {
                        left -= k as u64;
                    } else if !(k < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EINTR)) {
                        break;
                    }
                }
            }
        }
    }
}

impl Open {
    fn lose(&mut self, n: u64) {
        if n > 0 {
            self.pending_lost += n;
            self.stats.lost.fetch_add(n, Ordering::SeqCst);
            self.stats.changed.store(true, Ordering::SeqCst);
        }
    }

    /// The file open at its end, with any loss said in it first. false = it cannot be written now.
    fn ready(&mut self) -> bool {
        if self.f.is_none() {
            if let Some(d) = self.path.parent() {
                let _ = fs::create_dir_all(d);
            }
            // one writer per file, always at its end (not O_APPEND: the kernel cannot splice into such a file)
            match OpenOptions::new().create(true).write(true).truncate(false).open(&self.path) {
                Ok(mut f) => {
                    self.size = f.seek(SeekFrom::End(0)).unwrap_or(0);
                    self.f = Some(f);
                }
                Err(_) => return false,
            }
        }
        if self.pending_lost > 0 {
            let mark = lost_mark(self.pending_lost);
            let f = self.f.as_mut().unwrap();
            if f.write_all(&mark).is_err() {
                let _ = f.set_len(self.size); // no half line
                self.f = None;
                return false;
            }
            self.size += mark.len() as u64;
            self.pending_lost = 0;
        }
        true
    }

    /// The file cannot take bytes now. From a device's pipe they wait where they are while the pipe is less than half
    /// full (a short outage loses nothing: they go in once writing works, and they are in the fd store meanwhile); past
    /// that, everything in the pipe is let go and counted, so the pipe never fills and the console never stops. Bytes in
    /// memory (what a command printed) are let go and counted at once.
    /// "Half full" is counted in bytes, but a pipe fills by pieces: a device that prints in small pieces (a line at a
    /// time) fills every slot of it with a few kilobytes inside. The pipe then took nothing more, the bytes in it were
    /// "less than half" for ever, and the device stood still for as long as the disk was full (found with a real full
    /// disk on a member, 2026-11-27: 2 095 lines in 10 s from a device that prints 13 000 a second). So a pipe that is
    /// full by its own word (`full`: the device's next bytes did not fit) is let go of too.
    fn fail(&mut self, src: &mut Src, n: u64, null: &File) {
        if let Src::Pipe(p) = src {
            let room = unsafe { libc::fcntl(*p, libc::F_GETPIPE_SZ) }.max(4096) as u64;
            let waiting = pipe_len(*p);
            if waiting < room / 2 && !self.last && !self.full {
                return;
            }
            src.discard(waiting, null);
            return self.lose(waiting);
        }
        src.discard(n, null);
        self.lose(n);
    }

    /// `n` bytes of `src` into the file. false = the file failed (see `fail`): nothing more goes in this turn.
    fn put(&mut self, src: &mut Src, n: u64, null: &File) -> bool {
        if n == 0 {
            return true;
        }
        if !self.ready() {
            self.fail(src, n, null);
            return false;
        }
        let (done, failed) = src.put(self.f.as_mut().unwrap(), n);
        self.size += done;
        if failed {
            self.f = None; // opened again (and its real length read) at the next write
            self.fail(src, n - done, null);
            return false;
        }
        true
    }

    /// `avail` new bytes of `src` arrive: the boot's head first, then, past the bound, only what will be kept goes in.
    /// false = the file failed; what is left waits or was let go (see `fail`).
    fn take(&mut self, src: &mut Src, avail: u64, null: &File) -> bool {
        if avail == 0 {
            return true;
        }
        if self.stats.off.load(Ordering::SeqCst) {
            src.discard(avail, null); // the console works and its readiness is seen; nothing reaches the disk
            return true;
        }
        if !self.ready() {
            self.fail(src, avail, null);
            return false;
        }
        let mut left = avail;
        if self.size < self.head_keep {
            let n = left.min(self.head_keep - self.size);
            if !self.put(src, n, null) {
                return false;
            }
            left -= n;
        }
        if left > 0 && self.size + left > self.boot_max {
            // keep the boot's head (its boot messages) and its newest bytes; the middle goes, with one marker saying so
            let keep = self.boot_max / 2;
            let skip = self.head_keep + if self.gapped { GAP.len() as u64 } else { 0 };
            let body = self.size.saturating_sub(skip);
            let in_keep = left.min(keep);
            let file_keep = body.min(keep - in_keep);
            let dropped = (body - file_keep) + (left - in_keep);
            if (body > file_keep || !self.gapped) && !self.rewrite(file_keep) {
                self.fail(src, left, null); // past the bound and no room can be made: not written beyond it
                return false;
            }
            src.discard(left - in_keep, null); // newer bytes follow them: they would only be dropped again
            self.stats.dropped.fetch_add(dropped, Ordering::SeqCst);
            self.stats.changed.store(true, Ordering::SeqCst);
            left = in_keep;
        }
        self.put(src, left, null)
    }

    /// The file becomes head + GAP + its last `tail` bytes, through a new file put in place by rename (a kill at any
    /// moment leaves the old file or the new one, never half of one).
    fn rewrite(&mut self, tail: u64) -> bool {
        self.f = None;
        let Ok(mut f) = File::open(&self.path) else { return false };
        let moved = moved_in(&f); // what the old file had in front, the new one has too
        let mut head = vec![0u8; self.head_keep as usize];
        let got = f.read(&mut head).unwrap_or(0);
        head.truncate(got);
        let real = f.seek(SeekFrom::End(0)).unwrap_or(self.size);
        let mut end = Vec::new();
        if f.seek(SeekFrom::Start(real.saturating_sub(tail).max(got as u64 + if self.gapped { GAP.len() as u64 } else { 0 }))).is_ok() {
            let _ = f.read_to_end(&mut end);
        }
        let tmp = self.path.with_extension("log.tmp");
        // synced before its rename: a power cut never leaves the boot's whole record empty (LF-12; the writer thread waits).
        // While the main thread waits for this one, the write to the disk is only begun: it is there moments later, long
        // before the file system writes the rename down by itself
        let flush = flush_begins();
        let sync = |o: &File| {
            if flush {
                return synced(o.sync_data());
            }
            unsafe { libc::sync_file_range(o.as_raw_fd(), 0, 0, libc::SYNC_FILE_RANGE_WRITE) };
            Ok(())
        };
        let new = File::create(&tmp).inspect(|o| set_moved_in(o, &moved));
        let ok = new.and_then(|mut o| o.write_all(&head).and_then(|_| o.write_all(GAP)).and_then(|_| o.write_all(&end)).and_then(|_| sync(&o))).is_ok();
        let ok = ok && fs::rename(&tmp, &self.path).is_ok();
        if flush {
            flush_ends();
        }
        if !ok {
            let _ = fs::remove_file(&tmp);
            return false;
        }
        self.gapped = true;
        self.ready()
    }

    /// The files of every boot of this device.
    fn boot_files(&self) -> Vec<PathBuf> {
        let all = self.path.parent().and_then(|d| fs::read_dir(d).ok()).into_iter().flatten().flatten();
        let boot = |n: &str| n.starts_with("boot-") && n.ends_with(".log");
        all.filter(|e| e.file_type().is_ok_and(|t| t.is_file()) && e.file_name().to_str().is_some_and(boot)).map(|e| e.path()).collect()
    }

    /// `data` (moved text `mid`) in front of what the file holds. -> the bytes the size bound then dropped, or None when the
    /// file holds it already. On an error the file is as it was.
    fn prepend(&mut self, data: &[u8], mid: &str) -> std::io::Result<Option<u64>> {
        self.f = None; // opened again (and its real length read) at the next write
        if let Some(d) = self.path.parent() {
            fs::create_dir_all(d)?;
        }
        let have = match fs::read(&self.path) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e), // never replaced by a file without it
            r => r.unwrap_or_default(),
        };
        // taken just before a restart lost its "done": not put in front twice, nor in a boot that began since
        if !mid.is_empty() && self.boot_files().iter().any(|p| File::open(p).is_ok_and(|f| moved_in(&f) == mid.as_bytes())) {
            return Ok(None);
        }
        let new = [data, &have[..]].concat();
        replace(&self.path.with_extension("log.tmp"), &self.path, &new, true, Some(mid))?;
        self.size = (data.len() + have.len()) as u64;
        let mut dropped = 0;
        if self.size > self.boot_max {
            let skip = self.head_keep + if self.gapped { GAP.len() as u64 } else { 0 };
            let start = skip.max(self.size - self.boot_max / 2);
            if self.rewrite(self.size - start) {
                dropped = start - skip;
            }
        }
        Ok(Some(dropped))
    }
}

fn eventfd_ping(fd: RawFd) {
    let one: u64 = 1;
    unsafe { libc::write(fd, &one as *const u64 as *const libc::c_void, 8) };
}

impl Writer {
    pub fn start() -> Writer {
        let (tx, rx) = std::sync::mpsc::channel::<Cmd>();
        let wake = unsafe { libc::eventfd(0, libc::EFD_NONBLOCK | libc::EFD_CLOEXEC) };
        NEWS.store(wake, Ordering::SeqCst);
        let done: Arc<Mutex<Vec<(u64, Value)>>> = Arc::new(Mutex::new(Vec::new()));
        let answers = done.clone();
        std::thread::spawn(move || {
            let null = OpenOptions::new().write(true).open("/dev/null").expect("/dev/null");
            let mut open: HashMap<u64, Open> = HashMap::new();
            for cmd in rx {
                let mut news = false;
                match cmd {
                    Cmd::Open { id, path, boot_max, head_keep, gapped, stats } => {
                        let mut o = Open { path, f: None, size: 0, gapped, pending_lost: 0, last: false, full: false, boot_max, head_keep, stats };
                        o.ready();
                        open.insert(id, o);
                    }
                    Cmd::Append { id, data } => {
                        if let Some(o) = open.get_mut(&id) {
                            let _ = o.take(&mut Src::Bytes(&data), data.len() as u64, &null);
                            let was = o.stats.queued.fetch_sub(data.len() as u64, Ordering::SeqCst);
                            // room again: what was skipped meanwhile can be said (`refresh`), also when nothing is printed any more
                            let room = was > QUEUE_MAX / 2 && was - data.len() as u64 <= QUEUE_MAX / 2;
                            news = room || o.stats.changed.load(Ordering::SeqCst);
                        }
                    }
                    Cmd::Lost { id, n } => {
                        if let Some(o) = open.get_mut(&id) {
                            o.lose(n);
                            if !o.stats.off.load(Ordering::SeqCst) {
                                o.ready(); // says it in the file now: no more output may come
                            }
                            news = true;
                        }
                    }
                    Cmd::Prepend { id, mut boot, data, mid, said, n, token } => {
                        let (v, back) = match open.get_mut(&id).unwrap_or(&mut boot).prepend(&data, &mid) {
                            Ok(Some(dropped)) => (json!({ "ok": true, "boot": n, "dropped": dropped }), Vec::new()),
                            Ok(None) => (json!({ "ok": true, "boot": n, "before": true }), Vec::new()),
                            Err(e) => (json!({ "ok": false, "error": format!("the earlier console text could not be written: {}", e) }), data),
                        };
                        if let Ok(mut s) = said.lock() {
                            *s = Told { answer: v.clone(), back };
                        }
                        if let Ok(mut d) = answers.lock() {
                            d.push((token, v));
                        }
                        news = true;
                        flush_ends(); // (counted when it was queued)
                    }
                    Cmd::Drain { id, pipe, last, full } => match open.get_mut(&id) {
                        Some(o) => {
                            o.last = last;
                            o.full = full;
                            if full {
                                o.stats.kicked.store(false, Ordering::SeqCst); // one that comes from here on asks again
                            }
                            // what waits now; more may arrive meanwhile and comes with the next Drain
                            for _ in 0..16 {
                                let avail = pipe_len(pipe);
                                if avail == 0 || !o.take(&mut Src::Pipe(pipe), avail, &null) {
                                    break;
                                }
                            }
                            news = o.stats.changed.load(Ordering::SeqCst);
                        }
                        None => Src::Pipe(pipe).discard(pipe_len(pipe), &null), // no boot is open: nothing to record it in
                    },
                    Cmd::Forget { id } => {
                        open.remove(&id);
                    }
                    Cmd::Job { token, job } => {
                        let v = job();
                        if let Ok(mut d) = answers.lock() {
                            d.push((token, v));
                        }
                        news = true;
                    }
                    Cmd::Barrier(done) => {
                        let _ = done.send(());
                    }
                }
                if news {
                    eventfd_ping(wake);
                }
            }
        });
        Writer { tx, wake, done }
    }

    /// Wait until everything queued so far is in its file (before anything reads or replaces a file).
    pub fn barrier(&self) {
        let (tx, rx) = sync_channel(1);
        if self.tx.send(Cmd::Barrier(tx)).is_ok() {
            let _ = rx.recv();
        }
    }

    fn forget(&self, id: u64) {
        let _ = self.tx.send(Cmd::Forget { id });
    }

    /// Run `job` on the writer thread after everything queued before it; its answer comes back by `answers`.
    pub fn job(&self, token: u64, job: Job) {
        let _ = self.tx.send(Cmd::Job { token, job });
    }

    /// The answers of finished jobs (the eventfd said there may be some).
    pub fn answers(&self) -> Vec<(u64, Value)> {
        let mut n = 0u64;
        unsafe { libc::read(self.wake, &mut n as *mut u64 as *mut libc::c_void, 8) };
        self.finished()
    }

    /// The same without taking the eventfd's word: it still wakes the main thread for whatever else it was written for.
    pub fn finished(&self) -> Vec<(u64, Value)> {
        self.done.lock().map(|mut d| std::mem::take(&mut *d)).unwrap_or_default()
    }
}

pub struct Record {
    pub dir: PathBuf,
    id: u64,
    pub boots: Vec<Value>, // [{n, started, ended, bytes, dropped, lost?}]
    open: bool,
    printed: u64, // what the device printed in this boot (moved or appended here; what the file holds, plus what it does not)
    skipped: u64, // of those, not even queued (QUEUE_MAX) and not told to the writer yet
    stats: Arc<Stats>,
    ring: Vec<u8>,
    raw: bool, // this boot is recorded as it came off a telnet console: its option bytes are taken out when it is read
    pub boot_max: u64,
    pub device_max: u64,
    head_keep: u64,
    keep: bool,                             // false: this lab's consoles are not recorded (CB-26: a per-lab switch)
    ready_rx: Option<String>,               // the type's readiness pattern for this device (engine step 5c), None = it has none
    matcher: Option<crate::ready::Matcher>, // looking for it in the current boot; None once it was seen (or with no pattern)
}

pub fn name_ok(lab: &str) -> bool {
    let b = lab.as_bytes();
    !b.is_empty() && b.len() <= 81 && b[0].is_ascii_alphanumeric() && b.iter().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'-'))
}

fn read_file(path: &PathBuf, offset: u64, limit: u64) -> Vec<u8> {
    let mut out = Vec::new();
    if let Ok(mut f) = File::open(path) {
        if f.seek(SeekFrom::Start(offset)).is_ok() {
            let _ = f.take(limit).read_to_end(&mut out);
        }
    }
    out
}

/// Boot files newer than the index knows: the recorder was killed before the index of their start was written (or the index
/// is gone). They are listed as they are, so what they hold is read, and their numbers are never given to a later boot,
/// which would empty them.
fn newer_boots(dir: &Path, boots: &mut Vec<Value>) {
    let last = boots.iter().filter_map(|b| b["n"].as_u64()).max().unwrap_or(0);
    let mut more: Vec<(u64, u64, f64)> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| {
            let n: u64 = e.file_name().to_str()?.strip_prefix("boot-")?.strip_suffix(".log")?.parse().ok()?;
            let m = e.metadata().ok().filter(|m| m.is_file() && n > last)?;
            let at = m.created().or_else(|_| m.modified()).ok()?.duration_since(std::time::UNIX_EPOCH).ok()?;
            Some((n, m.len(), at.as_secs_f64()))
        })
        .collect();
    more.sort_by_key(|b| b.0);
    for (n, len, at) in more {
        if let Some(b) = boots.last_mut().filter(|b| b["ended"].is_null()) {
            b["ended"] = json!(at);
        }
        boots.push(json!({ "n": n, "started": at, "ended": null, "bytes": len, "dropped": 0 }));
    }
}

impl Record {
    pub fn load(root: &str, lab: &str, node: i64, id: u64) -> Record {
        let dir = PathBuf::from(root).join(lab).join(node.to_string());
        let index = dir.join("index.json");
        let mut boots: Vec<Value> = save_pending(&index)
            .or_else(|| fs::read(&index).ok())
            .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
            .and_then(|v| v.get("boots").and_then(|b| b.as_array().cloned()))
            .unwrap_or_default()
            .into_iter()
            // only boots this code can read: an entry of another shape crash-looped the recorder for every device of the
            // machine (audit L15-7); a numbered object is kept, anything else is left out
            .filter(|b| b.is_object() && b["n"].as_u64().is_some())
            .collect();
        newer_boots(&dir, &mut boots);
        Record { dir, id, boots, open: false, printed: 0, skipped: 0, stats: Arc::default(), ring: Vec::new(), raw: false, keep: true, ready_rx: None, matcher: None, boot_max: BOOT_MAX, device_max: DEVICE_MAX, head_keep: HEAD_KEEP.min(BOOT_MAX / 2) }
    }

    /// Recorded or not, from now on (CB-26). A boot during which recording was off says so in the index ("off").
    pub fn set_keep(&mut self, keep: bool) {
        self.keep = keep;
        self.stats.off.store(!keep, Ordering::SeqCst);
        if !keep && self.open {
            if let Some(b) = self.boots.last_mut() {
                if b["off"].as_bool() != Some(true) {
                    b["off"] = json!(true);
                    self.save();
                }
            }
        }
    }

    pub fn set_bounds(&mut self, boot_max: u64, device_max: u64) {
        self.boot_max = boot_max;
        self.device_max = device_max;
        self.head_keep = HEAD_KEEP.min(boot_max / 2);
    }

    fn save(&self) {
        save_later(self.dir.join("index.json"), serde_json::to_vec(&json!({ "boots": self.boots })).unwrap_or_default());
    }

    fn path(&self, n: u64) -> PathBuf {
        self.dir.join(format!("boot-{}.log", n))
    }

    /// The writer thread has news for the index (a trim, a loss): say it on disk (it survives a kill). Or its queue has room
    /// again: what was skipped is told to it (its answer is the next news).
    pub fn refresh(&mut self, w: &Writer) {
        if self.stats.queued.load(Ordering::SeqCst) <= QUEUE_MAX / 2 {
            self.say_skipped(w);
        }
        if self.stats.changed.swap(false, Ordering::SeqCst) {
            self.stamp();
            self.save();
        }
    }

    /// The current boot is recorded raw off a telnet console from here on (said in the index, so any reader strips it).
    pub fn set_raw(&mut self) {
        self.raw = true;
        if let Some(b) = self.boots.last_mut() {
            if b["raw"].as_bool() != Some(true) {
                b["raw"] = json!(true);
                self.save();
            }
        }
    }

    fn is_raw(&self, n: u64) -> bool {
        self.boots.iter().any(|b| b["n"].as_u64() == Some(n) && b["raw"].as_bool() == Some(true))
    }

    /// What a client is shown (already free of option bytes): kept in memory for the next console that opens.
    /// The device's readiness pattern (its type's; None = none). A recorder that was restarted finds it again in what the
    /// current boot has printed so far. -> the sentence for a pattern that cannot be used (the device is then recorded
    /// without readiness: "unknown", never "ready").
    pub fn set_ready(&mut self, pattern: Option<&str>) -> Option<String> {
        self.ready_rx = None;
        self.matcher = None;
        let p = pattern.filter(|p| !p.is_empty())?;
        let mut m = match crate::ready::Matcher::new(p) {
            Ok(m) => m,
            Err(e) => return Some(e),
        };
        self.ready_rx = Some(p.to_string());
        if self.open && self.boots.last().is_some_and(|b| b.get("ready").is_none_or(|r| r.is_null())) {
            if let Some(n) = self.current() {
                let mut text = read_file(&self.path(n), 0, self.boot_max);
                if self.raw {
                    text = crate::wire::strip_iac(&text, &mut Vec::new());
                }
                if m.feed(&text) {
                    self.mark_ready();
                    self.late_anyway("found"); // seen in the file by a recorder that came back: the moment is not known
                }
            }
            if !m.done() {
                self.matcher = Some(m);
            }
        }
        None
    }

    /// The current boot said it is ready, now: seconds since the boot began, kept in the index (once per boot).
    fn mark_ready(&mut self) {
        let now = crate::wire::now();
        if let Some(b) = self.boots.last_mut() {
            let started = b["started"].as_f64().unwrap_or(now);
            b["ready"] = json!(((now - started).max(0.0) * 1000.0).round() / 1000.0);
        }
        self.matcher = None;
        self.save();
    }

    /// From now on a readiness line seen in this boot is not a true time to ready (a measurement): something was typed
    /// into the device (a prompt can be its answer), or part of what it printed was not seen (the recorder came late or
    /// was away), so the first such line may be lost. The device still becomes ready when the line comes; only the time
    /// is not one. Said once; never taken back within the boot. (The same as agent/conrec.py.) Called on a keystroke: the
    /// disk is never touched here. The mark is kept in memory (and in the index at its next save) and written beside the
    /// boot (`boot-<n>.late`) by the writer thread, so a recorder restarted before the next save finds it again.
    pub fn late(&mut self, w: &Writer, why: &str) {
        if !self.open {
            return;
        }
        let Some(n) = self.current() else { return };
        if let Some(b) = self.boots.last_mut() {
            if b.get("ready").is_none_or(|r| r.is_null()) && b.get("late").is_none_or(|l| l.is_null()) {
                b["late"] = json!(why);
                let (path, text) = (self.dir.join(format!("boot-{}.late", n)), why.to_string());
                w.job(0, Box::new(move || {
                    let _ = fs::write(&path, text);
                    Value::Null
                }));
            }
        }
    }

    fn late_path(&self, n: u64) -> PathBuf {
        self.dir.join(format!("boot-{}.late", n))
    }

    fn late_anyway(&mut self, why: &str) {
        if let Some(b) = self.boots.last_mut() {
            if b.get("late").is_none_or(|l| l.is_null()) {
                b["late"] = json!(why);
                self.save();
            }
        }
    }

    /// Seconds from the current boot's start to its readiness line, or null (not seen yet, or the type has no pattern).
    pub fn ready(&self) -> Value {
        if !self.open {
            return Value::Null;
        }
        self.boots.last().and_then(|b| b.get("ready").cloned()).unwrap_or(Value::Null)
    }

    /// Why the current boot's readiness time is not a true time to ready, or null (a true time, or not ready yet).
    pub fn ready_late(&self) -> Value {
        if self.ready().is_null() {
            return Value::Null;
        }
        self.boots.last().and_then(|b| b.get("late").cloned()).unwrap_or(Value::Null)
    }

    pub fn has_ready_pattern(&self) -> bool {
        self.ready_rx.is_some()
    }

    pub fn seen(&mut self, data: &[u8]) {
        if self.matcher.as_mut().is_some_and(|m| m.feed(data)) {
            self.mark_ready();
        }
        self.ring.extend_from_slice(data);
        if self.ring.len() > RING * 2 {
            let cut = self.ring.len() - RING;
            self.ring.drain(..cut);
        }
    }

    /// `n` bytes of the device were moved into its pipe: counted now; the writer is asked for them later (main.rs DRAIN_DELAY).
    pub fn counted(&mut self, n: u64) {
        if !self.open || self.current().is_none() {
            return;
        }
        self.printed += n;
        self.stamp();
    }

    /// Have the writer put what waits in the pipe in the file (`n` more bytes counted first).
    pub fn moved(&mut self, w: &Writer, n: u64, pipe: RawFd) {
        if !self.open || self.current().is_none() {
            return;
        }
        let _ = w.tx.send(Cmd::Drain { id: self.id, pipe, last: false, full: false });
        self.printed += n;
        self.stamp();
    }

    /// The pipe is full: ask the writer again (it may have nothing queued while the pipe waits), and tell it so: when
    /// the file cannot be written either, what waits is let go, never the device held back.
    pub fn kick(&self, w: &Writer, pipe: RawFd) {
        if self.open && !self.stats.kicked.swap(true, Ordering::SeqCst) {
            let _ = w.tx.send(Cmd::Drain { id: self.id, pipe, last: false, full: true });
        }
    }

    /// Everything waiting in a device's pipe goes into the current boot's file, and is there when this returns. `last`:
    /// the pipe is closed next (what cannot be written is counted as lost now, not left in it).
    pub fn drain_now(&self, w: &Writer, pipe: RawFd, last: bool) {
        let _ = w.tx.send(Cmd::Drain { id: self.id, pipe, last, full: false });
        w.barrier();
    }

    pub fn current(&self) -> Option<u64> {
        self.boots.last().and_then(|b| b["n"].as_u64())
    }

    pub fn known(&self) -> Vec<u64> {
        self.boots.iter().filter_map(|b| b["n"].as_u64()).collect()
    }

    fn stamp(&mut self) {
        let (bytes, dropped, lost) = (self.printed, self.stats.dropped.load(Ordering::SeqCst), self.stats.lost.load(Ordering::SeqCst));
        if let Some(b) = self.boots.last_mut() {
            b["bytes"] = json!(bytes);
            b["dropped"] = json!(dropped);
            if lost > 0 {
                b["lost"] = json!(lost);
            }
        }
    }

    fn close(&mut self, w: &Writer, now: f64) {
        if self.open {
            self.open = false;
            self.say_skipped(w);
            w.barrier();
            w.forget(self.id);
            self.stats.changed.store(false, Ordering::SeqCst);
            self.stamp();
            if let Some(b) = self.boots.last_mut() {
                b["ended"] = json!(now);
            }
        }
    }

    /// The writer starts on boot `n`'s file with what the index says of it.
    fn open_in_writer(&mut self, w: &Writer, n: u64, dropped: u64, lost: u64) {
        self.stats = Arc::new(Stats::default());
        self.stats.dropped.store(dropped, Ordering::SeqCst);
        self.stats.lost.store(lost, Ordering::SeqCst);
        self.stats.off.store(!self.keep, Ordering::SeqCst);
        if !self.keep {
            if let Some(b) = self.boots.last_mut() {
                b["off"] = json!(true);
            }
        }
        let _ = w.tx.send(Cmd::Open { id: self.id, path: self.path(n), boot_max: self.boot_max, head_keep: self.head_keep, gapped: dropped > 0, stats: self.stats.clone() });
        self.open = true;
    }

    /// The device starts: close the previous boot, open the next. -> its number.
    pub fn new_boot(&mut self, w: &Writer, now: f64) -> u64 {
        self.close(w, now);
        w.barrier();
        w.forget(self.id);
        if let Some(n) = self.current() {
            // the boot before was never ended (its recorder died, or it was replaced without a word): it ends now, with
            // what is on disk as its size
            let on_disk = fs::metadata(self.path(n)).map(|m| m.len()).unwrap_or(0);
            if let Some(b) = self.boots.last_mut() {
                if b["ended"].is_null() {
                    let dropped = b["dropped"].as_u64().unwrap_or(0);
                    let lost = b["lost"].as_u64().unwrap_or(0);
                    b["ended"] = json!(now);
                    b["bytes"] = json!((on_disk + dropped + lost).saturating_sub(if dropped > 0 { GAP.len() as u64 } else { 0 }));
                }
            }
        }
        let n = self.current().map(|n| n + 1).unwrap_or(1);
        let _ = fs::remove_file(self.late_path(n)); // a mark left by an earlier record of this number is not this boot's
        self.boots.push(json!({ "n": n, "started": now, "ended": null, "bytes": 0, "dropped": 0 }));
        self.matcher = self.ready_rx.as_deref().and_then(|p| crate::ready::Matcher::new(p).ok()); // readiness belongs to one boot
        let _ = fs::create_dir_all(&self.dir);
        let _ = File::create(self.path(n));
        self.printed = 0;
        self.raw = false;
        self.ring.clear();
        self.trim_device();
        self.open_in_writer(w, n, 0, 0);
        self.save();
        n
    }

    /// Go on writing the current boot (the recorder restarted, or the device arrived by a live move). `pending`: a pipe
    /// kept from before a restart, whose bytes were printed in this boot and go into its file first.
    pub fn resume(&mut self, w: &Writer, now: f64, pending: Option<RawFd>) -> u64 {
        if self.open {
            return self.current().unwrap_or(0);
        }
        let Some(n) = self.current() else { return self.new_boot(w, now) }; // a kept pipe's bytes then open the first boot
        w.barrier();
        w.forget(self.id);
        let _ = fs::create_dir_all(&self.dir);
        let dropped = self.boots.last().and_then(|b| b["dropped"].as_u64()).unwrap_or(0);
        let lost = self.boots.last().and_then(|b| b["lost"].as_u64()).unwrap_or(0);
        self.open_in_writer(w, n, dropped, lost);
        if let Some(p) = pending {
            self.drain_now(w, p, false);
        } else {
            w.barrier();
        }
        let size = fs::metadata(self.path(n)).map(|m| m.len()).unwrap_or(0);
        self.printed = (size + dropped + lost).saturating_sub(if dropped > 0 { GAP.len() as u64 } else { 0 });
        let mark = fs::read_to_string(self.late_path(n)).ok();
        if let Some(b) = self.boots.last_mut() {
            b["ended"] = Value::Null;
            if let Some(why) = mark.filter(|_| b.get("late").is_none_or(|l| l.is_null())) {
                b["late"] = json!(why.trim()); // said before a restart, written beside the boot
            }
        }
        self.raw = self.is_raw(n);
        self.ring = read_file(&self.path(n), size.saturating_sub(RING as u64), RING as u64);
        if self.raw {
            self.ring = crate::wire::strip_iac(&self.ring, &mut Vec::new());
        }
        self.stats.changed.store(false, Ordering::SeqCst);
        self.stamp();
        self.save();
        n
    }

    /// Append console bytes to the current boot (queued to the writer thread; the counters are right at once).
    pub fn write(&mut self, w: &Writer, data: &[u8]) {
        if data.is_empty() || !self.open || self.current().is_none() {
            return;
        }
        let n = data.len() as u64;
        if self.stats.queued.load(Ordering::SeqCst) + n > QUEUE_MAX {
            self.skipped += n; // the disk stands still: the console goes on, this much of it is not recorded (REC-N6)
        } else {
            self.say_skipped(w);
            self.stats.queued.fetch_add(n, Ordering::SeqCst);
            let _ = w.tx.send(Cmd::Append { id: self.id, data: data.to_vec() });
        }
        self.printed += n;
        self.seen(data);
        self.stamp();
    }

    fn say_skipped(&mut self, w: &Writer) {
        let n = std::mem::take(&mut self.skipped);
        if n > 0 {
            let _ = w.tx.send(Cmd::Lost { id: self.id, n });
        }
    }

    /// Put earlier bytes of this same boot in front of what is recorded here (a device that arrived by a live move): asked
    /// of the writer thread, since megabytes are written and flushed (REC-N3). Its answer comes back by `answers` as
    /// `token`: {"ok": true, "boot": n, "dropped": d} once the file holds them (then `prepended` counts them), {"ok": true,
    /// "boot": n, "before": true} when it held move `mid` already, or the error that left the file as it was (REC-N8), the
    /// text then given back in `said`.
    pub fn prepend(&self, w: &Writer, data: Vec<u8>, mid: String, token: u64, said: Arc<Mutex<Told>>) {
        let Some(n) = self.current() else { return };
        let gapped = self.boots.last().and_then(|b| b["dropped"].as_u64()).unwrap_or(0) > 0;
        let boot = Box::new(Open { path: self.path(n), f: None, size: 0, gapped, pending_lost: 0, last: false, full: false, boot_max: self.boot_max, head_keep: self.head_keep, stats: Arc::default() });
        SLOW.fetch_add(1, Ordering::SeqCst); // until the writer is done with it
        let _ = w.tx.send(Cmd::Prepend { id: self.id, boot, data, mid, said, n, token });
    }

    /// Nothing is recorded here of a device whose moved text came: a first boot for it, over already. No file is open and
    /// nothing is waited for.
    pub fn past_boot(&mut self, now: f64) {
        self.boots.push(json!({ "n": 1, "started": now, "ended": now, "bytes": 0, "dropped": 0 }));
        self.save();
    }

    /// Boot `n` has `len` more bytes in front, `dropped` of them (or of what was there) left out; `end` is their last part.
    pub fn prepended(&mut self, n: u64, len: u64, dropped: u64, end: &[u8]) {
        if self.open && self.current() == Some(n) {
            self.printed += len;
            self.stats.dropped.fetch_add(dropped, Ordering::SeqCst);
            self.stamp();
            let mut ring = end[end.len().saturating_sub(RING)..].to_vec();
            ring.extend_from_slice(&self.ring);
            self.ring = ring[ring.len().saturating_sub(RING)..].to_vec();
        } else if let Some(b) = self.boots.iter_mut().find(|b| b["n"].as_u64() == Some(n)) {
            b["bytes"] = json!(b["bytes"].as_u64().unwrap_or(0) + len);
            b["dropped"] = json!(b["dropped"].as_u64().unwrap_or(0) + dropped);
        } else {
            return; // that boot was trimmed meanwhile
        }
        self.save();
    }

    pub fn total(&self) -> u64 {
        self.boots.last().and_then(|b| b["bytes"].as_u64()).unwrap_or(0)
    }

    pub fn end_boot(&mut self, w: &Writer, now: f64) {
        self.close(w, now);
        self.save();
    }

    /// Keep what is known on disk without ending the boot (the recorder itself is stopping; the device runs on).
    pub fn checkpoint(&mut self, w: &Writer) {
        self.say_skipped(w);
        w.barrier();
        self.stamp();
        self.save();
    }

    fn trim_device(&mut self) {
        // oldest boots go first until the device is within its bound; the current boot is never removed
        loop {
            let on_disk: u64 = self.boots.iter().filter_map(|b| b["n"].as_u64()).map(|n| fs::metadata(self.path(n)).map(|m| m.len()).unwrap_or(0)).sum();
            if self.boots.len() <= 1 || on_disk + self.boot_max <= self.device_max {
                break;
            }
            let old = self.boots.remove(0);
            if let Some(n) = old["n"].as_u64() {
                let _ = fs::remove_file(self.path(n));
                let _ = fs::remove_file(self.late_path(n));
            }
        }
    }

    /// A read of one boot, done on the writer thread after every byte queued before it is in its file (so the main thread
    /// never waits for the disk to answer it). -> the control reply.
    pub fn read_job(&self, boot: Option<u64>, offset: u64, limit: u64) -> Job {
        let n = boot.or(self.current());
        let known = self.known();
        let mut info = self.boots.clone();
        let raw = n.is_some_and(|n| self.is_raw(n));
        let path = n.map(|n| self.path(n));
        let stats = if self.open { Some(self.stats.clone()) } else { None };
        Box::new(move || {
            if let (Some(s), Some(b)) = (&stats, info.last_mut()) {
                b["dropped"] = json!(s.dropped.load(Ordering::SeqCst)); // as of now, with what the writer has done
                let lost = s.lost.load(Ordering::SeqCst);
                if lost > 0 {
                    b["lost"] = json!(lost);
                }
            }
            let page = |offset: u64, limit: u64| -> (u64, u64, Vec<u8>) {
                match (n, &path) {
                    (Some(n), Some(p)) if known.contains(&n) => {
                        let data = read_file(p, offset, limit.min(4 << 20));
                        if raw {
                            // recorded as it came off a telnet console: its option bytes are not console text. A sequence cut
                            // by the end of this page is left for the next one.
                            let mut held = Vec::new();
                            let text = crate::wire::strip_iac(&data, &mut held);
                            return (offset, offset + (data.len() - held.len()) as u64, text);
                        }
                        (offset, offset + data.len() as u64, data)
                    }
                    _ => (0, 0, Vec::new()),
                }
            };
            let (off, next, data) = page(offset, limit);
            let first = if known.is_empty() { String::new() } else { first_line(&page(0, 4096).2) };
            json!({ "ok": true, "boot": n, "offset": off, "next": next, "boots": known, "data": crate::wire::b64_encode(&data), "first_line": first, "info": info })
        })
    }

    /// The newest bytes of the current boot, from memory (what a console that opens now is shown first).
    pub fn tail(&self) -> &[u8] {
        let from = self.ring.len().saturating_sub(RING);
        &self.ring[from..]
    }

    /// The user deleted this device's record while it runs (CB-26; review 6 round 2, item 2): every stored boot goes and
    /// recording goes on in a fresh first boot that keeps the running boot's start, readiness and telnet mode; the
    /// console itself is never touched. Not open: the record just goes. -> the new boot's number.
    pub fn clear(&mut self, w: &Writer, now: f64) -> Option<u64> {
        let old = self.boots.last().cloned();
        let was_open = self.open;
        let raw = self.raw;
        self.remove(w, now);
        if !was_open {
            return None;
        }
        let n = self.new_boot(w, now);
        self.raw = raw;
        if let (Some(o), Some(b)) = (old, self.boots.last_mut()) {
            for k in ["started", "ready", "late", "raw"] {
                if !o[k].is_null() {
                    b[k] = o[k].clone();
                }
            }
            if !o["ready"].is_null() {
                self.matcher = None; // already ready: never "ready" again in this boot
            }
            b["cleared"] = json!(now);
        }
        self.save();
        Some(n)
    }

    /// The device was wiped or deleted: its record goes with it.
    pub fn remove(&mut self, w: &Writer, now: f64) {
        self.close(w, now);
        w.barrier();
        w.forget(self.id);
        save_forget(&self.dir);
        let _ = fs::remove_dir_all(&self.dir);
        self.boots.clear();
    }
}

/// The first non-empty line a boot printed (the proof that nothing before it was lost).
fn first_line(data: &[u8]) -> String {
    let text: Vec<u8> = data.iter().copied().filter(|b| *b != b'\r').collect();
    for line in text.split(|b| *b == b'\n') {
        if line.iter().any(|b| !b.is_ascii_whitespace()) {
            return String::from_utf8_lossy(line).into_owned();
        }
    }
    String::new()
}

#[cfg(test)]
mod durable_tests {
    use super::*;

    #[test]
    fn a_state_file_is_replaced_whole_and_leaves_no_temp_file() {
        let dir = std::env::temp_dir().join(format!("twinax-durable-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let (tmp, dst) = (dir.join(".index.tmp"), dir.join("index.json"));
        save_durable(&tmp, &dst, b"{\"boots\":[1]}").unwrap();
        save_durable(&tmp, &dst, b"{\"boots\":[1,2]}").unwrap();
        assert_eq!(std::fs::read(&dst).unwrap(), b"{\"boots\":[1,2]}");
        assert!(!tmp.exists());
        assert!(save_durable(&dir.join("gone/.t"), &dir.join("gone/x"), b"x").is_err()); // said, never a half file
        // a save that fails after its temp file was made takes it away again (REC-N2)
        std::fs::create_dir_all(dir.join("taken/inside")).unwrap();
        assert!(save_durable(&tmp, &dir.join("taken"), b"x").is_err());
        assert!(!tmp.exists());
        // a file system that has nothing to sync is no failure (REC-N7); a full or broken one is
        for (no, fine) in [(libc::EINVAL, true), (libc::EROFS, true), (libc::ENOTSUP, true), (libc::EBADF, true), (libc::EIO, false), (libc::ENOSPC, false)] {
            assert_eq!(synced(Err(std::io::Error::from_raw_os_error(no))).is_ok(), fine, "{no}");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_save_waits_for_the_disk_alone_and_only_the_newest_one_is_written() {
        let dir = std::env::temp_dir().join(format!("twinax-saver-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("gone")).unwrap();
        let (dst, fifo) = (dir.join("index.json"), dir.join(".index.tmp"));
        let c = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(c.as_ptr(), 0o600) }, 0); // a disk that stands still: the save's open waits for a reader
        let t = Instant::now();
        for n in 1..=3 {
            save_later(dst.clone(), n.to_string().into_bytes());
            std::thread::sleep(Duration::from_millis(50));
        }
        save_later(dir.join("gone/index.json"), b"x".to_vec());
        assert!(t.elapsed() < Duration::from_secs(1));
        assert_eq!(save_pending(&dst).as_deref(), Some(&b"3"[..])); // a record loaded now sees its own last save
        assert_eq!(save_state().0, 3); // the one under way, the newest of that file, and the other file
        save_forget(&dir.join("gone")); // deleted while its save waits: never made again
        std::fs::remove_dir_all(dir.join("gone")).unwrap();
        assert_eq!(std::fs::read(&fifo).unwrap(), b"1"); // the disk moves again
        save_flush(Duration::from_secs(10));
        assert_eq!(std::fs::read(&dst).unwrap(), b"3");
        assert!(save_pending(&dst).is_none() && !dir.join("gone").exists());
        // refused: said, kept, and written once the disk takes it
        std::fs::create_dir(&fifo).unwrap();
        save_later(dst.clone(), b"4".to_vec());
        let end = Instant::now() + Duration::from_secs(5);
        while save_state().1.is_empty() && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(save_state(), (1, vec![dst.display().to_string()]));
        save_flush(Duration::from_secs(10)); // not waited for at the recorder's end
        std::fs::remove_dir(&fifo).unwrap();
        let end = Instant::now() + SAVE_AGAIN + Duration::from_secs(3);
        while std::fs::read(&dst).unwrap() != b"4" && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert_eq!((std::fs::read(&dst).unwrap(), save_state().1.len()), (b"4".to_vec(), 0));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
