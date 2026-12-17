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
time.sleep(0.2)

led = digitalio.DigitalInOut(board.LED)
led.switch_to_output(value=False)

import busio
import adafruit_mpu6050
from adafruit_ble import BLERadio
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.services.nordic import UARTService

i2c = busio.I2C(board.SCL, board.SDA)
mpu = adafruit_mpu6050.MPU6050(i2c)
mpu.gyro_range = adafruit_mpu6050.GyroRange.RANGE_2000_DPS
print("MPU6050 found, VCC control =", vcc.value)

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
