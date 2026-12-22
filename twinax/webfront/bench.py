#!/usr/bin/env python3
"""How long the web front takes to answer, as numbers (AGENTS.md "language by bench": a native front only if these say so).

    bench.py URL [URL ...] [--n 2000] [--threads 8] [--gzip]      p50 / p99 / worst in ms and requests per second, per URL
    bench.py --self [--n 2000]                                     the same against this front started here on a free port,
                                                                   serving a 300 kB script, a 2 kB page and a small icon

Run it against any server that serves the same file (the old web front on its port, this one on another) for a
head-to-head on one machine. Exits 0 when every request was answered 200 or 304, else 1."""
import argparse, http.client, os, statistics, sys, tempfile, threading, time, urllib.parse


def one(url, n, threads, gz):
    u = urllib.parse.urlsplit(url)
    times, bad, lock = [], [0], threading.Lock()

    def work(count):
        mine = []
        for _ in range(count):
            t0 = time.perf_counter()
            try:
                c = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(u.hostname, u.port, timeout=20)
                c.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"Accept-Encoding": "gzip"} if gz else {})
                r = c.getresponse()
                r.read()
                c.close()
                ok = r.status in (200, 304)
            except OSError:
                ok = False
            mine.append((time.perf_counter() - t0) * 1000)
            if not ok:
                with lock:
                    bad[0] += 1
        with lock:
            times.extend(mine)
    t0 = time.perf_counter()
    ts = [threading.Thread(target=work, args=(n // threads,)) for _ in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    took = time.perf_counter() - t0
    times.sort()
    q = lambda p: times[min(len(times) - 1, int(len(times) * p))]
    print(f"{url}  n={len(times)} threads={threads}{' gzip' if gz else ''}: p50 {q(0.5):.2f} ms  p99 {q(0.99):.2f} ms  worst {times[-1]:.2f} ms  "
          f"mean {statistics.mean(times):.2f} ms  {len(times) / took:.0f} req/s  failed {bad[0]}")
    return bad[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--gzip", action="store_true")
    ap.add_argument("--self", action="store_true")
    a = ap.parse_args()
    urls, bad = list(a.urls), 0
    if a.self:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        import webfront
        d = tempfile.mkdtemp(prefix="front-bench-")
        os.makedirs(os.path.join(d, "app", "assets"))
        for name, size in (("app/assets/app.js", 300_000), ("app/index.html", 2_000), ("app/favicon.png", 4_000)):
            with open(os.path.join(d, name), "w") as f:
                f.write(("const x = 'twinax lab';\n" * (size // 24 + 1))[:size])

        class Quiet(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *x):
                pass

            def handle_one(self, method):
                self.send_error(404)

        class Server(ThreadingHTTPServer):
            request_queue_size, daemon_threads = 128, True
        srv = webfront.start(Quiet, Server, webfront.Config(www=d, data=d, images=()), http=("127.0.0.1", 0), https=None)[0]
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        urls += [base + "/assets/app.js", base + "/", base + "/favicon.png"]
    if not urls:
        ap.error("give a URL or --self")
    for url in urls:
        bad += one(url, a.n, a.threads, a.gzip)
        if a.self and url.endswith(".js"):
            bad += one(url, a.n, a.threads, True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
