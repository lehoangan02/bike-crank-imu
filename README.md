# Bike crank IMU

Cadence sensor for a bike crank: SuperMini nRF52840 + MPU6050 (or an MPU6500 clone sold as one), running CircuitPython 11. It counts crank turns and sends `rpm,revs` over USB serial and Bluetooth.

## Wiring

| Sensor pin | Board pin |
|---|---|
| VCC | VCC |
| GND | GND |
| SCL | 020 (P0_20) |
| SDA | 017 (P0_17) |

Leave XCL, XDA, AD0 and INT unconnected.

## Board setup

1. Double-tap RST to GND. Drag the CircuitPython `.uf2` for **SuperMini NRF52840** from circuitpython.org onto the `NICENANO` drive.
2. From the Adafruit library bundle (11.x), copy into `CIRCUITPY/lib`:
   - `adafruit_ble/`: only `__init__`, `advertising/__init__` + `standard`, `attributes/`, `characteristics/__init__` + `stream`, `services/__init__` + `nordic`, `uuid/`. The full library doesn't fit on the drive.
3. Copy `board/code.py` to `CIRCUITPY/code.py`.

## Running

- **USB:** open the serial console (Thonny or `screen /dev/cu.usbmodem* 115200`). Each line is `rpm,revs`.
- **Bluetooth:** `pip install bleak`, then run `receive.py` from the Mac's Terminal app (or double-click `ble-test.command`). The board advertises as `CrankIMU`.

## Notes

- This sensor reports chip ID `0x70` (an MPU6500 clone), so the code reads the gyro registers directly instead of using `adafruit_mpu6050`.
- Hardware I2C was unreliable with this wiring, so the code uses software I2C (`bitbangio`) at 20 kHz.
- The code doesn't send a soft reset (`PWR_MGMT_1 = 0x80`): the clone stopped answering after one.
- `VCC_OFF` (P0_13) set high switches the board's VCC pin on.

## Testing app

`app/index.html` is a small Mac-style testing app. It connects straight to the board over **USB** (Web Serial) or **Bluetooth** (Web Bluetooth), and shows live cadence, revolutions, average/max, a chart, a log, and simple checks. It can export the data as CSV. A demo signal lets you try it without the board.

Serve it locally and open it in **Chrome** (Safari has no USB/Bluetooth access):

```bash
python3 -m http.server 8765 --bind 127.0.0.1 --directory app
```

Then open http://localhost:8765. Close Thonny or any other serial monitor first, because only one program can use the USB port at a time.

Shortcuts: ⌥U USB · ⌥B Bluetooth · ⌥D demo · ⌥X disconnect · ⌥R reset · ⌥E export · ⌘1/⌘2 Live/Log.
