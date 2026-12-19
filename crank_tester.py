"""Crank Tester: native macOS-style testing app for the bike crank IMU.

Reads "rpm,revs,phase" lines from the board over USB (pyserial) or Bluetooth
(bleak, Nordic UART) and shows live cadence, crank phase, a chart, a log and
simple checks. Calibrate (Cmd-K) sends "cal ..." commands back to the board.

    pip install PySide6-Essentials pyserial bleak
    python3 crank_tester.py

Run it from the Terminal app (or double-click "Crank Tester.command") so macOS
lets it use Bluetooth.
"""
import asyncio
import csv
import glob
import math
import os
import random
import re
import sys
import threading
import time

import PySide6

# Anaconda ships a qt.conf next to python that points Qt at its own (older)
# plugins, so PySide6 can't find its macOS plugin. Point it back.
os.environ["QT_PLUGIN_PATH"] = os.path.join(os.path.dirname(PySide6.__file__), "Qt", "plugins")

from PySide6.QtCore import (QByteArray, QEasingCurve, QObject, QPointF,
                            QPropertyAnimation, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import (QAction, QColor, QFont, QGuiApplication, QIcon,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QFileDialog,
                               QFrame, QGraphicsDropShadowEffect,
                               QGraphicsOpacityEffect, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QMainWindow,
                               QPushButton, QSizePolicy, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

NUS = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # board -> computer
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # computer -> board
# "rpm,revs" (old firmware) or "rpm,revs,phase"
LINE_RE = re.compile(r"(-?\d+(?:\.\d+)?),(\d+)(?:,(\d+(?:\.\d+)?))?\s*$")  # rpm < 0 = backward
ANSI_RE = re.compile(r"\x1b\][^\x1b\x07]*(?:\x1b\\|\x07)|\x1b\[[0-9;]*[A-Za-z]")

# ---------------------------------------------------------------- colours
LIGHT = dict(
    accent="#007AFF", green="#28CD41", orange="#FF9500", red="#FF3B30",
    green_t="#248A3D", red_t="#D70015",
    label="#1D1D1F", label2="#6E6E73", label3="#B9B9BE",
    window="#ECECEC", content="#FFFFFF", grouped="#F5F5F7", card="#FFFFFF",
    sidebar="#E9E9EC", sep="#DCDCDE", hover="rgba(0,0,0,0.06)", track="rgba(0,0,0,0.07)",
    shadow=28,
)
DARK = dict(
    accent="#0A84FF", green="#32D74B", orange="#FF9F0A", red="#FF453A",
    green_t="#32D74B", red_t="#FF453A",
    label="#E3E3E3", label2="#98989D", label3="#5A5A5E",
    window="#1E1E1E", content="#282828", grouped="#1E1E1E", card="#2C2C2E",
    sidebar="#2A2A2C", sep="#3A3A3C", hover="rgba(255,255,255,0.08)", track="rgba(255,255,255,0.09)",
    shadow=90,
)

# Line icons (Lucide-style, matching SF Symbols weight).
PATHS = {
    "usb": '<circle cx="10" cy="7" r="1"/><circle cx="4" cy="20" r="1"/><path d="M4.7 19.3 19 5"/><path d="m21 3-3 1 2 2Z"/><path d="M9.26 7.68 5 12l2 5"/><path d="m10 14 5 2 3.5-3.5"/><path d="m18 12 1-1 1 1-1 1Z"/>',
    "bt": '<path d="m7 7 10 10-5 5V2l5 5L7 17"/>',
    "wave": '<path d="M2 12h3l3-8 4 16 3-8h7"/>',
    "gauge": '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "reset": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    "down": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
    "x": '<path d="M18 6 6 18M6 6l12 12"/>',
    "bike": '<circle cx="5.5" cy="17.5" r="3.5"/><circle cx="18.5" cy="17.5" r="3.5"/><circle cx="15" cy="5" r="1"/><path d="M12 17.5V14l-3-3 4-3 2 3h2"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "target": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="1"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3"/>',
}


def icon(name, color, size=18, width=1.8):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
           f'stroke-linejoin="round">{PATHS[name]}</svg>')
    r = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    r.render(p)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def shadow(widget, C, blur=6, dy=1):
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(0, 0, 0, C["shadow"] // 2))
    widget.setGraphicsEffect(eff)


# ---------------------------------------------------------------- sources
class Hub(QObject):
    line = Signal(str)
    status = Signal(str, str, str)  # source kind, state (on/wait/off), text


class UsbSource:
    kind = "usb"

    def __init__(self, hub):
        self.hub = hub
        self.stopping = False
        self.ser = None

    def start(self):
        import serial
        ports = sorted(glob.glob("/dev/cu.usbmodem*"))
        if not ports:
            raise RuntimeError("No board on USB. Plug it in with a data cable.")
        self.device = ports[0].replace("/dev/cu.", "")
        try:
            self.ser = serial.Serial(ports[0], 115200, timeout=0.3)
        except Exception as e:  # port busy (Thonny open?) etc.
            raise RuntimeError(f"Can't open {self.device}. Close Thonny or other serial apps. ({e})")
        threading.Thread(target=self._run, daemon=True).start()
        self.hub.status.emit("usb", "on", f"Connected over USB · {self.device}")

    def _run(self):
        buf = b""
        try:
            while not self.stopping:
                d = self.ser.read(256)
                if d:
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.hub.line.emit(line.decode(errors="replace"))
        except Exception:
            if not self.stopping:
                self.hub.status.emit("usb", "off", "USB disconnected")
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
    kind = "ble"

    def __init__(self, hub):
        self.hub = hub
        self.stopping = False
        self.loop = None
        self.stop_evt = None
        self.device = "CrankIMU"
        self.client = None

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()
        self.hub.status.emit("ble", "wait", "Searching for CrankIMU…")

    async def _main(self):
        from bleak import BleakClient, BleakScanner
        self.loop = asyncio.get_running_loop()
        self.stop_evt = asyncio.Event()
        try:
            dev = await BleakScanner.find_device_by_filter(
                lambda d, ad: (d.name or ad.local_name or "").startswith("CrankIMU")
                or NUS in [u.lower() for u in ad.service_uuids],
                timeout=15)
            if self.stopping:
                return
            if dev is None:
                self.hub.status.emit("ble", "off", "CrankIMU not found. Is the board on and not connected elsewhere?")
                return
            self.device = dev.name or "CrankIMU"
            self.hub.status.emit("ble", "wait", f"Connecting to {self.device}…")
            buf = ""

            def on_data(_, data):
                nonlocal buf
                buf += data.decode(errors="ignore")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    self.hub.line.emit(line)

            async with BleakClient(dev, disconnected_callback=lambda c: self.stop_evt.set()) as client:
                await client.start_notify(NUS_TX, on_data)
                self.client = client
                self.hub.status.emit("ble", "on", f"Connected over Bluetooth · {self.device}")
                await self.stop_evt.wait()
                self.client = None
            if not self.stopping:
                self.hub.status.emit("ble", "off", "Bluetooth disconnected")
        except Exception as e:
            if not self.stopping:
                self.hub.status.emit("ble", "off", f"Bluetooth error: {e}")

    def send(self, text):
        if self.client and self.loop:
            asyncio.run_coroutine_threadsafe(
                self.client.write_gatt_char(NUS_RX, (text + "\n").encode(), response=False), self.loop)

    def stop(self):
        self.stopping = True
        if self.loop and self.stop_evt:
            self.loop.call_soon_threadsafe(self.stop_evt.set)


class DemoSource:
    """Simulated board: cadence, phase, and answers to calibration commands."""
    kind = "demo"
    device = "Simulated"

    def __init__(self, hub):
        self.hub = hub
        self.timer = QTimer()
        self.timer.timeout.connect(self._tick)
        self.revs, self.angle, self.t0 = 0, 0.0, 0.0
        self.cal = {"still": False, "spin": False, "zero": False}
        self.spinning_until = 0.0

    def start(self):
        self.t0 = time.monotonic()
        self.timer.start(100)
        self.hub.status.emit("demo", "on", "Demo signal")

    def _tick(self):
        t = time.monotonic() - self.t0
        target = 0 if t < 3 else 78 + 14 * math.sin(t / 9) + 6 * math.sin(t / 2.3)
        if time.monotonic() < self.spinning_until:
            target = 30
        rpm = max(0.0, target + (random.random() - 0.5) * 4) if target else 0.0
        before = math.floor(self.angle / 360)
        self.angle += rpm * 6 * 0.1
        self.revs += math.floor(self.angle / 360) - before
        self.hub.line.emit(f"{rpm:.1f},{self.revs},{self.angle % 360:.1f}")

    def _reply(self, text, delay=0.0):
        QTimer.singleShot(int(delay * 1000), lambda: self.hub.line.emit(text))

    def _done(self, step):
        self.cal[step] = True
        if step == "spin":
            self.cal["zero"] = False
        if step == "zero":
            self.angle = math.ceil(self.angle / 360) * 360
        self.hub.line.emit(f"cal: {step} ok")

    def send(self, text):
        c = text.strip().lower()
        if c == "cal ?":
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
            QTimer.singleShot({"still": 2000, "spin": 4000, "zero": 600}[step], lambda: self._done(step))

    def stop(self):
        self.timer.stop()


# ---------------------------------------------------------------- widgets
class Dot(QWidget):
    def __init__(self, C, size=8):
        super().__init__()
        self.C, self.state = C, "off"
        self.setFixedSize(size, size)

    def set(self, state):
        self.state = state
        if getattr(self, "hide_when_off", False):
            self.setVisible(state != "off")
        self.update()

    def paintEvent(self, _):
        if self.state == "off":
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.C["green"] if self.state == "on" else self.C["orange"]))
        p.drawEllipse(self.rect())


class SideRow(QPushButton):
    def __init__(self, text, icon_name, icon_color, C, right=None):
        super().__init__()
        self.C, self.icon_name, self.icon_color = C, icon_name, icon_color
        self.setObjectName("siderow")
        self.setFixedHeight(30)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(8)
        self.ic = QLabel()
        self.ic.setFixedSize(18, 18)
        self.txt = QLabel(text)
        lay.addWidget(self.ic)
        lay.addWidget(self.txt)
        lay.addStretch(1)
        self.right = right
        if right is not None:
            lay.addWidget(right)
        self.set_selected(False)

    def set_selected(self, on):
        self.setProperty("selected", on)
        color = "#FFFFFF" if on else self.icon_color
        self.ic.setPixmap(icon(self.icon_name, color).pixmap(18, 18))
        self.txt.setStyleSheet(f"color: {'#FFFFFF' if on else self.C['label']}; background: transparent;")
        if isinstance(self.right, QLabel):
            self.right.setStyleSheet(f"color: {'#FFFFFF' if on else self.C['label2']}; background: transparent; font-size: 12px;")
        self.style().unpolish(self)
        self.style().polish(self)


class Chart(QWidget):
    def __init__(self, win, C):
        super().__init__()
        self.win, self.C, self.span = win, C, 60
        self.setMinimumHeight(160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def paintEvent(self, _):
        C = self.C
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        now = time.time()
        pts = [(s[0], abs(s[1])) for s in self.win.samples if s[0] >= now - self.span]
        top = max(60, math.ceil(max([s[1] for s in pts] + [0]) / 30) * 30)
        L, R, T, B = 34, 8, 8, 22
        pw, ph = w - L - R, h - T - B
        f = QFont(self.font())
        f.setPixelSize(11)
        p.setFont(f)
        for i in range(5):
            y = T + ph - ph * i / 4
            p.setPen(QPen(QColor(C["sep"]), 1))
            p.drawLine(QPointF(L, y), QPointF(w - R, y))
            p.setPen(QColor(C["label2"]))
            p.drawText(QRectF(0, y - 8, L - 6, 16), Qt.AlignRight | Qt.AlignVCenter, str(round(top * i / 4)))
        for i in range(5):
            secs = self.span - self.span * i / 4
            label = "now" if secs == 0 else (f"{secs / 60:g} min" if secs >= 60 else f"{secs:g} s")
            x = L + pw * i / 4
            if i == 4:
                p.drawText(QRectF(x - 60, h - 18, 60, 16), Qt.AlignRight | Qt.AlignVCenter, label)
            elif i == 0:
                p.drawText(QRectF(x, h - 18, 60, 16), Qt.AlignLeft | Qt.AlignVCenter, label)
            else:
                p.drawText(QRectF(x - 30, h - 18, 60, 16), Qt.AlignCenter, label)
        if len(pts) < 2:
            return
        X = lambda t: L + pw * (1 - (now - t) / self.span)
        Y = lambda v: T + ph - ph * min(v, top) / top
        path = QPainterPath(QPointF(X(pts[0][0]), Y(pts[0][1])))
        for s in pts[1:]:
            path.lineTo(X(s[0]), Y(s[1]))
        fill = QPainterPath(path)
        fill.lineTo(X(pts[-1][0]), T + ph)
        fill.lineTo(X(pts[0][0]), T + ph)
        fill.closeSubpath()
        acc = QColor(C["accent"])
        fa = QColor(acc)
        fa.setAlpha(22)
        p.fillPath(fill, fa)
        pen = QPen(acc, 2)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
        p.setPen(Qt.NoPen)
        p.setBrush(acc)
        p.drawEllipse(QPointF(X(pts[-1][0]), Y(pts[-1][1])), 3.5, 3.5)


class CrankDial(QWidget):
    """The crank seen from the side: 0 deg = arm straight up, turning clockwise (forward)."""

    def __init__(self, C):
        super().__init__()
        self.C = C
        self.phase = None
        self.rpm = 0.0
        self.at = 0.0
        self.shown = None  # angle on screen, glides toward the readings
        self.shown_at = 0.0
        self.setMinimumSize(150, 150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set(self, phase, rpm):
        self.phase, self.rpm, self.at = phase, rpm, time.monotonic()

    def angle(self):
        """Angle to draw. Bluetooth delivers readings in bursts, so the arm keeps turning
        at the current speed between them and is eased toward each new reading instead
        of jumping to it."""
        if self.phase is None:
            self.shown = None
            return None
        now = time.monotonic()
        vel = self.rpm * 6  # degrees per second, negative = backward
        if self.shown is None:
            self.shown, self.shown_at = self.phase, now
        dt = min(now - self.shown_at, 0.1)
        self.shown_at = now
        self.shown += vel * dt
        target = self.phase + vel * min(now - self.at, 0.5)
        err = (target - self.shown + 180) % 360 - 180
        if abs(err) > 90:  # reconnected or zero just set: jump
            self.shown = target
        else:
            self.shown += err * min(1.0, dt * 8)
        self.shown %= 360
        return self.shown

    def paintEvent(self, _):
        C = self.C
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        r = min(w, h) / 2 - 10
        cx, cy = w / 2, h / 2
        pt = lambda deg, rr: QPointF(cx + rr * math.sin(math.radians(deg)), cy - rr * math.cos(math.radians(deg)))
        p.setPen(QPen(QColor(C["sep"]), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)
        f = QFont(self.font())
        f.setPixelSize(10)
        p.setFont(f)
        for deg in range(0, 360, 30):
            major = deg % 90 == 0
            p.setPen(QPen(QColor(C["label2"] if major else C["label3"]), 1.5 if major else 1))
            p.drawLine(pt(deg, r), pt(deg, r - (9 if major else 5)))
            if major:
                p.setPen(QColor(C["label2"]))
                c = pt(deg, r - 20)
                p.drawText(QRectF(c.x() - 16, c.y() - 7, 32, 14), Qt.AlignCenter, f"{deg}°")
        a = self.angle()
        if a is None:
            p.setPen(QColor(C["label2"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, "No phase yet")
            return
        acc = QColor(C["accent"])
        # A short trail behind the arm shows how fast it is turning.
        sweep = max(-270, min(self.rpm * 6 * 0.25, 270))  # negative when pedalling backward
        if abs(sweep) > 2:
            tr = QColor(acc)
            tr.setAlpha(45)
            pen = QPen(tr, 8)
            pen.setCapStyle(Qt.FlatCap)
            p.setPen(pen)
            rr = r * 0.72
            p.drawArc(QRectF(cx - rr, cy - rr, 2 * rr, 2 * rr), int((90 - a) * 16), int(sweep * 16))
        pen = QPen(acc, 6)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(cx, cy), pt(a, r * 0.72))
        p.setPen(Qt.NoPen)
        p.setBrush(acc)
        p.drawEllipse(pt(a, r * 0.72), 8, 8)
        p.setBrush(QColor(C["card"]))
        p.drawEllipse(QPointF(cx, cy), 4, 4)


class CalibrateSheet(QDialog):
    """Three-step calibration, as a sheet on the main window."""

    STEPS = (
        ("still", "Keep it still", "Leave the crank and bike completely still for 2 seconds.", "Start"),
        ("spin", "Turn the crank forward", "Turn the pedals forward, slowly, 2 full turns.", "Start"),
        ("zero", "Arm straight up", "Hold the crank arm with the sensor pointing straight up, then press Set zero.", "Set zero"),
    )

    def __init__(self, win):
        super().__init__(win)
        self.win, self.C = win, win.C
        self.setWindowFlags(Qt.Sheet)
        self.setObjectName("sheet")
        self.setFixedWidth(460)
        self.running = None
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(self._no_answer)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 18)
        v.setSpacing(4)
        t = QLabel("Calibrate the crank sensor")
        t.setObjectName("title")
        v.addWidget(t)
        sub = QLabel("Do the steps in order after mounting the sensor. The board keeps the result, "
                     "so you only need to do it again if you move it.")
        sub.setObjectName("secondary_text")
        sub.setWordWrap(True)
        v.addWidget(sub)
        v.addSpacing(12)
        g = QFrame()
        g.setObjectName("group")
        gv = QVBoxLayout(g)
        gv.setContentsMargins(12, 0, 12, 0)
        gv.setSpacing(0)
        self.rows = {}
        for i, (key, title, desc, btext) in enumerate(self.STEPS):
            row = QFrame()
            row.setObjectName("kvrow" if i < 2 else "kvlast")
            rh = QHBoxLayout(row)
            rh.setContentsMargins(0, 10, 0, 10)
            rh.setSpacing(10)
            badge = QLabel()
            badge.setFixedSize(22, 22)
            badge.setAlignment(Qt.AlignCenter)
            rh.addWidget(badge, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(2)
            tl = QLabel(title)
            tl.setObjectName("steptitle")
            dl = QLabel(desc)
            dl.setObjectName("stepdesc")
            dl.setWordWrap(True)
            sl = QLabel("")
            sl.setObjectName("stepstate")
            sl.setWordWrap(True)
            col.addWidget(tl)
            col.addWidget(dl)
            col.addWidget(sl)
            rh.addLayout(col, 1)
            b = win._button(btext, False, None, lambda _=False, k=key: self.start(k))
            rh.addWidget(b, 0, Qt.AlignTop)
            self.rows[key] = dict(badge=badge, state=sl, btn=b, n=i + 1)
            gv.addWidget(row)
        v.addWidget(g)
        v.addSpacing(16)
        bottom = QHBoxLayout()
        self.forget = win._button("Forget calibration", False, None, self.clear)
        bottom.addWidget(self.forget)
        bottom.addStretch(1)
        done = win._button("Done", True, None, self.accept)
        done.setDefault(True)
        bottom.addWidget(done)
        v.addLayout(bottom)
        for k in self.rows:
            self.show_state(k)

    def _badge(self, key, kind):
        b, C = self.rows[key]["badge"], self.C
        if kind == "done":
            b.setText("")
            b.setPixmap(icon("check", "#FFFFFF", 14, 2.4).pixmap(14, 14))
            b.setStyleSheet(f"background: {C['green']}; border-radius: 11px;")
        else:
            b.setPixmap(QPixmap())
            b.setText(str(self.rows[key]["n"]))
            on = kind == "running"
            b.setStyleSheet(f"background: {C['accent'] if on else C['track']}; color: {'#FFFFFF' if on else C['label2']};"
                            "border-radius: 11px; font-size: 12px; font-weight: 600;")

    def show_state(self, key, text=None, bad=False):
        st = self.win.cal_state.get(key)
        r = self.rows[key]
        busy = self.running is not None
        r["btn"].setEnabled(not busy and self.win.conn is not None)
        self.forget.setEnabled(not busy and self.win.conn is not None)
        if self.running == key:
            self._badge(key, "running")
        else:
            self._badge(key, "done" if st else "todo")
        if text is None:
            text = "Done" if st else ("Not done yet" if st is False else "")
        r["state"].setText(text)
        r["state"].setStyleSheet(f"color: {self.C['red_t'] if bad else (self.C['green_t'] if text == 'Done' else self.C['label2'])};")

    def start(self, key):
        self.running = key
        self.win.send(f"cal {key}")
        self.show_state(key, {"still": "Measuring, keep it still…", "spin": "Turn the pedals forward…",
                              "zero": "Hold it there…"}[key])
        for k in self.rows:
            if k != key:
                self.show_state(k)
        self.timeout.start(25000)

    def clear(self):
        self.win.send("cal clear")

    def _no_answer(self):
        key, self.running = self.running, None
        if key:
            self.show_state(key, "No answer from the board. Is the new code.py on it?", True)
            for k in self.rows:
                if k != key:
                    self.show_state(k)

    def on_cal(self, text):
        """Called with each "cal: ..." line from the board."""
        m = re.match(r"(still|spin|zero) (ok|failed|started|\d+)(?:,\s*(.*))?", text)
        if text.startswith("unknown command"):
            self.running = None
            self.timeout.stop()
            for k in self.rows:
                self.show_state(k, "The board's code.py is too old for calibration. Copy the new one onto it.", True)
            return
        if not m:  # a status report: refresh every row
            for k in self.rows:
                self.show_state(k)
            return
        key, what, rest = m.group(1), m.group(2), m.group(3) or ""
        if what == "started":
            self.timeout.start(25000)
            return
        if what.isdigit():
            self.show_state(key, f"Turned {what}° of 720°…")
            return
        self.running = None
        self.timeout.stop()
        for k in self.rows:
            if k != key:
                self.show_state(k)
        if what == "ok":
            self.show_state(key)
        else:
            self.show_state(key, rest[:1].upper() + rest[1:] if rest else "Failed. Try again.", True)


# ---------------------------------------------------------------- main window
class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        self.C = C = DARK if dark else LIGHT
        self.hub = Hub()
        self.hub.line.connect(self.on_line)
        self.hub.status.connect(self.on_status)
        self.source = None
        self.conn = None
        self.since = 0.0
        self.samples = []  # (t, rpm, revs, raw)
        self.rev_base = None
        self.lines = self.bad = 0
        self.last_at = 0.0
        self.still_seen = False
        self.mov_sum = self.mov_n = 0
        self.mov_max = 0.0
        self.view = "live"
        self.cal_state = {"still": None, "spin": None, "zero": None}  # None = unknown
        self.back_n = 0
        self.sheet = None

        self.setWindowTitle("Crank Tester")
        self.resize(1180, 760)
        self.setMinimumSize(720, 600)
        # Normal macOS title bar: native dragging, resizing and full screen.
        # (Extending content under the title bar broke dragging and resizing.)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._sidebar())
        main = QWidget()
        main.setObjectName("main")
        mv = QVBoxLayout(main)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(0)
        mv.addWidget(self._toolbar())
        body = QWidget()
        bh = QHBoxLayout(body)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.setObjectName("pane")
        self.stack.addWidget(self._empty())
        self.stack.addWidget(self._live())
        self.stack.addWidget(self._log())
        bh.addWidget(self.stack, 1)
        self.inspector = self._inspector()
        bh.addWidget(self.inspector)
        mv.addWidget(body, 1)
        h.addWidget(main, 1)

        self._toast = QLabel(root)
        self._toast.setObjectName("toast")
        self._toast.hide()
        self._toast_fx = QGraphicsOpacityEffect(self._toast)
        self._toast.setGraphicsEffect(self._toast_fx)
        self._toast_anim = QPropertyAnimation(self._toast_fx, b"opacity", self)
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self._hide_toast)

        self._menus()
        self.setStyleSheet(self._qss())
        self.refresh()
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(250)
        self.anim = QTimer(self)
        self.anim.timeout.connect(self._animate)
        self.anim.start(33)

    # ---------- building ----------
    def _sidebar(self):
        C = self.C
        sb = QWidget()
        sb.setObjectName("sidebar")
        sb.setFixedWidth(232)
        v = QVBoxLayout(sb)
        v.setContentsMargins(10, 16, 10, 14)
        v.setSpacing(1)

        def head(t):
            l = QLabel(t)
            l.setObjectName("sidehead")
            return l

        v.addWidget(head("Connect"))
        self.dots = {}
        self.conn_rows = {}
        for kind, text, ic, col, sc in (("usb", "USB cable", "usb", C["accent"], "⌘U"),
                                        ("ble", "Bluetooth", "bt", "#5856D6", "⌘B"),
                                        ("demo", "Demo signal", "wave", C["orange"], "⌘D")):
            d = Dot(C)
            self.dots[kind] = d
            row = SideRow(text, ic, col, C, d)
            row.setToolTip(f"Connect: {text}  {sc}")
            row.clicked.connect(lambda _=False, k=kind: self.connect_to(k))
            self.conn_rows[kind] = row
            v.addWidget(row)
        v.addSpacing(16)
        v.addWidget(head("View"))
        self.view_rows = {}
        r1 = QLabel("⌘1")
        self.log_count = QLabel("0")
        for key, text, ic, col, right in (("live", "Live", "gauge", C["green"], r1),
                                          ("log", "Log", "list", "#8E8E93", self.log_count)):
            row = SideRow(text, ic, col, C, right)
            row.clicked.connect(lambda _=False, k=key: self.set_view(k))
            self.view_rows[key] = row
            v.addWidget(row)
        v.addStretch(1)
        foot = QLabel("Board: SuperMini nRF52840\nAdvertises as CrankIMU")
        foot.setObjectName("sidefoot")
        v.addWidget(foot)
        return sb

    def _toolbar(self):
        tb = QWidget()
        tb.setObjectName("toolbar")
        tb.setFixedHeight(52)
        h = QHBoxLayout(tb)
        h.setContentsMargins(20, 0, 12, 0)
        h.setSpacing(6)
        tv = QVBoxLayout()
        tv.setSpacing(0)
        self.title = QLabel("Live")
        self.title.setObjectName("title")
        sub = QHBoxLayout()
        sub.setSpacing(6)
        self.status_dot = Dot(self.C)
        self.status_dot.hide_when_off = True
        self.status_dot.hide()
        self.status = QLabel("Not connected")
        self.status.setObjectName("subtitle")
        sub.addWidget(self.status_dot)
        sub.addWidget(self.status)
        sub.addStretch(1)
        tv.addStretch(1)
        tv.addWidget(self.title)
        tv.addLayout(sub)
        tv.addStretch(1)
        h.addLayout(tv)
        h.addStretch(1)
        self.tb = {}
        for key, ic, tip, fn in (("cal", "target", "Calibrate  ⌘K", self.open_calibrate),
                                 ("reset", "reset", "Reset session  ⌘R", self.reset_session),
                                 ("export", "down", "Export CSV  ⌘E", self.export_csv),
                                 ("disc", "x", "Disconnect  ⌘.", self.disconnect)):
            b = QPushButton()
            b.setObjectName("tbbtn")
            b.setFixedSize(28, 28)
            b.setIcon(icon(ic, self.C["label2"], 17))
            b.setIconSize(QSize(17, 17))
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, f=fn: f())
            self.tb[key] = b
            h.addWidget(b)
        return tb

    def _button(self, text, primary, ic=None, cb=None):
        b = QPushButton(text)
        b.setObjectName("primary" if primary else "secondary")
        b.setFixedHeight(28)
        if ic:
            b.setIcon(icon(ic, "#FFFFFF" if primary else self.C["label"], 15))
            b.setIconSize(QSize(15, 15))
        if cb:
            b.clicked.connect(cb)
        if not primary:
            shadow(b, self.C, 3, 1)
        return b

    def _empty(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addStretch(1)
        ic = QLabel()
        ic.setPixmap(icon("bike", self.C["label3"], 44, 1.4).pixmap(44, 44))
        ic.setAlignment(Qt.AlignCenter)
        t = QLabel("Connect your crank sensor")
        t.setObjectName("emptytitle")
        t.setAlignment(Qt.AlignCenter)
        p = QLabel("Plug the board in with USB, or turn it on and connect over\nBluetooth. Cadence shows up here as you turn the crank.")
        p.setObjectName("secondary_text")
        p.setAlignment(Qt.AlignCenter)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        row.addWidget(self._button("Connect USB  ⌘U", True, "usb", lambda: self.connect_to("usb")))
        row.addWidget(self._button("Bluetooth  ⌘B", False, "bt", lambda: self.connect_to("ble")))
        row.addWidget(self._button("Try demo  ⌘D", False, None, lambda: self.connect_to("demo")))
        row.addStretch(1)
        v.addWidget(ic)
        v.addSpacing(10)
        v.addWidget(t)
        v.addSpacing(2)
        v.addWidget(p)
        v.addSpacing(14)
        v.addLayout(row)
        self.empty_err = QLabel("")
        self.empty_err.setObjectName("errtext")
        self.empty_err.setAlignment(Qt.AlignCenter)
        v.addSpacing(12)
        v.addWidget(self.empty_err)
        v.addStretch(1)
        return w

    def _card(self, key, unit, hero=False):
        c = QFrame()
        c.setObjectName("card")
        shadow(c, self.C)
        v = QVBoxLayout(c)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(2)
        k = QLabel(key)
        k.setObjectName("cardkey")
        row = QHBoxLayout()
        row.setSpacing(4)
        val = QLabel("0" if hero else "–")
        val.setObjectName("hero" if hero else "cardval")
        row.addWidget(val, 0, Qt.AlignBottom)
        if unit:
            u = QLabel(unit)
            u.setObjectName("unit")
            row.addWidget(u, 0, Qt.AlignBottom)
            c.unit = u
        row.addStretch(1)
        v.addWidget(k)
        v.addLayout(row)
        v.addStretch(1)
        return c, val

    def _live(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(0)
        g = QGridLayout()
        g.setSpacing(12)
        c1, self.v_rpm = self._card("Cadence", "RPM", True)
        c2, self.v_revs = self._card("Revolutions", None)
        c3, self.v_avg = self._card("Average", "RPM")
        c4, self.v_max = self._card("Max", "RPM")
        c1.setMinimumWidth(150)
        for c in (c2, c3, c4):
            c.setMinimumWidth(120)
        self.stat_cards, self.stats_grid, self.stats_cols = [c1, c2, c3, c4], g, 0
        self._layout_stats(4)
        v.addLayout(g)
        v.addSpacing(24)
        lower = QHBoxLayout()
        lower.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(8)
        st = QLabel("Cadence over time")
        st.setObjectName("sectiontitle")
        left.addWidget(st)
        card = QFrame()
        card.setObjectName("card")
        shadow(card, self.C)
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 10, 14, 8)
        head = QHBoxLayout()
        k = QLabel("RPM")
        k.setObjectName("cardkey")
        head.addWidget(k)
        head.addStretch(1)
        seg = QFrame()
        seg.setObjectName("seg")
        sh = QHBoxLayout(seg)
        sh.setContentsMargins(2, 2, 2, 2)
        sh.setSpacing(0)
        self.seg_btns = []
        for secs, text in ((30, "30 s"), (60, "1 min"), (300, "5 min")):
            b = QPushButton(text)
            b.setObjectName("segbtn")
            b.setCheckable(True)
            b.setChecked(secs == 60)
            b.setFixedHeight(22)
            b.clicked.connect(lambda _=False, s=secs, bb=b: self._set_span(s, bb))
            self.seg_btns.append(b)
            sh.addWidget(b)
        head.addWidget(seg)
        cv.addLayout(head)
        self.chart = Chart(self, self.C)
        cv.addWidget(self.chart, 1)
        left.addWidget(card, 1)
        lower.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        st2 = QLabel("Crank phase")
        st2.setObjectName("sectiontitle")
        right.addWidget(st2)
        dc = QFrame()
        dc.setObjectName("card")
        dc.setFixedWidth(230)
        shadow(dc, self.C)
        dv = QVBoxLayout(dc)
        dv.setContentsMargins(14, 10, 14, 12)
        dv.setSpacing(4)
        dh = QHBoxLayout()
        self.v_phase = QLabel("–")
        self.v_phase.setObjectName("cardval")
        dh.addWidget(self.v_phase, 0, Qt.AlignBottom)
        dh.addStretch(1)
        calb = QPushButton("Calibrate…")
        calb.setObjectName("linkbtn")
        calb.setCursor(Qt.PointingHandCursor)
        calb.setToolTip("Calibrate  ⌘K")
        calb.clicked.connect(self.open_calibrate)
        dh.addWidget(calb, 0, Qt.AlignTop)
        dv.addLayout(dh)
        self.dial = CrankDial(self.C)
        dv.addWidget(self.dial, 1)
        self.phase_hint = QLabel("")
        self.phase_hint.setObjectName("stepdesc")
        self.phase_hint.setWordWrap(True)
        dv.addWidget(self.phase_hint)
        right.addWidget(dc, 1)
        lower.addLayout(right)
        v.addLayout(lower, 1)
        return w

    def _layout_stats(self, cols):
        """Four cards in a row when there is room, otherwise a 2 x 2 grid."""
        if cols == self.stats_cols:
            return
        g = self.stats_grid
        for c in self.stat_cards:
            g.removeWidget(c)
        for i in range(4):
            g.setColumnStretch(i, 0)
        for i, c in enumerate(self.stat_cards):
            g.addWidget(c, i // cols, i % cols)
        for i in range(cols):
            g.setColumnStretch(i, 14 if (cols == 4 and i == 0) else 10)
        self.stats_cols = cols

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.width()
        # Narrow windows: hide the inspector first, then stack the stat cards.
        self.inspector.setVisible(w >= 1060)
        content = w - 232 - (272 if self.inspector.isVisible() else 0)
        self._layout_stats(4 if content >= 640 else 2)

    def _set_span(self, secs, btn):
        for b in self.seg_btns:
            b.setChecked(b is btn)
        self.chart.span = secs
        self.chart.update()

    def _log(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 20, 20, 20)
        t = QTableWidget(0, 5)
        t.setObjectName("table")
        t.setHorizontalHeaderLabels(["Time", "Cadence", "Revs", "Phase", "Raw line"])
        t.verticalHeader().hide()
        t.setShowGrid(False)
        t.setAlternatingRowColors(True)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.verticalHeader().setDefaultSectionSize(26)
        hh = t.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for i, wd in enumerate((120, 90, 70, 80)):
            t.setColumnWidth(i, wd)
        hh.setStretchLastSection(True)
        hh.setHighlightSections(False)
        shadow(t, self.C)
        self.table = t
        v.addWidget(t)
        return w

    def _inspector(self):
        w = QWidget()
        w.setObjectName("inspector")
        w.setFixedWidth(272)
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(6)
        self.kv = {}

        def group(title, rows):
            h = QLabel(title)
            h.setObjectName("insphead")
            v.addWidget(h)
            g = QFrame()
            g.setObjectName("group")
            gv = QVBoxLayout(g)
            gv.setContentsMargins(10, 0, 10, 0)
            gv.setSpacing(0)
            for i, (key, label) in enumerate(rows):
                row = QFrame()
                row.setObjectName("kvrow" if i < len(rows) - 1 else "kvlast")
                rh = QHBoxLayout(row)
                rh.setContentsMargins(0, 7, 0, 7)
                if label:
                    l = QLabel(label)
                    l.setObjectName("kvlabel")
                    rh.addWidget(l)
                    rh.addStretch(1)
                r = QLabel("–")
                r.setObjectName("kvvalue")
                if not label:
                    r.setObjectName("raw")
                    r.setWordWrap(True)
                rh.addWidget(r)
                self.kv[key] = r
                gv.addWidget(row)
            v.addWidget(g)
            v.addSpacing(12)

        group("Connection", [("transport", "Transport"), ("device", "Device"), ("time", "Connected for")])
        group("Data", [("lines", "Lines received"), ("rate", "Rate"), ("bad", "Unparsed lines"), ("age", "Last update")])
        group("Last line", [("last", None)])
        group("Checks", [("c_stream", "Sensor streaming"), ("c_still", "Still reads 0 RPM"), ("c_turns", "Turns counted"), ("c_back", "Backward seen"), ("c_cal", "Calibrated")])
        v.addStretch(1)
        return w

    def _menus(self):
        mb = self.menuBar()
        dev = mb.addMenu("Device")
        view = mb.addMenu("View")

        def act(menu, text, seq, fn):
            a = QAction(text, self)
            a.setShortcut(QKeySequence(seq))
            a.triggered.connect(fn)
            menu.addAction(a)
            return a

        act(dev, "Connect over USB", "Ctrl+U", lambda: self.connect_to("usb"))
        act(dev, "Connect over Bluetooth", "Ctrl+B", lambda: self.connect_to("ble"))
        act(dev, "Demo Signal", "Ctrl+D", lambda: self.connect_to("demo"))
        act(dev, "Disconnect", "Ctrl+.", self.disconnect)
        dev.addSeparator()
        act(dev, "Reset Session", "Ctrl+R", self.reset_session)
        act(dev, "Export CSV…", "Ctrl+E", self.export_csv)
        dev.addSeparator()
        act(dev, "Calibrate…", "Ctrl+K", self.open_calibrate)
        act(view, "Live", "Ctrl+1", lambda: self.set_view("live"))
        act(view, "Log", "Ctrl+2", lambda: self.set_view("log"))

    def _qss(self):
        C = self.C
        return f"""
        QWidget {{ font-size: 13px; color: {C['label']}; }}
        #root {{ background: {C['window']}; }}
        #sidebar {{ background: {C['sidebar']}; border-right: 1px solid {C['sep']}; }}
        #sidehead {{ font-size: 11px; font-weight: 600; color: {C['label2']}; padding: 0 10px 4px 10px; background: transparent; }}
        #sidefoot {{ font-size: 11px; color: {C['label2']}; padding: 0 10px; background: transparent; }}
        #siderow {{ border: none; border-radius: 6px; background: transparent; text-align: left; }}
        #siderow:hover {{ background: {C['hover']}; }}
        #siderow[selected="true"] {{ background: {C['accent']}; }}
        #main {{ background: {C['content']}; }}
        #toolbar {{ background: {C['content']}; border-bottom: 1px solid {C['sep']}; }}
        #title {{ font-size: 15px; font-weight: 700; background: transparent; }}
        #subtitle {{ font-size: 12px; color: {C['label2']}; background: transparent; }}
        #tbbtn {{ border: none; border-radius: 6px; background: transparent; }}
        #tbbtn:hover {{ background: {C['hover']}; }}
        #tbbtn:disabled {{ background: transparent; }}
        #pane, #pane > QWidget {{ background: {C['grouped']}; }}
        #primary {{ background: {C['accent']}; color: white; border: none; border-radius: 6px; padding: 0 14px; font-weight: 500; }}
        #primary:pressed {{ background: {QColor(C['accent']).darker(115).name()}; }}
        #secondary {{ background: {C['card']}; color: {C['label']}; border: 1px solid {C['sep']}; border-radius: 6px; padding: 0 14px; font-weight: 500; }}
        #secondary:pressed {{ background: {C['hover']}; }}
        #secondary:disabled {{ color: {C['label3']}; }}
        #emptytitle {{ font-size: 17px; font-weight: 600; background: transparent; }}
        #secondary_text {{ color: {C['label2']}; background: transparent; }}
        #errtext {{ color: {C['red_t']}; background: transparent; }}
        #card {{ background: {C['card']}; border-radius: 10px; }}
        #card QLabel {{ background: transparent; }}
        #cardkey {{ font-size: 12px; color: {C['label2']}; }}
        #cardval {{ font-size: 26px; font-weight: 600; }}
        #hero {{ font-size: 44px; font-weight: 600; }}
        #unit {{ font-size: 13px; color: {C['label2']}; padding-bottom: 5px; }}
        #sectiontitle {{ font-size: 13px; font-weight: 600; color: {C['label2']}; padding-left: 4px; background: transparent; }}
        #seg {{ background: {C['track']}; border-radius: 6px; }}
        #segbtn {{ border: none; background: transparent; border-radius: 5px; padding: 0 10px; font-size: 12px; }}
        #segbtn:checked {{ background: {C['card']}; }}
        #inspector {{ background: {C['content']}; border-left: 1px solid {C['sep']}; }}
        #insphead {{ font-size: 11px; font-weight: 600; color: {C['label2']}; background: transparent; }}
        #group {{ background: {C['grouped']}; border-radius: 8px; }}
        #group QLabel, #kvrow, #kvlast {{ background: transparent; }}
        #kvrow {{ border-bottom: 1px solid {C['sep']}; }}
        #kvlabel {{ color: {C['label2']}; }}
        #raw {{ font-family: Menlo; font-size: 11px; }}
        #table {{ background: {C['card']}; alternate-background-color: {C['grouped']}; border: none; border-radius: 10px;
                  selection-background-color: {C['accent']}; selection-color: white; }}
        #table QHeaderView::section {{ background: {C['card']}; color: {C['label2']}; font-size: 11px; font-weight: 600;
                  border: none; border-bottom: 1px solid {C['sep']}; padding: 6px 8px; }}
        #table::item {{ padding: 0 8px; }}
        #linkbtn {{ border: none; background: transparent; color: {C['accent']}; font-size: 12px; padding: 2px 0; }}
        #linkbtn:hover {{ text-decoration: underline; }}
        #sheet {{ background: {C['content']}; }}
        #sheet QLabel {{ background: transparent; }}
        #steptitle {{ font-weight: 600; }}
        #stepdesc {{ font-size: 12px; color: {C['label2']}; background: transparent; }}
        #stepstate {{ font-size: 12px; }}
        #toast {{ background: {C['card']}; border: 1px solid {C['sep']}; border-radius: 8px; padding: 8px 14px; }}
        QToolTip {{ background: {C['card']}; color: {C['label']}; border: 1px solid {C['sep']}; padding: 4px 8px; font-size: 11px; }}
        """

    # ---------- state ----------
    def refresh(self):
        has = self.conn is not None or bool(self.samples)
        idx = 0 if not has else (1 if self.view == "live" else 2)
        self.stack.setCurrentIndex(idx)
        self.title.setText("Live" if self.view == "live" else "Log")
        for k, r in self.view_rows.items():
            r.set_selected(k == self.view)
        self.tb["disc"].setEnabled(self.conn is not None)
        self.tb["cal"].setEnabled(self.conn is not None)
        self.tb["reset"].setEnabled(bool(self.samples))
        self.tb["export"].setEnabled(bool(self.samples))
        for b in self.tb.values():
            b.setIcon(icon({"cal": "target", "reset": "reset", "export": "down", "disc": "x"}[[k for k, v in self.tb.items() if v is b][0]],
                           self.C["label2"] if b.isEnabled() else self.C["label3"], 17))

    def set_view(self, v):
        self.view = v
        if v == "log":
            self._fill_log()
        self.refresh()

    def set_status(self, text, state):
        self.status.setText(text)
        self.status_dot.set(state)
        for k, d in self.dots.items():
            d.set(state if k == self.conn else "off")

    def connect_to(self, kind):
        if self.conn == kind:
            return
        self.disconnect(quiet=True)
        self.empty_err.setText("")
        src = {"usb": UsbSource, "ble": BleSource, "demo": DemoSource}[kind](self.hub)
        self.source, self.conn, self.since = src, kind, time.time()
        try:
            src.start()
        except Exception as e:
            self.source = self.conn = None
            self.set_status("Not connected", "off")
            self.empty_err.setText(str(e))
            self.toast(str(e), ok=False)
        self.refresh()

    def disconnect(self, quiet=False):
        if self.source:
            self.source.stop()
        was = self.conn
        self.source = self.conn = None
        self.cal_state = dict.fromkeys(self.cal_state)
        if self.sheet:
            self.sheet.reject()
        self.set_status("Not connected", "off")
        self.refresh()
        if was and not quiet:
            self.toast("Disconnected")

    def on_status(self, kind, state, text):
        if kind != self.conn:
            return
        if state == "off":
            self.source = self.conn = None
            self.cal_state = dict.fromkeys(self.cal_state)
            if self.sheet:
                self.sheet.reject()
            self.empty_err.setText(text)
            self.toast(text, ok=False)
        elif state == "on":
            self.since = time.time()
            self.toast(text.split(" · ")[0])
            QTimer.singleShot(600, lambda: self.send("cal ?"))
        self.set_status(text if state != "off" else "Not connected", state)
        self.refresh()

    def on_line(self, raw):
        clean = ANSI_RE.sub("", raw).strip()
        if not clean or self.conn is None:
            return
        self.lines += 1
        self.kv["last"].setText(clean)
        if clean.startswith("cal:"):
            self.on_cal(clean[4:].strip())
            return
        if clean.startswith("status:"):
            return
        m = LINE_RE.search(clean)
        if not m:
            self.bad += 1
            return
        rpm, revs = float(m.group(1)), int(m.group(2))
        back = rpm < 0
        c1 = self.stat_cards[0]
        c1.unit.setText("RPM · backward" if back else "RPM")
        c1.unit.setStyleSheet(f"color: {self.C['orange']}; font-weight: 600;" if back else "")
        if back:
            self.back_n += 1
        phase = float(m.group(3)) if m.group(3) else None
        if self.rev_base is None or revs < self.rev_base:
            self.rev_base = revs
        s = (time.time(), rpm, revs - self.rev_base, clean, phase)
        if phase is not None:
            self.dial.set(phase, rpm)
            self.v_phase.setText(f"{phase:.0f}°")
        first = not self.samples
        self.samples.append(s)
        if len(self.samples) > 20000:
            del self.samples[:5000]
        self.last_at = s[0]
        if rpm == 0:
            self.still_seen = True
        if rpm > 5:
            self.mov_sum += rpm
            self.mov_n += 1
            self.mov_max = max(self.mov_max, rpm)
        self.v_rpm.setText(str(round(abs(rpm))))
        self.v_revs.setText(str(s[2]))
        self.v_avg.setText(str(round(self.mov_sum / self.mov_n)) if self.mov_n else "–")
        self.v_max.setText(str(round(self.mov_max)) if self.mov_n else "–")
        self.log_count.setText(str(len(self.samples)))
        if self.view == "log":
            self._log_row(s)
        if first:
            self.refresh()

    def _log_row(self, s):
        t = self.table
        t.insertRow(0)
        ts = time.strftime("%H:%M:%S", time.localtime(s[0])) + f".{int(s[0] * 10) % 10}"
        ph = f"{s[4]:.0f}°" if s[4] is not None else "–"
        for col, text, right in ((0, ts, False), (1, f"{s[1]:.1f}", True), (2, str(s[2]), True), (3, ph, True), (4, s[3], False)):
            it = QTableWidgetItem(text)
            it.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
            if col == 4:
                it.setFont(QFont("Menlo", 11))
            t.setItem(0, col, it)
        if t.rowCount() > 500:
            t.setRowCount(500)

    def _fill_log(self):
        self.table.setRowCount(0)
        for s in self.samples[-500:]:
            self._log_row(s)

    def reset_session(self):
        self.samples.clear()
        self.lines = self.bad = 0
        self.rev_base = None
        self.still_seen = False
        self.mov_sum = self.mov_n = 0
        self.mov_max = 0.0
        self.back_n = 0
        self.table.setRowCount(0)
        self.log_count.setText("0")
        self.kv["last"].setText("–")
        for w in (self.v_avg, self.v_max):
            w.setText("–")
        self.v_rpm.setText("0")
        self.v_revs.setText("0")
        self.v_phase.setText("–")
        self.dial.phase = None
        self.refresh()
        self.toast("Session reset")

    def export_csv(self):
        if not self.samples:
            return
        name = time.strftime("crank-%Y-%m-%d-%H-%M-%S.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", name, "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time_iso", "rpm", "revs", "phase_deg"])
            for t, rpm, revs, _, ph in self.samples:
                w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}",
                            rpm, revs, "" if ph is None else ph])
        self.toast(f"Exported {len(self.samples)} samples")

    def _check(self, key, ok, yes, no):
        lab = self.kv[key]
        if ok is None:
            lab.setText("–")
            lab.setStyleSheet("")
        else:
            lab.setText(yes if ok else no)
            lab.setStyleSheet(f"color: {self.C['green_t'] if ok else self.C['red_t']};")

    def _tick(self):
        now = time.time()
        names = {"usb": "USB", "ble": "Bluetooth", "demo": "Demo signal"}
        on = self.conn is not None
        self.kv["transport"].setText(names[self.conn] if on else "–")
        self.kv["device"].setText(getattr(self.source, "device", "–") if on else "–")
        secs = int(now - self.since)
        self.kv["time"].setText(f"{secs // 60}:{secs % 60:02d}" if on else "–")
        self.kv["lines"].setText(str(self.lines))
        self.kv["bad"].setText(str(self.bad))
        recent = sum(1 for s in self.samples[-40:] if s[0] > now - 3)
        self.kv["rate"].setText(f"{recent / 3:.1f} /s" if on else "–")
        self.kv["age"].setText(f"{now - self.last_at:.1f} s ago" if self.last_at else "–")
        self._check("c_stream", (self.last_at and now - self.last_at < 2) if on else None, "Yes", "No data")
        self._check("c_still", self.still_seen if self.samples else None, "Yes", "Not yet")
        last = self.samples[-1] if self.samples else None
        self._check("c_turns", (last[2] > 0) if last else None, f"{last[2] if last else 0} so far", "Spin it")
        sp = self.cal_state["spin"]
        self._check("c_back", None if not self.samples else (True if self.back_n else (None if sp else False)),
                    "Yes", "Needs spin step")
        cs = list(self.cal_state.values())
        self._check("c_cal", None if (not on or None in cs) else all(cs), "Yes",
                    "Partly" if any(cs) else "No")
        if self.stack.currentIndex() == 1:
            self.chart.update()

    def _animate(self):
        if self.stack.currentIndex() == 1 and self.dial.phase is not None:
            self.dial.update()

    # ---------- calibration ----------
    def send(self, text):
        if self.source and hasattr(self.source, "send"):
            try:
                self.source.send(text)
            except Exception as e:
                self.toast(f"Couldn't send to the board: {e}", ok=False)

    def open_calibrate(self):
        if self.conn is None:
            return
        if self.sheet is None:
            self.sheet = CalibrateSheet(self)
            self.sheet.finished.connect(lambda _: setattr(self, "sheet", None))
            self.sheet.open()
        self.send("cal ?")

    def on_cal(self, text):
        for step, st in re.findall(r"(still|spin|zero) (done|not done)", text):
            self.cal_state[step] = st == "done"
        m = re.match(r"(still|spin|zero) ok", text)
        if m:
            self.cal_state[m.group(1)] = True
            if m.group(1) == "spin":
                self.cal_state["zero"] = False
            if all(self.cal_state.values()):
                self.toast("Calibration saved on the board")
        if text.startswith("cleared"):
            self.toast("Calibration cleared")
        z = self.cal_state["zero"]
        self.phase_hint.setText("" if z or z is None else "0° isn't set yet, so the angle starts wherever the arm was. "
                                "Calibrate to make 0° the arm pointing up.")
        if self.sheet:
            self.sheet.on_cal(text)

    # ---------- toast ----------
    def toast(self, text, ok=True):
        color = self.C["green"] if ok else self.C["red"]
        self._toast.setText(f'<span style="color:{color}">●</span>&nbsp;&nbsp;{text}')
        self._toast.adjustSize()
        par = self.centralWidget()
        self._toast.move((par.width() - self._toast.width()) // 2 + 116, par.height() - self._toast.height() - 32)
        self._toast.show()
        self._toast.raise_()
        self._toast_anim.stop()
        self._toast_anim.setDuration(180)
        self._toast_anim.setStartValue(self._toast_fx.opacity() if self._toast.isVisible() else 0.0)
        self._toast_anim.setEndValue(1.0)
        self._toast_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._toast_anim.start()
        self._toast_timer.start(2200)

    def _hide_toast(self):
        self._toast_anim.stop()
        self._toast_anim.setDuration(220)
        self._toast_anim.setStartValue(1.0)
        self._toast_anim.setEndValue(0.0)
        self._toast_anim.start()

    def closeEvent(self, e):
        self.disconnect(quiet=True)
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Crank Tester")
    w = Main()
    if "--demo" in sys.argv:
        w.connect_to("demo")
    if "--snapshot" in sys.argv:  # render a PNG of the window for checking layout
        out = sys.argv[sys.argv.index("--snapshot") + 1]
        view = "log" if "--log" in sys.argv else "live"
        w.show()

        def snap():
            w.set_view(view)
            QTimer.singleShot(400, lambda: (w.grab().save(out), app.quit()))
        QTimer.singleShot(int(float(sys.argv[sys.argv.index("--after") + 1]) * 1000) if "--after" in sys.argv else 300, snap)
    else:
        w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
