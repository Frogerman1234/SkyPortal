"""Physical Xbox 360 portal: hot-plug monitor and a queue-based USB link."""
from __future__ import annotations

import errno
import logging
import queue
import threading

log = logging.getLogger(__name__)

# The two IDs Xenia Canary also looks for.
KNOWN_PORTALS = ((0x1430, 0x1F17), (0x24C6, 0xFA00))
# Our own virtual device carries this revision so we never "detect" ourselves.
VIRTUAL_BCD = 0x5350
READ_TIMEOUT_MS = 100
WRITE_TIMEOUT_MS = 500


class PhysicalLink:
    """Owns the USB handle. One thread reads into .inbox, one writes the outbox;
    .closed is set on unplug. Neither side ever waits on the other."""

    def __init__(self, dev, ep_in: int, ep_out: int, release=lambda: None) -> None:
        self.ids = (dev.idVendor, dev.idProduct)
        self.inbox: queue.SimpleQueue = queue.SimpleQueue()
        self.closed = threading.Event()
        self._outbox: queue.Queue = queue.Queue()
        self._dev, self._in, self._out, self._release = dev, ep_in, ep_out, release
        self._threads = [threading.Thread(target=t, name=n, daemon=True)
                         for t, n in ((self._reader, "usb-in"), (self._writer, "usb-out"))]
        for t in self._threads:
            t.start()

    def send(self, frame: bytes, droppable: bool = False) -> None:
        if droppable and self._outbox.qsize() > 64:
            return  # late speaker audio is worthless; commands are never dropped
        self._outbox.put(frame)

    def close(self) -> None:
        self.closed.set()
        self._outbox.put(None)

    def join(self) -> None:
        for t in self._threads:
            t.join(2)
        self._release()

    @staticmethod
    def _is_timeout(e) -> bool:
        return type(e).__name__ == "USBTimeoutError" or getattr(e, "errno", None) in (
            errno.ETIMEDOUT, 10060)

    def _reader(self) -> None:
        errors = 0
        while not self.closed.is_set():
            try:
                self.inbox.put(bytes(self._dev.read(self._in, 32, READ_TIMEOUT_MS)))
                errors = 0
            except Exception as e:  # usb.core.USBError; pyusb is optional at import
                if self._is_timeout(e):
                    continue
                errors += 1
                if errors >= 3 or getattr(e, "errno", None) == errno.ENODEV:
                    log.info("portal unplugged: %s", e)
                    self.close()
                self.closed.wait(0.02)

    def _writer(self) -> None:
        while (frame := self._outbox.get()) is not None:
            try:
                self._dev.write(self._out, frame, WRITE_TIMEOUT_MS)
            except Exception as e:
                if not self.closed.is_set():
                    log.warning("portal write failed: %s", e)


def open_portal(dev) -> PhysicalLink:
    import usb.util

    try:
        dev.get_active_configuration()
    except Exception:
        dev.set_configuration()
    intf = dev.get_active_configuration()[(0, 0)]
    usb.util.claim_interface(dev, 0)
    ep_in, ep_out = 0x81, 0x02
    for ep in intf:
        if usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_INTR:
            if ep.bEndpointAddress & 0x80:
                ep_in = ep.bEndpointAddress
            else:
                ep_out = ep.bEndpointAddress
    return PhysicalLink(dev, ep_in, ep_out, lambda: usb.util.dispose_resources(dev))


def _make_finder():
    import usb.core

    try:
        import libusb_package
        backend = libusb_package.get_libusb1_backend()
    except ImportError:
        backend = None  # pyusb then looks for a libusb-1.0.dll on PATH

    def find():
        return list(usb.core.find(
            find_all=True, backend=backend,
            custom_match=lambda d: (d.idVendor, d.idProduct) in KNOWN_PORTALS
            and d.bcdDevice != VIRTUAL_BCD))
    return find


class HotplugMonitor(threading.Thread):
    """Polls for a portal once a second, opens it and hands over the link.

    on_link(link) runs when a portal is ready and on_unlink(ids) after unplug;
    on_status(text) carries problems worth showing ("" clears them)."""

    def __init__(self, on_link, on_unlink, on_status, finder=None, opener=open_portal,
                 interval: float = 1.0) -> None:
        super().__init__(name="usb-hotplug", daemon=True)
        self._cb = (on_link, on_unlink, on_status)
        self._finder, self._opener, self._interval = finder, opener, interval
        self._quit = threading.Event()

    def stop(self) -> None:
        self._quit.set()
        if self.is_alive():
            self.join(5)

    def run(self) -> None:
        on_link, on_unlink, on_status = self._cb
        try:
            finder = self._finder or _make_finder()
        except ImportError as e:
            on_status(f"Physical portals disabled: {e}. Run pip install -r requirements.txt.")
            return
        link, message = None, ""
        while not self._quit.is_set():
            problem = ""
            if link and link.closed.is_set():
                link.join()
                on_unlink(link.ids)
                link = None
            elif not link:
                try:
                    found = finder()
                except Exception as e:  # e.g. no libusb backend
                    found, problem = [], f"USB scan failed: {e}"
                if found:
                    try:
                        link = self._opener(found[0])
                        on_link(link)
                    except Exception as e:
                        problem = (f"Portal found but could not be opened ({e}). Give it the "
                                   "WinUSB driver with Zadig, and start this app before Xenia.")
            if problem != message:
                message = problem
                on_status(problem)
            self._quit.wait(0.1 if link else self._interval)
        if link:
            link.close()
            link.join()
