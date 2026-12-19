# Bike crank IMU

Cadence sensor for a bike crank: SuperMini nRF52840 + MPU6050 (or an MPU6500 clone sold as one), running CircuitPython 11. It counts crank turns and sends `rpm,revs,phase` (cadence, turns, crank angle) over USB serial and Bluetooth.

## Wiring

| Sensor pin | Board pin |
|---|---|
| VCC | VCC |
| GND | GND |
| SCL | 020 (P0_20) |
| SDA | 017 (P0_17) |

Leave XCL, XDA, AD0 and INT unconnected.

## Install

Everything (the reading library, the desktop app and the board firmware) is one Python package, installed straight from GitHub:

```bash
pip install "crankimu[app] @ git+https://github.com/lehoangan02/bike-crank-imu"
cranklink
```

Leave out `[app]` if you only want the library (no Qt download). The repo is private, so pip needs your GitHub access (it uses your git login).

The first time CrankLink opens, its **Setup Assistant** walks through the rest: wiring, putting CircuitPython on the board, installing the firmware (it copies `code.py`, `safemode.py` and the Bluetooth library for you), checking the sensor, and calibrating. Open it again any time from **Help ▸ Setup Assistant**.

Without the app: `crankimu --install-firmware` copies the firmware onto a plugged-in `CIRCUITPY` drive.

### Mac app (no Terminal window)

```bash
make app        # builds dist/CrankLink.app
make install    # same, then copies it to /Applications
```

Or double-click **CrankLink.command**: it builds the app the first time (and after the code changes), opens it and closes its own Terminal window. The app asks for Bluetooth permission itself, so it works when opened from Finder or the Dock. Other rules: `make test`, `make run`, `make clean`.

## Use the data in other programs

Open CrankLink and connect to the board. While it's open, any program on this Mac can read the live data; nothing in this repo needs changing. Open <http://localhost:8765> (Device ▸ Open Feed Page) for live numbers and copy-paste examples.

| How | Address | Good for |
|---|---|---|
| WebSocket | `ws://localhost:8765/ws` | browser pages, Unity, Node |
| HTTP | `http://localhost:8765/latest` (JSON), `/stream` (Server-Sent Events) | anything, `curl` |
| UDP | JSON datagrams to `127.0.0.1:8766` | Python, Unity, Processing |
| OSC | `127.0.0.1:9000`: `/crank/rpm`, `/crank/cadence`, `/crank/revs`, `/crank/phase`, `/crank/backward` | TouchDesigner, Max, Pure Data |

Each reading: `{"rpm": 72.4, "cadence": 72.4, "revs": 118, "phase": 215.0, "backward": false, "time": …, "device": "CrankIMU"}`. Turn it off or change ports in Settings ▸ Sharing. Only this Mac can connect.

```python
import socket, json   # Python, no packages needed
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 8766))
while True:
    r = json.loads(s.recv(1024)); print(r["rpm"], r["revs"], r["phase"])
```

## Library

```python
import crankimu

with crankimu.connect("ble") as sensor:      # "usb", "ble" or "demo"
    for r in sensor:
        print(r.rpm, r.revs, r.phase, r.backward)
```

- `connect(kind, name="CrankIMU", port=None, on_message=None, timeout=20)` returns a `Sensor`. Iterate it, or call `read(timeout)`.
- `sensor.calibrate("still" | "spin" | "zero" | "?" | "clear")` sends calibration commands. Answers (`cal: ...`) and status lines go to `on_message` and `sensor.messages`.
- `parse_line(text)` turns one board line into a `Reading` (or `None`).
- Command line: `crankimu ble` (or `usb`, `demo`) prints readings; `crankimu --help` for options.

On macOS, Bluetooth only works from the built app or from the Terminal app, not from an editor's built-in terminal.

## Board setup by hand

1. Double-tap RST to GND. Drag the CircuitPython `.uf2` for **SuperMini NRF52840** from circuitpython.org onto the `NICENANO` drive.
2. From the Adafruit library bundle (11.x), copy into `CIRCUITPY/lib`:
   - `adafruit_ble/`: only `__init__`, `advertising/__init__` + `standard`, `attributes/`, `characteristics/__init__` + `stream`, `services/__init__` + `nordic`, `uuid/`.
3. Copy `src/crankimu/firmware/code.py` and `safemode.py` to `CIRCUITPY/` (`board/` links to the same folder).

## Running without the app

- **USB:** open the serial console (Thonny or `screen /dev/cu.usbmodem* 115200`). Each line is `rpm,revs,phase`.
- **Bluetooth:** `crankimu ble`, or `receive.py` from the Mac's Terminal app (or double-click `ble-test.command`). The board advertises as `CrankIMU`.

## Notes

- Training apps (MyWhoosh, Zwift…): the board also advertises the standard Bluetooth **Cycling Speed and Cadence** and **Cycling Power** services, so it pairs as a **cadence sensor** and a **power source** named `CrankIMU`. The watts are **estimated** from cadence (the sensor can't feel how hard you push): set them in CrankLink ▸ Settings ▸ Device (watts at 60 RPM, friction or magnetic resistance), or send `power 60 friction`. Fine for riding alone; don't race other people on estimated watts. One Bluetooth connection at a time: disconnect CrankLink before pairing it in the app.

- This sensor reports chip ID `0x70` (an MPU6500 clone), so the code reads the gyro registers directly instead of using `adafruit_mpu6050`.
- Hardware I2C was unreliable with this wiring, so the code uses software I2C (`bitbangio`) at 20 kHz.
- The code doesn't send a soft reset (`PWR_MGMT_1 = 0x80`): the clone stopped answering after one.
- `VCC_OFF` (P0_13) set high switches the board's VCC pin on.

## CrankLink app

CrankLink is a native Mac-style desktop app (PySide6). It connects to the board over **USB** or **Bluetooth** and shows live cadence, revolutions, crank angle, a chart, a log and simple checks, calibrates the board, installs its firmware, and exports CSV. A demo signal lets you try it without the board. Close Thonny first, because only one program can use the USB port at a time. From a checkout, `python3 cranklink.py` also starts it.

Shortcuts: ⌘U USB · ⌘B Bluetooth · ⌘D demo · ⌘. disconnect · ⌘K calibrate · ⌘R reset session · ⇧⌘E export CSV · ⌘1/⌘2 Live/Log · ⌥⌘I inspector · ⌥⌘R raw stream panel · ⌥⌘L Debug Console · ⌘, Settings · F1 or ⌘? guide.

Every command is in the menu bar, and **Help ▸ CrankLink Guide** lists them all with what they do. The app logs to the Debug Console and to `~/Library/Logs/CrankLink/app.log` (Help ▸ Reveal Logs in Finder).

With Anaconda, the app sets `QT_PLUGIN_PATH` itself, because Anaconda's `qt.conf` otherwise hides PySide6's macOS plugin.
