# Reading the crank data from other programs

While **CrankLink** is open and connected to the board, it shares every reading with programs on this Mac. Your program never talks to the board or to this repo's code: it just listens on one of the addresses below. Only this Mac can connect (everything listens on `127.0.0.1`).

Turn sharing on or off, or change the ports, in **Settings ▸ Sharing**. **Device ▸ Open Feed Page** opens <http://localhost:8765>, which shows the live numbers and these examples.

## What a reading looks like

About 10 readings a second, as JSON:

```json
{"rpm": 72.4, "cadence": 72.4, "revs": 118, "phase": 215.0, "backward": false,
 "time": 1766150000.123, "device": "CrankIMU"}
```

| Field | Meaning |
|---|---|
| `rpm` | Cadence in turns per minute. Negative when pedalling backward (once the board is calibrated). |
| `cadence` | `abs(rpm)`: speed without the direction. |
| `revs` | Full forward turns since the board started. |
| `phase` | Crank angle in degrees, 0–360, 0 = arm straight up, increasing forward. `null` from old firmware. |
| `backward` | `true` while pedalling backward. |
| `time` | When CrankLink received it (Unix seconds). |
| `device` | Board name (`CrankIMU`, or `Simulated` for the demo signal). |

## The four ways in

| How | Address | Best for |
|---|---|---|
| WebSocket | `ws://localhost:8765/ws` | browser pages, Unity, Node, Godot |
| HTTP | `http://localhost:8765/latest` (newest reading), `/stream` (Server-Sent Events) | quick checks, polling, `curl` |
| UDP | JSON datagrams sent to `127.0.0.1:8766` | Python, Unity, Processing: simplest to code |
| OSC | `127.0.0.1:9000` | TouchDesigner, Max, Pure Data, VCV Rack |

OSC addresses: `/crank/rpm` (float), `/crank/cadence` (float), `/crank/revs` (int), `/crank/phase` (float), `/crank/backward` (int 0/1).

## Examples

### Browser / JavaScript

```html
<div id="rpm">–</div>
<script>
const ws = new WebSocket("ws://localhost:8765/ws");
ws.onmessage = e => {
  const r = JSON.parse(e.data);
  document.getElementById("rpm").textContent = r.cadence.toFixed(0) + " RPM";
};
</script>
```

### Python (UDP, no packages)

```python
import json, socket

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", 8766))
while True:
    r = json.loads(s.recv(1024))
    print(r["rpm"], r["revs"], r["phase"])
```

Only one program can bind a UDP port. If several programs need the data at once, use the WebSocket or HTTP instead: any number can connect.

### Python (HTTP, poll the newest value)

```python
import json, urllib.request
r = json.load(urllib.request.urlopen("http://localhost:8765/latest"))
print(r and r["cadence"])     # None until a board is connected
```

### Unity (C#, UDP)

```csharp
using System.Net; using System.Net.Sockets; using System.Text; using System.Threading;
using UnityEngine;

[System.Serializable] public class CrankReading { public float rpm, cadence, phase; public int revs; public bool backward; }

public class CrankInput : MonoBehaviour {
    public CrankReading latest = new CrankReading();
    UdpClient udp; Thread thread;

    void Start() {
        udp = new UdpClient(new IPEndPoint(IPAddress.Loopback, 8766));
        thread = new Thread(() => {
            var ep = new IPEndPoint(IPAddress.Any, 0);
            try { while (true) latest = JsonUtility.FromJson<CrankReading>(Encoding.UTF8.GetString(udp.Receive(ref ep))); }
            catch (SocketException) { }   // closed in OnDestroy
        }) { IsBackground = true };
        thread.Start();
    }
    void OnDestroy() { udp?.Close(); }
    // Use it, e.g. move forward with cadence:
    void Update() { transform.Translate(0, 0, latest.cadence * 0.01f * Time.deltaTime); }
}
```

### Command line

```bash
curl http://localhost:8765/latest
curl -N http://localhost:8765/stream      # live, one "data: {...}" line per reading
```

## Without CrankLink

The `crankimu` Python library reads the board directly (see the README), and can do anything above in your own code. The feed is also a small class you can reuse: `crankimu.feed.Feed().start()`, then `feed.publish(reading_dict(rpm, revs, phase))`.

## Troubleshooting

- **Nothing arrives:** CrankLink must be connected to the board (or the demo signal), and Settings ▸ Sharing must be on. The inspector's **Sharing** row says `On · N listening`.
- **"Port 8765 is in use":** another program has that port. Pick another in Settings ▸ Sharing.
- **MyWhoosh is open:** the board takes one Bluetooth connection at a time, so CrankLink can't connect while a training app holds the board.
