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
from PIL import Image, ImageFilter, ImageSequence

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
# Mouth shapes cut from the owner's speaking reference (kb/design/v3/lipsync),
# only the mouth and a little of the jaw: the rest of the portrait never changes.
# Each frame is aligned on the nose and eyes, then nudged so that its CLOSED
# mouth sits on the portrait's closed mouth, and tone-matched with the same
# closed frame so the patch edge does not show on the skin. Shipped as one strip;
# "closed" is the base picture itself, so nothing is drawn for it.
REFERENCE = SRC / "lipsync" / "speak-c.gif"
SHAPES = (("small", 1), ("mid", 6), ("wide", 5), ("round", 4), ("teeth", 3))
MOUTH_BOX = (524, 570, 156, 92)    # x, y, width, height in picture pixels
MOUTH_CENTRE, MOUTH_MASK, MOUTH_FEATHER = (601, 611), (76, 40), 0.22  # feather: share of the radius
FACE_BOX = (470, 385, 740, 560)    # nose and eyes: what a frame is aligned on
LIP_BOX = (540, 582, 662, 628)


def grab(gif: Image.Image, t: tuple, box: tuple) -> np.ndarray:
    """`box` of the portrait as seen in a gif frame: gif = scale * portrait + offset."""
    scale, ox, oy = t
    x0, y0, x1, y1 = box
    return np.asarray(gif.transform(
        (x1 - x0, y1 - y0), Image.AFFINE,
        (scale, 0, ox + scale * x0, 0, scale, oy + scale * y0), resample=Image.BICUBIC,
    )).astype(np.float32)


def mismatch(a: np.ndarray, b: np.ndarray) -> float:
    d = a.mean(axis=2) - b.mean(axis=2)
    return float(((d - d.mean()) ** 2).mean())


def fit(gif: Image.Image, base: np.ndarray, box: tuple, start: tuple, steps: tuple) -> tuple:
    """Coordinate descent on (scale, offset x, offset y), halving the steps."""
    target = base[box[1]:box[3], box[0]:box[2]].astype(np.float32)
    best, score = list(start), mismatch(grab(gif, start, box), target)
    steps = list(steps)
    for _ in range(7):
        moved = True
        while moved:
            moved = False
            for i, step in enumerate(steps):
                for sign in (1, -1):
                    trial = list(best)
                    trial[i] += sign * step
                    if i == 0:  # scale about the box centre, not the corner
                        trial[1] -= sign * step * (box[0] + box[2]) / 2
                        trial[2] -= sign * step * (box[1] + box[3]) / 2
                    value = mismatch(grab(gif, tuple(trial), box), target)
                    if value < score - 1e-6:
                        best, score, moved = trial, value, True
        steps = [v / 2 for v in steps]
    return tuple(best)


def reference_frames() -> list:
    gif = Image.open(REFERENCE)
    return [Image.fromarray(flatten_white(np.asarray(f.convert("RGB")))) for f in ImageSequence.Iterator(gif)]


def mouth_strip(open_rgb: np.ndarray) -> Image.Image:
    frames = reference_frames()
    # Eyes are 222 px apart in the portrait, ~87 px in the reference.
    guess = (0.392, 252 - 0.392 * 606, 128 - 0.392 * 420)
    face = fit(frames[0], open_rgb, FACE_BOX, guess, (0.008, 3.0, 3.0))
    lips = fit(frames[0], open_rgb, LIP_BOX, face, (0.0, 1.0, 1.0))
    nudge = (lips[1] - face[1], lips[2] - face[2])

    x, y, w, h = MOUTH_BOX
    box = (x, y, x + w, y + h)
    closed = grab(frames[0], lips, box)
    tone = open_rgb[y:y + h, x:x + w].astype(np.float32) - closed
    for axis in (0, 1, 0, 1):  # two box blurs per axis: only the broad tone is wanted
        pad = [(11, 11) if a == axis else (0, 0) for a in range(3)]
        total = np.cumsum(np.pad(tone, pad, mode="edge"), axis=axis, dtype=np.float64)
        total = np.insert(total, 0, 0, axis=axis)
        n = tone.shape[axis]
        tone = ((total.take(range(23, 23 + n), axis=axis) - total.take(range(n), axis=axis)) / 23).astype(np.float32)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = ((np.abs(xx + x - MOUTH_CENTRE[0]) / MOUTH_MASK[0]) ** 3
         + (np.abs(yy + y - MOUTH_CENTRE[1]) / MOUTH_MASK[1]) ** 3) ** (1 / 3)
    t = np.clip((1.0 - d) / MOUTH_FEATHER, 0, 1)
    alpha = (t * t * (3 - 2 * t) * 255).astype(np.uint8)

    strip = Image.new("RGBA", (w * len(SHAPES), h))
    for i, (_, index) in enumerate(SHAPES):
        t_face = fit(frames[index], open_rgb, FACE_BOX, face, (0.004, 1.5, 1.5))
        placed = (t_face[0], t_face[1] + nudge[0], t_face[2] + nudge[1])
        rgb = np.clip(grab(frames[index], placed, box) + tone, 0, 255).astype(np.uint8)
        # The GIF is dithered: a 3 px median takes the speckle out, keeps edges.
        patch = Image.fromarray(rgb).filter(ImageFilter.MedianFilter(3)).convert("RGBA")
        patch.putalpha(Image.fromarray(alpha))
        strip.paste(patch, (i * w, 0))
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
        f"export const MOUTH_PATCH = {{ x: {mx}, y: {my}, width: {mw}, height: {mh}, frames: {len(SHAPES)} }} as const;\n"
        "// Shape n of the strip (1-based); 0 is the closed mouth of the base picture.\n"
        f"export const MOUTH_SHAPES = {[name for name, _ in SHAPES]} as const;\n"
    )
    if debug:
        base = Image.fromarray(open_rgb).convert("RGBA")
        row = Image.new("RGB", (180 * (len(SHAPES) + 1) * 3, 120 * 3))
        for i in range(len(SHAPES) + 1):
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
