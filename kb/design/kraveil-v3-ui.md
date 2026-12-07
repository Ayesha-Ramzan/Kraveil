---
type: design
owner: orchestrator
updated: 2026-12-07
---

# Kraveil v3 UI: light "Orchestrator portrait"

Owner brief 2026-12-07 (Roman Urdu, translated). Redesign the web UI like the mockup `v3/mockup-full-screenshot.png` (the ChatGPT mockup inside a browser screenshot: crop out the browser chrome). **Every feature the UI has today must still be reachable here**, plus the features added since v2 (interrupted runs in the Audit pane, setup wizard + "Run setup again", wake-by-sound panel in Voice Settings, models and spend, proposals, policy/auto-approve banner, phones and pairing). Nothing may be lost; if a pane has no obvious home it goes into the dock or the `⌘K` Search palette.

Reference images in `kb/design/v3/`:
| File | What it is |
|---|---|
| `mockup-full-screenshot.png` | the target layout (1920x1080 screenshot; the mockup itself is the white card in the middle) |
| `ref-command-bar-and-dock.png` | command bar ("Ask Kraveil anything…", Clear, Send) and the 13-icon dock under it |
| `ref-arcs-to-animate.png` | the red arcs around the character: these must move (see Motion) |
| `ref-flowing-dashed-connectors.png` | current v2 orb with dashed connectors: the dashes between nodes must visibly flow like this |
| `bot-eyes-open.png`, `bot-eyes-closed.png` | the character (1138x1382 and 1137x1383, RGB, white background) |

## Look (from the mockup)
- Light theme, white/pale-grey surfaces with soft shadows, **red** accent (`--laser` family from v2), black for text and the character's armour. Keep the v2 palette tokens and add the light ones next to them; the v2 dark theme stays available and is only the non-default (a theme toggle in Settings is enough).
- Wordmark KRAVEIL top-left with a "Connected" pill; top-right: Voice button, Search `⌘K`, the clock.
- Left column: red mono kicker ("TRANSMISSION CHANNEL OPEN"), headline "What should Kraveil do?" (last "?" red), the one-line warning about real control, a Text / Voice switch, the AUDIO choice (this device's mic & speaker / laptop mic & speaker).
- Centre: the character portrait inside concentric red rings. The Orchestrator core sits on her chest with the label pill "ORCHESTRATOR · Idle". Sub-agent nodes (System-ops, Research, Reviewer, later Growth) sit on the ring as round white nodes with an icon, name and state, connected to the core. Keep the live agent states and click-for-details from v2.
- Right column: NOW card (state + badge), LAST REPORT card, TRY ASKING list with arrows.
- Bottom: command bar + the 13-icon dock (each icon = a pane: map them to the real panes; tooltip + accessible name on every icon).
- Everything stays usable at 390x844 (the portrait shrinks, the side columns stack, the dock scrolls), at 1440x900 and at 1920x1080.

## Motion (owner's words: slow, real, never fast; "the mark should look like it shines")
All motion is CSS/SVG/Web Animations only, pauses when the tab is hidden, and is off under `prefers-reduced-motion` (a static, fully correct picture remains).
1. **Rings and arcs move as dashes.** The thin and the thick red arcs around the portrait (`ref-arcs-to-animate.png`) are SVG strokes with `stroke-dasharray`; animate `stroke-dashoffset` so the dashes crawl along the circle, each ring at its own slow speed (one revolution about 40-90 s, alternating directions). The connectors between the core and the agent nodes get flowing dashes as in `ref-flowing-dashed-connectors.png` (one cycle about 5-8 s); a connector of a working agent flows a little faster and brighter, an idle one stays slow.
2. **Forehead mark shine.** The red triangle on her forehead gets a soft light layer that sweeps across it (a narrow gradient moving through a mask shaped like the triangle) every ~4-5 s with an ease-in-out, plus a faint glow pulse. It must read as "shining", not flashing.
3. **Blink.** The eyes blink slowly like a person: close ~110 ms, hold ~40 ms, open ~180 ms (ease), at random intervals of 3-7 s, and occasionally (about 1 in 6) a quick double blink. Implementation: use a crop of the eye region from `bot-eyes-closed.png` laid over `bot-eyes-open.png` with a feathered mask, so the rest of the face never shifts; opacity animated by the Web Animations API with a randomised timer (not a fixed CSS loop). No jitter: both images must be aligned (they differ by 1 px in size; align on the face, not the canvas).
4. Idle breathing of the chest core stays subtle; "working" and "waiting for you" states keep their v2 meaning (laser sweep, coral attention).

## UPDATE 2026-12-07: clean images supplied by the owner
`v3/bot-clean-eyes-open.png` and `v3/bot-clean-eyes-closed.png` (both 1205x1306 RGB, plain white background, NO rings, labels or nodes) replace the two baked images below: use these and ignore the "Assets" section's cleaning work. Look closely: the two pictures are NOT pixel-aligned (the closed-eyes head sits slightly left of the open one, the forehead triangle and headphones differ by a few to ~20 px). So never cross-fade the whole picture: use the open picture as the only base, cut the eye region (brows to cheeks, feathered mask) from the closed picture, shift it so the eye corners and lashes line up with the open picture (measure the offset on the face, check at 100% zoom), and animate only that patch's opacity. The forehead triangle is a separate SVG overlay positioned on the open picture's triangle. The white background must blend into the light page (make it transparent or use exactly the page white; no visible box). Optimise to webp, well under 400 KB each.

## (superseded) Assets: the images are not clean cutouts
`bot-eyes-open.png` and `bot-eyes-closed.png` have the rings, the ORCHESTRATOR label, the RESEARCH node and the shield icon **baked into the picture**, and a white background. Those elements must be real SVG/HTML layers (they animate and show live state), so the baked ones have to go. The web agent first checks what can be removed cleanly (the rings lie on the white background outside the silhouette; the labels and nodes can be painted over with the background colour; the headphone area overlaps the left/right arcs, check it closely). If the result is not clean at 100% zoom, the agent stops with a `/conflict-report` that says exactly which part is bad, and the orchestrator asks the owner for a regenerated, rings-free version ("same character, same pose, no circles, no labels, no node icons, plain white background", open and closed eyes, same canvas size). Never ship a picture with ghost rings.

## PR split (one agent, one PR at a time)
1. Layout + theme + dock mapping + assets (static, all panes reachable, no animation yet).
2. Motion: moving dashes, forehead shine, blink.
3. Verification pass: every pane opened and screenshot-checked at 390x844, 1440x900, 1920x1080; contrast AA in both themes; CPU use idle (a few percent at most) and no animation when the tab is hidden.

## Out of scope
New backend features, new panes, the Android app, redrawing the character.
