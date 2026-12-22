# Technical notes

## Why there is a bridge as well as a DLL

Canary talks to the portal through a libusb that is compiled into `xenia_canary.exe`.
That libusb:

1. finds devices through the Windows device tree, so a DLL cannot invent one, and
2. loads `C:\Windows\System32\winusb.dll` by its full path, so a copy next to the exe is ignored.

(Sources: `src/xenia/hid/portal/hardware_portal.cc` in xenia-canary and
`load_system_library` in libusb's `windows_common.c`.)

So there are two clients for the same shared memory:

| Client | Use it for |
|---|---|
| **USB/IP bridge** (`portal_app/usbip_bridge.py`) | Stock Xenia Canary. Windows sees a real USB portal. |
| **`winusb.dll` proxy** (`native/`) | A host that loads `winusb.dll` by plain name. |

Use one at a time. Each ring allows one client.

## Logs

Every session is recorded to `logs/portal_txrx_YYYYMMDD_HHMMSS.log` next to the app (or in
`%LOCALAPPDATA%\SkyPortal\logs` if that folder is read-only). Files roll over at 25 MB and only the
newest five are kept. `logs/skyportal.log` has full error tracebacks.

They are plain text, one record per line, with fixed columns:

    date time dir path cmd slot seq count summary | 32 raw bytes in hex

    grep ' EVT ' FILE                 errors, slow answers, connection changes
    grep -v ' CACHED_S ' FILE         everything except idle status polls
    awk '$5=="W"' FILE                every figure write
    awk '$5=="Q" && $6==0' FILE       reads of slot 0
    grep '| 0B 14 52' FILE            frames by their raw bytes
    tail -f FILE | grep ' EVT '       watch a running session

- `--devmode` or `Ctrl+Shift+D` opens the live view. Without either it stays hidden.
- `EVT` rows are remarks from the app: errors, connection changes, slow USB answers, and the game
  resetting the portal, which is how a disconnect looks from this side.
- Unchanged `S` polls share one line: `x250` is the count and `(until ...)` the time of the last one. A long run is written every
  30 seconds. Speaker audio is collapsed too and keeps only its first frame.
- Times are when the packet worker handled a frame, accurate to a few milliseconds. `CACHED_S` rows
  are counted from the client's own counter.

## Dropped connections

Xenia Canary closes its portal when *any* device leaves the PC, such as a controller going to sleep,
and looks again only when a device arrives. SkyPortal watches for that and tells Xenia to look again
at once. If Xenia still stays quiet, it replugs the virtual portal by itself. `EVT` rows in the log
name the device that left. See `portal_app/guard.py`.

## Timing

Xenia waits up to 100 ms for each portal read and treats a timeout as an empty read. SkyPortal
answers from a separate high-priority process that keeps serving the last status even if the window
is busy. If a game drops the portal, look for `EVT` rows near that moment, then try another
`status_ms` (1 to 50, default 4) in `%LOCALAPPDATA%\SkyPortal\settings.json` with the app closed.

## Build the DLL (optional)

    native\build_msvc.bat      cl /O2 /W3 /MT /LD winusb_proxy.c /Fe:winusb.dll /link /DEF:winusb.def
    native\build_mingw.bat     gcc -m64 -O2 -shared -static -o winusb.dll winusb_proxy.c winusb.def

It exports the 20 common WinUSB functions. Isochronous calls are not forwarded.

## Layout

    native/shared_portal.h        shared-memory contract (frozen)
    native/winusb_proxy.c, .def   winusb.dll proxy
    portal_app/shared_portal.py   the same contract in ctypes + mmap
    portal_app/protocol.py        frames, slot bits, CRC
    portal_app/profiles.py        six games: reset IDs, allowed figures, slots
    portal_app/catalog.py         JSON catalog loader (data/catalog.json, 702 entries)
    portal_app/figures.py         1,024-byte images, background saving
    portal_app/virtual_portal.py  emulated portal and slot transitions
    portal_app/arbiter.py         pass-through: reply ownership, own Q reads, status pacing
    portal_app/physical.py        hot-plug monitor and USB threads
    portal_app/worker.py          the packet loop
    portal_app/usbip_bridge.py    virtual USB device for stock Canary (own process)
    portal_app/bridge_manager.py  starts the bridge, runs usbip.exe
    portal_app/controller.py      app logic without Qt
    portal_app/guard.py           keeps Xenia attached
    portal_app/packetlog.py       always-on packet recorder
    portal_app/driver_setup.py    pinned driver download
    packaging/, build_exe.bat     installer build
    portal_app/hotkeys.py         RegisterHotKey thread
    portal_app/ui/                PySide6 window
    tests/                        python -m pytest tests

## Where this differs from the original spec

- **Header.** Wired Xbox 360 frames are `0B 14` plus a 30-byte message; speaker audio is `0B 17`.
  The spec left this out. Frames without the header are also accepted.
- **IN endpoint** is `0x81` on the bus (endpoint 1, direction IN).
- **Status pacing.** The DLL answers every read at once, as specified. The bridge sends replies at
  once but status frames at most every 4 ms, like hardware, so a game that reads until the portal
  goes quiet cannot spin. Change it with `--status-ms`.
- **Python is in the USB path** with the bridge, in a separate process from the window. Canary's own
  100 ms USB timeout bounds any stall.
- **`J` and `M`** are answered. Trap Team sends them, and they are not in the spec.
- **Two USB IDs.** Canary looks for `1430:1F17`, then `24C6:FA00`. If a physical portal uses the
  first, the virtual one moves to the second, so the two never compete.
- **Slot names** (Trap, Vehicle, Creation Crystal) are this app's layout. On the wire a slot is only
  a number.
- **The log writer runs at normal priority**, not low. Python threads share one lock, so a paused
  low-priority thread could stall the packet worker.
- **Block 0** ignores writes, as on a real tag.
