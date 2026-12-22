"""Readiness: a device is ready when its own console says so in the current boot (engine step 5c, spec section 8).

    m = Matcher(r"Press RETURN to get started")     # the type's readiness.pattern; raises ValueError with a sentence
    m.feed(chunk) -> bool                           # True once, on the chunk that completes the first match

The pattern is matched on console TEXT: terminal control sequences (colours, cursor moves, window titles) and carriage
returns are taken out first, so a line reads the same whether or not the device paints it. Chunks arrive cut anywhere:
a pattern split over two reads matches, and so does one with a control sequence cut in half between them. The last
TAIL bytes of text are kept between reads; after the first match nothing is looked at any more (one match per boot).
The native recorder has the same thing (native/console/src/ready.rs); the two are held to the same cases by
tests/unit/test_ready.py. Python 3.10+ stdlib only."""
import re

TAIL = 512                    # bytes of cleaned text kept between reads: the longest thing a pattern can span. Every read
                              # searches the kept text again and a device prints a few bytes per read: 4096 cost the
                              # native recorder 100 us a read (native/console/src/ready.rs); a readiness line is one line
PATTERN_MAX = 512             # a pattern longer than this is refused (it is a type's one line, not a program)


class Cleaner:
    """Console bytes -> text bytes, as a stream: ESC [ ... final, ESC ] ... (BEL | ESC \\), other ESC x, and \\r are dropped."""
    def __init__(self):
        self.state = 0            # 0 text, 1 after ESC, 2 in CSI, 3 in OSC, 4 in OSC after ESC

    def feed(self, data):
        out, st = bytearray(), self.state
        for b in data:
            if st == 0:
                if b == 0x1B:
                    st = 1
                elif b != 0x0D:
                    out.append(b)
            elif st == 1:
                st = 2 if b == 0x5B else 3 if b == 0x5D else 0       # ESC [ = CSI, ESC ] = OSC, any other: a two-byte sequence
            elif st == 2:
                if 0x40 <= b <= 0x7E:
                    st = 0                                           # the final byte of a CSI sequence
            elif st == 3:
                if b == 0x07:
                    st = 0
                elif b == 0x1B:
                    st = 4
            else:
                st = 0 if b == 0x5C else 3                           # ESC \ ends an OSC; anything else was part of it
        self.state = st
        return bytes(out)


class Matcher:
    def __init__(self, pattern):
        if not isinstance(pattern, str) or not pattern or len(pattern) > PATTERN_MAX:
            raise ValueError("the readiness pattern is empty or too long")
        try:
            self.rx = re.compile(pattern.encode(), re.MULTILINE)
        except (re.error, UnicodeError, OverflowError) as e:
            raise ValueError(f"the readiness pattern is not a valid regular expression: {e}")
        self.clean, self.tail, self.done = Cleaner(), b"", False

    def feed(self, data):
        """True on the read that completes the first match; False before, and for ever after."""
        if self.done or not data:
            return False
        text = self.tail + self.clean.feed(data)
        if self.rx.search(text):
            self.done, self.tail = True, b""
            return True
        self.tail = text[-TAIL:]
        return False
