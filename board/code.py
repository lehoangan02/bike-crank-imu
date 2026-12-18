# Bike crank cadence sensor: SuperMini nRF52840 + MPU6050 (or MPU6500 clone), CircuitPython 11.
#
# Built to keep running whatever happens to the wiring:
# - Bluetooth starts first and stays up, with or without the sensor.
# - The sensor is searched for on both pin orders (SDA=017/SCL=020 and swapped)
#   and at both addresses (0x68, and 0x69 when AD0 is high).
# - If the sensor stops answering, it is woken again, then power-cycled and
#   searched for again. The code never stops and never needs a reset.
# - safemode.py restarts the board after a power dip.
#
# Output, over USB serial and Bluetooth UART (device name CrankIMU):
#   "rpm,revs"       every 0.25 s while the sensor works
#   "status: ..."    what is wrong, every 2 s while it doesn't
# LED: toggles once per crank revolution; blinks fast while the sensor is missing.
import math
import struct
import time

import bitbangio
import board
import digitalio
import supervisor
from adafruit_ble import BLERadio
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.services.nordic import UARTService

# The board's VCC pin (which powers the sensor) is switched by a MOSFET on P0_13. High = on.
vcc = digitalio.DigitalInOut(board.VCC_OFF)
vcc.switch_to_output(value=True)
time.sleep(0.3)  # let the sensor power up

led = digitalio.DigitalInOut(board.LED)
led.switch_to_output(value=False)

# (scl, sda, description). The wired order first, then swapped in case the wires are crossed.
PAIRS = (
    (board.SCL, board.SDA, "SDA=017 SCL=020"),
    (board.SDA, board.SCL, "SDA=020 SCL=017 (swapped, works anyway)"),
)
ADDRESSES = (0x68, 0x69)
GYRO_IDS = {0x68: "MPU6050", 0x69: "MPU6050", 0x70: "MPU6500", 0x71: "MPU9250",
            0x72: "MPU6500", 0x73: "MPU9255", 0x74: "MPU6515", 0x98: "ICM20689"}
GYRO_SCALE = 1 / 16.4  # LSB -> degrees/s at +-2000 dps

# ---------- Bluetooth: up first, always ----------
ble = BLERadio()
ble.name = "CrankIMU"
uart = UARTService()
adv = ProvideServicesAdvertisement(uart)


def keep_advertising():
    try:
        if not ble.connected and not ble.advertising:
            ble.start_advertising(adv)
    except Exception:
        pass


def send(line):
    print(line)
    if ble.connected:
        try:
            uart.write((line + "\n").encode())
        except Exception:
            pass


# ---------- Sensor ----------
def power_cycle_sensor():
    vcc.value = False
    time.sleep(0.4)
    vcc.value = True
    time.sleep(0.4)


def unstick_bus(scl_pin, sda_pin):
    # A sensor reset mid-transfer can hold SDA low forever. Clocking SCL up to
    # nine times lets it finish, which frees the line.
    try:
        sda = digitalio.DigitalInOut(sda_pin)
        sda.switch_to_input(pull=digitalio.Pull.UP)
        scl = digitalio.DigitalInOut(scl_pin)
        scl.switch_to_output(value=True, drive_mode=digitalio.DriveMode.OPEN_DRAIN)
        for _ in range(9):
            if sda.value:
                break
            scl.value = False
            time.sleep(0.0001)
            scl.value = True
            time.sleep(0.0001)
        scl.deinit()
        sda.deinit()
    except Exception:
        pass


class Sensor:
    def __init__(self, bus, addr, wiring):
        self.bus = bus
        self.addr = addr
        self.wiring = wiring
        self.who = self.read(0x75, 1)[0]

    def write(self, reg, val):
        for _ in range(5):
            try:
                self.bus.writeto(self.addr, bytes([reg, val]))
                return
            except OSError:
                time.sleep(0.02)
        raise OSError("write failed")

    def read(self, reg, n):
        buf = bytearray(n)
        for _ in range(3):
            try:
                self.bus.writeto_then_readfrom(self.addr, bytes([reg]), buf)
                return buf
            except OSError:
                time.sleep(0.005)
        raise OSError("read failed")

    def setup(self):
        # No soft reset (0x6B=0x80): some clone chips stop answering after it.
        self.write(0x6B, 0x01)  # wake, PLL clock
        time.sleep(0.05)
        self.write(0x1A, 0x03)  # low-pass filter ~41 Hz
        self.write(0x1B, 0x18)  # gyro range +-2000 dps
        # The first readings after waking are garbage (seen: 499 deg/s while still). Drop them.
        time.sleep(0.1)
        for _ in range(5):
            try:
                self.read(0x43, 6)
            except OSError:
                pass
            time.sleep(0.01)

    def gyro(self):  # degrees/s
        x, y, z = struct.unpack(">hhh", self.read(0x43, 6))
        return x * GYRO_SCALE, y * GYRO_SCALE, z * GYRO_SCALE

    def close(self):
        try:
            self.bus.unlock()
            self.bus.deinit()
        except Exception:
            pass


def find_sensor():
    """Return (Sensor, None), or (None, what is wrong)."""
    no_pullup = 0
    other = []
    for scl, sda, wiring in PAIRS:
        unstick_bus(scl, sda)
        try:
            bus = bitbangio.I2C(scl, sda, frequency=20000)
        except Exception:
            # Raised when SDA/SCL read low: no pull-ups, so the sensor has no power.
            no_pullup += 1
            continue
        while not bus.try_lock():
            pass
        try:
            found = bus.scan()
        except Exception:
            found = []
        for addr in ADDRESSES:
            if addr in found:
                try:
                    s = Sensor(bus, addr, wiring)
                    s.setup()
                    return s, None
                except Exception:
                    other.append("answers at 0x%02x but won't start" % addr)
        if found and not other:
            other.append("only something else answers: " + ", ".join("0x%02x" % a for a in found))
        bus.unlock()
        bus.deinit()
    if other:
        return None, "; ".join(other)
    if no_pullup == len(PAIRS):
        return None, "sensor has no power: check MPU VCC -> nRF VCC and MPU GND -> nRF GND"
    return None, "no answer on 017/020: check the SDA and SCL wires"


def calibrate(sensor, n=60):
    # Median of each axis, so one bad sample can't skew the zero point.
    xs, ys, zs = [], [], []
    for _ in range(n):
        try:
            g = sensor.gyro()
        except OSError:
            continue
        xs.append(g[0])
        ys.append(g[1])
        zs.append(g[2])
        time.sleep(0.005)
    if len(xs) < n // 2:
        raise OSError("too many failed reads while calibrating")
    return [sorted(v)[len(v) // 2] for v in (xs, ys, zs)]


# ---------- Main loop ----------
def main():
    keep_advertising()
    sensor = None
    bias = [0.0, 0.0, 0.0]
    tries = 0
    next_search = 0.0
    fails = 0
    still_time = 0.0
    angle = 0.0
    revs = 0
    rpm = 0.0
    last = time.monotonic()
    last_out = last
    blink_at = last

    while True:
        now = time.monotonic()
        keep_advertising()

        # No sensor: search every 2 s, power-cycle it every third try, blink fast.
        if sensor is None:
            if now - blink_at >= 0.1:
                blink_at = now
                led.value = not led.value
            if now >= next_search:
                tries += 1
                sensor, why = find_sensor()
                if sensor:
                    name = GYRO_IDS.get(sensor.who, "unknown chip")
                    send("status: sensor OK, %s (ID 0x%02x) at 0x%02x, %s"
                         % (name, sensor.who, sensor.addr, sensor.wiring))
                    try:
                        bias = calibrate(sensor)
                    except OSError:
                        bias = [0.0, 0.0, 0.0]
                    tries = fails = 0
                    led.value = False
                    last = last_out = time.monotonic()
                else:
                    send("status: %s (try %d)" % (why, tries))
                    if tries % 3 == 0:
                        power_cycle_sensor()
                    next_search = time.monotonic() + 2
            time.sleep(0.02)
            continue

        dt = now - last
        last = now

        # One bad read is skipped. 20 in a row: wake the sensor again.
        # 100 in a row: drop it and search from scratch.
        try:
            gx, gy, gz = sensor.gyro()
            fails = 0
        except OSError:
            fails += 1
            if fails == 20:
                try:
                    sensor.setup()
                except OSError:
                    pass
            elif fails >= 100:
                send("status: sensor stopped answering, searching again")
                sensor.close()
                sensor = None
                power_cycle_sensor()
                next_search = 0.0
            time.sleep(0.01)
            continue

        ux, uy, uz = gx - bias[0], gy - bias[1], gz - bias[2]
        dps = math.sqrt(ux * ux + uy * uy + uz * uz)

        # Keep the zero point right: after 1 s of near stillness, nudge the bias.
        if dps < 3:
            still_time += dt
            if still_time > 1:
                bias[0] += 0.02 * ux
                bias[1] += 0.02 * uy
                bias[2] += 0.02 * uz
        else:
            still_time = 0.0

        if dps < 15:  # ignore noise and small wobbles
            dps = 0.0
        angle += dps * dt
        while angle >= 360:
            angle -= 360
            revs += 1
            led.value = not led.value

        rpm = rpm * 0.8 + (dps / 6.0) * 0.2

        if now - last_out >= 0.25:
            last_out = now
            send("{:.1f},{}".format(rpm, revs))

        time.sleep(0.01)


if __name__ == "__main__":
    while True:
        try:
            main()
        except Exception as e:  # anything unexpected: report it and start clean
            try:
                send("status: error %r, restarting" % e)
            except Exception:
                pass
            time.sleep(1)
            supervisor.reload()
