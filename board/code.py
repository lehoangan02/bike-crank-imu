# Bike crank cadence sensor: SuperMini nRF52840 + MPU6050, CircuitPython.
# Wiring: MPU VCC->VCC, GND->GND, SCL->020 (P0_20), SDA->017 (P0_17).
# Prints "rpm,revs" over USB serial and sends the same line over BLE UART.
import time
import math
import board
import digitalio

# The board's VCC pin is switched by a MOSFET on P0_13. High = VCC on.
vcc = digitalio.DigitalInOut(board.VCC_OFF)
vcc.switch_to_output(value=True)
time.sleep(0.5)

led = digitalio.DigitalInOut(board.LED)
led.switch_to_output(value=False)

import bitbangio
import struct
from adafruit_ble import BLERadio
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.services.nordic import UARTService

# Talk to the sensor directly. Works for MPU6050 (ID 0x68) and the
# MPU6500 clones often sold as MPU6050 (ID 0x70); the gyro registers match.
ADDR = 0x68
# Software I2C: the hardware I2C was unreliable with this sensor/wiring.
i2c = bitbangio.I2C(board.SCL, board.SDA, frequency=20000)
while not i2c.try_lock():
    pass


def wreg(reg, val):
    for _ in range(5):
        try:
            i2c.writeto(ADDR, bytes([reg, val]))
            return
        except OSError:
            time.sleep(0.05)
    raise OSError("IMU not answering at 0x68")


def rreg(reg, n):
    buf = bytearray(n)
    i2c.writeto_then_readfrom(ADDR, bytes([reg]), buf)
    return buf


# No soft reset (0x6B=0x80): some clone chips stop answering after it.
wreg(0x6B, 0x01)  # wake, PLL clock
time.sleep(0.05)
wreg(0x1A, 0x03)  # low-pass filter ~41 Hz
wreg(0x1B, 0x18)  # gyro range +-2000 dps
GYRO_SCALE = math.radians(1 / 16.4)  # LSB -> rad/s


class Gyro:
    @property
    def gyro(self):
        x, y, z = struct.unpack(">hhh", rreg(0x43, 6))
        return (x * GYRO_SCALE, y * GYRO_SCALE, z * GYRO_SCALE)


mpu = Gyro()
print("IMU found, ID = 0x%02x, VCC control = %s" % (rreg(0x75, 1)[0], vcc.value))

print("Calibrating, keep still...")
bias = [0.0, 0.0, 0.0]
N = 200
for _ in range(N):
    g = mpu.gyro
    for i in range(3):
        bias[i] += g[i] / N
    time.sleep(0.005)
print("Done.")

ble = BLERadio()
ble.name = "CrankIMU"
uart = UARTService()
adv = ProvideServicesAdvertisement(uart)
ble.start_advertising(adv)

angle = 0.0  # degrees turned, total
revs = 0
rpm = 0.0
last = time.monotonic()
last_out = last

while True:
    now = time.monotonic()
    dt = now - last
    last = now

    gx, gy, gz = mpu.gyro  # rad/s
    w = math.sqrt((gx - bias[0]) ** 2 + (gy - bias[1]) ** 2 + (gz - bias[2]) ** 2)
    dps = math.degrees(w)
    if dps < 15:  # ignore noise and small wobbles
        dps = 0.0
    angle += dps * dt
    while angle >= 360:
        angle -= 360
        revs += 1
        led.value = not led.value

    inst_rpm = dps / 6.0
    rpm = rpm * 0.8 + inst_rpm * 0.2

    if now - last_out >= 0.25:
        last_out = now
        line = "{:.1f},{}".format(rpm, revs)
        print(line)
        if ble.connected:
            try:
                uart.write((line + "\n").encode())
            except Exception:
                pass
        elif not ble.advertising:
            ble.start_advertising(adv)

    time.sleep(0.01)
