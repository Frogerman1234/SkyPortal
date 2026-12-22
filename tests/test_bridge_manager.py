import os
import sys

import pytest
from conftest import wait_for

from portal_app.bridge_manager import BridgeManager
from portal_app.shared_portal import SharedPortal


@pytest.mark.skipif(sys.platform == "win32", reason="uses a stand-in usbip script")
def test_connect_switch_identity_disconnect(shm_file, tmp_path, monkeypatch):
    log = tmp_path / "calls"
    exe = tmp_path / "usbip"
    exe.write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\necho "$@" >> {log}\necho "successfully attached to port 3"\n')
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    SharedPortal()
    m = BridgeManager(lambda s, t: None)
    m.connect()
    wait_for(lambda: m.state == "on", 20)
    first = m._proc
    m.avoid((0x24C6, 0xFA00))  # not ours: nothing happens
    m.avoid((0x1430, 0x1F17))  # a real portal took our IDs
    wait_for(lambda: m.state == "on" and m._proc not in (None, first), 20)
    assert m.identity == (0x24C6, 0xFA00) and "FA00" in m._proc.args
    second = m._proc
    m.replug()  # same process, new plug-in
    wait_for(lambda: log.read_text().count("attach -r") == 3, 20)
    m._pool.submit(lambda: None).result()
    assert m._proc is second and m.state == "on"
    m.shutdown()
    assert m.state == "off" and first.returncode is not None
    assert log.read_text().splitlines() == ["attach -r 127.0.0.1 -b 1-1", "detach -p 3"] * 3


def test_missing_driver_is_explained(monkeypatch):
    monkeypatch.setattr("portal_app.bridge_manager.find_usbip", lambda: None)
    seen = []
    m = BridgeManager(lambda s, t: seen.append((s, t)))
    m.connect()
    m._pool.shutdown(wait=True)
    assert seen[-1][0] == "error" and "usbip-win2" in seen[-1][1]
