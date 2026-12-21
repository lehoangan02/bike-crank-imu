# Build & run CrankLink on Ubuntu / Linux

CrankLink is a PySide6 (Qt) desktop app. On Linux it runs as a native binary
built with PyInstaller. These steps were verified on **Ubuntu 22.04 (x86_64)**.

## 1. System packages

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip \
  libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1
```

- `python3-venv` is required to create the build environment.
- The `libxcb*`/`libxkbcommon*`/GL packages are the Qt xcb platform runtime
  libraries. (On a desktop Ubuntu they are usually present already; the command
  is harmless if they are.)
- Bluetooth uses BlueZ via DBus (already present on standard Ubuntu). Your user
  must be allowed to access Bluetooth (default on a desktop session).

## 2. Get the source

```bash
git clone https://github.com/lehoangan02/bike-crank-imu.git
cd bike-crank-imu
```

## 3. Build the Linux binary

```bash
make app
```

This creates a local `.venv`, installs the app + PyInstaller, and builds the app.
Result:

```
dist/CrankLink/CrankLink
```

Run it:

```bash
./dist/CrankLink/CrankLink
# or
make run
```

Notes:
- On Linux the menu bar is attached to the window (the macOS build uses the
  global menu bar). This is handled automatically.
- Use the **Device** menu (or the connection controls) to connect over USB or
  Bluetooth, or pick **Demo** to see simulated data.

## 4. Install for your user (optional)

```bash
make install-linux
```

Copies the app to `~/.local/share/cranklink/` and creates a launcher at
`~/.local/bin/cranklink`. Make sure `~/.local/bin` is on your `PATH`.

## 5. Build a release tarball

```bash
make dist
# -> dist/CrankLink-linux-x86_64.tar.gz
```

The tarball contains the `CrankLink/` directory (the binary plus its bundled
Qt/Python libraries). Extract and run:

```bash
tar -xzf CrankLink-linux-x86_64.tar.gz
./CrankLink/CrankLink
```

## 6. Run from source (no binary build)

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[app]"
.venv/bin/cranklink
```

Or without the desktop UI, print readings on the command line:

```bash
.venv/bin/python -m pip install -e .
.venv/bin/crankimu demo        # simulated data
.venv/bin/crankimu usb         # real board over USB
.venv/bin/crankimu ble         # real board over Bluetooth
```

## 7. Build a release on GitHub (maintainers)

Releases are built automatically by GitHub Actions
(`.github/workflows/release.yml`) for Linux (x86_64) and macOS when a version
tag is pushed:

```bash
git tag v1.2.0
git push origin v1.2.0
```

The workflow builds the binaries and attaches them to a GitHub Release for that
tag. You can also trigger it manually from the Actions tab (`workflow_dispatch`).

## Troubleshooting

- **`qt.qpa.plugin: Could not load the Qt platform plugin "xcb"` / missing
  `libxcb-cursor.so.0`**: install the packages in step 1 (`libxcb-cursor0`).
- **No menu bar**: make sure you are running a build that includes the Linux
  menu-bar fix (menu bar is attached to the window on non-macOS). Rebuild with
  `make clean && make app`.
- **Bluetooth not found / permission errors**: confirm BlueZ is running
  (`systemctl status bluetooth`) and that you are on a local desktop session
  (Bluetooth is managed by the session DBus). USB does not need Bluetooth.
- **App starts but no window on a headless box**: CrankLink is a GUI app; it
  needs an X11/Wayland display (`$DISPLAY` / `$WAYLAND_DISPLAY`).
