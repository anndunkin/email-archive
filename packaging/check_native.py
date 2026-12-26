"""CI only: attach to the running native window through the WebView2 debugging port and confirm that the
file-picker functions reached the page and the Browse buttons are visible."""
import json, sys, time, urllib.request
import websocket  # websocket-client

port = int(sys.argv[1]) if len(sys.argv) > 1 else 9222
deadline = time.time() + 60
target = None
while time.time() < deadline and not target:
    try:
        pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3))
        target = next((p for p in pages if p.get("type") == "page" and "127.0.0.1:8765" in p.get("url", "")), None)
    except Exception:
        pass
    time.sleep(1)
if not target:
    try:
        print("pages seen:", urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3).read()[:500])
    except Exception as e:
        print("debugging port unreachable:", e)
    sys.exit("native page not found on the debugging port")
ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=20)


def ev(expr, n=[0]):
    n[0] += 1
    ws.send(json.dumps({"id": n[0], "method": "Runtime.evaluate",
                        "params": {"expression": expr, "returnByValue": True, "awaitPromise": True}}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == n[0]:
            return m["result"]["result"].get("value")


for _ in range(30):
    if ev("typeof window.pywebview !== 'undefined' && !!window.pywebview.api && typeof window.pywebview.api.pick_file === 'function'"):
        break
    time.sleep(1)
funcs = ev("Object.keys((window.pywebview||{}).api||{}).sort().join(',')")
shown = ev("document.querySelectorAll('button.native:not([hidden])').length")
print("exposed functions:", funcs, "| visible Browse buttons:", shown)
if funcs != "pick_file,pick_folder" or not shown:
    sys.exit("Browse is not wired up in the native window")

# Startup: ask for a location on fresh settings, connect without asking once one is set.
expect = sys.argv[2] if len(sys.argv) > 2 else "setup"
title = loc = ""
for _ in range(20):
    title = ev("(document.querySelector('dialog[open] h3')||{}).textContent||''")
    loc = ev("document.querySelector('#loc').textContent")
    if title or (loc or "").startswith("Home: "):
        break
    time.sleep(1)
print("startup:", expect, "| dialog:", title, "| location:", loc)
if (expect == "setup" and title != "Choose where the archive files go") or \
        (expect == "connected" and (title or not loc.startswith("Home: "))):
    sys.exit("The startup location check failed")
