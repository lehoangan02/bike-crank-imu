"""Print readings from the board:  python -m crankimu [usb|ble|demo]  (or: crankimu)"""
import argparse
import logging
import sys

from . import DEFAULT_NAME, connect


def main(argv=None):
    ap = argparse.ArgumentParser(prog="crankimu", description="Print cadence, revolutions and crank phase from the board.")
    ap.add_argument("kind", nargs="?", default="ble", choices=("usb", "ble", "demo"),
                    help="how to connect (default: ble)")
    ap.add_argument("--name", default=DEFAULT_NAME, help="Bluetooth name (default: %(default)s)")
    ap.add_argument("--port", help="serial port for usb (default: the first one that looks like the board)")
    ap.add_argument("--cal", choices=("still", "spin", "zero", "?", "clear"), help="send a calibration command first")
    ap.add_argument("-n", type=int, default=0, help="stop after this many readings")
    ap.add_argument("-v", "--verbose", action="store_true", help="show connection details")
    ap.add_argument("--install-firmware", action="store_true",
                    help="copy the crank firmware and libraries onto the CIRCUITPY drive, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, format="%(message)s")
    if a.install_firmware:
        from .install import find_circuitpy, install_firmware
        drive = find_circuitpy()
        if not drive:
            print("No CIRCUITPY drive. Plug the board in with a data cable (CircuitPython must be on it).",
                  file=sys.stderr)
            return 1
        install_firmware(drive)
        return 0
    try:
        sensor = connect(a.kind, name=a.name, port=a.port, on_message=print)
    except ConnectionError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Connected to {sensor.device}. Ctrl-C to stop.", file=sys.stderr)
    if a.cal:
        sensor.calibrate(a.cal)
    n = 0
    try:
        for r in sensor:
            phase = "" if r.phase is None else f"   phase {r.phase:5.1f}°"
            way = "  backward" if r.backward else ""
            print(f"Cadence {r.cadence:6.1f} RPM{way}   revs {r.revs}{phase}", flush=True)
            n += 1
            if a.n and n >= a.n:
                break
    except KeyboardInterrupt:
        pass
    finally:
        sensor.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
