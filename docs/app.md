# CrankLink

CrankLink is a native Mac-style app (PySide6) for the crank sensor:

- It connects over **USB** or **Bluetooth**.
- It shows cadence, revolutions, crank angle, a chart and a log, and exports CSV.
- It calibrates the board and installs its firmware.
- It **shares the live data with other programs** (see [feed.md](feed.md)).
- A **demo signal** lets you try everything without a board.

## Getting it

- **Installed with pip:** run `cranklink`. The older name `crank-tester` also works.
- **Built app:** `make app` builds `dist/CrankLink.app`. It opens from Finder or the Dock without a Terminal window, and asks for Bluetooth permission itself. `make install` also copies it to /Applications.
- **From a checkout:** `python3 cranklink.py`, or double-click `CrankLink.command`, which builds the app when needed, opens it and closes its own window.

macOS only lets an app use Bluetooth if it is the built app or was started from the Terminal app. Started from an editor's built-in terminal, it's stopped the moment it touches Bluetooth.

## First launch: Setup Assistant

On first launch, the Setup Assistant takes a new board from parts to calibrated. Each page checks itself and gets a ✓ when done:

1. **Welcome:** what you need.
2. **Wire the sensor:** a pin table (VCC, GND, SCL → 020, SDA → 017, INT → 022).
3. **CircuitPython:** finds the `CIRCUITPY` or bootloader drive, and can copy a `.uf2` onto it.
4. **Crank firmware:** copies `code.py`, `safemode.py` and the Bluetooth library. If the board has a different `code.py`, it's saved to `~/Library/Application Support/CrankLink/backups` first.
5. **Check the sensor:** live RPM, revs and angle.
6. **Calibrate:** still, spin, zero.
7. **All set:** tips.

Open it again from **Help ▸ Setup Assistant**.

## Menus and shortcuts

Every command is in the menu bar. **Help ▸ CrankLink Guide** (F1) lists them all with what they do, and you can search it.

| Menu | Commands |
|---|---|
| File | Settings… ⌘, · Export CSV ⇧⌘E · Close ⌘W |
| View | Live ⌘1 · Log ⌘2 · Chart Span · Show/Hide Inspector ⌥⌘I |
| Device | Connect over USB ⌘U · Bluetooth ⌘B · Demo Signal ⌘D · Disconnect ⌘. · Calibrate… ⌘K · Forget Calibration… · Share Data with Other Apps · Open Feed Page · Copy Feed Address · Install Firmware… · Reset Session… ⌘R |
| Window | Minimize ⌘M · Zoom · Raw Stream ⌥⌘R · Debug Console ⌥⌘L · Reset Layout |
| Help | Setup Assistant… · CrankLink Guide F1 / ⌘? · Reveal Logs in Finder |

## Settings (⌘,)

| Tab | Settings |
|---|---|
| General | Appearance (System, Light, Dark) · chart span |
| Device | Bluetooth name · read calibration on connect · **Estimated power** (watts at 60 RPM) · **Resistance** (friction or magnetic). The power settings are saved on the board. |
| Sharing | Share live data on or off · web, UDP and OSC ports · Open Feed Page |
| Advanced | Log view rows · how long to keep data · debug logging · Reset All Settings |

## Logs

The Debug Console (⌥⌘L) shows what the app and the board are doing. The same log goes to `~/Library/Logs/CrankLink/app.log` (5 × 1 MB). Unexpected errors show an alert with **Show Debug Console**.

## Code

`src/crankimu/app.py` is the app. It uses the library for everything that isn't UI:

| Module | Does |
|---|---|
| `protocol` | line parsing |
| `sources` | USB, Bluetooth and demo connections |
| `install` | firmware installer |
| `feed` | sharing |
