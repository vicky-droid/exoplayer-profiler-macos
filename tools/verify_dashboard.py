"""Verify a dashboard page in headless Chromium and save a screenshot.

Usage: python3 tools/verify_dashboard.py <url> <out.png> [--expr "<js>"]
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request

CHROME = os.path.expanduser(
    "~/Library/Caches/ms-playwright/chromium-1224/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)
PORT = 9333


def start_chrome():
    proc = subprocess.Popen(
        [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            "--user-data-dir=/tmp/chrome-cdp-profile",
            f"--remote-debugging-port={PORT}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1).read()
            return proc
        except Exception:
            time.sleep(0.25)
    proc.kill()
    raise RuntimeError("Chromium did not expose the debugging port")


def cdp(ws, method, params=None, _id=[0]):
    _id[0] += 1
    mid = _id[0]
    ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == mid:
            if "error" in msg:
                raise RuntimeError(f"{method}: {msg['error']}")
            return msg.get("result", {})


def main():
    url = sys.argv[1]
    out_png = sys.argv[2] if len(sys.argv) > 2 else "/tmp/dashboard.png"
    expr = None
    if "--expr" in sys.argv:
        expr = sys.argv[sys.argv.index("--expr") + 1]

    proc = start_chrome()
    try:
        import websockets.sync.client as wsc

        target = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(
                    f"http://127.0.0.1:{PORT}/json/new?{urllib.parse.quote(url, safe='')}",
                    method="PUT",
                ),
                timeout=5,
            ).read()
        )
        with wsc.connect(target["webSocketDebuggerUrl"], max_size=64 * 1024 * 1024) as ws:
            cdp(ws, "Page.enable")
            cdp(ws, "Runtime.enable")
            cdp(ws, "Emulation.setDeviceMetricsOverride",
                {"width": 1600, "height": 1200, "deviceScaleFactor": 1, "mobile": False})
            cdp(ws, "Page.navigate", {"url": url})
            time.sleep(6)
            result = cdp(ws, "Runtime.evaluate", {
                "expression": expr or "document.title",
                "returnByValue": True,
                "awaitPromise": True,
            })
            print(json.dumps(result.get("result", {}).get("value"), indent=2)[:8000])
            shot = cdp(ws, "Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True})
            with open(out_png, "wb") as fh:
                fh.write(base64.b64decode(shot["data"]))
            print(f"screenshot: {out_png}")
    finally:
        proc.kill()


if __name__ == "__main__":
    import urllib.parse
    main()
