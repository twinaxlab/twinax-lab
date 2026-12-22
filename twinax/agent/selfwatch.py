"""A twinax process watches its own CPU. One that keeps a core busy for minutes says so in its log, with the stack of every
thread at that moment, so the cause is in the journal before anyone hears the fan (2026-11-25: the server spun one core
for 4 h 18 min on a dead connection; the user found it by the noise). Used by the server and by the agent. Stdlib only.

    selfwatch.start("twinax-agent")       # a daemon thread; never raises"""
import faulthandler, logging, os, sys, threading, time

EVERY_S = 30.0            # one look
BUSY_PCT = 60.0           # of one core, over a whole look
LOOKS = 4                 # this many busy looks in a row (2 minutes) = said
AGAIN_S = 1800.0          # then at most this often
log = logging.getLogger("selfwatch")


def cpu_seconds(times=os.times):
    t = times()
    return t.user + t.system


class Watch:
    def __init__(self, name, clock=time.monotonic, cpu=cpu_seconds, dump=None, say=None):
        self.name, self.clock, self.cpu = name, clock, cpu
        self.dump = dump or (lambda: faulthandler.dump_traceback(file=sys.stderr, all_threads=True))
        self.say = say or (lambda text: print(text, file=sys.stderr, flush=True))     # stderr: in the journal whatever the log level
        self.at, self.used, self.busy, self.said_at, self.pct = clock(), cpu(), 0, None, 0.0

    def look(self):
        """One look. -> True when it has just said that this process is burning CPU."""
        now, used = self.clock(), self.cpu()
        span = now - self.at
        if span <= 0:
            return False
        self.pct = 100.0 * (used - self.used) / span
        self.at, self.used = now, used
        self.busy = self.busy + 1 if self.pct >= BUSY_PCT else 0
        if self.busy < LOOKS or (self.said_at is not None and now - self.said_at < AGAIN_S):
            return False
        self.said_at = now
        self.say(f"{self.name}: this process has used {self.pct:.0f} % of a core for {int(self.busy * EVERY_S)} s. "
                 f"What every thread is doing right now follows:")
        try:
            self.dump()
        except Exception:
            pass
        return True


def start(name):
    w = Watch(name)

    def loop():
        while True:
            time.sleep(EVERY_S)
            try:
                w.look()
            except Exception:
                pass
    threading.Thread(target=loop, daemon=True, name="selfwatch").start()
    return w
