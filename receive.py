"""Receive cadence from the CrankIMU board over Bluetooth (Nordic UART).

pip install bleak
python receive.py
"""
import asyncio
from bleak import BleakScanner, BleakClient

NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # board -> computer


async def main():
    print("Scanning for CrankIMU...")
    dev = await BleakScanner.find_device_by_filter(
        lambda d, ad: (d.name or ad.local_name or "").startswith("CrankIMU")
        or "6e400001-b5a3-f393-e0a9-e50e24dcca9e" in ad.service_uuids,
        timeout=15,
    )
    if dev is None:
        print("Not found. Is the board powered and running code.py?")
        return
    buf = ""

    def on_data(_, data: bytearray):
        nonlocal buf
        buf += data.decode(errors="ignore")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            try:
                parts = line.split(",")
                rpm, revs = float(parts[0]), int(parts[1])
                phase = f"   phase {float(parts[2]):5.1f}°" if len(parts) > 2 else ""
                way = "  backward" if rpm < 0 else ""
                print(f"Cadence {abs(rpm):6.1f} RPM{way}   revs {revs}{phase}")
            except (ValueError, IndexError):
                if line:
                    print(line)  # status lines, e.g. "status: sensor has no power ..."

    async with BleakClient(dev) as client:
        print("Connected to", dev.name or dev.address)
        await client.start_notify(NUS_TX, on_data)
        while client.is_connected:
            await asyncio.sleep(1)
    print("Disconnected.")


if __name__ == "__main__":
    asyncio.run(main())
