# Bike crank IMU

A cadence sensor you strap to a bike crank or pedal exerciser: a SuperMini nRF52840 and an MPU6050 (or an MPU6500 clone sold as one) running CircuitPython 11. It measures cadence, counts revolutions and tracks the crank angle. It sends them over USB and Bluetooth: to **training apps** (MyWhoosh, Zwift), to the **CrankLink** Mac app, and through CrankLink to **your own programs**.

| Read the data with | How |
|---|---|
| MyWhoosh, Zwift… | Pair `CrankIMU` as a cadence sensor and power source (watts are estimated) |
| CrankLink (Mac app) | Live cadence, angle, chart, log, calibration, firmware install ([docs/app.md](docs/app.md)) |
| Your programs, games, browser pages | CrankLink shares every reading on this Mac over WebSocket, HTTP, UDP and OSC ([docs/feed.md](docs/feed.md)) |
| Your Python code | The `crankimu` library, straight from the board |

## Install

Everything (the library, CrankLink and the board firmware) is one Python package, installed from GitHub:

```bash
pip install "crankimu[app] @ git+https://github.com/lehoangan02/bike-crank-imu"
cranklink
```

- **Library only:** leave out `[app]` and you skip the Qt download.
- **Access:** the repo is private, so pip uses your GitHub login.
- **Setup:** on first launch, CrankLink's **Setup Assistant** walks through the rest. That covers wiring, putting CircuitPython on the board, installing the firmware, checking the sensor and calibrating.

### Desktop app (no terminal window)

**macOS**

```bash
make app        # builds dist/CrankLink.app
make install    # same, then copies it to /Applications
```

Or double-click **CrankLink.command**. It builds the app the first time (and after the code changes), opens it, and closes its own Terminal window.

**Ubuntu / Linux** (see [docs/build-linux.md](docs/build-linux.md) for the full guide)

```bash
sudo apt-get install -y python3 python3-venv python3-pip libxcb-cursor0 libxkbcommon-x11-0
make app            # builds dist/CrankLink/CrankLink
make install-linux  # installs to ~/.local/share/cranklink and ~/.local/bin/cranklink
```

Other rules: `make test`, `make run`, `make clean`, `make dist` (release tarball).

## Wiring

| Sensor pin | Board pin |
|---|---|
| VCC | VCC |
| GND | GND |
| SCL | 020 (P0_20) |
| SDA | 017 (P0_17) |
| INT | 022 (P0_22): optional, wakes the board instantly when you start pedalling |

Leave XCL, XDA and AD0 unconnected. The firmware also finds the sensor if SDA and SCL are swapped.

**Battery:** connect the LiPo to the TP4056 BAT pads, then through the switch to the board's B+ and B−. Charge it through the TP4056's USB port.

## Training apps (MyWhoosh, Zwift)

The board advertises the standard Bluetooth **Cycling Speed and Cadence** and **Cycling Power** services. In the app, pair `CrankIMU` as both the **cadence sensor** and the **power source**.

- **Watts are estimated from cadence.** The sensor can't feel how hard you push. Set the watts at 60 RPM and the resistance type (a friction knob, or magnetic) in CrankLink ▸ Settings ▸ Device. Good enough for riding alone, but don't race other people on estimated watts.
- **One Bluetooth connection at a time:** close CrankLink before pairing in a training app.
- **Sleep:** after 60 s without pedalling the board sleeps, and the app reconnects when you pedal again.

## Use the data in your own programs

Open CrankLink and connect. While it's open, any program on this Mac can read the live readings, e.g. `{"rpm": 72.4, "revs": 118, "phase": 215.0, …}`:

| How | Address |
|---|---|
| WebSocket | `ws://localhost:8765/ws` |
| HTTP | `http://localhost:8765/latest`, `/stream` |
| UDP | JSON to `127.0.0.1:8766` |
| OSC | `127.0.0.1:9000` (`/crank/rpm`, `/crank/revs`, `/crank/phase`, …) |

Live page with examples: <http://localhost:8765>. Examples for JavaScript, Python, Unity and OSC are in [docs/feed.md](docs/feed.md).

## Library

```python
import crankimu

with crankimu.connect("ble") as sensor:      # "usb", "ble" or "demo"
    for r in sensor:
        print(r.rpm, r.revs, r.phase, r.backward)
```

- `connect(kind, name="CrankIMU", port=None, on_message=None, timeout=20)` returns a `Sensor`. Iterate it, or call `read(timeout)`.
- `sensor.calibrate("still" | "spin" | "zero" | "?" | "clear")` runs a calibration step, and `sensor.set_power(80, "magnetic")` sets the estimated power.
- `cal:`, `power:` and `status:` messages go to `on_message` and `sensor.messages`.
- `parse_line(text)` turns one board line into a `Reading`, or `None` for other lines.
- `crankimu.feed.Feed` is the sharing server CrankLink uses.
- Command line:
  - `crankimu ble` (or `usb`, `demo`) prints readings.
  - `crankimu --install-firmware` copies the firmware onto a plugged-in board.

On macOS, Bluetooth only works from the built app or from the Terminal app, not from an editor's built-in terminal.

## Firmware

`src/crankimu/firmware/code.py` (`board/` links there) is the CircuitPython code on the board. [docs/firmware.md](docs/firmware.md) covers:
- Bluetooth services and data formats
- the text protocol and commands (`cal …`, `power …`)
- the flash layout and hardware notes

**Install it by hand:**
1. Put CircuitPython for the **SuperMini NRF52840** on the board: double-tap RST to GND, then drag the `.uf2` from circuitpython.org onto the `NICENANO` drive.
2. Copy the needed `adafruit_ble` files into `CIRCUITPY/lib`. They're listed in the firmware doc.
3. Copy `code.py` and `safemode.py` onto `CIRCUITPY/`.

**Without any app:**
- **USB:** a serial console (`screen /dev/cu.usbmodem* 115200`, or Thonny) shows `rpm,revs,phase` lines.
- **Bluetooth:** `crankimu ble`, or `receive.py`, or double-click `ble-test.command`.

## Repo layout

| Path | What |
|---|---|
| `src/crankimu/` | Library: `protocol`, `sources`, `sensor`, `feed`, `install`, CLI (`__main__`) |
| `src/crankimu/app.py` | CrankLink |
| `src/crankimu/firmware/` | Board code (`board/` is a link to it) |
| `packaging/`, `Makefile` | Building CrankLink.app (PyInstaller) |
| `tests/` | `make test` |
| `docs/` | App, feed and firmware reference |
| `TODO.md` | What's left to test on the hardware |
