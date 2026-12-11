#!/usr/bin/env python3
"""The README's screenshots, taken from the demo (scripts/demo.py) in Chrome as an iPhone would show them.

Usage: python scripts/screenshots.py [--out docs]

Writes screenshots-light.png and screenshots-dark.png: the session list, a conversation that waits for
your permission, and a Markdown document in the viewer. Chrome (or Chromium) runs headless through its
DevTools protocol, emulating an iPhone's screen (390 x 844 points, 3 pixels a point) with reduced
motion, and with notifications shown as already on, as on a phone that is set up. Needs Pillow besides
the app's requirements (aiohttp, which talks to Chrome, comes with them).
"""

import argparse
import asyncio
import base64
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import aiohttp
from PIL import Image, ImageDraw, ImageFilter

from demo import WEBSHOP, Demo

POINTS, SCALE = (390, 844), 3  # an iPhone's screen in points, and pixels per point
SHOT_WIDTH = 600               # each screen in the composed picture, in pixels
GAP, MARGIN, RADIUS = 56, 48, 40  # in the composed picture; RADIUS in points, like an iPhone's corners
THEMES = {"light": {"border": (0, 0, 0, 40), "shadow": 70}, "dark": {"border": (255, 255, 255, 46), "shadow": 0}}
# Runs before the app in each page: notifications are on, as on a phone that is set up. The subscription
# has no keys, so the demo server turns it down and no push is ever sent.
NOTIFICATIONS_ON = """
Object.defineProperty(Notification, 'permission', { get: () => 'granted' });
PushManager.prototype.getSubscription = async function () { return { toJSON: () => ({}) }; };
"""


def browser():
    for app in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if os.access(app, os.X_OK):
            return app
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("Google Chrome or Chromium is needed for the screenshots.")


class DevTools:
    """Just enough of Chrome's DevTools protocol: send a command, wait for its answer or an event."""

    def __init__(self, ws):
        self.ws, self.n, self.events = ws, 0, []

    async def _next(self, timeout=30):
        msg = await self.ws.receive_json(timeout=timeout)
        if "method" in msg:
            self.events.append(msg["method"])
        return msg

    async def call(self, method, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        while True:
            msg = await self._next()
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def until(self, event, timeout=30):
        end = time.time() + timeout
        while event not in self.events:
            await self._next(max(0.1, end - time.time()))
        self.events.clear()


async def capture(chrome, shots, profile):
    """shots: [(url, theme, png path)], taken one after another in one headless Chrome."""
    proc = subprocess.Popen([chrome, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars",
                             "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port_file = Path(profile) / "DevToolsActivePort"
        for _ in range(200):
            if port_file.exists() and len(port_file.read_text().split()) >= 2:
                break
            time.sleep(0.1)
        port = int(port_file.read_text().split()[0])
        async with aiohttp.ClientSession() as http:
            async with http.get(f"http://127.0.0.1:{port}/json/list") as r:
                page = next(t for t in await r.json() if t["type"] == "page")
            async with http.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                tab = DevTools(ws)
                await tab.call("Page.enable")
                await tab.call("Emulation.setDeviceMetricsOverride", width=POINTS[0], height=POINTS[1],
                               deviceScaleFactor=SCALE, mobile=True)
                await tab.call("Page.addScriptToEvaluateOnNewDocument", source=NOTIFICATIONS_ON)
                for url, theme, out in shots:
                    await tab.call("Emulation.setEmulatedMedia", features=[
                        {"name": "prefers-color-scheme", "value": theme}, {"name": "prefers-reduced-motion", "value": "reduce"}])
                    await tab.call("Page.navigate", url=url)
                    await tab.until("Page.loadEventFired")
                    await asyncio.sleep(3)  # the app fetches what it shows, then draws it
                    shot = await tab.call("Page.captureScreenshot", format="png")
                    Path(out).write_bytes(base64.b64decode(shot["data"]))
    finally:
        proc.terminate()
        proc.wait(10)


def screen(path, theme):
    """One screenshot as an iPhone screen: rounded corners and a hairline edge, scaled for the README."""
    img = Image.open(path).convert("RGBA")
    radius, box = RADIUS * SCALE, [0, 0, img.width - 1, img.height - 1]
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    img.putalpha(mask)
    edge = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(edge).rounded_rectangle(box, radius=radius, outline=THEMES[theme]["border"], width=SCALE * 2)
    img = Image.alpha_composite(img, edge)
    return img.resize((SHOT_WIDTH, round(img.height * SHOT_WIDTH / img.width)), Image.LANCZOS)


def compose(screens, theme, out):
    """The screens side by side on a transparent background (with a soft shadow in light mode)."""
    w, h = screens[0].size
    canvas = Image.new("RGBA", (2 * MARGIN + len(screens) * w + (len(screens) - 1) * GAP, 2 * MARGIN + h), (0, 0, 0, 0))
    if THEMES[theme]["shadow"]:
        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        for i, s in enumerate(screens):
            blob = Image.new("RGBA", s.size, (0, 0, 0, 255))
            blob.putalpha(s.getchannel("A").point(lambda a: a * THEMES[theme]["shadow"] // 255))
            shadow.alpha_composite(blob, (MARGIN + i * (w + GAP), MARGIN + 12))
        canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(22)))
    for i, s in enumerate(screens):
        canvas.alpha_composite(s, (MARGIN + i * (w + GAP), MARGIN))
    canvas.save(out, optimize=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "docs"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    doc = quote("~/code/webshop/docs/checkout-rounding.md", safe="")
    views = {"list": "", "conversation": f"#/s/{WEBSHOP}", "document": f"#/s/{WEBSHOP}/f/{doc}"}
    with Demo(0, quiet=True) as demo, tempfile.TemporaryDirectory() as tmp:
        time.sleep(4)  # one more round of the server's loop: what Claude says in the working session
        # every shot loads the page afresh (?shot=), rather than only changing the part after #
        shots = [(f"{demo.url}/?theme={theme}&shot={name}{route}", theme, Path(tmp) / f"{name}-{theme}.png")
                 for theme in THEMES for name, route in views.items()]
        asyncio.run(capture(browser(), shots, Path(tmp) / "profile"))
        for theme in THEMES:
            compose([screen(png, theme) for _, t, png in shots if t == theme], theme, out / f"screenshots-{theme}.png")
            print("wrote", out / f"screenshots-{theme}.png")


if __name__ == "__main__":
    main()
