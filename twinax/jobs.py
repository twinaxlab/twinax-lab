"""One long-running job per lab (snapshots, save points), run in a thread; its outcome is kept for the next poll."""
import threading, time


class Busy(Exception):
    def __init__(self, label):
        super().__init__(f"busy: {label} is still running")
        self.label = label


class Jobs:
    def __init__(self):
        self._jobs, self._lock = {}, threading.Lock()

    def state(self, key):
        return self._jobs.get(key, {"running": False, "label": "", "step": "", "last": None})

    def start(self, key, label, fn):
        with self._lock:
            j = self._jobs.setdefault(key, {"running": False, "label": "", "step": "", "last": None})
            if j["running"]:
                raise Busy(j["label"])
            j.update(running=True, label=label, step="", started=int(time.time()))

        def work():
            try:
                msg = fn(j)
                j["last"] = {"ok": True, "label": label, "message": msg or "done", "at": int(time.time())}
            except Exception as e:
                j["last"] = {"ok": False, "label": label, "message": getattr(e, "msg", None) or f"{type(e).__name__}: {e}", "at": int(time.time())}
            finally:
                j["running"] = False
        threading.Thread(target=work, daemon=True).start()
        return {"started": label}
