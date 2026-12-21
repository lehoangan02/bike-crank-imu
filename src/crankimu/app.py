"""CrankLink: native macOS-style testing app for the bike crank IMU.

Part of the crankimu package: pip install "crankimu[app]", then run cranklink.

Reads "rpm,revs,phase" lines from the board over USB (pyserial) or Bluetooth
(bleak, Nordic UART) and shows live cadence, crank phase, a chart, a log and
simple checks. Calibrate (Cmd-K) sends "cal ..." commands back to the board.

Every command is in the menu bar with its shortcut; Help > CrankLink Guide
(F1) lists them all. Settings is Cmd-, and Window > Debug Console (Opt-Cmd-L)
shows the log, which is also written to ~/Library/Logs/CrankLink/app.log.

Bluetooth on macOS needs the app built with "make app" (CrankLink.app), or
started from the Terminal app: macOS stops it when started from an editor.
"""
import csv
import html
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler

import PySide6

# Anaconda ships a qt.conf next to python that points Qt at its own (older)
# plugins, so PySide6 can't find its macOS plugin. Point it back.
os.environ["QT_PLUGIN_PATH"] = os.path.join(os.path.dirname(PySide6.__file__), "Qt", "plugins")

from crankimu import __version__
from crankimu.protocol import ANSI_RE, LINE_RE
from crankimu.feed import Feed, reading_dict
from crankimu.install import (CIRCUITPYTHON_URL, board_info, copy_uf2, find_bootloader,
                              find_circuitpy, firmware_state, install_firmware,
                              missing_libraries)
from crankimu.sources import BleSource, DemoSource, UsbSource

from PySide6.QtCore import (QByteArray, QEasingCurve, QEvent, QObject, QPointF,
                            QPropertyAnimation, QRectF, QSettings, QSignalBlocker,
                            QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QGuiApplication,
                           QIcon, QKeySequence, QPainter, QPainterPath, QPen,
                           QPixmap, QTextCursor)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDialog, QDockWidget, QFileDialog, QFrame,
                               QGraphicsDropShadowEffect, QGraphicsOpacityEffect,
                               QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit,
                               QMainWindow, QMenuBar, QMessageBox, QPlainTextEdit,
                               QPushButton, QSizePolicy, QSpinBox, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QToolButton,
                               QVBoxLayout, QWidget)

VERSION = __version__

# Spacing, defined once (Big Sur skill, section 6). Use nothing else.
INSET = 20       # content inset from the sidebar and window edges
GAP = 12         # between cards or groups
SECTION = 20     # before a new titled section
TITLE_GAP = 6    # section title to its group
PAD_H, PAD_V = 10, 10  # inside cards and rows
CTRL_GAP = 8     # between buttons and other controls
SIDEBAR_W = 232
INSPECTOR_W = 280

# ---------------------------------------------------------------- logging
LOG_DIR = os.path.expanduser("~/Library/Logs/CrankLink")
log = logging.getLogger("crank")
uilog, dlog, slog = log.getChild("ui"), log.getChild("board"), log.getChild("settings")


class LogBridge(QObject):
    """Carries log lines to the Debug Console from any thread; keeps the last 10,000."""
    line = Signal(int, str)

    def __init__(self):
        super().__init__()
        self.buffer = deque(maxlen=10000)
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            return list(self.buffer)

    def clear(self):
        with self.lock:
            self.buffer.clear()


class QtLogHandler(logging.Handler):
    def __init__(self, bridge):
        super().__init__()
        self.bridge = bridge

    def emit(self, rec):
        try:
            text = self.format(rec)
            with self.bridge.lock:
                self.bridge.buffer.append((rec.levelno, text))
            self.bridge.line.emit(rec.levelno, text)
        except Exception:
            self.handleError(rec)


def setup_logging():
    """Same lines to the terminal, the Debug Console and a rotating file."""
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
    bridge = LogBridge()
    handlers = [logging.StreamHandler(), QtLogHandler(bridge)]
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        handlers.append(RotatingFileHandler(os.path.join(LOG_DIR, "app.log"), maxBytes=1_000_000, backupCount=5))
    except OSError as e:
        print(f"Can't write the log file: {e}", file=sys.stderr)
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    return bridge


class CrashBridge(QObject):
    crashed = Signal(str, str)  # where, message


class TaskBridge(QObject):
    """Progress from a background job (firmware install) back to the window."""
    say = Signal(str)
    done = Signal(bool, str)


# ---------------------------------------------------------------- settings
# Preferences only: nothing live (connection, faults) is remembered.
DEFAULTS = {"appearance": "system", "chart_span": 60, "ble_name": "CrankIMU", "ask_cal": True,
            "log_rows": 500, "history_min": 30, "debug_logging": False, "show_inspector": True,
            "show_setup": True, "power_w60": 60, "power_kind": "friction",
            "share": True, "share_http": 8765, "share_udp": 8766, "share_osc": 9000}


class Settings(QObject):
    """The one shared state for preferences. Emits only when a value really changes."""
    changed = Signal(str, object)

    def __init__(self):
        super().__init__()
        path = os.environ.get("CRANK_SETTINGS")  # tests use a scratch file
        self.q = QSettings(path, QSettings.IniFormat) if path else QSettings("CrankLink", "CrankLink")
        if not path and not self.q.contains("migrated/crank_tester"):  # once, after the rename
            old = QSettings("Crank Tester", "Crank Tester")
            for k in old.allKeys():  # on macOS allKeys() also lists system-wide keys: copy only ours
                if k.split("/")[0] in ("prefs", "geom", "state") and not self.q.contains(k):
                    self.q.setValue(k, old.value(k))
            self.q.setValue("migrated/crank_tester", True)
        self.v = {}
        for k, d in DEFAULTS.items():
            raw = self.q.value("prefs/" + k, d)
            try:
                self.v[k] = (raw in (True, "true", "1", 1)) if isinstance(d, bool) else type(d)(raw)
            except (TypeError, ValueError):
                self.v[k] = d

    def get(self, k):
        return self.v[k]

    def set(self, k, val):
        if self.v.get(k) == val:
            return
        old, self.v[k] = self.v[k], val
        self.q.setValue("prefs/" + k, val)
        slog.info("%s: %r -> %r", k, old, val)
        self.changed.emit(k, val)

    def reset(self, keys=None):
        for k in keys or DEFAULTS:
            self.set(k, DEFAULTS[k])

# ---------------------------------------------------------------- colours
LIGHT = dict(
    accent="#007AFF", green="#28CD41", orange="#FF9500", red="#FF3B30",
    indigo="#5856D6", gray="#8E8E93",
    green_t="#248A3D", red_t="#D70015", orange_t="#C93400", selinactive="#DCDCDE",
    label="#1D1D1F", label2="#6E6E73", label3="#B9B9BE",
    window="#ECECEC", content="#FFFFFF", grouped="#F5F5F7", card="#FFFFFF",
    sidebar="#E9E9EC", sep="#DCDCDE", hover="rgba(0,0,0,0.06)", track="rgba(0,0,0,0.07)",
    shadow=28,
)
DARK = dict(
    accent="#0A84FF", green="#32D74B", orange="#FF9F0A", red="#FF453A",
    indigo="#5E5CE6", gray="#98989D",
    green_t="#32D74B", red_t="#FF453A", orange_t="#FF9F0A", selinactive="#464648",
    label="#E3E3E3", label2="#98989D", label3="#5A5A5E",
    window="#1E1E1E", content="#282828", grouped="#1E1E1E", card="#2C2C2E",
    sidebar="#2A2A2C", sep="#3A3A3C", hover="rgba(255,255,255,0.08)", track="rgba(255,255,255,0.09)",
    shadow=90,
)

# Line icons (Lucide-style, matching SF Symbols weight).
PATHS = {
    "share": '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/>',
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
    "gear": '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
    "chip": '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M15 2v2M15 20v2M2 15h2M2 9h2M20 15h2M20 9h2M9 2v2M9 20v2"/>',
    "sliders": '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M2 14h4M10 8h4M18 16h4"/>',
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


SHADOWS = []


def shadow(widget, C, blur=6, dy=1):
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(0, 0, 0, C["shadow"] // 2))
    widget.setGraphicsEffect(eff)
    SHADOWS.append(eff)


def retint_shadows(C):
    """Dark mode needs stronger shadows; called when the appearance changes."""
    alive = []
    for eff in SHADOWS:
        try:
            eff.setColor(QColor(0, 0, 0, C["shadow"] // 2))
            alive.append(eff)
        except RuntimeError:  # its widget is gone
            pass
    SHADOWS[:] = alive


# ---------------------------------------------------------------- sources
class Hub(QObject):
    """Qt signals the sources call from their threads (signals are thread-safe)."""
    line = Signal(str)
    status = Signal(str, str, str)  # source kind, state (on/wait/off), text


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
    """Sidebar row: coloured glyph, rounded inset highlight (accent, grey when the window is inactive)."""

    def __init__(self, text, icon_name, color_key, C, right=None):
        super().__init__()
        self.C, self.icon_name, self.color_key = C, icon_name, color_key
        self.selected, self.active = False, True
        self.setObjectName("siderow")
        self.setFixedHeight(28)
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
        self.selected = on
        self.retint()

    def set_active(self, on):
        self.active = on
        self.retint()

    def retint(self):
        on, white = self.selected, self.selected and self.active
        self.setProperty("selected", "active" if white else ("inactive" if on else ""))
        color = "#FFFFFF" if white else self.C[self.color_key]
        self.ic.setPixmap(icon(self.icon_name, color).pixmap(18, 18))
        self.txt.setStyleSheet(f"color: {'#FFFFFF' if white else self.C['label']}; background: transparent;")
        if isinstance(self.right, QLabel):
            self.right.setStyleSheet(f"color: {'#FFFFFF' if white else self.C['label2']}; background: transparent; font-size: 12px;")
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
        step = 1 if pw >= 300 else 2  # narrow chart: fewer time labels so they never touch
        for i in range(0, 5, step):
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
        v.setContentsMargins(INSET, INSET, INSET, INSET)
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
        self.forget = win._button("Forget Calibration…", False, None, win.forget_calibration)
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


# ---------------------------------------------------------------- style
def qss(C):
    """One stylesheet for every window, rebuilt when the appearance changes."""
    return f"""
    QWidget {{ font-size: 13px; color: {C['label']}; }}
    #root {{ background: {C['window']}; }}
    #sidebar {{ background: {C['sidebar']}; border-right: 1px solid {C['sep']}; }}
    #sidehead {{ font-size: 11px; font-weight: 600; color: {C['label2']}; padding: 0 10px; background: transparent; }}
    #sidefoot {{ font-size: 11px; color: {C['label2']}; padding: 0 10px; background: transparent; }}
    #siderow {{ border: none; border-radius: 6px; background: transparent; text-align: left; }}
    #siderow:hover {{ background: {C['hover']}; }}
    #siderow[selected="active"] {{ background: {C['accent']}; }}
    #siderow[selected="inactive"] {{ background: {C['selinactive']}; }}
    #main {{ background: {C['content']}; }}
    #toolbar {{ background: {C['content']}; border-bottom: 1px solid {C['sep']}; }}
    #title {{ font-size: 15px; font-weight: 700; background: transparent; }}
    #subtitle {{ font-size: 12px; color: {C['label2']}; background: transparent; }}
    #tbbtn {{ border: none; border-radius: 6px; background: transparent; }}
    #tbbtn:hover {{ background: {C['hover']}; }}
    #tbbtn:disabled {{ background: transparent; }}
    #pane, #pane > QWidget {{ background: {C['grouped']}; }}
    #primary {{ background: {C['accent']}; color: white; border: none; border-radius: 6px; padding: 0 12px; font-weight: 500; }}
    #primary:pressed {{ background: {QColor(C['accent']).darker(115).name()}; }}
    #primary[big="true"] {{ padding: 0 20px; font-size: 14px; }}
    #secondary {{ background: {C['card']}; color: {C['label']}; border: 1px solid {C['sep']}; border-radius: 6px; padding: 0 10px; font-weight: 500; }}
    #secondary:pressed, #secondary:checked {{ background: {C['hover']}; }}
    #secondary:disabled {{ color: {C['label3']}; }}
    #secondary[big="true"] {{ padding: 0 14px; }}
    #greettitle {{ font-size: 26px; font-weight: 700; background: transparent; }}
    #secondary_text {{ color: {C['label2']}; background: transparent; }}
    #errtext {{ color: {C['red_t']}; background: transparent; }}
    #card {{ background: {C['card']}; border-radius: 8px; }}
    #card QLabel {{ background: transparent; }}
    #cardkey {{ font-size: 12px; color: {C['label2']}; }}
    #cardval {{ font-size: 26px; font-weight: 600; }}
    #hero {{ font-size: 44px; font-weight: 600; }}
    #unit {{ font-size: 13px; color: {C['label2']}; padding-bottom: 5px; }}
    #unit[warn="true"] {{ color: {C['orange_t']}; font-weight: 600; }}
    #sectiontitle {{ font-size: 13px; font-weight: 600; color: {C['label2']}; padding-left: 4px; background: transparent; }}
    #seg {{ background: {C['track']}; border-radius: 6px; }}
    #segbtn {{ border: none; background: transparent; border-radius: 5px; padding: 0 10px; font-size: 12px; }}
    #segbtn:checked {{ background: {C['card']}; }}
    #inspector {{ background: {C['content']}; border-left: 1px solid {C['sep']}; }}
    #insphead {{ font-size: 11px; font-weight: 600; color: {C['label2']}; background: transparent; padding-left: 4px; }}
    #group {{ background: {C['grouped']}; border-radius: 10px; }}
    #group QLabel, #kvrow, #kvlast {{ background: transparent; }}
    #kvrow {{ border-bottom: 1px solid {C['sep']}; }}
    #kvlabel {{ color: {C['label2']}; }}
    #kvvalue[state="good"] {{ color: {C['green_t']}; }}
    #kvvalue[state="bad"] {{ color: {C['red_t']}; }}
    #raw {{ font-family: Menlo; font-size: 11px; }}
    #table, #guide {{ background: {C['card']}; alternate-background-color: {C['grouped']}; border: none; border-radius: 10px;
              selection-background-color: {C['accent']}; selection-color: white; }}
    #table QHeaderView::section, #guide QHeaderView::section {{ background: {C['card']}; color: {C['label2']}; font-size: 11px;
              font-weight: 600; border: none; border-bottom: 1px solid {C['sep']}; padding: 6px 8px; }}
    #table::item {{ padding: 0 8px; }}
    #guide::item {{ padding: 4px 8px; }}
    #linkbtn {{ border: none; background: transparent; color: {C['accent']}; font-size: 12px; padding: 2px 0; }}
    #linkbtn:hover {{ text-decoration: underline; }}
    #sheet, #settingswin, #guidewin, #consolewin, #panel, #setuppage {{ background: {C['content']}; }}
    #sheet QLabel, #settingswin QLabel, #guidewin QLabel, #setupwin QLabel {{ background: transparent; }}
    #setupbar {{ background: {C['window']}; border-top: 1px solid {C['sep']}; }}
    #setupstate {{ font-size: 13px; }}
    #steptitle {{ font-weight: 600; }}
    #stepdesc {{ font-size: 11px; color: {C['label2']}; background: transparent; }}
    #stepstate {{ font-size: 12px; }}
    #prefbar, #consolebar {{ background: {C['window']}; border-bottom: 1px solid {C['sep']}; }}
    #preftab {{ border: none; border-radius: 6px; background: transparent; font-size: 11px; color: {C['label2']}; }}
    #preftab:hover {{ background: {C['hover']}; }}
    #preftab:checked {{ background: {C['track']}; color: {C['accent']}; }}
    #prefpage {{ background: {C['content']}; }}
    #search {{ background: {C['track']}; border: none; border-radius: 6px; padding: 3px 7px; min-height: 18px; }}
    #console, #mono {{ font-family: Menlo; font-size: 11px; background: {C['content']}; border: none; }}
    #mono {{ background: {C['grouped']}; border-radius: 6px; padding: 4px; }}
    #consolefoot {{ font-size: 11px; color: {C['label2']}; background: {C['window']}; border-top: 1px solid {C['sep']}; padding: 4px 20px; }}
    QDockWidget {{ font-size: 11px; font-weight: 600; color: {C['label2']}; }}
    QDockWidget::title {{ background: {C['window']}; padding: 5px 10px; border-top: 1px solid {C['sep']}; }}
    #toast {{ background: {C['card']}; border: 1px solid {C['sep']}; border-radius: 8px; padding: 8px 14px; }}
    QToolTip {{ background: {C['card']}; color: {C['label']}; border: 1px solid {C['sep']}; padding: 4px 8px; font-size: 11px; }}
    """


# ---------------------------------------------------------------- commands and panels
@dataclass
class Cmd:
    """One command. The same QAction is used in the menu bar, toolbar, sidebar and guide."""
    key: str
    text: str
    shortcut: object  # str, QKeySequence.StandardKey, a list of those, or None
    tip: str  # one-line explanation: tooltip, status tip and the guide
    fn: object
    role: object = None
    checkable: bool = False


@dataclass
class PanelSpec:
    """A tool panel, opened from Window. Add one entry (and its builder) to add a panel."""
    key: str
    title: str
    shortcut: str
    tip: str
    factory: object
    area: object = Qt.BottomDockWidgetArea


def build_raw_stream(win):
    w = QWidget()
    w.setObjectName("panel")
    v = QVBoxLayout(w)
    v.setContentsMargins(10, 8, 10, 10)
    v.setSpacing(6)
    bar = QHBoxLayout()
    bar.setSpacing(8)
    hint = QLabel("Every line the board sends, newest at the bottom")
    hint.setObjectName("stepdesc")
    bar.addWidget(hint)
    bar.addStretch(1)
    pause = win._button("Pause", False)
    pause.setCheckable(True)
    clear = win._button("Clear", False)
    bar.addWidget(pause)
    bar.addWidget(clear)
    v.addLayout(bar)
    text = QPlainTextEdit()
    text.setObjectName("mono")
    text.setReadOnly(True)
    text.setMaximumBlockCount(2000)
    v.addWidget(text, 1)

    def add(raw):
        clean = ANSI_RE.sub("", raw).strip()
        if clean and not pause.isChecked():
            text.appendPlainText(time.strftime("%H:%M:%S  ") + clean)

    win.hub.line.connect(add)
    pause.toggled.connect(lambda on: pause.setText("Resume" if on else "Pause"))
    clear.clicked.connect(text.clear)
    return w


PANELS = [
    PanelSpec("raw", "Raw Stream", "Alt+Ctrl+R",
              "Show every line the board sends, including its status and calibration messages.",
              build_raw_stream),
]


def confirm(parent, title, text, verb):
    """Alert for something that can't be undone. Cancel is the default button."""
    m = QMessageBox(parent)
    m.setIcon(QMessageBox.Warning)
    m.setText(title)
    m.setInformativeText(text)
    go = m.addButton(verb, QMessageBox.DestructiveRole)
    cancel = m.addButton(QMessageBox.Cancel)
    m.setDefaultButton(cancel)
    m.setEscapeButton(cancel)
    m.exec()
    ok = m.clickedButton() is go
    uilog.info("confirm %r: %s", title, verb if ok else "Cancel")
    return ok


# ---------------------------------------------------------------- main window
class Main(QMainWindow):
    def __init__(self, settings, logs):
        super().__init__()
        self.S, self.logs = settings, logs
        self.C = dict(LIGHT)
        self.hub = Hub()
        self.hub.line.connect(self.on_line)
        self.hub.status.connect(self.on_status)
        self.source = None
        self.conn = None
        self.since = 0.0
        self.samples = []  # (t, rpm, revs, raw, phase)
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
        self.windows = {}
        self.crash_box = None
        self.task = TaskBridge()
        self.from_board = False  # True while copying the board's power setting into Settings
        self.feed = None
        self.feed_err = ""
        self.ticks = 0
        self.theming = False

        self.setWindowTitle("CrankLink")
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

        self._commands()
        self._panels()
        self._menus()
        self._wire_controls()
        self.default_state = self.saveState()
        q = self.S.q
        if q.value("geom/main") is not None:
            self.restoreGeometry(q.value("geom/main"))
        if q.value("state/main") is not None:
            self.restoreState(q.value("state/main"))

        self.S.changed.connect(self.on_setting)
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _: self.apply_theme())
        self.apply_theme()
        for k in ("chart_span", "show_inspector", "ble_name"):
            self.on_setting(k, self.S.get(k))
        self.refresh()
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(250)
        self.anim = QTimer(self)
        self.anim.timeout.connect(self._animate)
        self.anim.start(33)
        uilog.info("CrankLink started")

    # ---------- commands, menus, panels ----------
    def _commands(self):
        K = QKeySequence.StandardKey
        R = QAction.MenuRole
        cmds = [
            Cmd("settings", "Settings…", K.Preferences,
                "Open Settings: appearance, chart span, Bluetooth name and advanced options.",
                lambda: self.show_window("settings"), R.PreferencesRole),
            Cmd("export", "Export CSV…", "Shift+Ctrl+E",
                "Save every reading of this session (time, RPM, revolutions, phase) as a CSV file.", self.export_csv),
            Cmd("close", "Close Window", K.Close,
                "Close the front window. Closing the main window quits CrankLink.", self.close_front),
            Cmd("live", "Live", "Ctrl+1", "Show live cadence, the cadence chart and the crank phase dial.",
                lambda: self.set_view("live")),
            Cmd("log", "Log", "Ctrl+2", "Show the readings as a table, newest first.", lambda: self.set_view("log")),
            Cmd("span30", "30 Seconds", None, "Show the last 30 seconds on the cadence chart.",
                lambda: self.S.set("chart_span", 30), checkable=True),
            Cmd("span60", "1 Minute", None, "Show the last minute on the cadence chart.",
                lambda: self.S.set("chart_span", 60), checkable=True),
            Cmd("span300", "5 Minutes", None, "Show the last 5 minutes on the cadence chart.",
                lambda: self.S.set("chart_span", 300), checkable=True),
            Cmd("inspector", "Hide Inspector", "Alt+Ctrl+I",
                "Show or hide the inspector on the right: connection, data rate and checks.",
                lambda: self.S.set("show_inspector", not self.S.get("show_inspector"))),
            Cmd("usb", "Connect over USB", "Ctrl+U",
                "Read the board through the USB cable (the first /dev/cu.usbmodem port).",
                lambda: self.connect_to("usb")),
            Cmd("ble", "Connect over Bluetooth", "Ctrl+B",
                "Search for the board by its Bluetooth name (Settings ▸ Device) and connect. Takes up to 15 s.",
                lambda: self.connect_to("ble")),
            Cmd("demo", "Demo Signal", "Ctrl+D", "Play a simulated crank, to try the app without the board.",
                lambda: self.connect_to("demo")),
            Cmd("disconnect", "Disconnect", "Ctrl+.",
                "Stop reading from the board and free the USB port or Bluetooth link.", self.disconnect),
            Cmd("calibrate", "Calibrate…", "Ctrl+K",
                "Teach the board which way is forward and where 0° is, in three short steps.", self.open_calibrate),
            Cmd("share", "Share Data with Other Apps", None,
                "Send live cadence, revolutions and crank angle to other programs on this Mac "
                "(WebSocket, HTTP, UDP and OSC on localhost). Ports are in Settings ▸ Sharing.",
                lambda: self.S.set("share", not self.S.get("share")), checkable=True),
            Cmd("feedpage", "Open Feed Page", None,
                "Open http://localhost:8765 in the browser: live numbers and copy-paste examples "
                "for JavaScript, Python, Unity and OSC.", self.open_feed_page),
            Cmd("copyfeed", "Copy Feed Address", None,
                "Copy the WebSocket address (ws://localhost:8765/ws) to paste into another program.",
                self.copy_feed_address),
            Cmd("forget", "Forget Calibration…", None,
                "Erase the calibration saved on the board. Asks first.", self.forget_calibration),
            Cmd("firmware", "Install Firmware…", None,
                "Copy the crank firmware and its Bluetooth library onto the board (CIRCUITPY drive).",
                lambda: self.show_window("setup", "firmware")),
            Cmd("reset", "Reset Session…", "Ctrl+R",
                "Clear this session's readings, chart and counters. Asks first.", self.reset_session),
            Cmd("minimize", "Minimize", "Ctrl+M", "Minimize the front window to the Dock.",
                lambda: self.front().showMinimized()),
            Cmd("zoom", "Zoom", None, "Make the front window as large as the screen allows, or put it back.",
                self.zoom_front),
            Cmd("console", "Debug Console", "Alt+Ctrl+L",
                "Show the app's log live: actions, connections, board messages and errors.",
                lambda: self.show_window("console")),
            Cmd("resetlayout", "Reset Layout", None,
                "Put the window size, the inspector and the panels back the way they started.", self.reset_layout),
            Cmd("setup", "Setup Assistant…", None,
                "Step by step from parts to a calibrated sensor: wiring, CircuitPython, firmware, check, calibrate.",
                lambda: self.show_window("setup")),
            Cmd("guide", "CrankLink Guide", [K.HelpContents, "F1"],
                "Search every command: where it is, its shortcut and what it does.",
                lambda: self.show_window("guide")),
            Cmd("logs", "Reveal Logs in Finder", None, "Open the folder with the app's log files.", self.reveal_logs),
            Cmd("about", "About CrankLink", None, "Show the version and what the app is for.", self.about,
                R.AboutRole),
        ]
        self.cmds, self.A = cmds, {}
        for c in cmds:
            if not c.tip:
                raise RuntimeError(f"Command {c.key!r} has no explanation for the guide")
            a = QAction(c.text, self)
            if c.shortcut is not None:
                seqs = c.shortcut if isinstance(c.shortcut, list) else [c.shortcut]
                a.setShortcuts([QKeySequence(s) for s in seqs])
                a.setShortcutContext(Qt.ApplicationShortcut)
            a.setStatusTip(c.tip)
            a.setToolTip(c.tip)
            a.setMenuRole(c.role or R.NoRole)
            a.setCheckable(c.checkable)
            a.triggered.connect(lambda _=False, c=c: self._run(c))
            self.A[c.key] = a
        grp = QActionGroup(self)
        for k in ("span30", "span60", "span300"):
            grp.addAction(self.A[k])

    def _run(self, c):
        uilog.info("action: %s", self.A[c.key].text())
        c.fn()

    def _panels(self):
        self.docks = {}
        for p in PANELS:
            d = QDockWidget(p.title, self)
            d.setObjectName("dock_" + p.key)
            d.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea | Qt.BottomDockWidgetArea)
            d.setWidget(p.factory(self))
            self.addDockWidget(p.area, d)
            d.hide()
            a = d.toggleViewAction()
            a.setShortcut(QKeySequence(p.shortcut))
            a.setShortcutContext(Qt.ApplicationShortcut)
            a.setMenuRole(QAction.MenuRole.NoRole)
            a.setToolTip(p.tip)
            a.setStatusTip(p.tip)
            a.triggered.connect(lambda on, t=p.title: uilog.info("action: %s %s", "Show" if on else "Hide", t))
            key = "panel_" + p.key
            self.A[key] = a
            self.cmds.append(Cmd(key, p.title, p.shortcut, p.tip, None))
            self.docks[p.key] = d

    MENUS = {
        "File": ["settings", "-", "export", "-", "close"],
        "View": ["live", "log", "-", "Chart Span:span30,span60,span300", "-", "inspector"],
        "Device": ["usb", "ble", "demo", "disconnect", "-", "calibrate", "forget", "-", "share", "feedpage", "copyfeed", "-", "firmware", "-", "reset"],
        "Window": ["minimize", "zoom", "-", "@panels", "console", "-", "resetlayout"],
        "Help": ["setup", "guide", "logs", "-", "about"],
    }

    def _menus(self):
        # macOS shows one native menu bar for the whole app; on Linux/Windows the
        # menu bar must be attached to the window or it won't be visible.
        self.mb = QMenuBar(None) if sys.platform == "darwin" else self.menuBar()
        self.where = {}
        for title, items in self.MENUS.items():
            m = self.mb.addMenu(title)
            for it in items:
                if it == "-":
                    m.addSeparator()
                elif it == "@panels":
                    for p in PANELS:
                        m.addAction(self.A["panel_" + p.key])
                        self.where["panel_" + p.key] = title
                elif ":" in it:
                    name, keys = it.split(":")
                    sub = m.addMenu(name)
                    for k in keys.split(","):
                        sub.addAction(self.A[k])
                        self.where[k] = f"{title} ▸ {name}"
                else:
                    m.addAction(self.A[it])
                    self.where[it] = title
        self.where["settings"] = "CrankLink (app menu)"
        self.where["about"] = "CrankLink (app menu)"
        missing = [c.key for c in self.cmds if c.key not in self.where]
        if missing:
            raise RuntimeError(f"Commands not in any menu: {missing}")

    def _wire_controls(self):
        """Window controls trigger the same actions as the menus."""
        for k, row in self.conn_rows.items():
            row.clicked.connect(self.A[k].trigger)
            row.setToolTip(self._tip(k))
        for k, row in self.view_rows.items():
            row.clicked.connect(self.A[k].trigger)
            row.setToolTip(self._tip(k))
        for k, b in self.tb.items():
            b.clicked.connect(self.A[k].trigger)
            b.setToolTip(self._tip(k))
        self.cal_link.clicked.connect(self.A["calibrate"].trigger)
        self.cal_link.setToolTip(self._tip("calibrate"))

    def _tip(self, key):
        a = self.A[key]
        sc = a.shortcut().toString(QKeySequence.NativeText)
        return f"{a.text()}  {sc}" if sc else a.text()

    def guide_entries(self):
        """(command, where, shortcut, what it does, action or None) for the Help guide."""
        out = []
        for c in self.cmds:
            a = self.A[c.key]
            out.append((c.text, self.where[c.key], a.shortcut().toString(QKeySequence.NativeText), c.tip, a))
        for name, where, tip in GUIDE_EXTRA:
            out.append((name, where, "", tip, None))
        return out

    # ---------- building ----------
    def _sidebar(self):
        C = self.C
        sb = QWidget()
        sb.setObjectName("sidebar")
        sb.setFixedWidth(SIDEBAR_W)
        v = QVBoxLayout(sb)
        v.setContentsMargins(10, 16, 10, 14)
        v.setSpacing(0)

        def head(t):
            l = QLabel(t)
            l.setObjectName("sidehead")
            return l

        v.addWidget(head("Connect"))
        v.addSpacing(TITLE_GAP)
        self.dots = {}
        self.conn_rows = {}
        for kind, text, ic, col in (("usb", "USB cable", "usb", "accent"),
                                    ("ble", "Bluetooth", "bt", "indigo"),
                                    ("demo", "Demo signal", "wave", "orange")):
            d = Dot(C)
            self.dots[kind] = d
            row = SideRow(text, ic, col, C, d)
            self.conn_rows[kind] = row
            v.addWidget(row)
        v.addSpacing(SECTION)
        v.addWidget(head("View"))
        v.addSpacing(TITLE_GAP)
        self.view_rows = {}
        self.log_count = QLabel("0")
        for key, text, ic, col, right in (("live", "Live", "gauge", "green", None),
                                          ("log", "Log", "list", "gray", self.log_count)):
            row = SideRow(text, ic, col, C, right)
            self.view_rows[key] = row
            v.addWidget(row)
        v.addStretch(1)
        self.foot = QLabel("")
        self.foot.setObjectName("sidefoot")
        v.addWidget(self.foot)
        return sb

    def _toolbar(self):
        tb = QWidget()
        tb.setObjectName("toolbar")
        tb.setFixedHeight(52)
        h = QHBoxLayout(tb)
        h.setContentsMargins(INSET, 0, INSET - 6, 0)
        h.setSpacing(4)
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
        self.tb_icons = {"calibrate": "target", "reset": "reset", "export": "down", "disconnect": "x"}
        for key in self.tb_icons:
            b = QPushButton()
            b.setObjectName("tbbtn")
            b.setFixedSize(28, 28)
            b.setIconSize(QSize(17, 17))
            self.tb[key] = b
            h.addWidget(b)
        return tb

    def _button(self, text, primary, ic=None, cb=None, height=22):
        b = QPushButton(text)
        b.setObjectName("primary" if primary else "secondary")
        b.setFixedHeight(height)
        b.setProperty("big", height > 22)
        if ic:
            b.setIcon(icon(ic, "#FFFFFF" if primary else self.C["label"], 15))
            b.setIconSize(QSize(15, 15))
        if cb:
            b.clicked.connect(lambda _=False: cb())
        if not primary:
            shadow(b, self.C, 3, 1)
        return b

    def _empty(self):
        """Greeting screen: one decision (how to connect), so it is roomy."""
        w = QWidget()
        outer = QHBoxLayout(w)
        outer.addStretch(1)
        col = QWidget()
        col.setFixedWidth(440)
        v = QVBoxLayout(col)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addStretch(1)
        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignCenter)
        t = QLabel("Connect your crank sensor")
        t.setObjectName("greettitle")
        t.setAlignment(Qt.AlignCenter)
        p = QLabel("Plug the board in with USB, or turn it on and connect over Bluetooth. "
                   "Cadence shows up here as you turn the crank.")
        p.setObjectName("secondary_text")
        p.setWordWrap(True)
        p.setAlignment(Qt.AlignCenter)
        go = self._button("Connect over USB", True, "usb", lambda: self.A["usb"].trigger(), height=32)
        go.setMinimumWidth(220)
        row = QHBoxLayout()
        row.setSpacing(CTRL_GAP)
        row.addStretch(1)
        row.addWidget(self._button("Bluetooth", False, "bt", lambda: self.A["ble"].trigger(), height=28))
        row.addWidget(self._button("Try the demo", False, "wave", lambda: self.A["demo"].trigger(), height=28))
        row.addStretch(1)
        v.addWidget(self.empty_icon)
        v.addSpacing(16)
        v.addWidget(t)
        v.addSpacing(8)
        v.addWidget(p)
        v.addSpacing(24)
        v.addWidget(go, 0, Qt.AlignHCenter)
        v.addSpacing(12)
        v.addLayout(row)
        v.addSpacing(16)
        new = QPushButton("New board? Open the Setup Assistant…")
        new.setObjectName("linkbtn")
        new.setCursor(Qt.PointingHandCursor)
        new.clicked.connect(lambda: self.A["setup"].trigger())
        v.addWidget(new, 0, Qt.AlignHCenter)
        self.empty_err = QLabel("")
        self.empty_err.setObjectName("errtext")
        self.empty_err.setWordWrap(True)
        self.empty_err.setAlignment(Qt.AlignCenter)
        v.addSpacing(16)
        v.addWidget(self.empty_err)
        v.addStretch(1)
        outer.addWidget(col)
        outer.addStretch(1)
        return w

    def _card(self, key, unit, hero=False):
        c = QFrame()
        c.setObjectName("card")
        shadow(c, self.C)
        v = QVBoxLayout(c)
        v.setContentsMargins(PAD_H, PAD_V, PAD_H, PAD_V)
        v.setSpacing(2)
        k = QLabel(key)
        k.setObjectName("cardkey")
        row = QHBoxLayout()
        row.setSpacing(4)
        val = QLabel("0" if hero else "–")
        val.setObjectName("hero" if hero else "cardval")
        row.addWidget(val, 0, Qt.AlignBottom)
        c.unit = None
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

    def _section(self, title, widget, stretch=1):
        box = QVBoxLayout()
        box.setSpacing(0)
        st = QLabel(title)
        st.setObjectName("sectiontitle")
        box.addWidget(st)
        box.addSpacing(TITLE_GAP)
        box.addWidget(widget, stretch)
        return box

    def _live(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(INSET, INSET, INSET, INSET)
        v.setSpacing(0)
        g = QGridLayout()
        g.setSpacing(GAP)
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
        v.addSpacing(SECTION)
        lower = QHBoxLayout()
        lower.setSpacing(GAP)

        card = QFrame()
        card.setObjectName("card")
        shadow(card, self.C)
        cv = QVBoxLayout(card)
        cv.setContentsMargins(PAD_H, PAD_V, PAD_H, PAD_V)
        cv.setSpacing(6)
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
        self.seg_btns = {}
        for secs, text in ((30, "30 s"), (60, "1 min"), (300, "5 min")):
            b = QPushButton(text)
            b.setObjectName("segbtn")
            b.setCheckable(True)
            b.setFixedHeight(20)
            b.setToolTip(self.cmd_tip(f"span{secs}"))
            b.clicked.connect(lambda _=False, s=secs: self.S.set("chart_span", s))
            self.seg_btns[secs] = b
            sh.addWidget(b)
        head.addWidget(seg)
        cv.addLayout(head)
        self.chart = Chart(self, self.C)
        cv.addWidget(self.chart, 1)
        lower.addLayout(self._section("Cadence over time", card), 1)

        dc = QFrame()
        dc.setObjectName("card")
        dc.setFixedWidth(230)
        shadow(dc, self.C)
        dv = QVBoxLayout(dc)
        dv.setContentsMargins(PAD_H, PAD_V, PAD_H, PAD_V)
        dv.setSpacing(4)
        dh = QHBoxLayout()
        self.v_phase = QLabel("–")
        self.v_phase.setObjectName("cardval")
        dh.addWidget(self.v_phase, 0, Qt.AlignBottom)
        dh.addStretch(1)
        self.cal_link = QPushButton("Calibrate…")
        self.cal_link.setObjectName("linkbtn")
        self.cal_link.setCursor(Qt.PointingHandCursor)
        dh.addWidget(self.cal_link, 0, Qt.AlignTop)
        dv.addLayout(dh)
        self.dial = CrankDial(self.C)
        dv.addWidget(self.dial, 1)
        self.phase_hint = QLabel("")
        self.phase_hint.setObjectName("stepdesc")
        self.phase_hint.setWordWrap(True)
        dv.addWidget(self.phase_hint)
        lower.addLayout(self._section("Crank phase", dc))
        v.addLayout(lower, 1)
        return w

    def cmd_tip(self, key):
        return {"span30": "Show the last 30 seconds", "span60": "Show the last minute",
                "span300": "Show the last 5 minutes"}[key]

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

    def _update_inspector(self):
        # Narrow windows: hide the inspector first, then stack the stat cards.
        cw = self.centralWidget().width()
        greeting = self.stack.currentIndex() == 0  # nothing to inspect before connecting
        want = self.S.get("show_inspector") and not greeting
        self.inspector.setVisible(want and cw >= 1060)
        content = cw - SIDEBAR_W - (INSPECTOR_W if self.inspector.isVisible() else 0)
        self._layout_stats(4 if content >= 640 else 2)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_inspector()

    def _log(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(INSET, INSET, INSET, INSET)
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
        w.setFixedWidth(INSPECTOR_W)
        v = QVBoxLayout(w)
        v.setContentsMargins(INSET, INSET, INSET, INSET)
        v.setSpacing(0)
        self.kv = {}

        def group(title, rows, last=False):
            h = QLabel(title)
            h.setObjectName("insphead")
            v.addWidget(h)
            v.addSpacing(TITLE_GAP)
            g = QFrame()
            g.setObjectName("group")
            gv = QVBoxLayout(g)
            gv.setContentsMargins(PAD_H, 0, PAD_H, 0)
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
            if not last:
                v.addSpacing(SECTION)

        group("Connection", [("transport", "Transport"), ("device", "Device"), ("time", "Connected for")])
        group("Data", [("lines", "Lines received"), ("rate", "Rate"), ("bad", "Unparsed lines"), ("age", "Last update")])
        group("Sharing", [("share", "Other apps"), ("share_addr", "Address")])
        group("Last line", [("last", None)])
        group("Checks", [("c_stream", "Sensor streaming"), ("c_still", "Still reads 0 RPM"), ("c_turns", "Turns counted"),
                         ("c_back", "Backward seen"), ("c_cal", "Calibrated")], last=True)
        v.addStretch(1)
        return w

    # ---------- theme ----------
    def apply_theme(self):
        if self.theming:
            return
        self.theming = True
        try:
            pref = self.S.get("appearance")
            hints = QGuiApplication.styleHints()
            hints.setColorScheme({"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(pref, Qt.ColorScheme.Unknown))
            dark = hints.colorScheme() == Qt.ColorScheme.Dark
            self.C.clear()
            self.C.update(DARK if dark else LIGHT)
            QApplication.instance().setStyleSheet(qss(self.C))
            retint_shadows(self.C)
            self.empty_icon.setPixmap(icon("bike", self.C["label3"], 48, 1.4).pixmap(48, 48))
            for r in list(self.conn_rows.values()) + list(self.view_rows.values()):
                r.retint()
            self.refresh()
            for w in self.windows.values():
                if hasattr(w, "retint"):
                    w.retint()
            uilog.info("appearance: %s (%s)", pref, "dark" if dark else "light")
        finally:
            self.theming = False

    # ---------- settings ----------
    def on_setting(self, key, val):
        if key == "appearance":
            self.apply_theme()
        elif key == "chart_span":
            self.chart.span = val
            self.chart.update()
            for s, b in self.seg_btns.items():
                b.setChecked(s == val)
            for s in (30, 60, 300):
                self.A[f"span{s}"].setChecked(s == val)
        elif key == "show_inspector":
            self.A["inspector"].setText("Hide Inspector" if val else "Show Inspector")
            self._update_inspector()
        elif key == "ble_name":
            self.foot.setText(f"Board: SuperMini nRF52840\nAdvertises as {val}")
        elif key == "share":
            self.A["share"].setChecked(bool(val))
            self.start_feed() if val else self.stop_feed()
        elif key in ("share_http", "share_udp", "share_osc") and self.S.get("share"):
            self.stop_feed()
            self.start_feed()
        elif key in ("power_w60", "power_kind") and not self.from_board and self.conn:
            self.send(f"power {self.S.get('power_w60')} {self.S.get('power_kind')}")
        elif key == "log_rows":
            if self.view == "log":
                self._fill_log()
        elif key == "history_min":
            self._trim()
        elif key == "debug_logging":
            log.setLevel(logging.DEBUG if val else logging.INFO)

    # ---------- windows ----------
    def front(self):
        w = QApplication.activeWindow()
        return w if w is not None else self

    def close_front(self):
        w = self.front()
        (self if w is self else w).close()

    def zoom_front(self):
        w = self.front()
        w.showNormal() if w.isMaximized() else w.showMaximized()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and hasattr(self, "view_rows"):
            for r in list(self.conn_rows.values()) + list(self.view_rows.values()):
                r.set_active(self.isActiveWindow())

    def show_window(self, key, page=None):
        """Each secondary window exists once; asking again brings it to the front."""
        w = self.windows.get(key)
        if w is None:
            w = {"settings": SettingsWindow, "console": ConsoleWindow, "guide": GuideWindow,
                 "setup": SetupWindow}[key](self)
            g = self.S.q.value(f"geom/{key}")
            if g is not None:
                w.restoreGeometry(g)
            self.windows[key] = w
        w.show()
        w.raise_()
        w.activateWindow()
        if page:
            w.go(page)
        return w

    def reset_layout(self):
        self.restoreState(self.default_state)
        self.showNormal()
        self.resize(1180, 760)
        self.S.set("show_inspector", True)
        for k, w in self.windows.items():
            self.S.q.remove(f"geom/{k}")
        self.toast("Layout reset")

    def reveal_logs(self):
        subprocess.Popen(["open", LOG_DIR])

    def about(self):
        QMessageBox.about(self, "About CrankLink",
                          f"<b>CrankLink</b> {VERSION}<br><br>Tests the bike crank IMU: live cadence, crank phase "
                          "and calibration, over USB or Bluetooth.")

    def on_crash(self, where, message):
        if self.crash_box is not None:  # one alert at a time
            return
        m = QMessageBox(self)
        m.setIcon(QMessageBox.Critical)
        m.setText(f"Something went wrong in {where}")
        m.setInformativeText(message + "\n\nThe details are in the Debug Console and the log file.")
        show = m.addButton("Show Debug Console", QMessageBox.ActionRole)
        m.addButton(QMessageBox.Ok)
        self.crash_box = m
        m.exec()
        self.crash_box = None
        if m.clickedButton() is show:
            self.show_window("console")

    # ---------- state ----------
    def refresh(self):
        has = self.conn is not None or bool(self.samples)
        idx = 0 if not has else (1 if self.view == "live" else 2)
        self.stack.setCurrentIndex(idx)
        self.title.setText("CrankLink" if idx == 0 else ("Live" if self.view == "live" else "Log"))
        for k, r in self.view_rows.items():
            r.set_selected(k == self.view and has)
        on = self.conn is not None
        for k in ("disconnect", "calibrate", "forget"):
            self.A[k].setEnabled(on)
        for k in ("reset", "export"):
            self.A[k].setEnabled(bool(self.samples))
        self.A["live"].setEnabled(has)
        self.A["log"].setEnabled(has)
        self._update_inspector()
        for k, b in self.tb.items():
            b.setVisible(has)
            b.setEnabled(self.A[k].isEnabled())
            b.setIcon(icon(self.tb_icons[k], self.C["label2"] if b.isEnabled() else self.C["label3"], 17))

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
        on_line, on_status = self.hub.line.emit, self.hub.status.emit
        if kind == "ble":
            src = BleSource(on_line, on_status, self.S.get("ble_name"))
        else:
            src = {"usb": UsbSource, "demo": DemoSource}[kind](on_line, on_status)
        self.source, self.conn, self.since = src, kind, time.time()
        try:
            src.start()
        except Exception as e:
            log.getChild(kind).warning("couldn't connect: %s", e)
            self.source = self.conn = None
            self.set_status("Not connected", "off")
            self.empty_err.setText(str(e))
            self.toast(str(e), ok=False)
        self.refresh()

    def disconnect(self, quiet=False):
        if self.source:
            self.source.stop()
            log.getChild(self.conn).info("disconnected")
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
        lg = log.getChild(kind)
        if state == "off":
            lg.warning("%s", text)
            self.source = self.conn = None
            self.cal_state = dict.fromkeys(self.cal_state)
            if self.sheet:
                self.sheet.reject()
            self.empty_err.setText(text)
            self.toast(text, ok=False)
        elif state == "on":
            lg.info("%s", text)
            self.since = time.time()
            self.toast(text.split(" · ")[0])
            if self.S.get("ask_cal"):
                QTimer.singleShot(600, lambda: self.send("cal ?"))
            QTimer.singleShot(900, lambda: self.send("power ?"))
        else:
            lg.info("%s", text)
        self.set_status(text if state != "off" else "Not connected", state)
        self.refresh()

    def on_line(self, raw):
        clean = ANSI_RE.sub("", raw).strip()
        if not clean or self.conn is None:
            return
        self.lines += 1
        self.kv["last"].setText(clean)
        if clean.startswith("cal:"):
            dlog.info("%s", clean)
            self.on_cal(clean[4:].strip())
            return
        if clean.startswith("status:"):
            dlog.info("%s", clean)
            return
        if clean.startswith("power:"):
            dlog.info("%s", clean)
            self.on_power(clean[6:].strip())
            return
        m = LINE_RE.search(clean)
        if not m:
            self.bad += 1
            dlog.debug("unparsed line: %r", clean)
            return
        rpm, revs = float(m.group(1)), int(m.group(2))
        back = rpm < 0
        c1 = self.stat_cards[0]
        c1.unit.setText("RPM · backward" if back else "RPM")
        c1.unit.setProperty("warn", back)
        c1.unit.style().unpolish(c1.unit)
        c1.unit.style().polish(c1.unit)
        if back:
            self.back_n += 1
        phase = float(m.group(3)) if m.group(3) else None
        if self.rev_base is None or revs < self.rev_base:
            self.rev_base = revs
        s = (time.time(), rpm, revs - self.rev_base, clean, phase)
        if self.feed:
            self.feed.publish(reading_dict(rpm, revs, phase, s[0], getattr(self.source, "device", None)))
        if phase is not None:
            self.dial.set(phase, rpm)
            self.v_phase.setText(f"{phase:.0f}°")
        first = not self.samples
        self.samples.append(s)
        self._trim()
        self.last_at = s[0]
        if rpm == 0:
            self.still_seen = True
        if abs(rpm) > 5:
            self.mov_sum += abs(rpm)
            self.mov_n += 1
            self.mov_max = max(self.mov_max, abs(rpm))
        self.v_rpm.setText(str(round(abs(rpm))))
        self.v_revs.setText(str(s[2]))
        self.v_avg.setText(str(round(self.mov_sum / self.mov_n)) if self.mov_n else "–")
        self.v_max.setText(str(round(self.mov_max)) if self.mov_n else "–")
        self.log_count.setText(str(len(self.samples)))
        if self.view == "log":
            self._log_row(s)
        if first:
            self.refresh()

    def _trim(self):
        """Keep only Settings ▸ Advanced ▸ Keep data for (readings come 10 a second)."""
        cap = self.S.get("history_min") * 60 * 12
        if len(self.samples) > cap * 1.1:
            del self.samples[:len(self.samples) - cap]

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
        cap = self.S.get("log_rows")
        if t.rowCount() > cap:
            t.setRowCount(cap)

    def _fill_log(self):
        self.table.setRowCount(0)
        for s in self.samples[-self.S.get("log_rows"):]:
            self._log_row(s)

    def reset_session(self):
        n = len(self.samples)
        if n and not confirm(self, f"Discard {n:,} readings from this session?",
                             "The chart, the log and the counters start again from zero. "
                             "Export CSV first if you want to keep them.", "Discard"):
            return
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
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", os.path.join(os.path.expanduser("~/Desktop"), name),
                                              "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["time_iso", "rpm", "revs", "phase_deg"])
                for t, rpm, revs, _, ph in self.samples:
                    w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}",
                                rpm, revs, "" if ph is None else ph])
        except OSError as e:
            uilog.error("export failed: %s", e)
            self.toast(f"Couldn't save: {e.strerror}", ok=False)
            return
        uilog.info("exported %d readings to %s", len(self.samples), path)
        self.toast(f"Exported {len(self.samples):,} readings to {os.path.basename(path)}")

    def _check(self, key, ok, yes, no):
        lab = self.kv[key]
        if ok is None:
            lab.setText("–")
            lab.setProperty("state", "")
        else:
            lab.setText(yes if ok else no)
            lab.setProperty("state", "good" if ok else "bad")
        lab.style().unpolish(lab)
        lab.style().polish(lab)

    def _tick(self):
        now = time.time()
        names = {"usb": "USB", "ble": "Bluetooth", "demo": "Demo signal"}
        on = self.conn is not None
        if "share" in self.kv:
            if self.feed:
                n = self.feed.client_count
                self.kv["share"].setText(f"On · {n} listening" if n else "On")
                self.kv["share_addr"].setText(f"localhost:{self.S.get('share_http')}")
            else:
                self.kv["share"].setText(self.feed_err or "Off")
                self.kv["share_addr"].setText("–")
        self.kv["transport"].setText(names[self.conn] if on else "–")
        self.kv["device"].setText(getattr(self.source, "device", "–") if on else "–")
        secs = int(now - self.since)
        self.kv["time"].setText(f"{secs // 60}:{secs % 60:02d}" if on else "–")
        self.kv["lines"].setText(f"{self.lines:,}")
        self.kv["bad"].setText(str(self.bad))
        recent = sum(1 for s in self.samples[-40:] if s[0] > now - 3)
        self.kv["rate"].setText(f"{recent / 3:.1f} /s" if on else "–")
        self.kv["age"].setText(f"{now - self.last_at:.1f} s ago" if self.last_at else "–")
        self._check("c_stream", bool(self.last_at and now - self.last_at < 2) if on else None, "Yes", "No data")
        self._check("c_still", self.still_seen if self.samples else None, "Yes", "Not yet")
        last = self.samples[-1] if self.samples else None
        self._check("c_turns", (last[2] > 0) if last else None, f"{last[2] if last else 0} so far", "Spin it")
        sp = self.cal_state["spin"]
        self._check("c_back", None if not self.samples else (True if self.back_n else (None if sp else False)),
                    "Yes", "Needs spin step")
        cs = list(self.cal_state.values())
        self._check("c_cal", None if (not on or None in cs) else all(cs), "Yes", "Partly" if any(cs) else "No")
        if self.stack.currentIndex() == 1:
            self.chart.update()
        self.ticks += 1
        if on and self.ticks % 4 == 0:
            dlog.debug("rate %.1f lines/s, %d lines, %d unparsed", recent / 3, self.lines, self.bad)

    def _animate(self):
        if self.stack.currentIndex() == 1 and self.dial.phase is not None:
            self.dial.update()

    # ---------- calibration ----------
    # ---------- sharing with other programs ----------
    def start_feed(self):
        if self.feed:
            return
        try:
            self.feed = Feed(self.S.get("share_http"), self.S.get("share_udp"), self.S.get("share_osc")).start()
            self.feed_err = ""
        except OSError as e:
            self.feed = None
            self.feed_err = f"Port {self.S.get('share_http')} is in use"
            log.getChild("feed").error("couldn't share on port %s: %s", self.S.get("share_http"), e)
            self.toast(f"Couldn't share data: port {self.S.get('share_http')} is in use. "
                       "Pick another in Settings ▸ Sharing.", ok=False)
        self._tick()

    def stop_feed(self):
        if self.feed:
            self.feed.stop()
            self.feed = None
        self._tick()

    def feed_url(self, ws=False):
        port = self.S.get("share_http")
        return f"ws://localhost:{port}/ws" if ws else f"http://localhost:{port}"

    def open_feed_page(self):
        if not self.feed:
            self.S.set("share", True)
        QDesktopServices.openUrl(QUrl(self.feed_url()))

    def copy_feed_address(self):
        QGuiApplication.clipboard().setText(self.feed_url(ws=True))
        self.toast(f"Copied {self.feed_url(ws=True)}")

    def on_power(self, text):
        """The board's power setting ("60 W at 60 rpm, friction[, saved]") is the one that counts:
        copy it into Settings without sending it back."""
        m = re.match(r"(\d+(?:\.\d+)?) W at 60 rpm, (friction|magnetic)(, (saved|not saved))?", text)
        if not m:
            self.toast(f"Board: {text}", ok=False)
            return
        self.from_board = True
        try:
            self.S.set("power_w60", int(round(float(m.group(1)))))
            self.S.set("power_kind", m.group(2))
        finally:
            self.from_board = False
        if m.group(4):
            self.toast(f"Estimated power: {m.group(1)} W at 60 RPM, {m.group(2)}"
                       + ("" if m.group(4) == "saved" else " (not saved on the board)"), ok=m.group(4) == "saved")

    def send(self, text):
        if self.source and hasattr(self.source, "send"):
            try:
                self.source.send(text)
                log.getChild(self.conn).info("sent %r", text)
            except Exception as e:
                log.getChild(self.conn).error("couldn't send %r: %s", text, e)
                self.toast(f"Couldn't send to the board: {e}", ok=False)

    def open_calibrate(self):
        if self.conn is None:
            return
        if self.sheet is None:
            self.sheet = CalibrateSheet(self)
            self.sheet.finished.connect(lambda _: setattr(self, "sheet", None))
            self.sheet.open()
        self.send("cal ?")

    def forget_calibration(self):
        if self.conn is None:
            return
        if confirm(self.sheet or self, "Forget the calibration saved on the board?",
                   "The board loses which way is forward and where 0° is. "
                   "You'll need to do all three calibration steps again.", "Forget"):
            self.send("cal clear")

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
        self._toast.setText(f'<span style="color:{color}">●</span>&nbsp;&nbsp;{html.escape(text)}')
        self._toast.adjustSize()
        par = self.centralWidget()
        self._toast.move((par.width() - self._toast.width()) // 2 + SIDEBAR_W // 2,
                         par.height() - self._toast.height() - 32)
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
        q = self.S.q
        q.setValue("geom/main", self.saveGeometry())
        q.setValue("state/main", self.saveState())
        self.disconnect(quiet=True)
        self.stop_feed()
        for w in list(self.windows.values()):
            w.close()
        uilog.info("CrankLink closed")
        super().closeEvent(e)
        QApplication.quit()


# ---------------------------------------------------------------- secondary windows
class Remembered(QWidget):
    """A secondary window that remembers where it was."""
    key = ""

    def __init__(self, win):
        super().__init__(None, Qt.Window)
        self.win = win

    def hideEvent(self, e):
        self.win.S.q.setValue(f"geom/{self.key}", self.saveGeometry())
        super().hideEvent(e)


class SettingsWindow(Remembered):
    """Settings (Cmd-,): tab icons on top, sized to each tab, changes apply at once."""
    key = "settings"
    TABS = (("general", "General", "gear"), ("device", "Device", "chip"), ("sharing", "Sharing", "share"),
            ("advanced", "Advanced", "sliders"))
    KEYS = {"general": ("appearance", "chart_span"), "device": ("ble_name", "ask_cal", "power_w60", "power_kind"),
            "sharing": ("share", "share_http", "share_udp", "share_osc"),
            "advanced": ("log_rows", "history_min", "debug_logging")}

    def __init__(self, win):
        super().__init__(win)
        self.S = win.S
        self.setObjectName("settingswin")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.setSizeConstraint(QLayout.SetFixedSize)
        bar = QWidget()
        bar.setObjectName("prefbar")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(INSET, 6, INSET, 6)
        bh.setSpacing(4)
        bh.addStretch(1)
        self.tabs = {}
        for key, text, ic in self.TABS:
            b = QToolButton()
            b.setObjectName("preftab")
            b.setText(text)
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setIconSize(QSize(24, 24))
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setFixedSize(76, 54)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            self.tabs[key] = b
            bh.addWidget(b)
        bh.addStretch(1)
        v.addWidget(bar)
        self.pages = {}
        self.ctl = {}
        for key, _, _ in self.TABS:
            p = getattr(self, f"_page_{key}")()
            self.pages[key] = p
            v.addWidget(p)
        self.S.changed.connect(lambda k, _: self.load(k))
        for k in DEFAULTS:
            self.load(k)
        self.retint()
        self.show_tab(self.S.q.value("prefs_tab", "general"))

    def retint(self):
        for key, _, ic in self.TABS:
            self.tabs[key].setIcon(icon(ic, self.win.C["accent"] if self.tabs[key].isChecked() else self.win.C["label2"], 24))

    def show_tab(self, key):
        if key not in self.pages:
            key = "general"
        for k, p in self.pages.items():
            p.setVisible(k == key)
            self.tabs[k].setChecked(k == key)
        self.setWindowTitle(dict((k, t) for k, t, _ in self.TABS)[key])
        self.S.q.setValue("prefs_tab", key)
        self.retint()
        uilog.info("settings tab: %s", key)

    # pages
    def _form(self):
        page = QWidget()
        page.setObjectName("prefpage")
        g = QGridLayout(page)
        g.setContentsMargins(INSET, INSET, INSET, INSET)
        g.setHorizontalSpacing(CTRL_GAP)
        g.setVerticalSpacing(4)
        g.setColumnMinimumWidth(0, 130)
        g.setColumnMinimumWidth(1, 300)
        return page, g

    def _row(self, g, label, widget, note=None):
        r = g.rowCount()
        if r:
            g.setRowMinimumHeight(r, GAP)
            r += 1
        if label:
            g.addWidget(QLabel(label + ":"), r, 0, Qt.AlignRight | Qt.AlignVCenter)
        g.addWidget(widget, r, 1, Qt.AlignLeft | Qt.AlignVCenter)
        if note:
            n = QLabel(note)
            n.setObjectName("stepdesc")
            n.setWordWrap(True)
            n.setFixedWidth(300)
            g.addWidget(n, r + 1, 1)

    def _buttons(self, g, tab, extra=None):
        r = g.rowCount()
        g.setRowMinimumHeight(r, SECTION)
        row = QHBoxLayout()
        row.setSpacing(CTRL_GAP)
        if extra:
            row.addWidget(extra)
        row.addStretch(1)
        b = self.win._button("Reset to Defaults", False)
        b.setToolTip("Put this tab's settings back to how they started.")
        b.clicked.connect(lambda: (uilog.info("action: Reset %s settings", tab), self.S.reset(self.KEYS[tab])))
        row.addWidget(b)
        g.addLayout(row, r + 1, 0, 1, 2)

    def _combo(self, key, items):
        c = QComboBox()
        for text, val in items:
            c.addItem(text, val)
        c.currentIndexChanged.connect(lambda i: self.S.set(key, c.itemData(i)))
        self.ctl[key] = c
        return c

    def _page_general(self):
        page, g = self._form()
        self._row(g, "Appearance", self._combo("appearance", [("System", "system"), ("Light", "light"), ("Dark", "dark")]),
                  "System follows the Mac's light or dark setting.")
        self._row(g, "Chart shows", self._combo("chart_span", [("Last 30 seconds", 30), ("Last minute", 60),
                                                               ("Last 5 minutes", 300)]),
                  "The same choice as the 30 s / 1 min / 5 min switch above the chart.")
        self._buttons(g, "general")
        return page

    def _page_device(self):
        page, g = self._form()
        e = QLineEdit()
        e.setFixedWidth(200)
        e.setPlaceholderText("CrankIMU")
        e.editingFinished.connect(lambda: self.S.set("ble_name", e.text().strip() or DEFAULTS["ble_name"]))
        self.ctl["ble_name"] = e
        self._row(g, "Bluetooth name", e,
                  "The name the board advertises. Change it only if you changed it in code.py. "
                  "Used the next time you connect.")
        cb = QCheckBox("Read the calibration state when connecting")
        cb.toggled.connect(lambda on: self.S.set("ask_cal", on))
        self.ctl["ask_cal"] = cb
        self._row(g, "On connect", cb, "Sends \"cal ?\" to the board, so the Calibrated check is filled in.")
        sp = QSpinBox()
        sp.setRange(5, 600)
        sp.setSingleStep(5)
        sp.setSuffix(" W at 60 RPM")
        sp.setFixedWidth(160)
        sp.setKeyboardTracking(False)  # send once, not on every digit typed
        sp.valueChanged.connect(lambda n: self.S.set("power_w60", n))
        self.ctl["power_w60"] = sp
        self._row(g, "Estimated power", sp,
                  "Training apps such as MyWhoosh need watts to move your rider. The sensor can't feel how "
                  "hard you push, so it estimates: raise this if the ride feels too easy for the effort. "
                  "Saved on the board.")
        self._row(g, "Resistance", self._combo("power_kind", [("Friction knob", "friction"),
                                                             ("Magnetic", "magnetic")]),
                  "Friction (most mini pedal exercisers): watts grow with cadence. "
                  "Magnetic (DeskCycle, basic trainers): watts grow with cadence squared.")
        self._buttons(g, "device")
        return page

    def _page_sharing(self):
        page, g = self._form()
        cb = QCheckBox("Share live data with other apps on this Mac")
        cb.toggled.connect(lambda on: self.S.set("share", on))
        self.ctl["share"] = cb
        self._row(g, "Sharing", cb, "Only programs on this Mac can read it. Open the feed page for examples.")
        for key, label, note in (("share_http", "Web port", "WebSocket ws://localhost:PORT/ws, and HTTP /latest, /stream."),
                                 ("share_udp", "UDP port", "One JSON message per reading, sent to 127.0.0.1."),
                                 ("share_osc", "OSC port", "/crank/rpm, /crank/revs, /crank/phase, /crank/backward.")):
            sp = QSpinBox()
            sp.setRange(1024, 65535)
            sp.setFixedWidth(100)
            sp.setKeyboardTracking(False)
            sp.valueChanged.connect(lambda n, k=key: self.S.set(k, n))
            self.ctl[key] = sp
            self._row(g, label, sp, note)
        page_btn = self.win._button("Open Feed Page", False, cb=self.win.open_feed_page)
        page_btn.setToolTip("Live numbers and copy-paste examples for JavaScript, Python, Unity and OSC.")
        self._buttons(g, "sharing", page_btn)
        return page

    def _page_advanced(self):
        page, g = self._form()
        sp = QSpinBox()
        sp.setRange(100, 5000)
        sp.setSingleStep(100)
        sp.setSuffix(" rows")
        sp.setFixedWidth(120)
        sp.valueChanged.connect(lambda n: self.S.set("log_rows", n))
        self.ctl["log_rows"] = sp
        self._row(g, "Log view shows", sp, "The newest readings in the Log view. The CSV export has more.")
        self._row(g, "Keep data for", self._combo("history_min", [("10 minutes", 10), ("30 minutes", 30),
                                                                  ("1 hour", 60)]),
                  "Older readings are dropped from the chart and the CSV export, so memory stays small.")
        cb = QCheckBox("Include debug messages")
        cb.toggled.connect(lambda on: self.S.set("debug_logging", on))
        self.ctl["debug_logging"] = cb
        self._row(g, "Logging", cb, "Adds data rates and unparsed lines to the Debug Console and the log file.")
        allb = self.win._button("Reset All Settings…", False)
        allb.setToolTip("Put every setting back to how it started. Asks first.")
        allb.clicked.connect(self.reset_all)
        self._buttons(g, "advanced", allb)
        return page

    def reset_all(self):
        if confirm(self, "Reset all settings?", "Appearance, chart, Bluetooth name and the advanced options "
                   "go back to how they started. Your readings aren't affected.", "Reset"):
            self.S.reset()
            self.win.toast("All settings reset")

    def load(self, key):
        """Show the stored value. Blocked, so filling a control doesn't send the value back."""
        c = self.ctl.get(key)
        if c is None:
            return
        val = self.S.get(key)
        with QSignalBlocker(c):
            if isinstance(c, QComboBox):
                c.setCurrentIndex(max(0, c.findData(val)))
            elif isinstance(c, QLineEdit):
                c.setText(val)
            elif isinstance(c, QCheckBox):
                c.setChecked(bool(val))
            elif isinstance(c, QSpinBox):
                c.setValue(int(val))


class ConsoleWindow(Remembered):
    """Window ▸ Debug Console: the app's log, live."""
    key = "console"
    LEVELS = (("All messages", logging.DEBUG), ("Info and above", logging.INFO),
              ("Warnings and errors", logging.WARNING), ("Errors only", logging.ERROR))

    def __init__(self, win):
        super().__init__(win)
        self.setObjectName("consolewin")
        self.setWindowTitle("Debug Console")
        self.resize(820, 440)
        self.setMinimumSize(520, 260)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("consolebar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(INSET, 8, INSET, 8)
        h.setSpacing(CTRL_GAP)
        self.level = QComboBox()
        for text, lv in self.LEVELS:
            self.level.addItem(text, lv)
        self.level.setCurrentIndex(1)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(200)
        self.pause = win._button("Pause", False)
        self.pause.setCheckable(True)
        clear = win._button("Clear", False)
        copy = win._button("Copy", False)
        export = win._button("Export…", False)
        h.addWidget(self.level)
        h.addWidget(self.search)
        h.addStretch(1)
        for b in (self.pause, clear, copy, export):
            h.addWidget(b)
        v.addWidget(bar)
        self.view = QPlainTextEdit()
        self.view.setObjectName("console")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(10000)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.document().setDocumentMargin(INSET - 4)
        self.shown = 0
        v.addWidget(self.view, 1)
        self.foot = QLabel("")
        self.foot.setObjectName("consolefoot")
        v.addWidget(self.foot)
        self.level.currentIndexChanged.connect(lambda _: self.rerender())
        self.search.textChanged.connect(lambda _: self.rerender())
        self.pause.toggled.connect(self._pause)
        clear.clicked.connect(self.clear)
        copy.clicked.connect(self.copy)
        export.clicked.connect(self.export)
        win.logs.line.connect(self.add)
        self.rerender()

    def retint(self):
        self.rerender()

    def _match(self, lv, text):
        q = self.search.text().strip().lower()
        return lv >= self.level.currentData() and (not q or q in text.lower())

    def _html(self, lv, text):
        C = self.win.C
        col = C["red_t"] if lv >= logging.ERROR else C["orange_t"] if lv >= logging.WARNING else \
            C["label2"] if lv < logging.INFO else C["label"]
        return f'<span style="color:{col}; white-space:pre">{html.escape(text)}</span>'

    def add(self, lv, text):
        if self.pause.isChecked():
            self._status()
            return
        if self._match(lv, text):
            self.view.appendHtml(self._html(lv, text))
            self.shown = min(self.shown + 1, 10000)
        self._status()

    def rerender(self):
        self.view.clear()
        lines = [self._html(lv, t) for lv, t in self.win.logs.snapshot() if self._match(lv, t)]
        for ln in lines:
            self.view.appendHtml(ln)
        self.shown = len(lines)
        self.view.moveCursor(QTextCursor.End)
        self._status()

    def _status(self, extra=""):
        n = self.shown
        paused = "  ·  paused, new messages are kept" if self.pause.isChecked() else ""
        self.foot.setText(f"{n:,} lines shown{paused}{extra}  ·  log file: {LOG_DIR}/app.log")

    def _pause(self, on):
        self.pause.setText("Resume" if on else "Pause")
        uilog.info("action: %s Debug Console", "Pause" if on else "Resume")
        if not on:
            self.rerender()
        self._status()

    def clear(self):
        self.win.logs.clear()
        self.view.clear()
        self.shown = 0
        self._status("  ·  cleared here, the log file still has everything")

    def copy(self):
        QApplication.clipboard().setText(self.view.toPlainText())
        self._status("  ·  copied")

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Log", os.path.expanduser(
            time.strftime("~/Desktop/cranklink-log-%Y-%m-%d-%H-%M.txt")), "Text (*.txt)")
        if path:
            with open(path, "w") as f:
                f.write(self.view.toPlainText() + "\n")
            uilog.info("exported Debug Console to %s", path)
            self._status(f"  ·  saved {os.path.basename(path)}")


class GuideWindow(Remembered):
    """Help ▸ CrankLink Guide: every command, searchable, built from the command list."""
    key = "guide"

    def __init__(self, win):
        super().__init__(win)
        self.setObjectName("guidewin")
        self.setWindowTitle("CrankLink Guide")
        self.resize(820, 520)
        self.setMinimumSize(560, 320)
        v = QVBoxLayout(self)
        v.setContentsMargins(INSET, INSET, INSET, INSET)
        v.setSpacing(CTRL_GAP)
        top = QHBoxLayout()
        t = QLabel("Everything CrankLink can do")
        t.setObjectName("title")
        top.addWidget(t)
        top.addStretch(1)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(220)
        top.addWidget(self.search)
        v.addLayout(top)
        hint = QLabel("Double-click a command to run it. Every command is also in the menu bar, "
                      "and the Help menu's search box finds them too.")
        hint.setObjectName("stepdesc")
        v.addWidget(hint)
        t = self.table = QTableWidget(0, 4)
        t.setObjectName("guide")
        t.setHorizontalHeaderLabels(["Command", "Where", "Shortcut", "What it does"])
        t.verticalHeader().hide()
        t.setShowGrid(False)
        t.setAlternatingRowColors(True)
        t.setWordWrap(True)
        t.setTextElideMode(Qt.ElideNone)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        hh = t.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        for i, wd in enumerate((200, 170, 80)):
            t.setColumnWidth(i, wd)
        hh.setStretchLastSection(True)
        v.addWidget(t, 1)
        self.acts = []
        for name, where, sc, tip, act in win.guide_entries():
            r = t.rowCount()
            t.insertRow(r)
            for c, text in enumerate((name, where, sc, tip)):
                it = QTableWidgetItem(text)
                it.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                t.setItem(r, c, it)
            self.acts.append(act)
        self.search.textChanged.connect(self.filter)
        t.cellDoubleClicked.connect(self.run)
        self.search.setFocus()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self.table.resizeRowsToContents)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.table.resizeRowsToContents)

    def filter(self, q):
        q = q.strip().lower()
        t = self.table
        for r in range(t.rowCount()):
            t.setRowHidden(r, bool(q) and not any(q in t.item(r, c).text().lower() for c in range(4)))

    def visible_rows(self):
        return sum(not self.table.isRowHidden(r) for r in range(self.table.rowCount()))

    def run(self, row, _col):
        act = self.acts[row]
        if act is not None and act.isEnabled():
            self.win.raise_()
            self.win.activateWindow()
            act.trigger()


class SetupWindow(Remembered):
    """Help ▸ Setup Assistant: a new board from parts to calibrated, one page at a time.

    Greeting style (few decisions per page): large titles, one large primary action."""
    key = "setup"
    PAGES = (("welcome", "Welcome"), ("wiring", "Wire the sensor"), ("circuitpython", "CircuitPython"),
             ("firmware", "Crank firmware"), ("connect", "Check the sensor"), ("calibrate", "Calibrate"),
             ("done", "All set"))
    WIRES = (("VCC", "VCC", "red"), ("GND", "GND", "label"), ("SCL", "020  (P0.20)", "accent"),
             ("SDA", "017  (P0.17)", "green"), ("INT", "022  (P0.22), optional: instant wake", "orange"),
             ("XDA, XCL, AD0", "leave empty", "label3"))

    def __init__(self, win):
        super().__init__(win)
        self.setObjectName("setupwin")
        self.setWindowTitle("Setup Assistant")
        self.resize(860, 580)
        self.setMinimumSize(760, 520)
        self.busy = False
        self.cp = self.boot = None
        self.done = set()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(210)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(10, 16, 10, 14)
        sv.setSpacing(0)
        head = QLabel("Steps")
        head.setObjectName("sidehead")
        sv.addWidget(head)
        sv.addSpacing(TITLE_GAP)
        self.steps = {}
        for i, (key, title) in enumerate(self.PAGES):
            b = QPushButton(f"  {i + 1}   {title}")
            b.setObjectName("siderow")
            b.setFixedHeight(28)
            b.setStyleSheet("text-align: left; padding-left: 4px;")
            b.clicked.connect(lambda _=False, k=key: self.go(k))
            self.steps[key] = b
            sv.addWidget(b)
        sv.addStretch(1)
        self.startup = QCheckBox("Show when CrankLink opens")
        self.startup.setStyleSheet("font-size: 11px; background: transparent;")
        self.startup.setChecked(win.S.get("show_setup"))
        self.startup.toggled.connect(lambda on: win.S.set("show_setup", on))
        sv.addWidget(self.startup)
        h.addWidget(side)

        right = QWidget()
        right.setObjectName("setuppage")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        self.stack = QStackedWidget()
        rv.addWidget(self.stack, 1)
        bar = QWidget()
        bar.setObjectName("setupbar")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(INSET, 10, INSET, 10)
        bh.setSpacing(CTRL_GAP)
        self.back = win._button("Back", False, cb=lambda: self.step(-1))
        self.next = win._button("Continue", True, cb=lambda: self.step(1))
        self.next.setDefault(True)
        bh.addWidget(self.back)
        bh.addStretch(1)
        bh.addWidget(self.next)
        rv.addWidget(bar)
        h.addWidget(right, 1)

        self.pages = {}
        for key, _ in self.PAGES:
            p = getattr(self, f"_page_{key}")()
            self.pages[key] = p
            self.stack.addWidget(p)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(1000)
        self.go("welcome")

    # ---------- page frame ----------
    def _page(self, title, text):
        w = QWidget()
        outer = QHBoxLayout(w)
        outer.setContentsMargins(INSET * 2, INSET * 2, INSET * 2, INSET)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = QLabel(title)
        t.setObjectName("greettitle")
        t.setWordWrap(True)
        col.addWidget(t)
        col.addSpacing(10)
        p = QLabel(text)
        p.setObjectName("secondary_text")
        p.setWordWrap(True)
        p.setTextFormat(Qt.RichText)
        p.setOpenExternalLinks(True)
        col.addWidget(p)
        col.addSpacing(SECTION)
        outer.addLayout(col, 1)
        w.col = col
        return w

    def _state_label(self, page):
        s = QLabel("")
        s.setObjectName("setupstate")
        s.setWordWrap(True)
        s.setTextFormat(Qt.RichText)
        page.col.addWidget(s)
        page.col.addSpacing(GAP)
        return s

    def _big(self, page, text, cb, primary=True):
        b = self.win._button(text, primary, cb=cb, height=32)
        b.setMinimumWidth(200)
        page.col.addWidget(b, 0, Qt.AlignLeft)
        page.col.addSpacing(GAP)
        return b

    def _say(self, label, text, kind="info"):
        C = self.win.C
        col = {"good": C["green_t"], "bad": C["red_t"], "warn": C["orange_t"]}.get(kind, C["label"])
        mark = {"good": "✓ ", "bad": "✕ ", "warn": "● "}.get(kind, "")
        label.setText(f'<span style="color:{col}">{mark}</span>{text}')

    # ---------- pages ----------
    def _page_welcome(self):
        p = self._page("Set up your crank sensor",
                       "This assistant takes a new board from parts to a calibrated sensor on your crank, "
                       "in about 10 minutes. Each step checks itself, so you can see what's done.")
        g = QFrame()
        g.setObjectName("group")
        gv = QVBoxLayout(g)
        gv.setContentsMargins(PAD_H, 4, PAD_H, 4)
        items = (("chip", "SuperMini nRF52840 board"), ("target", "MPU6050 (or MPU6500) sensor module"),
                 ("usb", "USB-C data cable (some cables only charge)"),
                 ("bike", "For the bike: LiPo battery, TP4056 charger and a switch"))
        for i, (ic, text) in enumerate(items):
            row = QFrame()
            row.setObjectName("kvrow" if i < len(items) - 1 else "kvlast")
            rh = QHBoxLayout(row)
            rh.setContentsMargins(0, 8, 0, 8)
            rh.setSpacing(10)
            il = QLabel()
            il.setPixmap(icon(ic, self.win.C["accent"], 18).pixmap(18, 18))
            rh.addWidget(il)
            rh.addWidget(QLabel(text), 1)
            gv.addWidget(row)
        p.col.addWidget(g)
        p.col.addSpacing(SECTION)
        self._big(p, "Get Started", lambda: self.go("wiring"))
        p.col.addStretch(1)
        return p

    def _page_wiring(self):
        p = self._page("Wire the sensor to the board",
                       "Solder or plug four wires from the MPU module to the board. The firmware finds the "
                       "sensor even if SDA and SCL are swapped.")
        g = QFrame()
        g.setObjectName("group")
        gl = QGridLayout(g)
        gl.setContentsMargins(PAD_H, 6, PAD_H, 6)
        gl.setHorizontalSpacing(GAP)
        gl.setVerticalSpacing(8)
        for i, (a, b, col) in enumerate((("MPU pin", "Board pin", None),) + self.WIRES):
            if col is None:
                for c, t in enumerate((a, "", b)):
                    l = QLabel(t)
                    l.setObjectName("kvlabel")
                    gl.addWidget(l, 0, c)
                continue
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {self.win.C[col]}; background: transparent;")
            pin = QLabel(a)
            pin.setStyleSheet("font-weight: 600; background: transparent;")
            gl.addWidget(pin, i, 0)
            gl.addWidget(dot, i, 1)
            gl.addWidget(QLabel(b), i, 2)
        gl.setColumnStretch(2, 1)
        p.col.addWidget(g)
        p.col.addSpacing(GAP)
        note = QLabel("Battery: LiPo to the TP4056 BAT pads, then through the switch to the board's B+ and B−. "
                      "Charge through the TP4056's USB port.")
        note.setObjectName("stepdesc")
        note.setWordWrap(True)
        p.col.addWidget(note)
        p.col.addSpacing(SECTION)
        self._big(p, "I've Wired It", lambda: (self.done.add("wiring"), self.go("circuitpython")))
        p.col.addStretch(1)
        return p

    def _page_circuitpython(self):
        p = self._page("Put CircuitPython on the board",
                       "Plug the board into this Mac with a data cable. With CircuitPython on it, it shows up as "
                       "a drive called <b>CIRCUITPY</b>.")
        self.cp_state = self._state_label(p)
        self.cp_help = QLabel(
            "If no drive appears, start the board's bootloader: touch <b>RST</b> to <b>GND</b> twice quickly. "
            "A drive like <b>NICENANO</b> appears. Download CircuitPython for the SuperMini nRF52840, "
            "then copy it onto that drive.")
        self.cp_help.setObjectName("stepdesc")
        self.cp_help.setWordWrap(True)
        p.col.addWidget(self.cp_help)
        p.col.addSpacing(GAP)
        row = QHBoxLayout()
        row.setSpacing(CTRL_GAP)
        dl = self.win._button("Download CircuitPython…", False, cb=lambda: QDesktopServices.openUrl(
            QUrl(CIRCUITPYTHON_URL)), height=28)
        dl.setToolTip(CIRCUITPYTHON_URL)
        self.uf2 = self.win._button("Copy .uf2 to the Board…", False, cb=self.copy_uf2, height=28)
        row.addWidget(dl)
        row.addWidget(self.uf2)
        row.addStretch(1)
        p.col.addLayout(row)
        p.col.addStretch(1)
        return p

    def _page_firmware(self):
        p = self._page("Install the crank firmware",
                       "Copies <b>code.py</b> and <b>safemode.py</b> onto the board, and the Bluetooth library "
                       "from Adafruit's bundle if it's missing (needs the internet). If the board already has a "
                       "different code.py, it's saved on this Mac first.")
        self.fw_state = self._state_label(p)
        self.fw_btn = self._big(p, "Install Firmware", self.install)
        self.fw_log = QPlainTextEdit()
        self.fw_log.setObjectName("mono")
        self.fw_log.setReadOnly(True)
        self.fw_log.setMaximumHeight(130)
        self.fw_log.hide()
        p.col.addWidget(self.fw_log)
        p.col.addStretch(1)
        return p

    def _page_connect(self):
        p = self._page("Check the sensor",
                       "Connect to the board and turn the crank. Over USB it works right away; for Bluetooth, "
                       "unplug USB first and nudge the crank so the board is awake.")
        row = QHBoxLayout()
        row.setSpacing(CTRL_GAP)
        row.addWidget(self.win._button("Connect over USB", True, "usb", lambda: self.win.A["usb"].trigger(), height=32))
        row.addWidget(self.win._button("Connect over Bluetooth", False, "bt", lambda: self.win.A["ble"].trigger(), height=32))
        row.addStretch(1)
        p.col.addLayout(row)
        p.col.addSpacing(SECTION)
        self.cn_state = self._state_label(p)
        self.cn_live = QLabel("")
        self.cn_live.setObjectName("cardval")
        p.col.addWidget(self.cn_live)
        p.col.addStretch(1)
        return p

    def _page_calibrate(self):
        p = self._page("Calibrate on the bike",
                       "Mount the sensor on the crank first. Calibration teaches the board which way is "
                       "forward and where 0° is (the arm straight up). The board keeps it until you move the sensor.")
        self.cal_state = self._state_label(p)
        self.cal_btn = self._big(p, "Calibrate…", self.calibrate)
        p.col.addStretch(1)
        return p

    def _page_done(self):
        p = self._page("You're all set",
                       "Your crank sensor is ready. A few things worth knowing:")
        tips = QLabel(
            "• <b>Live</b> (⌘1) shows cadence, the chart and the crank angle; <b>Log</b> (⌘2) every reading.<br>"
            "• <b>Export CSV</b> (⇧⌘E) saves a ride's readings.<br>"
            "• <b>Help ▸ CrankLink Guide</b> (F1) lists everything the app can do.<br>"
            "• <b>Window ▸ Debug Console</b> (⌥⌘L) shows what the board and the app are doing.<br>"
            "• Run this assistant again any time from <b>Help ▸ Setup Assistant</b>.")
        tips.setWordWrap(True)
        tips.setTextFormat(Qt.RichText)
        p.col.addWidget(tips)
        p.col.addSpacing(SECTION)
        self._big(p, "Start Using CrankLink", self.finish)
        p.col.addStretch(1)
        return p

    # ---------- navigation ----------
    def go(self, key):
        keys = [k for k, _ in self.PAGES]
        self.cur = key
        self.stack.setCurrentWidget(self.pages[key])
        i = keys.index(key)
        self.back.setVisible(i > 0)
        self.next.setVisible(0 < i < len(keys) - 1)
        self.next.setText("Continue" if key not in ("calibrate",) else "Skip for Now")
        uilog.info("setup: %s", key)
        self.poll()

    def step(self, d):
        keys = [k for k, _ in self.PAGES]
        i = max(0, min(len(keys) - 1, keys.index(self.cur) + d))
        if d > 0:
            self.done.add(self.cur)
        self.go(keys[i])

    def retint(self):
        self.poll()

    # ---------- live checks ----------
    def poll(self):
        """Once a second: what's plugged in, what's on it, what the main window sees."""
        if not self.isVisible() and hasattr(self, "cur"):
            return
        self.cp, self.boot = find_circuitpy(), find_bootloader()
        w = self.win
        if self.cp:
            info = board_info(self.cp)
            self._say(self.cp_state, f"CircuitPython {info.get('version', '?')} is on the board "
                      f"(<b>{os.path.basename(self.cp)}</b>, {info.get('board', '?')}).", "good")
            if info.get("board", "").find("nrf52840") < 0:
                self._say(self.cp_state, f"Found CircuitPython for <b>{info.get('board')}</b>. Is this the "
                          "SuperMini nRF52840?", "warn")
            self.done.add("circuitpython")
        elif self.boot:
            self._say(self.cp_state, f"The bootloader drive <b>{os.path.basename(self.boot)}</b> is here. "
                      "Copy the CircuitPython .uf2 onto it.", "warn")
        else:
            self._say(self.cp_state, "No board drive yet. Plug the board in with a data cable.", "bad")
        self.uf2.setEnabled(bool(self.boot) and not self.busy)

        if not self.busy:
            if not self.cp:
                self._say(self.fw_state, "Plug the board in (CIRCUITPY drive) to install.", "bad")
                self.fw_btn.setEnabled(False)
            else:
                st, libs = firmware_state(self.cp), missing_libraries(self.cp)
                if st == "current" and not libs:
                    self._say(self.fw_state, "The board has this version of the firmware.", "good")
                    self.fw_btn.setText("Install Again")
                    self.done.add("firmware")
                else:
                    what = {"missing": "No code.py on the board yet.",
                            "different": "The board has a different code.py.",
                            "current": "The firmware is current."}[st]
                    lib = f" Missing library: {', '.join(libs)}." if libs else ""
                    self._say(self.fw_state, what + lib, "warn")
                    self.fw_btn.setText("Install Firmware")
                self.fw_btn.setEnabled(True)

        on = w.conn is not None
        fresh = bool(w.last_at and time.time() - w.last_at < 2)
        if on and fresh:
            last = w.samples[-1]
            self._say(self.cn_state, f"Receiving readings over {('USB', 'Bluetooth', 'the demo')[('usb', 'ble', 'demo').index(w.conn)]}. "
                      "Turn the crank: the numbers should move.", "good")
            ph = "" if last[4] is None else f"   ·   {last[4]:.0f}°"
            self.cn_live.setText(f"{abs(last[1]):.0f} RPM   ·   {last[2]} revs{ph}")
            if last[2] > 0 or abs(last[1]) > 5:
                self.done.add("connect")
        elif on:
            self._say(self.cn_state, w.status.text() + ". Waiting for readings…", "warn")
            self.cn_live.setText("")
        else:
            self._say(self.cn_state, "Not connected.", "bad")
            self.cn_live.setText("")

        cs = w.cal_state
        if not on:
            self._say(self.cal_state, "Connect first (previous step).", "bad")
        elif all(cs.values()):
            self._say(self.cal_state, "Calibrated: still, spin and zero are saved on the board.", "good")
            self.done.add("calibrate")
        else:
            left = [k for k, v in cs.items() if not v]
            self._say(self.cal_state, f"Steps left: {', '.join(left)}.", "warn")
        self.cal_btn.setEnabled(on)

        for key, b in self.steps.items():
            sel = key == getattr(self, "cur", "")
            b.setProperty("selected", "active" if sel else "")
            mark = "✓" if key in self.done else str([k for k, _ in self.PAGES].index(key) + 1)
            b.setText(f"  {mark}   {dict(self.PAGES)[key]}")
            b.setStyleSheet(f"text-align: left; padding-left: 4px; color: {'#FFFFFF' if sel else (w.C['green_t'] if key in self.done else w.C['label'])};")
            b.style().unpolish(b)
            b.style().polish(b)

    # ---------- actions ----------
    def install(self):
        drive = self.cp
        if not drive or self.busy:
            return
        if firmware_state(drive) == "different" and not confirm(
                self, "Replace the code.py on the board?",
                "The board's current code.py is saved on this Mac first "
                "(~/Library/Application Support/CrankLink/backups), then replaced by the crank firmware.",
                "Replace"):
            return
        self.busy = True
        self.fw_btn.setEnabled(False)
        self.fw_btn.setText("Installing…")
        self.fw_log.clear()
        self.fw_log.show()
        if self.win.conn == "usb":  # the board restarts; let go of the port cleanly
            self.win.disconnect(quiet=True)
        self.started = time.time()
        bridge = self.win.task

        def work():
            try:
                backup = install_firmware(drive, say=lambda t: bridge.say.emit(t))
                bridge.done.emit(True, backup or "")
            except Exception as e:
                log.getChild("install").exception("install failed")
                bridge.done.emit(False, str(e))

        bridge.say.connect(self._progress)
        bridge.done.connect(self._installed)
        threading.Thread(target=work, daemon=True, name="Firmware install").start()

    def _progress(self, text):
        el = time.time() - self.started
        self.fw_log.appendPlainText(f"{el:4.0f} s  {text}")
        self.fw_btn.setText(f"Installing… {el:.0f} s")

    def _installed(self, ok, info):
        bridge = self.win.task
        bridge.say.disconnect(self._progress)
        bridge.done.disconnect(self._installed)
        self.busy = False
        if ok:
            self.done.add("firmware")
            self.win.toast("Firmware installed. The board is restarting.")
            self._say(self.fw_state, "Installed. The board restarts with the new code.", "good")
        else:
            self._say(self.fw_state, f"Couldn't install: {html.escape(info)}. Check the cable and the internet "
                      "connection, then try again. Details are in the Debug Console.", "bad")
        self.fw_btn.setEnabled(True)
        self.fw_btn.setText("Install Again" if ok else "Try Again")

    def copy_uf2(self):
        drive = self.boot
        if not drive:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose the CircuitPython .uf2", os.path.expanduser("~/Downloads"),
                                              "UF2 firmware (*.uf2)")
        if not path:
            return
        try:
            copy_uf2(path, drive, say=lambda t: uilog.info("%s", t))
            self.win.toast("CircuitPython copied. The board restarts as CIRCUITPY.")
        except OSError as e:
            uilog.error("uf2 copy failed: %s", e)
            self.win.toast(f"Couldn't copy: {e.strerror}", ok=False)

    def calibrate(self):
        self.win.raise_()
        self.win.activateWindow()
        self.win.A["calibrate"].trigger()

    def finish(self):
        self.done.add("done")
        self.win.S.set("show_setup", False)
        self.close()
        self.win.toast("Setup finished")


GUIDE_EXTRA = [
    ("Enter Full Screen", "View (added by macOS)", "⌃⌘F", "Make the window fill the screen; the same shortcut leaves it."),
    ("Sidebar: USB cable, Bluetooth, Demo signal", "Main window, sidebar",
     "Connect, the same as the Device menu. The dot is green when connected and orange while connecting."),
    ("Sidebar: Live, Log", "Main window, sidebar", "Switch views, the same as View ▸ Live and View ▸ Log."),
    ("Toolbar buttons", "Main window, top right",
     "Calibrate, Reset Session, Export CSV and Disconnect. Point at one to see its name and shortcut."),
    ("Cadence card", "Live view", "Current RPM. Says \"RPM · backward\" in orange when pedalling backward "
     "(needs the Turn the crank forward calibration step)."),
    ("Chart span switch", "Live view, Cadence over time",
     "30 s, 1 min or 5 min of history. The same as View ▸ Chart Span and Settings ▸ General."),
    ("Crank phase dial", "Live view", "Where the crank arm is: 0° is straight up, turning clockwise when pedalling forward."),
    ("Calibrate… link", "Live view, Crank phase", "Opens calibration, the same as Device ▸ Calibrate…."),
    ("Calibration steps", "Device ▸ Calibrate…", "Keep it still, Turn the crank forward 2 turns, Arm straight up. "
     "The board saves the result."),
    ("Checks", "Inspector", "Quick checks: data streaming, 0 RPM when still, turns counted, backward seen, calibrated."),
    ("Raw Stream panel", "Window ▸ Raw Stream", "Docks at the bottom or the side, or floats. Drag its title bar to move it."),
]


# ---------------------------------------------------------------- app
def install_crash_handlers(bridge):
    def report(t, e, tb, where):
        log.error("Unexpected error in %s", where, exc_info=(t, e, tb))
        bridge.crashed.emit(where, f"{t.__name__}: {e}")

    sys.excepthook = lambda t, e, tb: report(t, e, tb, "the app")
    threading.excepthook = lambda a: None if a.exc_type is SystemExit else report(
        a.exc_type, a.exc_value, a.exc_traceback, a.thread.name if a.thread else "a background task")


def name_the_app(name):
    """Started as a Python script, macOS names the app menu "Python". Rename it in the
    process's bundle info before Qt builds the menu bar (plain ctypes, no extra packages)."""
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        import ctypes.util
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = objc.objc_msgSend
        send.restype = ctypes.c_void_p

        def msg(obj, sel, *args):
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_void_p] * len(args)
            return send(obj, objc.sel_registerName(sel), *args)

        def nsstr(t):
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
            return send(objc.objc_getClass(b"NSString"), objc.sel_registerName(b"stringWithUTF8String:"), t.encode())

        info = msg(msg(objc.objc_getClass(b"NSBundle"), b"mainBundle"), b"infoDictionary")
        if info:
            msg(info, b"setObject:forKey:", nsstr(name), nsstr("CFBundleName"))
    except Exception as e:  # cosmetic only
        log.debug("couldn't rename the app menu: %s", e)


def main():
    name_the_app("CrankLink")
    app = QApplication(sys.argv)
    app.setApplicationName("CrankLink")
    app.setApplicationVersion(VERSION)
    logs = setup_logging()
    settings = Settings()
    if settings.get("debug_logging"):
        log.setLevel(logging.DEBUG)
    crash = CrashBridge()
    install_crash_handlers(crash)
    w = Main(settings, logs)
    w.A["share"].setChecked(bool(settings.get("share")))
    if settings.get("share"):
        w.start_feed()
    crash.crashed.connect(w.on_crash)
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
        if settings.get("show_setup"):  # first launch, until finished or switched off
            QTimer.singleShot(300, lambda: w.show_window("setup"))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
