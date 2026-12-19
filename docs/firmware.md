# Board firmware

`src/crankimu/firmware/code.py` runs on a SuperMini nRF52840 with CircuitPython 11 (`board/` links to the same folder). Install it with CrankLink (**Device ▸ Install Firmware…**), `crankimu --install-firmware`, or by copying `code.py` and `safemode.py` onto the `CIRCUITPY` drive.

## What it does

- Reads the gyro and accelerometer about 200 times a second over software I2C (20 kHz).
- Works out cadence, a revolution count and the crank angle (phase). Gravity keeps the angle from drifting when the crank is slow or still.
- Sends the data over USB serial and Bluetooth.
- Keeps running whatever happens to the wiring. It searches both SDA/SCL orders and both addresses (0x68, 0x69), and power-cycles the sensor if it stops answering. `safemode.py` restarts the board after a power dip.
- Sleeps after 60 s without pedalling. The sensor's wake-on-motion wakes it: at once through INT → 022, or within 2 s without that wire.
- LED: toggles once per revolution, and blinks fast while the sensor is missing.

## Bluetooth

The board is named `CrankIMU` and offers three services. Only one device can connect at a time.

| Service | UUID | For |
|---|---|---|
| Cycling Speed and Cadence | `0x1816` | training apps (MyWhoosh, Zwift): cadence sensor |
| Cycling Power | `0x1818` | training apps: power source (estimated watts) |
| Nordic UART | `6e400001-b5a3-f393-e0a9-e50e24dcca9e` | CrankLink and the `crankimu` library: text lines and commands |

- **Cadence** (measurement `0x2A5B`, notify): flags `0x02`, cumulative crank revolutions (uint16), last crank event time (uint16, 1/1024 s). It's sent on every revolution and once a second.
- **Power** (measurement `0x2A63`, notify): flags `0x20`, watts (sint16), crank revolutions and event time as above. It's sent twice a second. Feature `0x2A65` = crank revolution data. Sensor location = right crank.
- **UART**: TX `6e400003-…` (board → computer), RX `6e400002-…` (computer → board). It carries the same text as USB.

The advertisement holds the three service UUIDs (27 bytes). The name is in the scan response.

### Estimated power

The sensor can't feel how hard you push, so the watts are estimated from cadence:

- **friction** knob (most mini pedal exercisers): `watts = W60 × rpm / 60`
- **magnetic** resistance (DeskCycle, basic trainers): `watts = W60 × (rpm / 60)²`

`W60` (watts at 60 RPM, default 60) and the resistance kind are set in CrankLink ▸ Settings ▸ Device, or with the `power` command. They're saved on the board. This is good enough for riding alone, but don't race other people on estimated watts.

## Text protocol (USB serial and Bluetooth UART)

The board sends:

| Line | Meaning |
|---|---|
| `72.4,118,215.0` | `rpm,revs,phase`, 10 times a second. `rpm` < 0 = backward (after `cal spin`). |
| `status: …` | Sensor found or missing, Bluetooth `advertising` / `connected`, sleeping and waking. |
| `cal: …` | Answers to calibration commands. |
| `power: …` | Answers to power commands, e.g. `power: 60 W at 60 rpm, friction, saved`. |

The board accepts these commands (one per line):

| Command | Does |
|---|---|
| `cal still` | Keep the crank still 2 s: measures the gyro zero point. |
| `cal spin` | Turn the crank forward 2 turns: learns which way is forward. Replies `cal: spin 180/360/540`, then `cal: spin ok`, or `failed, it wobbled` / `failed, only N degrees`. |
| `cal zero` | Hold the arm straight up: that becomes 0°. Needs `cal spin` first. |
| `cal ?` | Report what's calibrated, e.g. `cal: still done, spin done, zero not done`. |
| `cal clear` | Forget the calibration. |
| `power ?` | Report the power setting. |
| `power 80`, `power magnetic`, `power 80 magnetic` | Set watts at 60 RPM and/or the resistance kind. |

## Flash (`microcontroller.nvm`)

| Bytes | Content |
|---|---|
| 0–39 | `CRK1` + 9 floats: gyro zero point, crank axis, gravity at 0° (zeros = not set) |
| 64–72 | `PWR2` + float W60 + byte resistance kind (0 friction, 1 magnetic) |

## Libraries on the board

`lib/adafruit_ble/`, only the parts the firmware uses: `__init__`, `advertising/__init__` and `standard`, `attributes/__init__`, `characteristics/__init__` and `stream`, `services/__init__` and `nordic`, `uuid/__init__`. The installer copies these from the Adafruit bundle that matches the board's CircuitPython version.

## Hardware notes

- This sensor reports chip ID `0x70`, an MPU6500 clone, so the code reads the registers directly instead of using `adafruit_mpu6050`.
- Hardware I2C was unreliable with this wiring, so it uses `bitbangio` at 20 kHz.
- No soft reset (`PWR_MGMT_1 = 0x80`): the clone stopped answering after one.
- For about 0.3 s after waking, the clone's gyro reads wrong, so the first 0.5 s are discarded.
- `VCC_OFF` (P0_13) set high switches the board's VCC pin (which powers the sensor) on.
