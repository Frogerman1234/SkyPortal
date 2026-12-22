"""Compiles the real C header and runs it against the Python side."""
import ctypes
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from portal_app import protocol as P
from portal_app.shared_portal import SharedPortal, SharedPortalStruct
from portal_app.worker import PortalWorker

NATIVE = Path(__file__).resolve().parent.parent / "native"
CC = shutil.which("gcc") or shutil.which("clang")

HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <fcntl.h>
#include <sys/mman.h>
#include "shared_portal.h"
#define F(n) printf("%s %zu\n", #n, offsetof(SharedPortal, n));
int main(int argc, char **argv) {
    if (argc == 1) {
        F(magic) F(version) F(connected) F(mode) F(heartbeat) F(seq_offset) F(out_head)
        F(out_tail) F(in_head) F(in_tail) F(status_index) F(status_polls) F(out_dropped)
        F(client_pid) F(late_count) F(worst_ms) F(status) F(out_ring) F(in_ring)
        return 0;
    }
    SharedPortal *sp = mmap(0, SP_TOTAL_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED,
                            open(argv[1], O_RDWR), 0);
    unsigned total = atoi(argv[2]), sent = 0, got = 0, status = 0;
    uint8_t f[32], q[32] = {0x0B, 0x14, 'M'};
    if (!sp_ready(sp)) return 2;
    while (got < total) {
        /* Keep under 200 requests in flight so neither ring can overflow. */
        if (sent < total && sent - got < 200) { q[3] = (uint8_t)sent; sent += sp_push_out(sp, q, 5); }
        sp_read_frame(sp, f);
        if (f[2] == 'M') { if (f[3] != (uint8_t)got || f[5] != 0x19) return 3; got++; }
        else if (f[2] == 'S') { if (f[7] != (uint8_t)sp->status_polls) return 4;
            /* The test publishes only words whose four bytes are equal. */
            if (f[3] != f[4] || f[4] != f[5] || f[5] != f[6]) return 5; status++; }
        else return 6;
    }
    printf("%u\n", status);
    return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not CC:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("c")
    (d / "h.c").write_text(HARNESS)
    subprocess.run([CC, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-Wno-misleading-indentation", f"-I{NATIVE}",
                    str(d / "h.c"), "-o", str(d / "h")], check=True)
    return str(d / "h")


def test_layout_matches(harness):
    lines = subprocess.run([harness], capture_output=True, text=True, check=True).stdout
    for line in lines.splitlines():
        name, offset = line.split()
        assert getattr(SharedPortalStruct, name).offset == int(offset), name
    assert ctypes.sizeof(SharedPortalStruct) == 0x4400


def test_c_client_against_python_worker(harness, shm_file):
    worker = PortalWorker(SharedPortal(), b"\x01\x28")
    stop = threading.Event()
    worker._publish = lambda now: None

    def churn():
        n = 0
        while not stop.is_set():
            n = (n + 1) & 0xFF
            worker.shm.host_publish_status(P.build(P.status_msg(n * 0x01010101)))
    worker.start()
    t = threading.Thread(target=churn)
    t.start()
    try:
        r = subprocess.run([harness, str(shm_file), "20000"], capture_output=True, text=True, timeout=120)
        assert r.returncode == 0 and int(r.stdout) > 0
    finally:
        stop.set()
        t.join()
        worker.stop()


def test_stalled_app_never_blocks_the_client(shm_file):
    host, client = SharedPortal(), SharedPortal()
    host.host_init(7, P.build(P.status_msg(0)))
    start = time.perf_counter()
    for _ in range(300):
        client.client_push(b"\x0b\x14Q")
    frames = [client.client_read() for _ in range(300)]
    assert time.perf_counter() - start < 1
    assert host.s.out_dropped == 300 - 256
    assert [f[7] for f in frames] == [(i + 1) & 0xFF for i in range(300)]
    host.host_close()
    assert not client.client_ready()


def test_counters_wrap(shm_file):
    host, client = SharedPortal(), SharedPortal()
    host.s.out_head = host.s.out_tail = host.s.in_head = host.s.in_tail = 0xFFFFFFF0
    host.host_init(7, bytes(32))
    for i in range(64):
        client.client_push(bytes([i]))
        assert host.host_pop()[0] == i
        assert host.host_push_reply(bytes([i + 1]))
        assert client.client_read()[0] == i + 1
