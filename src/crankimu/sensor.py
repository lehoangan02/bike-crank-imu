"""The simple way to read the crank sensor from your own code."""
import logging
import queue
import threading

from .protocol import CAL_STEPS, DEFAULT_NAME, clean, is_message, parse_line
from .sources import BleSource, DemoSource, UsbSource

log = logging.getLogger("crank")
_END = object()


class Sensor:
    """A connection to the board. Iterate it for Readings:

        with crankimu.connect("ble") as s:
            for r in s:
                print(r.rpm, r.revs, r.phase)

    Status and calibration lines ("status: ...", "cal: ...") go to on_message(text)
    if you pass one, and are kept in .messages (the last 100).
    """

    def __init__(self, kind="usb", *, name=DEFAULT_NAME, port=None, on_message=None, timeout=20.0):
        if kind not in ("usb", "ble", "demo"):
            raise ValueError('kind must be "usb", "ble" or "demo"')
        self.kind, self.timeout = kind, timeout
        self.on_message = on_message
        self.messages = []
        self.state, self.status_text = "off", ""
        self._q = queue.Queue(maxsize=2000)
        self._changed = threading.Event()
        self._closed = False
        if kind == "usb":
            self.source = UsbSource(self._line, self._status, port=port)
        elif kind == "ble":
            self.source = BleSource(self._line, self._status, name=name)
        else:
            self.source = DemoSource(self._line, self._status)

    # ---- opening and closing
    def open(self):
        """Connect, waiting until the board answers. Raises ConnectionError if it can't."""
        self.source.start()
        while self.state != "on":
            self._changed.clear()
            if self.state == "off" and self.status_text:
                raise ConnectionError(self.status_text)
            if not self._changed.wait(self.timeout):
                self.close()
                raise ConnectionError(f"No connection after {self.timeout:g} s ({self.status_text})")
        return self

    def close(self):
        if not self._closed:
            self._closed = True
            self.source.stop()
            self._put(_END)

    def __enter__(self):
        return self if self.state == "on" else self.open()

    def __exit__(self, *exc):
        self.close()

    @property
    def device(self):
        return getattr(self.source, "device", None)

    # ---- reading
    def __iter__(self):
        while True:
            r = self._q.get()
            if r is _END:
                return
            yield r

    def read(self, timeout=None):
        """The next Reading, or None after timeout seconds or once disconnected."""
        try:
            r = self._q.get(timeout=timeout)
        except queue.Empty:
            return None
        if r is _END:
            self._put(_END)  # keep later reads ending too
            return None
        return r

    # ---- talking to the board
    def send(self, command):
        """Send a raw command line, e.g. "cal ?"."""
        self.source.send(command)

    def calibrate(self, step):
        """Start a calibration step: "still", "spin" or "zero" (do them in that order).
        The board answers with "cal: <step> ok" or "cal: <step> failed, ..." messages."""
        if step not in CAL_STEPS + ("?", "clear"):
            raise ValueError(f"step must be one of {CAL_STEPS + ('?', 'clear')}")
        self.send(f"cal {step}")

    def set_power(self, watts_at_60=None, resistance=None):
        """Set the board's estimated power: watts at 60 rpm, and "friction" or "magnetic"."""
        parts = [str(watts_at_60)] if watts_at_60 is not None else []
        if resistance is not None:
            parts.append(resistance)
        self.send("power " + (" ".join(parts) or "?"))

    # ---- callbacks from the source thread
    def _put(self, item):
        try:
            self._q.put_nowait(item)
        except queue.Full:  # nobody is reading: drop the oldest
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            self._q.put_nowait(item)

    def _line(self, raw):
        r = parse_line(raw)
        if r is not None:
            self._put(r)
        elif is_message(raw):
            text = clean(raw)
            self.messages = (self.messages + [text])[-100:]
            log.info("%s", text)
            if self.on_message:
                self.on_message(text)

    def _status(self, kind, state, text):
        was = self.state
        self.state, self.status_text = state, text
        self._changed.set()
        if state == "off" and was == "on":
            self.close()


def connect(kind="usb", **kwargs):
    """Open a Sensor: kind is "usb", "ble" (Bluetooth) or "demo" (no board needed).
    Keyword arguments: name= (Bluetooth name), port= (serial port), on_message=, timeout=."""
    return Sensor(kind, **kwargs).open()
