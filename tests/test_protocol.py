import time

import crankimu
from crankimu.protocol import is_message, parse_line


def test_data_line():
    r = parse_line("72.4,118,215.0\r\n", t=1.0)
    assert (r.rpm, r.revs, r.phase, r.time) == (72.4, 118, 215.0, 1.0)
    assert not r.backward and r.cadence == 72.4


def test_backward_and_old_firmware():
    r = parse_line("-45.0,12")
    assert r.backward and r.cadence == 45.0 and r.phase is None


def test_messages_and_noise():
    for line in ("status: sleeping, turn the crank to wake", "cal: still ok", "", "hello", "\x1b]0;title\x1b\\"):
        assert parse_line(line) is None
    assert is_message("cal: spin 360") and is_message("\x1b[0mstatus: awake")


def test_demo_sensor_and_calibration():
    msgs = []
    with crankimu.connect("demo", on_message=msgs.append) as s:
        first = s.read(timeout=2)
        assert isinstance(first, crankimu.Reading)
        s.calibrate("?")
        deadline = time.time() + 3
        while not msgs and time.time() < deadline:
            s.read(timeout=0.2)
    assert msgs and msgs[0].startswith("cal:")


def test_firmware_is_packaged():
    from crankimu.install import FIRMWARE_DIR, FIRMWARE_FILES
    import os
    for f in FIRMWARE_FILES:
        assert os.path.getsize(os.path.join(FIRMWARE_DIR, f)) > 100
