# Runs only when CircuitPython enters safe mode.
# On the crank there is no USB cable to press reset, so after a power dip
# (battery jumper wiggled, switch bounced) restart and run code.py again.
import microcontroller
import supervisor
from supervisor import SafeModeReason

if supervisor.runtime.safe_mode_reason == SafeModeReason.BROWNOUT:
    microcontroller.reset()
