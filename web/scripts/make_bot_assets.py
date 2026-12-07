"""Export the v3 portrait pictures for the web app (kb/design/v3/bot-clean-*.png).

Two things are done to the owner's clean pictures:

1. Their background is 253-255, not exactly white, so near-white pixels are
   lifted smoothly to exactly 255.
2. The background is made TRANSPARENT: the rings, arcs and agent connectors are
   live SVG layers drawn behind the character, so a white rectangle around her
   would hide them. Transparency is found by flood-filling the exact-white
   region that touches the picture's border; white armour or highlights inside
   the silhouette are enclosed by outlines and stay opaque. The edge is feathered
   by one pixel so there is no white halo on the rings.

The pictures are NOT pixel-aligned (the closed head sits left of the open one):
they are exported unchanged in size and position, and the blink patch is aligned
where it is used (part 2 of the v3 UI).

Run from the repo root:  .venv/bin/python web/scripts/make_bot_assets.py
Needs PIL + numpy (both are in the venv). `--debug DIR` also writes the pictures
over a red/dark backdrop, to look for leaks or halos.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "kb" / "design" / "v3"
OUT = ROOT / "web" / "public" / "kraveil"

# Smooth lift: min channel <= LO untouched, >= HI exactly white.
LO, HI = 240, 252


def flatten_white(arr: np.ndarray) -> np.ndarray:
    a = arr.astype(np.float32)
    t = np.clip((a.min(axis=2) - LO) / (HI - LO), 0, 1)
    t = (t * t * (3 - 2 * t))[..., None]
    return np.clip(np.round(a + (255.0 - a) * t), 0, 255).astype(np.uint8)


def border_connected(mask: np.ndarray) -> np.ndarray:
    """Pixels of `mask` 4-connected to the picture border (iterative flood)."""
    seeds = np.zeros_like(mask)
    seeds[0, :] = seeds[-1, :] = True
    seeds[:, 0] = seeds[:, -1] = True
    reach = seeds & mask
    while True:
        grown = reach.copy()
        # Several steps per pass: the fill is a long thin path in places.
        for _ in range(24):
            p = np.pad(grown, 1)
            grown = (p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]) & mask
        if (grown == reach).all():
            return reach
        reach = grown


def with_alpha(rgb: np.ndarray) -> Image.Image:
    white = rgb.min(axis=2) == 255
    bg = border_connected(white)
    soft = Image.fromarray((bg * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))
    alpha = 255 - np.asarray(soft)
    rgba = np.dstack([rgb, alpha])
    return Image.fromarray(rgba, "RGBA")


def main() -> None:
    debug = Path(sys.argv[sys.argv.index("--debug") + 1]) if "--debug" in sys.argv else None
    OUT.mkdir(parents=True, exist_ok=True)
    for src, name in (("bot-clean-eyes-open.png", "bot-open"), ("bot-clean-eyes-closed.png", "bot-closed")):
        rgb = flatten_white(np.asarray(Image.open(SRC / src).convert("RGB")))
        img = with_alpha(rgb)
        dest = OUT / f"{name}.webp"
        img.save(dest, quality=82, alpha_quality=90, method=6)
        print(name, img.size, dest.stat().st_size // 1024, "KB",
              "transparent %.0f%%" % (100 * (np.asarray(img)[..., 3] == 0).mean()))
        if debug:
            debug.mkdir(parents=True, exist_ok=True)
            back = Image.new("RGBA", img.size, (200, 20, 30, 255))
            back.alpha_composite(img)
            back.convert("RGB").save(debug / f"{name}-on-red.png")


if __name__ == "__main__":
    main()
