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
only the open one ships whole. The closed one supplies the blink patch
(`bot-blink.webp` + `web/lib/blinkPatch.ts`), aligned per eye, see below.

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


# --- the blink patch ------------------------------------------------------
#
# The open picture is the only base. Each closed eye is cut from the closed
# picture with a feathered mask and moved by its OWN translation, because the two
# pictures are not one rigid shift apart: the closed head sits left and slightly
# smaller, so the left eye needs ~14 px and the right ~7 px (nose and mouth need
# ~10, the temples ~21 and ~7). Brow matching is useless here (strokes slide
# along themselves), so the offsets were chosen on the face: eye corners and the
# left/right symmetry of the closed lids about the nose bridge, then checked as
# composites at 100% and 300% (`--debug DIR` writes them). `t` is how far the
# closed content moves: patch(p) = closed(p - t).
EYES = (
    {"name": "left", "centre": (479, 420), "t": (14, -9)},
    {"name": "right", "centre": (727, 420), "t": (7, -9)},
)
HALF = (92, 56)   # half size of each eye's mask, picture pixels
FEATHER = 16      # soft edge, picture pixels: the seam is on plain skin


def soft_mask(shape: tuple[int, int], centre: tuple[int, int]) -> np.ndarray:
    """A superellipse falling smoothly from 1 to 0 over FEATHER pixels (no hard corner)."""
    h, w = shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = ((np.abs(xx - centre[0]) / HALF[0]) ** 4 + (np.abs(yy - centre[1]) / HALF[1]) ** 4) ** 0.25
    m = np.clip((1.0 - d) / (FEATHER / min(HALF)), 0, 1)
    return m * m * (3 - 2 * m)


def blink_patch(open_rgb: np.ndarray, closed_rgb: np.ndarray):
    """The closed eyes, aligned into the open picture's coordinates, as RGBA + their box."""
    h, w = open_rgb.shape[:2]
    rgb = np.zeros((h, w, 3), np.float32)
    alpha = np.zeros((h, w), np.float32)
    closed_img = Image.fromarray(closed_rgb)
    for eye in EYES:
        tx, ty = eye["t"]
        moved = np.asarray(
            closed_img.transform(closed_img.size, Image.AFFINE, (1, 0, -tx, 0, 1, -ty), resample=Image.BICUBIC)
        ).astype(np.float32)
        m = soft_mask((h, w), eye["centre"])
        rgb = np.where((m > alpha)[..., None], moved, rgb)
        alpha = np.maximum(alpha, m)
    ys, xs = np.nonzero(alpha > 0)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    rgba = np.dstack([np.clip(rgb, 0, 255), alpha * 255]).astype(np.uint8)[y0:y1, x0:x1]
    return Image.fromarray(rgba, "RGBA"), (x0, y0, x1 - x0, y1 - y0)


# --- the talking mouth ----------------------------------------------------
#
# A few openings of the SAME mouth, warped from the open picture: the lower lip
# and the skin under it slide down, most at the centre and nothing at the
# corners, fading out before the chin; the gap is filled dark. Shipped as one
# strip (frame 1 = barely open ... last = widest); the closed mouth is simply
# the base picture, so at rest nothing is drawn.
MOUTH_BOX = (532, 578, 140, 84)   # x, y, width, height in picture pixels
LIP_LINE = ((545, 600.8), (560, 599.6), (578, 598.2), (590, 599.2), (601, 601.2),
            (612, 599.2), (624, 598.2), (642, 599.6), (657, 600.8))
MOUTH_CX, MOUTH_HALF = 601.0, 55.0
OPENINGS = (2.5, 4.5, 7.0, 10.0)  # widest gap at the centre, picture pixels
SCALE = 4                         # supersampling, for smooth lip edges
INSIDE_TOP, INSIDE_LOW = (38, 8, 12), (96, 34, 42)


def smooth(t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0, 1)
    return t * t * (3 - 2 * t)


def mouth_frame(open_rgb: np.ndarray, gap: float) -> Image.Image:
    x0, y0, w, h = MOUTH_BOX
    big = np.asarray(
        Image.fromarray(open_rgb[y0:y0 + h, x0:x0 + w]).resize((w * SCALE, h * SCALE), Image.BICUBIC)
    ).astype(np.float32)
    yy, xx = np.mgrid[0:h * SCALE, 0:w * SCALE].astype(np.float32)
    px, py = x0 + xx / SCALE, y0 + yy / SCALE
    line = np.interp(px, [p[0] for p in LIP_LINE], [p[1] for p in LIP_LINE])
    open_here = gap * np.clip(1 - ((px - MOUTH_CX) / MOUTH_HALF) ** 2, 0, 1) ** 0.85
    below = py - line
    # 1 over the lower lip (about 27 px), then fading to 0 on the chin.
    carry = 1 - smooth((below - open_here - 26) / 26)
    src = np.where(below >= open_here, np.clip(yy - open_here * carry * SCALE, 0, h * SCALE - 1), yy)
    lo = np.floor(src).astype(int)
    hi = np.minimum(lo + 1, h * SCALE - 1)
    f = (src - lo)[..., None]
    cols = xx.astype(int)
    out = big[lo, cols] * (1 - f) + big[hi, cols] * f
    inside = (below >= 0) & (below < open_here)
    depth = smooth(below / np.maximum(open_here, 1e-3))[..., None]
    dark = np.array(INSIDE_TOP, np.float32) * (1 - depth) + np.array(INSIDE_LOW, np.float32) * depth
    out = np.where(inside[..., None], dark, out)
    rgb = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    # Feathered border: the warp is already zero there, this only hides resampling.
    ey, ex = np.mgrid[0:h, 0:w].astype(np.float32)
    edge = np.minimum(np.minimum(ex, w - 1 - ex), np.minimum(ey, h - 1 - ey))
    rgb.putalpha(Image.fromarray((smooth(edge / 6) * 255).astype(np.uint8)))
    return rgb


def mouth_strip(open_rgb: np.ndarray) -> Image.Image:
    w, h = MOUTH_BOX[2], MOUTH_BOX[3]
    strip = Image.new("RGBA", (w * len(OPENINGS), h))
    for i, gap in enumerate(OPENINGS):
        strip.paste(mouth_frame(open_rgb, gap), (i * w, 0))
    return strip


def main() -> None:
    debug = Path(sys.argv[sys.argv.index("--debug") + 1]) if "--debug" in sys.argv else None
    OUT.mkdir(parents=True, exist_ok=True)
    open_rgb = flatten_white(np.asarray(Image.open(SRC / "bot-clean-eyes-open.png").convert("RGB")))
    closed_rgb = flatten_white(np.asarray(Image.open(SRC / "bot-clean-eyes-closed.png").convert("RGB")))

    img = with_alpha(open_rgb)
    dest = OUT / "bot-open.webp"
    img.save(dest, quality=82, alpha_quality=90, method=6)
    print("bot-open", img.size, dest.stat().st_size // 1024, "KB",
          "transparent %.0f%%" % (100 * (np.asarray(img)[..., 3] == 0).mean()))
    if debug:
        debug.mkdir(parents=True, exist_ok=True)
        back = Image.new("RGBA", img.size, (200, 20, 30, 255))
        back.alpha_composite(img)
        back.convert("RGB").save(debug / "bot-open-on-red.png")

    patch, (px, py, pw, ph) = blink_patch(open_rgb, closed_rgb)
    pdest = OUT / "bot-blink.webp"
    patch.save(pdest, quality=90, alpha_quality=95, method=6)
    print("bot-blink", patch.size, pdest.stat().st_size // 1024, "KB", f"at ({px},{py})")
    mdest = OUT / "bot-mouth.webp"
    strip = mouth_strip(open_rgb)
    strip.save(mdest, quality=92, alpha_quality=95, method=6)
    print("bot-mouth", strip.size, mdest.stat().st_size // 1024, "KB")
    mx, my, mw, mh = MOUTH_BOX
    (ROOT / "web" / "lib" / "mouthPatch.ts").write_text(
        "// GENERATED by web/scripts/make_bot_assets.py: do not edit.\n"
        "// Where the talking mouth sits, in the open picture's own pixels.\n"
        f"export const MOUTH_PATCH = {{ x: {mx}, y: {my}, width: {mw}, height: {mh}, frames: {len(OPENINGS)} }} as const;\n"
    )
    if debug:
        base = Image.fromarray(open_rgb).convert("RGBA")
        row = Image.new("RGB", (180 * 5 * 3, 120 * 3))
        for i in range(5):
            face = base.copy()
            if i:
                face.alpha_composite(strip.crop(((i - 1) * mw, 0, i * mw, mh)), (mx, my))
            c = face.crop((512, 555, 692, 675)).convert("RGB")
            row.paste(c.resize((540, 360), Image.LANCZOS), (i * 540, 0))
        row.save(debug / "mouth-frames.png")
    # Position as constants: the picture's own pixels, so the component places the
    # patch in percentages of the picture and it cannot drift at any size.
    (ROOT / "web" / "lib" / "blinkPatch.ts").write_text(
        "// GENERATED by web/scripts/make_bot_assets.py: do not edit.\n"
        "// Where the blink patch sits, in the open picture's own pixels.\n"
        f"export const PICTURE_PX = {{ width: {open_rgb.shape[1]}, height: {open_rgb.shape[0]} }} as const;\n"
        f"export const BLINK_PATCH = {{ x: {px}, y: {py}, width: {pw}, height: {ph} }} as const;\n"
    )
    if debug:
        base = Image.fromarray(open_rgb).convert("RGBA")
        closed = base.copy()
        closed.alpha_composite(patch, (px, py))
        box = (380, 330, 840, 500)
        for tag, im in (("open", base), ("closed", closed)):
            c = im.crop(box).convert("RGB")
            c.resize((c.width * 3, c.height * 3), Image.LANCZOS).save(debug / f"blink-{tag}-300.png")
            c.save(debug / f"blink-{tag}-100.png")
        # Difference: where the patch changes the picture (everything else is zero).
        diff = np.abs(np.asarray(closed.convert("RGB")).astype(int) - open_rgb.astype(int)).sum(axis=2)
        print("pixels changed outside the patch box:",
              int((diff[:py] > 0).sum() + (diff[py + ph:] > 0).sum() + (diff[:, :px] > 0).sum() + (diff[:, px + pw:] > 0).sum()))


if __name__ == "__main__":
    main()
