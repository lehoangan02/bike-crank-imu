"""The board's text protocol.

The board sends one line about 10 times a second:

    rpm,revs,phase        e.g. "72.4,118,215.0"

* rpm is negative when pedalling backward (once the board knows which way is
  forward: the "cal spin" calibration step).
* revs counts full forward turns since the board started.
* phase is the crank angle, 0-360 degrees, 0 = arm straight up (after "cal zero").
  Old firmware sends only "rpm,revs".

Other lines start with "status:" (sleeping, awake, sensor found...) or "cal:"
(answers to calibration commands). Commands sent to the board:
"cal still", "cal spin", "cal zero", "cal ?", "cal clear",
"power ?", "power 60 friction" (estimated watts at 60 rpm, friction or magnetic).
"""
import re
import time
from dataclasses import dataclass, field
from typing import Optional

NUS = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"     # Nordic UART service
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # board -> computer
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # computer -> board
DEFAULT_NAME = "CrankIMU"                          # Bluetooth name the board advertises

LINE_RE = re.compile(r"(-?\d+(?:\.\d+)?),(\d+)(?:,(\d+(?:\.\d+)?))?\s*$")
ANSI_RE = re.compile(r"\x1b\][^\x1b\x07]*(?:\x1b\\|\x07)|\x1b\[[0-9;]*[A-Za-z]")
CAL_STEPS = ("still", "spin", "zero")


@dataclass(frozen=True)
class Reading:
    """One data line from the board."""
    rpm: float                # cadence; negative = pedalling backward
    revs: int                 # full forward turns since the board started
    phase: Optional[float]    # crank angle in degrees, 0 = arm up; None from old firmware
    time: float = field(default_factory=time.time)  # when it arrived (Unix time)
    raw: str = ""

    @property
    def backward(self) -> bool:
        return self.rpm < 0

    @property
    def cadence(self) -> float:
        """Speed without the direction."""
        return abs(self.rpm)


def clean(raw: str) -> str:
    """Strip terminal escape codes (CircuitPython sends some on USB) and whitespace."""
    return ANSI_RE.sub("", raw).strip()


def parse_line(raw: str, t: Optional[float] = None) -> Optional[Reading]:
    """A Reading for a data line, or None for anything else (status, cal, noise)."""
    line = clean(raw)
    if not line or line.startswith(("status:", "cal:", "power:")):
        return None
    m = LINE_RE.search(line)
    if not m:
        return None
    phase = float(m.group(3)) if m.group(3) else None
    return Reading(float(m.group(1)), int(m.group(2)), phase, time.time() if t is None else t, line)


def is_message(raw: str) -> bool:
    """True for the board's "status: ...", "cal: ..." and "power: ..." lines."""
    return clean(raw).startswith(("status:", "cal:", "power:"))
