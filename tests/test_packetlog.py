import shutil
import subprocess
import time
from datetime import datetime

import pytest
from conftest import wait_for

from portal_app import packetlog as L
from portal_app import protocol as P
from portal_app.controller import Controller
from portal_app.figures import Figure, blank_image
from portal_app.physical import PhysicalLink
from portal_app.shared_portal import SharedPortal
from test_passthrough import FakePortal


def read(folder):
    """Parses the files the way a shell script would: by column."""
    rows = []
    for f in sorted(folder.glob(L.PATTERN)):
        assert b"\r" not in f.read_bytes()
        for line in f.read_text("utf-8").splitlines():
            if line.startswith("#"):
                continue
            left, raw = line.split("|")
            date, clock, direction, path, cmd, slot, seq, count, summary = left.split(None, 8)
            rows.append({"at": datetime.fromisoformat(f"{date} {clock}"), "dir": direction,
                         "path": path, "cmd": cmd, "slot": slot, "seq": seq,
                         "count": int(count[1:]), "summary": summary.strip(), "hex": raw.strip()})
    return rows


def seconds(row, log):
    return round((row["at"] - log.start_time).total_seconds(), 1)


def status(word, seq=0):
    f = bytearray(P.build(P.status_msg(word)))
    f[7] = seq
    return bytes(f)


@pytest.fixture
def plog(tmp_path):
    log = L.PacketLog(tmp_path / "logs")
    yield log
    log.stop()


def test_idle_polls_collapse_and_order_is_kept(plog, tmp_path):
    t = plog._t0
    for i in range(1000):
        plog.put(t + i * 0.004, L.RX, L.CACHED_S, status(1, i & 0xFF))
        if i % 2:  # speaker audio in between must not break the run
            plog.put(t + i * 0.004, L.TX, L.VIRTUAL, b"\x0b\x17" + bytes([i & 0xFF]) * 30)
    plog.put(t + 5, L.TX, L.VIRTUAL, P.build(b"C\xff\x80\x00"))
    plog.put(t + 6, L.RX, L.CACHED_S, status(1), 7)
    plog.put(t + 7, L.RX, L.CACHED_S, status(3))
    plog._drain(final=True)
    rows = read(tmp_path / "logs")
    assert [(r["cmd"], r["count"]) for r in rows] == [
        ("S", 1000), ("0x17", 500), ("C", 1), ("S", 7), ("S", 1)]
    assert seconds(rows[0], plog) == 0 and "(until " in rows[0]["summary"]
    assert rows[2]["summary"] == "#FF8000" and rows[2]["hex"].startswith("0B 14 43 FF 80 00") and len(rows[2]["hex"]) == 95
    assert sum(r.get("repeat_count", 0) for r in plog.live if r["cmd"] == "S") == 1008


def test_long_idle_is_checkpointed(plog, tmp_path):
    for i in range(41):
        plog.put(plog._t0 + i, L.RX, L.CACHED_S, status(0), 250)
        plog._drain()
    assert [r["count"] for r in read(tmp_path / "logs")] == [31 * 250]


def test_five_files_at_most(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    for n in range(8):
        (folder / f"portal_txrx_2020010{n + 1}_000000.{'jsonl' if n < 6 else 'log'}").write_text("# old\n")
    (folder / "keep.txt").write_text("mine")
    log = L.PacketLog(folder, max_bytes=2000)
    log.put(log._t0, L.TX, L.VIRTUAL, P.build(b"R"))
    log._drain()
    names = sorted(p.name for p in folder.glob("portal_txrx_*"))
    assert len(names) == 5 and names[0] == "portal_txrx_20200105_000000.jsonl"
    for i in range(200):
        log.put(log._t0 + i, L.TX, L.VIRTUAL, P.build(bytes((0x51, 0x10, i % 64))))
        log._drain()
        assert len(list(folder.glob("portal_txrx_*"))) <= 5
    log._file.close()
    files = sorted(folder.glob(L.PATTERN))
    assert all(p.stat().st_size <= 2000 for p in files) and (folder / "keep.txt").exists()
    assert seconds(read(folder)[-1], log) == 199  # newest survives, in order
    times = [r["at"] for r in read(folder)]
    assert times == sorted(times)


def test_overflow_drops_oldest_and_says_so(plog, tmp_path):
    for i in range(5000):
        plog.put(plog._t0 + i, L.TX, L.VIRTUAL, P.build(bytes((0x51, 0x10, i % 64))))
    plog._drain()
    rows = read(tmp_path / "logs")
    assert seconds(rows[0], plog) == 904 and "904 records lost" in rows[-1]["summary"]


def test_disk_trouble_never_reaches_the_worker(tmp_path):
    (tmp_path / "logs").write_text("a file, not a folder")
    errors = []
    log = L.PacketLog(tmp_path / "logs", errors.append)
    log.start()
    for _ in range(3):
        log.put(time.perf_counter(), L.TX, L.VIRTUAL, P.build(b"R"))
        time.sleep(0.3)
    log.stop()
    assert len(errors) == 1


def test_enqueue_is_cheap(plog):
    frame, now = status(1), time.perf_counter()
    start = time.perf_counter()
    for _ in range(100_000):
        plog.put(now, L.RX, L.CACHED_S, frame)
    assert (time.perf_counter() - start) / 100_000 < 20e-6


def test_real_session_with_physical_portal(shm_file, tmp_path):
    ctl = Controller(tmp_path / "home", monitor=False, log_folder=tmp_path / "logs")
    client = SharedPortal()
    client.client_push(P.build(b"R"))
    client.client_push(P.build(b"A\x01"))
    wait_for(lambda: client.client_read()[2] == ord("A"))
    portal = FakePortal()
    portal.vp.place(0, Figure("x", blank_image(16, 0)))
    ctl.worker.attach_link(PhysicalLink(portal, 0x81, 0x02))
    wait_for(lambda: client.client_read() and ctl.worker.view.slots[0].variant is not None)
    time.sleep(0.4)
    client.client_push(P.build(b"Q\x10\x05"))
    wait_for(lambda: client.client_read()[2] == ord("Q"))
    client.client_push(P.build(b"R"))
    wait_for(lambda: client.client_read()[2] == ord("R"))
    ctl.shutdown()  # must flush without waiting for the timer
    rows = read(tmp_path / "logs")
    seen = {(r["dir"], r["path"], r["cmd"]) for r in rows}
    assert {("TX", "VIRTUAL", "R"), ("RX", "VIRTUAL", "R"), ("RX", "CACHED_S", "S"),
            ("INT", "PASSTHRU", "Q"), ("TX", "PASSTHRU", "Q"), ("RX", "PASSTHRU", "Q")} <= seen
    ours = [r for r in rows if r["dir"] == "INT" and r["cmd"] == "Q" and "figure 16" in r["summary"]]
    assert ours and not any("figure 16" in r["summary"] for r in rows if r["dir"] == "RX")
    assert any("saw a disconnect" in r["summary"] for r in rows)
    assert any("Portal ID 01 28 (Spyro's Adventure)" == r["summary"] for r in rows)


def test_app_errors_land_in_the_same_file(shm_file, tmp_path):
    ctl = Controller(tmp_path / "home", monitor=False, log_folder=tmp_path / "logs")
    ctl.worker.post(lambda: 1 / 0)  # a crash inside the packet worker
    ctl.store.path("00016_00000").write_bytes(b"broken")
    ctl.place(ctl.catalog.by_key["00016_00000"])
    client = SharedPortal()
    client.client_push(P.build(b"R"))
    wait_for(lambda: client.client_read()[2] == ord("R"))  # and it kept running
    ctl.shutdown()
    text = [r["summary"] for r in read(tmp_path / "logs") if r["cmd"] == "EVT"]
    assert any("ZeroDivisionError" in t for t in text)
    assert any("Could not load Spyro" in t and "damaged" in t for t in text)


@pytest.mark.skipif(not (shutil.which("grep") and shutil.which("awk")), reason="needs grep and awk")
def test_readme_shell_recipes(plog, tmp_path):
    t = plog._t0
    plog.put(t, L.RX, L.CACHED_S, status(1), 50)
    plog.put(t + 1, L.TX, L.VIRTUAL, P.build(b"W\x11\x08" + b"z" * 16))
    plog.put(t + 2, L.TX, L.VIRTUAL, P.build(b"Q\x12\x01"))
    plog.note("ERROR: two\nlines | with a pipe")
    plog._drain(final=True)
    path = str(next((tmp_path / "logs").glob("*.log")))

    def sh(*cmd):
        return subprocess.run([*cmd, path], capture_output=True, text=True, check=True).stdout.splitlines()
    assert len([x for x in sh("grep", " EVT ") if x[0] != "#"]) == 1
    assert "two lines / with a pipe" in sh("grep", "ERROR")[0]
    assert len([x for x in sh("grep", "-v", " CACHED_S ") if x[0] != "#"]) == 3
    assert sh("awk", '$5=="W" {print $6, $8}') == ["1 x1"]
    assert len(sh("grep", "| 0B 14 51 12")) == 1
    assert sh("awk", "-F|", '!/^#/ && $1 ~ / W / {print $2}')[0].split()[2] == "57"


def test_only_a_reset_within_one_connection_is_suspicious(shm_file, tmp_path):
    ctl = Controller(tmp_path / "home", monitor=False, log_folder=tmp_path / "logs")
    client = SharedPortal()

    def ask(msg):
        client.client_push(P.build(msg))
        wait_for(lambda: client.client_read()[2] == msg[0])
    for pid in (11, 22):  # Xenia restarted on a new connection: not worth a remark
        client.s.client_pid = pid
        ask(b"R")
        ask(b"A\x01")
    client.client_push(P.build(b"S"))
    ask(b"R")
    ctl.shutdown()
    rows = read(tmp_path / "logs")
    assert sum("saw a disconnect" in r["summary"] for r in rows) == 1
    assert any(r["dir"] == "TX" and r["summary"] == "Status request" for r in rows)
