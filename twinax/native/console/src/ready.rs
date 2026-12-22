//! Readiness: a device is ready when its own console says so in the current boot (engine step 5c, spec section 8).
//! The same thing as agent/ready.py, held to the same cases (tests/unit/test_ready.py CASES and the tests below).
//!
//! The pattern is matched on console TEXT: terminal control sequences and carriage returns are taken out first. Chunks
//! arrive cut anywhere; the last TAIL bytes of text are kept between reads; after the first match nothing is looked at.
use regex::bytes::{Regex, RegexBuilder};

// Bytes of cleaned text kept between reads: the longest thing a pattern can span. Every read searches the kept text
// again, and a device prints a few bytes per read: with 4096 kept, each read cost 100 us (a boot of 6.4 KB in pieces of
// 3 bytes: 0.21 s of this one thread, per device; `cost` below). A readiness line is one line: 512 is 13 us a read.
pub const TAIL: usize = 512;
pub const PATTERN_MAX: usize = 512;

/// Console bytes -> text bytes, as a stream: ESC [ ... final, ESC ] ... (BEL | ESC \), other ESC x, and \r are dropped.
#[derive(Default)]
pub struct Cleaner {
    state: u8, // 0 text, 1 after ESC, 2 in CSI, 3 in OSC, 4 in OSC after ESC
}

impl Cleaner {
    pub fn feed(&mut self, data: &[u8], out: &mut Vec<u8>) {
        let mut st = self.state;
        for &b in data {
            match st {
                0 => {
                    if b == 0x1B {
                        st = 1;
                    } else if b != 0x0D {
                        out.push(b);
                    }
                }
                1 => st = if b == 0x5B { 2 } else if b == 0x5D { 3 } else { 0 },
                2 => {
                    if (0x40..=0x7E).contains(&b) {
                        st = 0;
                    }
                }
                3 => {
                    if b == 0x07 {
                        st = 0;
                    } else if b == 0x1B {
                        st = 4;
                    }
                }
                _ => st = if b == 0x5C { 0 } else { 3 },
            }
        }
        self.state = st;
    }
}

pub struct Matcher {
    rx: Regex,
    clean: Cleaner,
    tail: Vec<u8>,
    done: bool,
}

impl Matcher {
    /// Err = the sentence said to whoever attached the device (it is then recorded without readiness).
    pub fn new(pattern: &str) -> Result<Matcher, String> {
        if pattern.is_empty() || pattern.len() > PATTERN_MAX {
            return Err("the readiness pattern is empty or too long".into());
        }
        // on bytes, with ASCII classes: what Python's `re` does with the same pattern compiled from bytes (agent/ready.py)
        match RegexBuilder::new(pattern).multi_line(true).unicode(false).build() {
            Ok(rx) => Ok(Matcher { rx, clean: Cleaner::default(), tail: Vec::new(), done: false }),
            Err(e) => Err(format!("the readiness pattern is not a valid regular expression: {e}")),
        }
    }

    /// true on the read that completes the first match; false before, and for ever after.
    pub fn feed(&mut self, data: &[u8]) -> bool {
        if self.done || data.is_empty() {
            return false;
        }
        self.clean.feed(data, &mut self.tail);
        if self.rx.is_match(&self.tail) {
            self.done = true;
            self.tail = Vec::new();
            return true;
        }
        if self.tail.len() > TAIL {
            let cut = self.tail.len() - TAIL;
            self.tail.drain(..cut);
        }
        false
    }

    pub fn done(&self) -> bool {
        self.done
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn first(pattern: &str, chunks: &[&[u8]]) -> Vec<usize> {
        let mut m = Matcher::new(pattern).unwrap();
        chunks.iter().enumerate().filter(|(_, c)| m.feed(c)).map(|(i, _)| i).collect()
    }

    #[test]
    fn the_shared_cases() {
        // the same list as tests/unit/test_ready.py CASES
        let p = "Press RETURN to get started";
        assert_eq!(first(p, &[b"booting\r\n", b"Press RETURN to get started!\r\n", b"more"]), vec![1]);
        assert_eq!(first(p, &[b"Press RET", b"URN to get ", b"started"]), vec![2]);
        assert_eq!(first(p, &[b"Press \x1b[1mRETURN\x1b[0m to get started"]), vec![0]);
        assert_eq!(first(p, &[b"Press RETURN \x1b[", b"1;32mto get started"]), vec![1]);
        assert_eq!(first(p, &[b"\x1b]0;window title Press RETURN to get started\x07", b"nothing yet"]), Vec::<usize>::new());
        assert_eq!(first(r"VPCS> ?$", &[b"Welcome\r\n", b"\r\nVPCS> "]), vec![1]);
        assert_eq!(first(r"VPCS> ?$", &[b"VPCS> show\r\n"]), Vec::<usize>::new());
        assert_eq!(first(r"^login: $", &[b"Ubuntu 22.04\r\n\r\nhost login: "]), Vec::<usize>::new());
        assert_eq!(first(r"^\S+ login: $", &[b"Ubuntu 22.04\r\n\r\nhost login: "]), vec![0]);
        let long = vec![b'x'; 5000];
        assert_eq!(first(r"Switch>", &[&long, b"Swi", b"tch>"]), vec![2]);
        assert_eq!(first(r"ready", &[b"ready", b"ready"]), vec![0]);
        assert_eq!(first(r"Press RETURN to get started|initial configuration dialog\? \[yes/no\]",
                         &[b"Would you like to enter the initial configuration dia", b"log? [yes/no]: ", b"no\r\nPress RETURN to get started!"]), vec![1]);
    }

    #[test]
    fn only_the_last_text_is_kept_and_bad_patterns_are_refused() {
        let mut m = Matcher::new("never").unwrap();
        for _ in 0..100 {
            m.feed(&[b'a'; 10000]);
        }
        assert_eq!(m.tail.len(), TAIL);
        assert!(Matcher::new("(").err().unwrap().contains("readiness pattern"));
        assert!(Matcher::new("").err().unwrap().contains("readiness pattern"));
        assert!(Matcher::new(&"x".repeat(600)).err().unwrap().contains("readiness pattern"));
    }

    #[test]
    fn cleaning_is_the_same_however_the_bytes_are_cut() {
        let raw: &[u8] = b"a\x1b[31mb\x1b]2;t\x1b\\c\r\nd\x1bMe\x1b[?25l";
        for cut in 0..=raw.len() {
            let (mut c, mut out) = (Cleaner::default(), Vec::new());
            c.feed(&raw[..cut], &mut out);
            c.feed(&raw[cut..], &mut out);
            assert_eq!(out, b"abc\nde", "cut at {cut}");
        }
    }
}

#[cfg(test)]
mod cost {
    use super::*;

    /// What the matcher costs on a boot's worth of console output cut the way a device sends it (a few bytes at a time).
    /// `cargo test --release --bin twinax-console cost -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn of_a_boot_in_small_pieces() {
        let line = b"\x1b[5;2H| some boot text of a device, a line like many others 0123456789 |\r\n";
        for total in [6_400usize, 20_000, 200_000] {
            for piece in [3usize, 64, 4096] {
                let text: Vec<u8> = line.iter().cycle().take(total).copied().collect();
                let mut m = Matcher::new("Press RETURN to get started").unwrap();
                let t = std::time::Instant::now();
                for c in text.chunks(piece) {
                    m.feed(c);
                }
                let us = t.elapsed().as_micros();
                println!("{total:>7} bytes in pieces of {piece:>4}: {us:>8} us  ({:.2} us per piece)", us as f64 / (total / piece) as f64);
            }
        }
    }
}

#[cfg(test)]
mod build_cost {
    use super::*;

    /// What making a matcher costs (it is made at every attach of a device whose type has a readiness line).
    #[test]
    #[ignore]
    fn of_a_matcher() {
        for p in ["Press RETURN to get started", r"VPCS> ?$", r"^\S+ login: $"] {
            let t = std::time::Instant::now();
            for _ in 0..20 {
                let _ = Matcher::new(p).unwrap();
            }
            println!("{p:?}: {} us each", t.elapsed().as_micros() / 20);
        }
    }
}
