"""Export the v3 portrait pictures for the web app (kb/design/v3/bot-clean-*.png).

The owner's clean pictures have a background of 253-255 (not exactly white), so
placed on the white page they would show as a faint box. Pixels that are nearly
white are lifted smoothly to exactly 255 so the picture melts into a #ffffff
card; everything darker is untouched. The pictures are NOT pixel-aligned (the
closed head sits left of the open one): they are exported unchanged in size and
position, and the blink patch is aligned at use (part 2 of the v3 UI).

Run from the repo root:  .venv/bin/python web/scripts/make_bot_assets.py
Needs PIL + numpy (both are in the venv).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "kb" / "design" / "v3"
OUT = ROOT / "web" / "public" / "kraveil"

# Smooth lift: min channel <= LO untouched, >= HI exactly white.
LO, HI = 240, 252


def flatten_white(arr: np.ndarray) -> np.ndarray:
    a = arr.astype(np.float32)
    t = np.clip((a.min(axis=2) - LO) / (HI - LO), 0, 1)
    t = (t * t * (3 - 2 * t))[..., None]
    return a + (255.0 - a) * t


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for src, name in (("bot-clean-eyes-open.png", "bot-open"), ("bot-clean-eyes-closed.png", "bot-closed")):
        arr = np.asarray(Image.open(SRC / src).convert("RGB"))
        img = Image.fromarray(np.clip(flatten_white(arr), 0, 255).round().astype("uint8"))
        dest = OUT / f"{name}.webp"
        img.save(dest, quality=82, method=6)
        print(name, img.size, dest.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
