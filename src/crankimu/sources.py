"""Low-level connections: USB serial, Bluetooth (Nordic UART) and a simulated board.

Each source calls two functions you give it, from a background thread:
    on_line(text)                 every line the board sends
    on_status(kind, state, text)  state is "wait" (connecting), "on" or "off"
Most people want crankimu.connect() instead, which wraps these.
"""
import asyncio
import glob
import logging
import math
import random
import sys
import threading
import time

from .protocol import DEFAULT_NAME, NUS, NUS_RX, NUS_TX

log = logging.getLogger("crank")
ulog, blog, mlog = log.getChild("usb"), log.getChild("ble"), log.getChild("demo")


def find_ports():
    """Serial ports that look like the board, best guess first."""
    if sys.platform == "darwin":
        pats = ["/dev/cu.usbmodem*"]
    elif sys.platform.startswith("win"):
        try:
            from serial.tools import list_ports
            return [p.device for p in list_ports.comports() if p.vid == 0x239A] + \
                   [p.device for p in list_ports.comports() if p.vid != 0x239A]
        except ImportError:
            return []
    else:
        pats = ["/dev/ttyACM*", "/dev/ttyUSB*"]
    return sorted(p for pat in pats for p in glob.glob(pat))


class UsbSource:
    kind = "usb"

    def __init__(self, on_line, on_status, port=None):
        self.on_line, self.on_status = on_line, on_status
        self.port = port
        self.stopping = False
        self.ser = None
        self.device = None

    def start(self):
        import serial
        ports = [self.port] if self.port else find_ports()
        if not ports:
            raise RuntimeError("No board on USB. Plug it in with a data cable.")
        self.device = ports[0].replace("/dev/cu.", "").replace("/dev/", "")
        try:
            self.ser = serial.Serial(ports[0], 115200, timeout=0.3)
        except Exception as e:  # port busy (Thonny open?) etc.
            raise RuntimeError(f"Can't open {self.device}. Close Thonny or other serial apps. ({e})")
        threading.Thread(target=self._run, daemon=True, name="USB").start()
        ulog.info("opened %s", ports[0])
        self.on_status("usb", "on", f"Connected over USB · {self.device}")

    def _run(self):
        buf = b""
        try:
            while not self.stopping:
                d = self.ser.read(256)
                if d:
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.on_line(line.decode(errors="replace"))
        except Exception as e:
            if not self.stopping:
                ulog.warning("read stopped: %s", e)
                self.on_status("usb", "off", "USB disconnected")
        finally:
            try:
                self.ser.close()
            except Exception:
                pass

    def send(self, text):
        if self.ser:
            self.ser.write((text + "\r\n").encode())

    def stop(self):
        self.stopping = True


class BleSource:
    """Bluetooth through bleak. On macOS, run from the Terminal app: macOS stops
    programs started elsewhere (an editor's terminal) when they use Bluetooth."""
    kind = "ble"

    def __init__(self, on_line, on_status, name=DEFAULT_NAME, timeout=15):
        self.on_line, self.on_status = on_line, on_status
        self.name, self.timeout = name, timeout
        self.stopping = False
        self.loop = None
        self.stop_evt = None
        self.device = name
        self.client = None

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True, name="Bluetooth").start()
        self.on_status("ble", "wait", f"Searching for {self.name}…")

    async def _main(self):
        from bleak import BleakClient, BleakScanner
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(
            lambda _l, ctx: blog.error("asyncio: %s", ctx.get("message"), exc_info=ctx.get("exception")))
        self.stop_evt = asyncio.Event()
        try:
            blog.info("scanning for %s", self.name)
            dev = await BleakScanner.find_device_by_filter(
                lambda d, ad: (d.name or ad.local_name or "").startswith(self.name)
                or NUS in [u.lower() for u in ad.service_uuids],
                timeout=self.timeout)
            if self.stopping:
                return
            if dev is None:
                self.on_status("ble", "off", f"{self.name} not found. Is the board on and not connected elsewhere?")
                return
            self.device = dev.name or self.name
            blog.info("found %s (%s)", self.device, dev.address)
            self.on_status("ble", "wait", f"Connecting to {self.device}…")
            buf = ""

            def on_data(_, data):
                nonlocal buf
                buf += data.decode(errors="ignore")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    self.on_line(line)

            async with BleakClient(dev, disconnected_callback=lambda c: self.stop_evt.set()) as client:
                await client.start_notify(NUS_TX, on_data)
                self.client = client
                self.on_status("ble", "on", f"Connected over Bluetooth · {self.device}")
                await self.stop_evt.wait()
                self.client = None
            if not self.stopping:
                self.on_status("ble", "off", "Bluetooth disconnected")
        except Exception as e:
            if not self.stopping:
                blog.exception("Bluetooth error")
                self.on_status("ble", "off", f"Bluetooth error: {e}")

    def send(self, text):
        if self.client and self.loop:
            asyncio.run_coroutine_threadsafe(
                self.client.write_gatt_char(NUS_RX, (text + "\n").encode(), response=False), self.loop)

    def stop(self):
        self.stopping = True
        if self.loop and self.stop_evt:
            self.loop.call_soon_threadsafe(self.stop_evt.set)


class DemoSource:
    """A simulated board: cadence, phase, and answers to calibration commands."""
    kind = "demo"
    device = "Simulated"

    def __init__(self, on_line, on_status):
        self.on_line, self.on_status = on_line, on_status
        self.revs, self.angle, self.t0 = 0, 0.0, 0.0
        self.cal = {"still": False, "spin": False, "zero": False}
        self.power = (60.0, "friction")
        self.spinning_until = 0.0
        self.stopping = False
        self.lock = threading.Lock()

    def start(self):
        self.t0 = time.monotonic()
        threading.Thread(target=self._run, daemon=True, name="Demo").start()
        self.on_status("demo", "on", "Demo signal")

    def _run(self):
        while not self.stopping:
            self._tick()
            time.sleep(0.1)

    def _tick(self):
        t = time.monotonic() - self.t0
        target = 0 if t < 3 else 78 + 14 * math.sin(t / 9) + 6 * math.sin(t / 2.3)
        if time.monotonic() < self.spinning_until:
            target = 30
        rpm = max(0.0, target + (random.random() - 0.5) * 4) if target else 0.0
        with self.lock:
            before = math.floor(self.angle / 360)
            self.angle += rpm * 6 * 0.1
            self.revs += math.floor(self.angle / 360) - before
            line = f"{rpm:.1f},{self.revs},{self.angle % 360:.1f}"
        self.on_line(line)

    def _later(self, delay, fn):
        t = threading.Timer(delay, fn)
        t.daemon = True
        t.start()

    def _reply(self, text, delay=0.0):
        self._later(delay, lambda: self.on_line(text))

    def _done(self, step):
        with self.lock:
            self.cal[step] = True
            if step == "spin":
                self.cal["zero"] = False
            if step == "zero":
                self.angle = math.ceil(self.angle / 360) * 360
        self.on_line(f"cal: {step} ok")

    def send(self, text):
        c = text.strip().lower()
        mlog.info("sent %r", text)
        if c.startswith("power"):
            args = c[5:].split()
            if not args or args == ["?"]:
                self._reply("power: %.0f W at 60 rpm, %s" % self.power)
                return
            w, k = self.power
            try:
                for a in args:
                    if a in ("friction", "magnetic"):
                        k = a
                    else:
                        w = float(a)
            except ValueError:
                self._reply("power: use 'power 60', 'power friction', 'power 80 magnetic' or 'power ?'")
                return
            self.power = (w, k)
            self._reply("power: %.0f W at 60 rpm, %s, saved" % self.power)
        elif c == "cal ?":
            self._reply("cal: " + ", ".join(f"{k} {'done' if v else 'not done'}" for k, v in self.cal.items()))
        elif c == "cal clear":
            self.cal = dict.fromkeys(self.cal, False)
            self._reply("cal: cleared. still not done, spin not done, zero not done")
        elif c in ("cal still", "cal spin", "cal zero"):
            step = c[4:]
            if step == "zero" and not self.cal["spin"]:
                self._reply("cal: zero failed, do the spin step first")
                return
            self._reply(f"cal: {step} started")
            if step == "spin":
                self.spinning_until = time.monotonic() + 4
                for i in range(1, 4):
                    self._reply(f"cal: spin {i * 180}", i)
            self._later({"still": 2.0, "spin": 4.0, "zero": 0.6}[step], lambda: self._done(step))
        else:
            self._reply(f"cal: unknown command {text!r}")

    def stop(self):
        self.stopping = True
