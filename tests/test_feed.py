import base64
import json
import os
import socket
import struct
import time
import urllib.request

from crankimu.feed import Feed, osc_message, reading_dict


def free_port(kind=socket.SOCK_STREAM):
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_feed_everywhere():
    hp, up, op = free_port(), free_port(socket.SOCK_DGRAM), free_port(socket.SOCK_DGRAM)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", up))
    udp.settimeout(2)
    osc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    osc.bind(("127.0.0.1", op))
    osc.settimeout(2)
    feed = Feed(hp, up, op).start()
    try:
        ws = socket.create_connection(("127.0.0.1", hp), timeout=2)
        key = base64.b64encode(os.urandom(16)).decode()
        ws.sendall(f"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += ws.recv(1)
        assert b" 101 " in head
        deadline = time.time() + 2
        while feed.client_count < 1 and time.time() < deadline:
            time.sleep(0.02)

        r = reading_dict(-45.0, 12, 90.0, t=1.0, device="CrankIMU")
        feed.publish(r)

        frame = ws.recv(2)
        assert frame[0] == 0x81
        body = ws.recv(frame[1] & 0x7F)
        assert json.loads(body)["revs"] == 12 and json.loads(body)["backward"] is True
        assert json.loads(udp.recv(1024))["cadence"] == 45.0
        assert osc.recv(1024) == osc_message("/crank/rpm", -45.0)
        latest = json.load(urllib.request.urlopen(f"http://127.0.0.1:{hp}/latest", timeout=2))
        assert latest["phase"] == 90.0
        page = urllib.request.urlopen(f"http://127.0.0.1:{hp}/", timeout=2).read().decode()
        assert "CrankLink" in page and str(up) in page
        ws.close()
    finally:
        feed.stop()


def test_osc_encoding():
    m = osc_message("/crank/revs", 7)
    assert m == b"/crank/revs\0" + b",i\0\0" + struct.pack(">i", 7)
