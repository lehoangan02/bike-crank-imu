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
# Bluetooth: standard Cycling Speed and Cadence (0x1816) and Cycling Power (0x1818, ESTIMATED
# watts from cadence, see "power" below), so training apps such as MyWhoosh and Zwift see a
# cadence sensor and a power source, plus Nordic UART for Crank Tester.
# Output, over USB serial and Bluetooth UART (device name CrankIMU):
#   "rpm,revs,phase"  10 times a second while the sensor works. rpm is negative when
#                     pedalling backward (needs the "cal spin" step to know which way is forward).
#                     phase = crank angle in degrees, 0 = arm straight up, increasing forward.
#   "status: ..."     what is wrong, every 2 s while the sensor is missing
#   "cal: ..."        answers to calibration commands
# Commands (send a line over USB serial or Bluetooth UART):
#   cal still   keep the crank still 2 s: measures the gyro zero point
#   cal spin    turn the crank forward 2 turns: learns which way the crank turns
#   cal zero    hold the arm straight up: that position becomes phase 0
#   cal ?       report what is calibrated
#   cal clear   forget the calibration
#   power 60 friction   estimated power: watts at 60 rpm, and the resistance kind
#               (friction: power grows with rpm; magnetic: with rpm squared). "power ?" reports it
# Calibration is kept in the board's flash (survives power off).
# Sleep: after 60 s without pedalling the sensor goes into its low-power wake-on-motion
# mode (accelerometer only) and the board light-sleeps. Turning the crank wakes it:
# instantly through the MPU's INT pin wired to 022, or within 2 s without that wire.
# LED: toggles once per crank revolution; blinks fast while the sensor is missing.
import math
import struct
import sys
import time

import alarm
import bitbangio
import board
import digitalio
import microcontroller
import supervisor
from adafruit_ble import BLERadio
from adafruit_ble.advertising import Advertisement
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.characteristics import Characteristic, StructCharacteristic
from adafruit_ble.services import Service
from adafruit_ble.services.nordic import UARTService
from adafruit_ble.uuid import StandardUUID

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
ACC_SCALE = 1 / 4096  # LSB -> g at +-8 g
INT_PIN = board.P0_22  # MPU INT -> nRF 022
IDLE_SLEEP = 60  # seconds without pedalling before sleeping

# ---------- Bluetooth: up first, always ----------
class CadenceService(Service):
    """Standard Bluetooth Cycling Speed and Cadence (0x1816), crank data only.
    Training apps (MyWhoosh, Zwift, ...) find the sensor through this."""
    uuid = StandardUUID(0x1816)
    # flags (0x02 = crank data), cumulative crank revolutions, last crank event (1/1024 s)
    measurement = StructCharacteristic("<BHH", uuid=StandardUUID(0x2A5B), properties=Characteristic.NOTIFY)
    feature = StructCharacteristic("<H", uuid=StandardUUID(0x2A5C), properties=Characteristic.READ,
                                   initial_value=(0x0002,))  # crank revolutions supported
    location = StructCharacteristic("<B", uuid=StandardUUID(0x2A5D), properties=Characteristic.READ,
                                    initial_value=(6,))  # right crank


class PowerService(Service):
    """Standard Bluetooth Cycling Power (0x1818) with ESTIMATED watts: this sensor can't
    feel how hard you push. power = (watts at 60 rpm) x (cadence / 60) for a friction knob
    (constant drag), or x (cadence / 60)^2 for magnetic resistance. Lets apps that need a
    power source (MyWhoosh) move the rider."""
    uuid = StandardUUID(0x1818)
    # flags (0x20 = crank data), watts, cumulative crank revolutions, last crank event (1/1024 s)
    measurement = StructCharacteristic("<HhHH", uuid=StandardUUID(0x2A63), properties=Characteristic.NOTIFY)
    feature = StructCharacteristic("<I", uuid=StandardUUID(0x2A65), properties=Characteristic.READ,
                                   initial_value=(0x08,))  # crank revolution data supported
    location = StructCharacteristic("<B", uuid=StandardUUID(0x2A5D), properties=Characteristic.READ,
                                    initial_value=(6,))  # right crank


ble = BLERadio()
ble.name = "CrankIMU"
uart = UARTService()
csc = CadenceService()
cps = PowerService()
adv = ProvideServicesAdvertisement(csc, cps, uart)  # service list only: fits in 31 bytes
scan_response = Advertisement()
scan_response.complete_name = "CrankIMU"  # the name goes in the scan response


_ble_state = None


def keep_advertising():
    global _ble_state
    try:
        if not ble.connected and not ble.advertising:
            ble.start_advertising(adv, scan_response=scan_response)
        state = "connected" if ble.connected else ("advertising" if ble.advertising else "off")
    except Exception as e:
        state = "error: %r" % e
    if state != _ble_state:  # report changes only
        _ble_state = state
        send("status: bluetooth " + state)


def send_power(watts, revs, event_ns):
    if ble.connected:
        try:
            cps.measurement = (0x20, int(watts), revs & 0xFFFF, (event_ns * 1024 // 1_000_000_000) & 0xFFFF)
        except Exception:
            pass


# Estimated power setting, kept in flash after the calibration.
PWR_AT = 64  # nvm offset (calibration uses 0..39)
PWR_MAGIC = b"PWR2"
POWER_DEFAULT = (60.0, "friction")  # watts at 60 rpm, resistance kind
KINDS = ("friction", "magnetic")


def load_power():
    try:
        raw = bytes(microcontroller.nvm[PWR_AT:PWR_AT + 9])
        if raw[0:4] == PWR_MAGIC:
            w = struct.unpack("<f", raw[4:8])[0]
            if 0 < w <= 2000 and raw[8] < len(KINDS):
                return w, KINDS[raw[8]]
    except Exception:
        pass
    return POWER_DEFAULT


def save_power(w, kind):
    try:
        microcontroller.nvm[PWR_AT:PWR_AT + 9] = PWR_MAGIC + struct.pack("<fB", w, KINDS.index(kind))
        return True
    except Exception:
        return False


def estimate_watts(rpm, w60, kind):
    c = max(rpm, 0.0) / 60.0  # pedalling backward gives no power
    return min(2000.0, w60 * (c if kind == "friction" else c * c))


def describe_power(w60, kind):
    return "%.0f W at 60 rpm, %s" % (w60, kind)


def send_cadence(revs, event_ns):
    """Notify training apps: total forward crank turns and when the last one finished."""
    if ble.connected:
        try:
            csc.measurement = (0x02, revs & 0xFFFF, (event_ns * 1024 // 1_000_000_000) & 0xFFFF)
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

    def mpu6050(self):
        return self.who in (0x68, 0x69)

    def setup(self):
        # No soft reset (0x6B=0x80): some clone chips stop answering after it.
        self.write(0x6B, 0x01)  # wake, PLL clock (also ends low-power cycle mode)
        time.sleep(0.05)
        self.write(0x38, 0x00)  # no interrupts
        self.write(0x69, 0x00)  # motion detection off
        self.write(0x6C, 0x00)  # gyro and accel all on
        if not self.mpu6050():
            self.write(0x1D, 0x00)  # accel filter back to normal (MPU6500 only)
        self.write(0x1A, 0x03)  # low-pass filter ~41 Hz
        self.write(0x1B, 0x18)  # gyro range +-2000 dps
        self.write(0x1C, 0x10)  # accel range +-8 g (a fast crank pulls a few g)
        # For about 0.3 s after waking the gyro reads wrong (seen: 499 deg/s, then
        # drifting by 10 deg/s, while lying still). Throw away the first 0.5 s.
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            try:
                self.read(0x43, 6)
            except OSError:
                pass
            time.sleep(0.01)

    def sleep_until_motion(self):
        """Low-power mode: gyro off, accelerometer sampling slowly, INT pin goes
        high (and stays high until read) when the sensor moves."""
        self.write(0x38, 0x00)
        if self.mpu6050():
            self.write(0x1C, 0x11)  # +-8 g, high-pass 5 Hz for motion detection
            self.write(0x1F, 20)  # threshold 40 mg (2 mg per step)
            self.write(0x20, 1)  # 1 ms above threshold
            self.write(0x69, 0x15)
            self.write(0x37, 0x30)  # INT active high, latched, cleared by any read
            self.write(0x38, 0x40)  # motion interrupt
            self.write(0x6C, 0x47)  # wake 5 times a second, gyro off
            self.write(0x6B, 0x28)  # cycle mode, temperature off
        else:  # MPU6500 family, including the 0x70 clone
            self.write(0x6B, 0x00)
            self.write(0x6C, 0x07)  # gyro off
            self.write(0x1D, 0x09)  # accel filter for low-power mode
            self.write(0x37, 0x30)  # INT active high, latched, cleared by any read
            self.write(0x38, 0x40)  # wake-on-motion interrupt
            self.write(0x69, 0xC0)  # compare each sample with the one before
            self.write(0x1F, 16)  # threshold 64 mg (4 mg per step)
            self.write(0x1E, 5)  # 7.8 samples a second
            self.write(0x6B, 0x20)  # cycle mode
        # The first low-power samples have nothing to compare with, so they look like
        # movement and raise INT. Let a few go by, then clear the flag.
        time.sleep(0.5)
        self.read(0x3A, 1)

    def moved(self):  # True once, after movement, while in sleep_until_motion mode
        return bool(self.read(0x3A, 1)[0] & 0x40)

    def gyro(self):  # degrees/s
        x, y, z = struct.unpack(">hhh", self.read(0x43, 6))
        return x * GYRO_SCALE, y * GYRO_SCALE, z * GYRO_SCALE

    def motion(self):  # ((ax, ay, az) in g, (gx, gy, gz) in degrees/s), one read
        ax, ay, az, _t, gx, gy, gz = struct.unpack(">hhhhhhh", self.read(0x3B, 14))
        return ((ax * ACC_SCALE, ay * ACC_SCALE, az * ACC_SCALE),
                (gx * GYRO_SCALE, gy * GYRO_SCALE, gz * GYRO_SCALE))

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


# ---------- Vector helpers ----------
def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    return math.sqrt(dot(a, a))


def unit(a):
    n = norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-6 else None


def flat(v, axis):  # the part of v square to the axis
    d = dot(v, axis)
    return (v[0] - d * axis[0], v[1] - d * axis[1], v[2] - d * axis[2])


def wrap180(x):
    return (x + 180.0) % 360.0 - 180.0


# ---------- Calibration, kept in flash ----------
MAGIC = b"CRK1"
FMT = "<9f"  # gyro zero point xyz, crank axis xyz, gravity at phase 0 xyz (zeros = not set)


class Cal:
    def __init__(self):
        self.bias = [0.0, 0.0, 0.0]
        self.still = False  # True once the "keep it still" step has been done
        self.axis = None  # unit vector, sensor frame; turning forward = positive rate about it
        self.g0 = None  # gravity direction square to the axis when the arm points straight up
        self.load()

    def load(self):
        try:
            raw = bytes(microcontroller.nvm[0:4 + struct.calcsize(FMT)])
            if raw[0:4] != MAGIC:
                return
            v = struct.unpack(FMT, raw[4:])
            self.bias = list(v[0:3])
            self.still = any(self.bias)
            self.axis = unit(v[3:6])
            self.g0 = unit(v[6:9])
        except Exception:
            pass

    def save(self):
        try:
            v = list(self.bias) + list(self.axis or (0, 0, 0)) + list(self.g0 or (0, 0, 0))
            data = MAGIC + struct.pack(FMT, *v)
            microcontroller.nvm[0:len(data)] = data
            return True
        except Exception:
            return False

    def clear(self):
        self.bias, self.axis, self.g0, self.still = [0.0, 0.0, 0.0], None, None, False
        try:
            microcontroller.nvm[0:4] = b"\x00\x00\x00\x00"
        except Exception:
            pass

    def describe(self):
        return "still %s, spin %s, zero %s" % (
            "done" if self.still else "not done",
            "done" if self.axis else "not done",
            "done" if self.g0 else "not done")

    def gravity_phase(self, a):
        """Crank angle from the gravity direction, or None if it can't be told."""
        if not (self.axis and self.g0):
            return None
        gp = unit(flat(a, self.axis))
        if gp is None:
            return None
        return math.degrees(math.atan2(dot(cross(gp, self.g0), self.axis), dot(gp, self.g0))) % 360


# ---------- Commands from the app ----------
class Commands:
    def __init__(self):
        self.bufs = {"usb": "", "bt": ""}

    def poll(self):
        try:
            n = supervisor.runtime.serial_bytes_available
            if n:
                self.bufs["usb"] += sys.stdin.read(n)
        except Exception:
            pass
        try:
            if ble.connected and uart.in_waiting:
                d = uart.read(uart.in_waiting)
                if d:
                    self.bufs["bt"] += d.decode()
        except Exception:
            pass
        out = []
        for k in self.bufs:
            b = self.bufs[k].replace("\r", "\n")
            while "\n" in b:
                line, b = b.split("\n", 1)
                line = "".join(ch for ch in line if " " <= ch <= "~").strip().lower()
                if line:
                    out.append(line)
            self.bufs[k] = b[-100:]
        return out


# ---------- Sleep ----------
def sleep_until_pedalled(sensor, cmds):
    """Light sleep until the crank moves (or a command arrives). The sensor stays
    powered: deep sleep can't keep the VCC pin on, so it would cut the sensor off."""
    send("status: sleeping, turn the crank to wake")
    led.value = False
    try:
        if ble.advertising and not ble.connected:
            ble.stop_advertising()
    except Exception:
        pass
    sensor.sleep_until_motion()
    asleep_at = time.monotonic()
    while True:
        woke = alarm.light_sleep_until_alarms(
            alarm.pin.PinAlarm(INT_PIN, value=True, pull=True),
            alarm.time.TimeAlarm(monotonic_time=time.monotonic() + 2))
        if isinstance(woke, alarm.pin.PinAlarm):
            if time.monotonic() - asleep_at < 1:  # leftover from entering low-power mode
                try:
                    sensor.read(0x3A, 1)
                except OSError:
                    pass
                continue
            how = "INT pin"
            break
        try:  # no INT wire, or it missed: ask the sensor itself
            if sensor.moved():
                how = "motion check"
                break
        except OSError:
            how = "sensor not answering"
            break
        try:
            if supervisor.runtime.serial_bytes_available or (ble.connected and uart.in_waiting):
                how = "command"
                break
        except Exception:
            pass
    sensor.setup()
    send("status: awake (%s)" % how)


# ---------- Main loop ----------
def main():
    keep_advertising()
    cal = Cal()
    cmds = Commands()
    sensor = None
    tries = 0
    next_search = 0.0
    fails = 0
    still_time = 0.0
    phase = total = 0.0  # phase 0..360; total = unwrapped angle, for counting turns
    max_turn = 0
    revs = 0
    crank_event_ns = time.monotonic_ns()  # when the last full turn ended
    last_csc = 0.0
    last_cps = 0.0
    w60, pkind = load_power()
    rpm = 0.0
    job = None  # calibration step in progress
    active_at = time.monotonic()  # last time the crank turned or a command came in
    last = time.monotonic()
    last_out = last
    blink_at = last

    def start_job(kind, now):
        return {"kind": kind, "t0": now, "n": 0, "g": ([], [], []),
                "a": [0.0] * 3, "sum": [0.0] * 3, "turned": 0.0, "moved": False, "said": now}

    while True:
        now = time.monotonic()
        keep_advertising()

        for c in cmds.poll():
            active_at = now
            if c.startswith("power"):
                # "power ?", "power 60", "power friction", "power 80 magnetic"
                args = c[5:].split()
                if not args or args == ["?"]:
                    send("power: " + describe_power(w60, pkind))
                else:
                    try:
                        w, k = w60, pkind
                        for a in args:
                            if a in KINDS:
                                k = a
                            else:
                                w = float(a)
                                if not 1 <= w <= 2000:
                                    raise ValueError
                        w60, pkind = w, k
                        send("power: %s, %s" % (describe_power(w60, pkind),
                                                "saved" if save_power(w60, pkind) else "not saved"))
                    except ValueError:
                        send("power: use 'power 60', 'power friction', 'power 80 magnetic' or 'power ?'")
            elif c == "cal ?":
                send("cal: " + cal.describe())
            elif c == "cal clear":
                cal.clear()
                job = None
                send("cal: cleared. " + cal.describe())
            elif c in ("cal still", "cal spin", "cal zero"):
                kind = c[4:]
                if sensor is None:
                    send("cal: %s failed, no sensor" % kind)
                elif kind == "zero" and not cal.axis:
                    send("cal: zero failed, do the spin step first")
                else:
                    job = start_job(kind, now)
                    send("cal: %s started" % kind)
            else:
                send("cal: unknown command '%s'. Use cal still, cal spin, cal zero, cal ?, cal clear, power ?" % c)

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
                    send("cal: " + cal.describe())
                    if not cal.still:
                        try:
                            cal.bias = calibrate(sensor)
                        except OSError:
                            pass
                    # Start from the true crank position if phase 0 is calibrated.
                    try:
                        p = cal.gravity_phase(sensor.motion()[0])
                        if p is not None:
                            phase = total = p
                            max_turn = math.floor(total / 360)
                    except OSError:
                        pass
                    tries = fails = 0
                    led.value = False
                    last = last_out = time.monotonic()
                else:
                    job = None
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
            a, g = sensor.motion()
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

        b = cal.bias
        u = (g[0] - b[0], g[1] - b[1], g[2] - b[2])
        mag = norm(u)

        # ----- calibration step in progress -----
        if job:
            k, el = job["kind"], now - job["t0"]
            job["n"] += 1
            if k == "still":
                for i in range(3):
                    job["g"][i].append(g[i])
                if el >= 2:
                    # Median and the middle 80 %, so one bump or glitch doesn't spoil it.
                    mid, spread = [], 0.0
                    for v in job["g"]:
                        v.sort()
                        n = len(v)
                        mid.append(v[n // 2])
                        spread = max(spread, v[n * 9 // 10] - v[n // 10])
                    if spread > 2:
                        send("cal: still failed, it moved. Keep it still and try again")
                    else:
                        cal.bias = mid
                        cal.still = True
                        cal.save()
                        send("cal: still ok")
                    job = None
            elif k == "spin":
                if mag > 20:
                    for i in range(3):
                        job["sum"][i] += u[i] * dt
                    job["turned"] += mag * dt
                if now - job["said"] >= 1:
                    job["said"] = now
                    send("cal: spin %d" % job["turned"])
                if job["turned"] >= 720:
                    straight = norm(job["sum"]) / job["turned"]
                    if straight < 0.7:
                        send("cal: spin failed, it wobbled. Turn only the crank, forward, and try again")
                    else:
                        cal.axis = unit(job["sum"])
                        cal.g0 = None  # phase 0 belongs to the old axis: set it again
                        cal.save()
                        send("cal: spin ok")
                    job = None
                elif el >= 20:
                    send("cal: spin failed, only %d degrees in 20 s. Turn it 2 full turns" % job["turned"])
                    job = None
            elif k == "zero":
                for i in range(3):
                    job["a"][i] += a[i]
                if mag > 10:
                    job["moved"] = True
                if el >= 0.6:
                    n = job["n"]
                    g0 = unit(flat([x / n for x in job["a"]], cal.axis))
                    if job["moved"]:
                        send("cal: zero failed, it moved. Hold the arm still and try again")
                    elif g0 is None:
                        send("cal: zero failed, the crank axis points straight up or down")
                    else:
                        cal.g0 = g0
                        cal.save()
                        phase = 0.0
                        total = round(total / 360) * 360
                        max_turn = math.floor(total / 360)
                        send("cal: zero ok")
                    job = None

        # ----- crank rate and phase -----
        rate = dot(u, cal.axis) if cal.axis else mag  # degrees/s, forward positive
        step = rate * dt if abs(rate) >= 3 else 0.0
        phase += step
        total += step
        # Slow or stopped: gently pull the phase toward the angle gravity gives, so it never
        # drifts. Gently, because hands on the pedals shake the accelerometer.
        if abs(rate) < 30 and 0.7 < norm(a) < 1.3:
            p = cal.gravity_phase(a)
            if p is not None:
                err = wrap180(p - phase) * 0.03
                phase += err
                total += err
        phase %= 360.0
        turn = math.floor(total / 360)
        if turn > max_turn:
            revs += turn - max_turn
            max_turn = turn
            led.value = not led.value
            # The turn ended a little before now: back off by the overshoot.
            over = (total - turn * 360) / rate if rate > 1 else 0.0
            crank_event_ns = time.monotonic_ns() - int(min(max(over, 0.0), dt) * 1e9)
            send_cadence(revs, crank_event_ns)
            last_csc = now
        elif turn < max_turn - 1:  # pedalled backwards a full turn: follow it down
            max_turn = turn + 1

        # Keep the gyro zero right: after 1 s of near stillness, nudge it.
        if mag < 3 and not job:
            still_time += dt
            if still_time > 1:
                for i in range(3):
                    cal.bias[i] += 0.02 * u[i]
        else:
            still_time = 0.0

        # Signed once the spin step has taught it which way is forward:
        # negative RPM = pedalling backward. Without that step, always positive.
        speed = abs(rate)
        if speed < 15:  # ignore noise and small wobbles
            speed = 0.0
        signed = -speed if rate < 0 else speed
        rpm = rpm * 0.8 + (signed / 6.0) * 0.2
        if abs(rpm) < 0.05:
            rpm = 0.0

        if now - last_out >= 0.1:
            last_out = now
            send("{:.1f},{},{:.1f}".format(rpm, revs, phase))
        if now - last_cps >= 0.5:
            last_cps = now
            send_power(estimate_watts(rpm, w60, pkind), revs, crank_event_ns)
        if now - last_csc >= 1.0:  # repeat once a second: apps read "no new turn" as stopping
            last_csc = now
            send_cadence(revs, crank_event_ns)

        if speed > 0 or job:
            active_at = now
        if now - active_at > IDLE_SLEEP:
            try:
                sleep_until_pedalled(sensor, cmds)
            except OSError:
                pass  # sensor trouble: the normal loop will notice and recover
            rpm = 0.0
            active_at = last = last_out = time.monotonic()
            continue

        time.sleep(0.005)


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
