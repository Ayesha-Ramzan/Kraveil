#!/usr/bin/env python
"""Frame strips of the v3 motion, so the speed can be judged without running it.

Writes into OUT_DIR (default web/scripts/evidence/):
  blink-strip.png   8 frames over one blink (0, 40, 80, 110, 150, 200, 260, 330 ms)
  shine-strip.png   6 frames over one forehead sweep
  face-1440.png     the face at the 1440x900 home, eyes open (a full-size reference)

Each frame is taken by PAUSING the real animation at a time (Web Animations
`currentTime`), so the strip shows exactly what the browser draws, not a mock-up.

    PYTHONPATH=. .venv/bin/python web/scripts/motion_frames.py [OUT_DIR]
"""
from __future__ import annotations

import importlib.util
import io
import pathlib
import sys

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("v3", str(ROOT / "web/scripts/check_v3_home.py"))
v3 = importlib.util.module_from_spec(spec)
sys.modules["v3"] = v3
spec.loader.exec_module(v3)

BLINK_AT = [0, 40, 80, 110, 150, 200, 260, 330]
SHINE_AT = [150, 450, 700, 900, 1150, 1450]

# Picture-fraction boxes (of the picture's own 1205x1306 pixels).
EYES = (380 / 1205, 330 / 1306, 840 / 1205, 500 / 1306)
MARK = (540 / 1205, 270 / 1306, 670 / 1205, 365 / 1306)


def shot(page, frac, scale=1.0) -> Image.Image:
    box = page.evaluate("() => { const r = document.querySelector('[data-picture]').getBoundingClientRect();"
                        " return {x: r.left, y: r.top, w: r.width, h: r.height}; }")
    clip = {"x": box["x"] + frac[0] * box["w"], "y": box["y"] + frac[1] * box["h"],
            "width": (frac[2] - frac[0]) * box["w"], "height": (frac[3] - frac[1]) * box["h"]}
    im = Image.open(io.BytesIO(page.screenshot(clip=clip))).convert("RGB")
    return im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)


def strip(frames: list[Image.Image], labels: list[str], cols: int) -> Image.Image:
    w, h = frames[0].size
    rows = -(-len(frames) // cols)
    out = Image.new("RGB", (cols * w, rows * (h + 16)), "white")
    d = ImageDraw.Draw(out)
    for i, (f, lab) in enumerate(zip(frames, labels)):
        x, y = (i % cols) * w, (i // cols) * (h + 16)
        out.paste(f, (x, y + 16))
        d.text((x + 4, y + 2), lab, fill=(180, 0, 0))
    return out


def main() -> int:
    out_dir = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "web/scripts/evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    port = v3.start_server()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=v3.CHROME, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        page = ctx.new_page()
        v3.install(page, [], {})
        v3.goto(page, port)
        page.wait_for_timeout(500)

        # Blink: drive one real blink and pause it at each time.
        frames = []
        for t in BLINK_AT:
            page.evaluate(
                """(t) => { const el = document.querySelector('[data-blink]');
                  el.getAnimations().forEach((a) => a.cancel());
                  const a = el.animate([
                    {opacity: 0, offset: 0, easing: 'cubic-bezier(0.4,0,1,1)'},
                    {opacity: 1, offset: 110/330}, {opacity: 1, offset: 150/330, easing: 'cubic-bezier(0,0,0.3,1)'},
                    {opacity: 0, offset: 1}], {duration: 330, fill: 'both'});
                  a.pause(); a.currentTime = t; }""", t)
            page.wait_for_timeout(60)
            frames.append(shot(page, EYES, 0.5))
        strip(frames, [f"{t} ms" for t in BLINK_AT], 4).save(out_dir / "blink-strip.png")

        # Shine: drive one sweep (same keyframes as lib/shine.ts) and pause it.
        frames = []
        for t in SHINE_AT:
            page.evaluate("""(t) => { const q = (s) => document.querySelector(s);
              const run = (el, k) => { el.getAnimations().forEach((a) => a.cancel());
                const a = el.animate(k, {duration: 1600, easing: 'ease-in-out', fill: 'both'});
                a.pause(); a.currentTime = t; };
              run(q('.shine-band'), [{transform: 'translateX(-100%)', opacity: 0, offset: 0},
                {opacity: 1, offset: 0.18}, {opacity: 1, offset: 0.82},
                {transform: 'translateX(260%)', opacity: 0, offset: 1}]);
              run(q('.shine-glow'), [{opacity: 0}, {opacity: 0.6, offset: 0.45}, {opacity: 0}]); }""", t)
            page.wait_for_timeout(60)
            frames.append(shot(page, MARK, 3.0))
        strip(frames, [f"{t} ms" for t in SHINE_AT], 3).save(out_dir / "shine-strip.png")

        page.evaluate("() => ['.shine-band', '.shine-glow'].forEach((s) => "
                      "document.querySelector(s).getAnimations().forEach((a) => a.cancel()))")
        shot(page, (0.2, 0.15, 0.8, 0.55), 0.6).save(out_dir / "face-1440.png")
        browser.close()
    for f in sorted(out_dir.glob("*.png")):
        print(f, f.stat().st_size // 1024, "KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
