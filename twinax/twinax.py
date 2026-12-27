#!/usr/bin/env python3
"""twinax lab's launcher. The service lives in core.py; feature modules register their routes on import."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))    # /opt/twinax when installed
sys.path.insert(0, HERE)
import durable
durable.install()                               # every rename of the service reaches the disk whole (LF-12), first of all
import core
core.recover()                                  # a cut restore finished before any module below starts a thread (agy 5)
import watchdog
for name in ("web", "store", "auto", "term", "policy", "brand", "backup", "offsite", "live", "snapshots", "labs", "labfile", "moveout", "history", "topomaps", "configsets", "events", "catalogue", "impairments", "addrs", "checks", "cluster", "experiments", "pcapview", "day0", "enginetypes", "enginev1", "l6e_imagecommit", "l6f_routes", "l6g_routes", "decc_routes", "movein_routes", "declare", "imagesources"):
    __import__(name)
import enginetypes
enginetypes.start()                             # the device type store, read off the main thread at start
import live
import linkstyle
linkstyle.register(live)                        # a cable's style is a lab operation: versioned, pushed, undone (F10)
import cfgrunner
cfgrunner.register(core)                        # saved configs: the editor's routes, boot from saved or scratch, export
try:
    import labs
    labs.sweep_temps()                          # half-written lab files of a power cut (only here: nothing writes one yet)
except Exception as e:
    print(f"labs folder not swept: {e}", flush=True)
try:                                           # left-over downloads of a get that a restart cut: only the service's own start may
    import getimage                             # remove them (at import, any process loading it, a test run, removed a live one)
    getimage.sweep()
    import ocibuild                             # and the half-made container images of a build
    ocibuild.sweep(core.DATA + "/engine")
except Exception as e:
    print(f"image download folders not swept: {e}", flush=True)
try:                                            # a move-in run cut by the last stop is said; its leftovers swept 65 s later
    import movein_routes                        # (only the service's own start: at import a test run stopped a live one)
    movein_routes.after_restart()
except Exception as e:
    print(f"move-in restart check failed: {e}", flush=True)
try:                                            # graphical consoles: their routes, and a running screen's console port
    import gconsole                             # for desktop clients (vnc://, spice://, rdp://): signed-in peers only
    gconsole.start()
except Exception as e:
    print(f"screen relay not started: {e}", flush=True)
try:                                            # consoles over SSH for terminal programs (F26): ssh -p 2222 <account>@<server>
    import sshcon
    sshcon.start()
except Exception as e:
    print(f"SSH console server not started: {e}", flush=True)
try:
    live.watch_ready()                        # "ready" = the device's own console said so (engine step 5c), one event per boot
except Exception as e:
    print(f"readiness watch not started: {e}", flush=True)
try:                                            # after a reboot of this server: what was wanted running is started again
    import threading, time
    def _replay():
        time.sleep(15)                          # the container runtime and other services come up beside us after a boot
        try:
            live.replay_after_reboot()
        except Exception as e:
            print(f"replay after reboot failed: {type(e).__name__}: {e}", flush=True)
        try:                                    # boot-delay starts a restart cut are waited out (audit 12-13, A1-05)
            live.resume_delayed()
        except Exception as e:
            print(f"boot delays not resumed: {type(e).__name__}: {e}", flush=True)
    threading.Thread(target=_replay, daemon=True, name="replay").start()
except Exception as e:
    print(f"replay not started: {e}", flush=True)
for (method, path), handler in list(core.EXTRA_ROUTES.items()):
    if path.startswith("/admin/"):
        core.EXTRA_ROUTES[(method, "/manage/" + path[len("/admin/"):])] = handler
# These four admin endpoints are dispatched directly by core.H.route, not EXTRA_ROUTES.
for name in ("natcloud", "stop", "ksm", "fixpermissions"):
    path = "/admin/" + name
    core.EXTRA_ROUTES[("POST", "/manage/" + name)] = (
        lambda c, path=path: c.handler.route("POST", path, c.q, c.body, c.user, c.cookie)
    )
try:                                           # brief L6g: the proxy, log rotation, the Windows driver disk, release checks
    import l6g_routes
    l6g_routes.start()
except Exception as e:
    print(f"host-side services not started: {e}", flush=True)
core.ksm_startup()                 # memory merging on unless an admin turned it off
watchdog.start()
try:                                           # a core kept busy for minutes is said in the log, with every thread's stack
    sys.path.insert(0, os.path.join(HERE, "agent"))
    import selfwatch
    selfwatch.start("twinax server")
except Exception as e:
    print(f"self-watch not started: {e}", flush=True)
try:                                           # a stop saves the edits still inside the write delay (audit M-09: flush_all
    import signal, engine                      # had no caller, so every restart dropped up to half a second of edits)
    def _stop(sig, frame):
        try:
            if not engine.save_at_stop():
                print("edits of a busy lab not saved at stop (waited 5 s)", flush=True)
        except Exception as e:
            print(f"edits not saved at stop: {e}", flush=True)
        try:                                   # a Stop or Start the full disk did not take yet: once more, else the restart undoes it
            for kept in (getattr(getattr(sys.modules.get("cluster"), "CTL", None), "desired", None),
                         getattr(sys.modules.get("enginev1"), "WANTED", None)):
                if kept:
                    kept.save_again()
        except Exception as e:
            print(f"what is wanted not saved at stop: {e}", flush=True)
        try:
            import accounts
            accounts.flush(force=True)         # the sessions renewed in the last minute
        except Exception as e:
            print(f"sessions not written at stop: {e}", flush=True)
        try:
            import movein_routes
            movein_routes.stop_for_exit()      # an import in progress takes away what it made (<= 20 s), never left in GBs
        except Exception as e:
            print(f"move-in run not stopped: {e}", flush=True)
        try:                                   # the ARP watch (web.tick's tcpdump) ends with us: left to systemd it was
            web = sys.modules.get("web")       # SIGKILLed at every stop (KillMode=mixed), a kill line in the shutdown journal
            if web:                            # (Duet gr reboot check, 12-14); never imported at a stop
                web.stop_watch()
        except Exception as e:
            print(f"address watch not stopped: {e}", flush=True)
        signal.signal(sig, signal.SIG_DFL)     # then the stop it always was
        os.kill(os.getpid(), sig)
    signal.signal(signal.SIGTERM, _stop)
except Exception as e:
    print(f"save-at-stop not set: {e}", flush=True)
core.main()
