"""Open a URL in headless Chrome, print its console messages and exceptions for N seconds, screenshot it.

Stdlib only (a minimal Chrome DevTools Protocol client). Used to check the poster web map:

    uv run valleespyr poster serve neste &
    python tools/cdp.py "http://127.0.0.1:8642/#13/0.2336/0.2964" 20 /tmp/shot.png

    python tools/cdp.py URL [seconds] [screenshot.png] [js-to-eval-at-end]
"""
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

url = sys.argv[1]
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 15
shot = sys.argv[3] if len(sys.argv) > 3 else None
js = sys.argv[4] if len(sys.argv) > 4 else None
port = 9333
prof = tempfile.mkdtemp()
chrome = subprocess.Popen(["google-chrome", "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                           f"--remote-debugging-port={port}", f"--user-data-dir={prof}", "--window-size=1400,1000",
                           "--hide-scrollbars", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(50):
        try:
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list"))
            break
        except OSError:
            time.sleep(0.2)
    ws_url = next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"]
    host, path = ws_url[5:].split("/", 1)
    s = socket.create_connection(host.split(":")[0:1] and (host.split(":")[0], int(host.split(":")[1])))
    key = base64.b64encode(os.urandom(16)).decode()
    s.send(f"GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    buf = buf.split(b"\r\n\r\n", 1)[1]

    def send(obj):
        data = json.dumps(obj).encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + n.to_bytes(2, "big")
        else:
            hdr += bytes([0x80 | 127]) + n.to_bytes(8, "big")
        mask = os.urandom(4)
        s.send(bytes(hdr) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv_exact(n):
        global buf
        while len(buf) < n:
            chunk = s.recv(1 << 16)
            if not chunk:
                raise EOFError
            buf += chunk
        out, buf = buf[:n], buf[n:]
        return out

    def recv():
        msg = b""
        while True:
            b0, b1 = recv_exact(2)
            n = b1 & 0x7F
            if n == 126:
                n = int.from_bytes(recv_exact(2), "big")
            elif n == 127:
                n = int.from_bytes(recv_exact(8), "big")
            msg += recv_exact(n)
            if b0 & 0x80:
                return json.loads(msg)

    i = [0]

    def call(method, params=None):
        i[0] += 1
        send({"id": i[0], "method": method, "params": params or {}})
        return i[0]

    for m in ("Runtime", "Log", "Page"):
        call(f"{m}.enable")
    call("Page.navigate", {"url": url})
    s.settimeout(0.5)
    t_end = time.time() + secs
    want = {}
    while time.time() < t_end:
        try:
            m = recv()
        except TimeoutError:
            continue
        meth = m.get("method")
        if meth == "Runtime.consoleAPICalled":
            p = m["params"]
            args = " ".join(str(a.get("value", a.get("description", ""))) for a in p["args"])
            print("console." + p["type"], args[:600])
        elif meth == "Runtime.exceptionThrown":
            d = m["params"]["exceptionDetails"]
            print("EXCEPTION", d.get("text"), (d.get("exception") or {}).get("description", "")[:600])
        elif meth == "Log.entryAdded":
            e = m["params"]["entry"]
            print("log." + e["level"], e.get("text", "")[:400], e.get("url", ""))
    s.settimeout(30)
    if js:
        rid = call("Runtime.evaluate", {"expression": js, "returnByValue": True, "awaitPromise": True})
        while True:
            m = recv()
            if m.get("id") == rid:
                print("EVAL", json.dumps(m.get("result", {}).get("result", {}).get("value"))[:3000])
                break
    if shot:
        rid = call("Page.captureScreenshot", {"format": "png"})
        while True:
            m = recv()
            if m.get("id") == rid:
                open(shot, "wb").write(base64.b64decode(m["result"]["data"]))
                print("screenshot", shot)
                break
finally:
    chrome.terminate()
