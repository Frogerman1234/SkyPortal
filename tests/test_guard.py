import ast
import threading
import time
from pathlib import Path

from conftest import wait_for

from portal_app import guard as G
from portal_app import protocol as P
from portal_app.shared_portal import SharedPortal


def run(dog, start, stop, polls=None, attached=True, enabled=True, step=0.05):
    """polls=None means silence. Returns [(time, action)]."""
    out, t = [], start
    while t < stop:
        run.count = run.count + polls if polls else run.count
        a = dog.step(t, run.count, attached, enabled)
        if a:
            out.append((round(t, 2), a))
        t += step
    return out


run.count = 0


def test_normal_pauses_do_nothing():
    dog = G.Watchdog()
    assert run(dog, 0, 5) == []  # nobody has played yet
    for n in range(20):  # pauses as long as the worst real one
        assert run(dog, 10 + n, 10.7 + n, polls=5) == [] and run(dog, 10.7 + n, 10.99 + n) == []


def test_outage_nudge_then_one_replug():
    dog = G.Watchdog()
    run(dog, 0, 10, polls=5)
    assert [a for _, a in run(dog, 10, 12)] == ["nudge"]
    quiet = run(dog, 12, 60)
    assert [a for _, a in quiet] == ["replug"] and quiet[0][0] < 13
    assert run(dog, 60, 61, polls=5)[0][1].startswith("resumed")


def test_loading_game_gets_more_patience_once_xenia_was_told():
    dog = G.Watchdog()
    run(dog, 0, 10, polls=5)
    run(dog, 10, 11)
    dog.told(True)
    assert run(dog, 11, 17) == []
    assert run(dog, 17, 17.2, polls=5)[0][1].startswith("resumed 7")
    run(dog, 17.2, 30, polls=5)
    run(dog, 30, 31, attached=False)
    assert run(dog, 31, 32, attached=False)[0][1] == "replug"  # driver dropped us: hurry


class FakeBridge:
    state = "on"

    def __init__(self):
        self.replugs = 0

    def replug(self):
        self.replugs += 1


class FakeXenia:
    """Copies Canary's logic: any removal closes the portal, any arrival reopens it."""

    def __init__(self):
        self.has_portal, self.hears_us, self.drops = True, True, 0

    def listen(self, callback):
        self.report = callback

    def stop(self):
        pass

    def xenia_windows(self):
        return [1]

    def announce_arrival(self):
        if self.hears_us:
            self.has_portal = True
        return self.hears_us

    def device_leaves(self, name):
        self.has_portal = False
        self.drops += 1
        self.report(False, name)


def test_controller_going_to_sleep_mid_game(shm_file):
    host, client = SharedPortal(), SharedPortal()
    host.host_init(7, P.build(P.status_msg(1)))
    client.s.client_pid = 1
    xenia, bridge, notes = FakeXenia(), FakeBridge(), []
    guard = G.XeniaGuard(SharedPortal(), bridge, notes.append, windows=xenia)
    guard.start()
    stop, reads = threading.Event(), []

    def game():
        while not stop.is_set():
            if xenia.has_portal:
                client.client_read()
                reads.append(time.perf_counter())
            time.sleep(0.005)
    t = threading.Thread(target=game)
    t.start()
    try:
        wait_for(lambda: len(reads) > 250)
        for _ in range(5):
            xenia.device_leaves(r"\\?\USB#VID_045E&PID_028E#sleepy")
            wait_for(lambda: xenia.has_portal)
            time.sleep(0.5)
        gaps = [b - a for a, b in zip(reads, reads[1:])]
        assert max(gaps) < 0.3  # inside the game's own 300 ms patience
        assert bridge.replugs == 0 and sum("removed" in n for n in notes) == 5
        # Xenia cannot be told (say, it runs as administrator): replug instead.
        xenia.hears_us = False
        xenia.device_leaves(r"\\?\HID#something")
        wait_for(lambda: bridge.replugs == 1, 6)
        xenia.has_portal = True
        wait_for(lambda: any("again after" in n for n in notes))
    finally:
        stop.set()
        t.join()
        guard.stop()


def test_win32_code_at_least_refers_to_things_that_exist():
    """The Win32 part cannot run here; check it for typos in its own names."""
    tree = ast.parse(Path(G.__file__).read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_Windows")
    methods = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
    stored = {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute)
              and isinstance(n.ctx, ast.Store) and getattr(n.value, "id", "") == "self"}
    used = {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute)
            and isinstance(n.ctx, ast.Load) and getattr(n.value, "id", "") == "self"}
    assert used <= methods | stored
