"""crankimu: read the bike crank IMU (cadence, revolutions, crank phase) over USB or Bluetooth.

    import crankimu
    with crankimu.connect("ble") as sensor:      # or "usb", or "demo"
        for r in sensor:
            print(r.rpm, r.revs, r.phase)

The desktop app is in crankimu.app (pip install "crankimu[app]", then run crank-tester).
"""
from .protocol import CAL_STEPS, DEFAULT_NAME, Reading, parse_line
from .sensor import Sensor, connect
from .sources import find_ports

__version__ = "1.2.0"
__all__ = ["connect", "Sensor", "Reading", "parse_line", "find_ports", "CAL_STEPS", "DEFAULT_NAME", "__version__"]
