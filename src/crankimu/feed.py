"""Share live crank data with other programs on this computer (standard library only).

While CrankLink (or `crankimu ble --serve`) is connected, every reading goes out as:

* WebSocket  ws://localhost:8765/ws        JSON text messages (browsers, Unity, Node)
* HTTP       http://localhost:8765/latest  the newest reading as JSON
             http://localhost:8765/stream  Server-Sent Events (browser EventSource)
             http://localhost:8765/        a live page with examples
* UDP        127.0.0.1:8766                one JSON datagram per reading (Python, Unity)
* OSC        127.0.0.1:9000                /crank/rpm f, /crank/revs i, /crank/phase f,
                                           /crank/backward i (TouchDesigner, Max, Processing)

A reading looks like:
    {"rpm": 72.4, "cadence": 72.4, "revs": 118, "phase": 215.0, "backward": false,
     "time": 1766150000.12, "device": "CrankIMU"}
Only this computer can connect (everything listens on 127.0.0.1).
"""
import base64
import hashlib
import json
import logging
import socket
import socketserver
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler

log = logging.getLogger("crank.feed")
HOST = "127.0.0.1"
DEFAULTS = {"http": 8765, "udp": 8766, "osc": 9000}
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def reading_dict(rpm, revs, phase, t=None, device=None):
    return {"rpm": round(rpm, 1), "cadence": round(abs(rpm), 1), "revs": int(revs),
            "phase": None if phase is None else round(phase, 1), "backward": rpm < 0,
            "time": round(time.time() if t is None else t, 3), "device": device}


def _osc_string(s):
    b = s.encode() + b"\0"
    return b + b"\0" * (-len(b) % 4)


def osc_message(address, *args):
    """Encode one OSC message (float and int arguments)."""
    tags = "," + "".join("i" if isinstance(a, (bool, int)) else "f" for a in args)
    data = b"".join(struct.pack(">i", int(a)) if isinstance(a, (bool, int)) else struct.pack(">f", float(a))
                    for a in args)
    return _osc_string(address) + _osc_string(tags) + data


def ws_frame(text):
    payload = text.encode()
    n = len(payload)
    if n < 126:
        head = struct.pack(">BB", 0x81, n)
    elif n < 65536:
        head = struct.pack(">BBH", 0x81, 126, n)
    else:
        head = struct.pack(">BBQ", 0x81, 127, n)
    return head + payload


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>CrankLink feed</title>
<style>body{font:13px -apple-system,system-ui,sans-serif;margin:32px;color:#1d1d1f;max-width:760px}
h1{font-size:22px}.big{font-size:44px;font-weight:600;font-variant-numeric:tabular-nums}
.k{color:#6e6e73}pre{background:#f5f5f7;padding:10px 12px;border-radius:8px;overflow:auto}
code{font-family:ui-monospace,Menlo,monospace;font-size:12px}</style></head><body>
<h1>CrankLink live feed</h1>
<div class="big"><span id="rpm">–</span> <span class="k" style="font-size:20px">RPM</span>
 &nbsp; <span id="revs">–</span> <span class="k" style="font-size:20px">revs</span>
 &nbsp; <span id="phase">–</span><span class="k" style="font-size:20px">°</span></div>
<p class="k" id="st">Connecting…</p>
<h2>Read it from your program</h2>
<p><b>Browser / JavaScript</b> (WebSocket)</p>
<pre><code>const ws = new WebSocket("ws://localhost:%(http)d/ws");
ws.onmessage = e =&gt; { const r = JSON.parse(e.data); console.log(r.rpm, r.revs, r.phase); };</code></pre>
<p><b>Python</b> (UDP, no packages needed)</p>
<pre><code>import socket, json
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", %(udp)d))
while True:
    r = json.loads(s.recv(1024)); print(r["rpm"], r["revs"], r["phase"])</code></pre>
<p><b>Unity (C#)</b> (UDP)</p>
<pre><code>var udp = new System.Net.Sockets.UdpClient(%(udp)d);   // in a background thread:
var ep = new System.Net.IPEndPoint(System.Net.IPAddress.Any, 0);
string json = System.Text.Encoding.UTF8.GetString(udp.Receive(ref ep));
var r = JsonUtility.FromJson&lt;CrankReading&gt;(json);   // class with rpm, revs, phase fields</code></pre>
<p><b>Anything</b> (HTTP): <code>curl http://localhost:%(http)d/latest</code></p>
<p><b>OSC</b> to port %(osc)d: <code>/crank/rpm</code> (float), <code>/crank/revs</code> (int),
<code>/crank/phase</code> (float), <code>/crank/backward</code> (int)</p>
<script>
const st=document.getElementById("st");
function go(){const ws=new WebSocket("ws://"+location.host+"/ws");
ws.onopen=()=>st.textContent="Live";
ws.onmessage=e=>{const r=JSON.parse(e.data);
 document.getElementById("rpm").textContent=r.cadence.toFixed(0)+(r.backward?" ↺":"");
 document.getElementById("revs").textContent=r.revs;
 document.getElementById("phase").textContent=r.phase==null?"–":r.phase.toFixed(0);};
ws.onclose=()=>{st.textContent="CrankLink isn't sharing right now. Retrying…";setTimeout(go,2000);};}
go();
</script></body></html>"""


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class Feed:
    """Start it, then call publish() for every reading. Thread-safe."""

    def __init__(self, http_port=DEFAULTS["http"], udp_port=DEFAULTS["udp"], osc_port=DEFAULTS["osc"],
                 udp=True, osc=True):
        self.ports = {"http": http_port, "udp": udp_port, "osc": osc_port}
        self.use_udp, self.use_osc = udp, osc
        self.latest = None
        self.clients = set()  # (kind, wfile) for WebSocket and SSE
        self.lock = threading.Lock()
        self.server = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = 0

    # ---------- lifecycle ----------
    def start(self):
        feed = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                log.debug("http %s", fmt % args)

            def _send(self, code, body, ctype):
                data = body.encode() if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                    return self._websocket()
                if path == "/latest":
                    return self._send(200, json.dumps(feed.latest), "application/json")
                if path == "/stream":
                    return self._sse()
                if path in ("/", "/index.html"):
                    return self._send(200, PAGE % feed.ports, "text/html; charset=utf-8")
                self._send(404, "Not found. Try /, /latest, /stream or /ws\n", "text/plain")

            def _hold(self, kind):
                entry = (kind, self.wfile)
                with feed.lock:
                    feed.clients.add(entry)
                log.info("%s client connected (%d now)", kind, len(feed.clients))
                try:
                    if kind == "ws":
                        while True:  # read until the client closes; ignore what it sends
                            head = self.rfile.read(2)
                            if len(head) < 2 or head[0] & 0x0F == 0x8:
                                break
                            n = head[1] & 0x7F
                            if n == 126:
                                n = struct.unpack(">H", self.rfile.read(2))[0]
                            elif n == 127:
                                n = struct.unpack(">Q", self.rfile.read(8))[0]
                            self.rfile.read((4 if head[1] & 0x80 else 0) + n)
                    else:
                        while feed.server is not None:
                            time.sleep(1)
                            with feed.lock:
                                if entry not in feed.clients:
                                    break
                except OSError:
                    pass
                finally:
                    with feed.lock:
                        feed.clients.discard(entry)
                    log.info("%s client left (%d now)", kind, len(feed.clients))
                    self.close_connection = True

            def _websocket(self):
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()
                self.wfile.flush()
                if feed.latest:
                    self.wfile.write(ws_frame(json.dumps(feed.latest)))
                self._hold("ws")

            def _sse(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.flush()
                self._hold("sse")

        self.server = _Server((HOST, self.ports["http"]), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="Feed").start()
        log.info("sharing on http://%s:%d (UDP %s, OSC %s)", HOST, self.ports["http"],
                 self.ports["udp"] if self.use_udp else "off", self.ports["osc"] if self.use_osc else "off")
        return self

    def stop(self):
        srv, self.server = self.server, None
        if srv:
            with self.lock:
                for kind, w in list(self.clients):
                    try:
                        if kind == "ws":
                            w.write(b"\x88\x00")  # close frame
                    except OSError:
                        pass
                self.clients.clear()
            srv.shutdown()
            srv.server_close()
            log.info("sharing stopped")

    @property
    def client_count(self):
        with self.lock:
            return len(self.clients)

    # ---------- data ----------
    def publish(self, reading):
        """reading: a dict from reading_dict()."""
        self.latest = reading
        text = json.dumps(reading)
        if self.use_udp:
            try:
                self.sock.sendto(text.encode(), (HOST, self.ports["udp"]))
            except OSError:
                pass
        if self.use_osc:
            try:
                for msg in (osc_message("/crank/rpm", reading["rpm"]),
                            osc_message("/crank/cadence", reading["cadence"]),
                            osc_message("/crank/revs", reading["revs"]),
                            osc_message("/crank/phase", reading["phase"] if reading["phase"] is not None else 0.0),
                            osc_message("/crank/backward", int(reading["backward"]))):
                    self.sock.sendto(msg, (HOST, self.ports["osc"]))
            except OSError:
                pass
        dead = []
        with self.lock:
            clients = list(self.clients)
        for kind, w in clients:
            try:
                w.write(ws_frame(text) if kind == "ws" else f"data: {text}\n\n".encode())
                w.flush()
            except OSError:
                dead.append((kind, w))
        if dead:
            with self.lock:
                for d in dead:
                    self.clients.discard(d)
        self.sent += 1
