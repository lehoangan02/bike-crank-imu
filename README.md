# Bike crank IMU

SuperMini nRF52840 + MPU6050 cadence sensor, CircuitPython 11.

Wiring: MPU VCC→VCC, GND→GND, SCL→020, SDA→017.

- `board/code.py`: copy to the CIRCUITPY drive. Prints `rpm,revs` on USB serial and sends it over BLE (name `CrankIMU`).
- `receive.py`: run on the computer (`pip install bleak`) to read it over Bluetooth.

Libraries on the board: `circup install adafruit_mpu6050 adafruit_ble`.
