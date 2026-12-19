# PyInstaller recipe for CrankLink.app (macOS). Build with: make app
# The app is a normal bundle: no Terminal window, and it asks for Bluetooth
# permission itself (NSBluetoothAlwaysUsageDescription), so it can use Bluetooth
# when double-clicked from Finder or the Dock.
import os
import re

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
VERSION = re.search(r'__version__ = "([^"]+)"', open(os.path.join(ROOT, "src/crankimu/__init__.py")).read()).group(1)

a = Analysis(
    [os.path.join(SPECPATH, "cranklink_main.py")],
    pathex=[os.path.join(ROOT, "src")],
    datas=[(os.path.join(ROOT, "src/crankimu/firmware/code.py"), "crankimu/firmware"),
           (os.path.join(ROOT, "src/crankimu/firmware/safemode.py"), "crankimu/firmware")],
    hiddenimports=["bleak.backends.corebluetooth", "serial.tools.list_ports"],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore",
              "PySide6.QtMultimedia", "PySide6.QtPdf", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="CrankLink",
          console=False, argv_emulation=False, target_arch=None)
coll = COLLECT(exe, a.binaries, a.datas, name="CrankLink")
app = BUNDLE(
    coll,
    name="CrankLink.app",
    icon=os.path.join(SPECPATH, "CrankLink.icns") if os.path.exists(os.path.join(SPECPATH, "CrankLink.icns")) else None,
    bundle_identifier="io.github.lehoangan02.cranklink",
    version=VERSION,
    info_plist={
        "CFBundleName": "CrankLink",
        "CFBundleDisplayName": "CrankLink",
        "CFBundleShortVersionString": VERSION,
        "NSBluetoothAlwaysUsageDescription": "CrankLink connects to your crank sensor over Bluetooth to show cadence and crank angle.",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "NSRequiresAquaSystemAppearance": False,
    },
)
