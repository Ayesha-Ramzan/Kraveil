#!/usr/bin/env python
"""Check the v3 home, the dock panes and the theme on a MOCKED server.

No `kraveil serve` needed: it serves `kraveil/web-dist/` itself and answers the
websocket and the handful of REST calls the home makes, so it can prove things a
live server rarely produces on demand (a waiting agent, a pending confirmation
while a pane is open). For each viewport and theme it requires:

* no sideways scroll, nothing sticking out, every control >= 40px on a phone
  (reuses the probe of check_phone_layout.py),
* the dock lists all 14 modules, each with an accessible name, and each opens a pane,
* TRY ASKING sends the PROMPT (not the label) over the socket,
* the conversation stays reachable after a turn (the transcript replaces TRY ASKING),
* a pending confirmation is the topmost thing on screen, even with a pane open,
* the agent nodes are real buttons that open the agent pane,
* the theme choice persists across a reload and starts light.

    .venv/bin/python web/scripts/check_v3_home.py [--shots DIR]

Uses system Chrome (/usr/sbin/google-chrome-stable or $CHROME). Exits non-zero on any failure.
"""
from __future__ import annotations

import functools
import http.server
import importlib.util
import io
import json
import math
import os
import pathlib
import struct
import sys
import threading
import time
import wave

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
DIST = ROOT / "kraveil" / "web-dist"
CHROME = os.environ.get("CHROME", "/usr/sbin/google-chrome-stable")
SIZES = [(390, 844), (1440, 900), (1920, 1080)]
THEMES = ["light", "dark"]
MODULES = ["windows", "apps", "files", "screen", "system", "control", "habits", "schedule",
           "phones", "proposals", "models", "brain", "activity", "settings"]

spec = importlib.util.spec_from_file_location("cpl", str(ROOT / "web/scripts/check_phone_layout.py"))
cpl = importlib.util.module_from_spec(spec)
sys.modules["cpl"] = cpl
spec.loader.exec_module(cpl)

HELLO = {"t": "hello", "session_id": "s1", "assistant_name": "Kraveil", "skills": 123,
         "provider": "gemini", "model": "gemini-3.5-flash-lite", "environment": "niri", "local_client": True}
AGENTS = {"orchestrator_enabled": True, "agents": [
    {"name": "orchestrator", "purpose": "Plans and delegates", "model": "m", "tools": 20},
    {"name": "system-ops", "purpose": "Machine tasks", "model": "m", "tools": 12},
    {"name": "research", "purpose": "Looks things up", "model": "m", "tools": 5},
    {"name": "reviewer", "purpose": "Checks work", "model": "m", "tools": 4}]}

failures: list[str] = []


def expect(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def start_server() -> int:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(DIST))
    handler.log_message = lambda *a, **k: None  # type: ignore[method-assign]
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def install(page, sent: list, scenario: dict) -> None:
    def on_ws(ws):
        ws.send(json.dumps(HELLO))
        scenario["ws"] = ws  # lets a check push frames later (agent_state)

        def on_message(raw):
            try:
                msg = json.loads(raw)
            except Exception:
                return
            sent.append(msg)
            if msg.get("t") == "ask":
                tid = msg["id"]
                ws.send(json.dumps({"t": "turn_start", "id": tid}))
                ws.send(json.dumps({"t": "tool_call", "id": tid, "call_id": "c1", "name": "disk_usage",
                                    "args": {}, "display": "disk_usage"}))
                if scenario.get("confirm"):
                    ws.send(json.dumps({"t": "confirm_request", "id": tid, "confirm_id": "k1",
                                        "action": "Delete the cache folder", "detail": "~/.cache/x",
                                        "danger": "destructive", "timeout": 120}))
                    return
                ws.send(json.dumps({"t": "answer", "id": tid, "text": "You are using 42 GB."}))
                ws.send(json.dumps({"t": "turn_end", "id": tid, "iterations": 1}))

        ws.on_message(on_message)

    page.route_web_socket("**/ws*", on_ws)

    def api(route):
        u = route.request.url.split("?")[0]
        if u.endswith("/api/agents"):
            return route.fulfill(json=AGENTS)
        if u.endswith("/api/agents/state"):
            return route.fulfill(json={"states": []})
        if u.endswith("/api/voice"):
            return route.fulfill(json={"stt_backend": "w", "stt_model": "b", "tts_available": True, "live_configured": True})
        if u.endswith("/api/setup/checks"):
            return route.fulfill(json={"first_run": False, "completed": True, "checks": []})
        if u.endswith("/api/proposals"):
            return route.fulfill(json={"proposals": []})
        return route.fulfill(json={}, status=404)

    page.route("**/api/**", api)


def goto(page, port: int, frag: str = "") -> None:
    page.goto(f"http://127.0.0.1:{port}/?token=x&r={time.time()}" + (f"#{frag}" if frag else ""))
    page.wait_for_timeout(900)


RUNNING = """() => {
  const names = (sel) => [...document.querySelectorAll(sel)];
  const anims = document.getAnimations();
  const running = (sel) => names(sel).filter((el) =>
    anims.some((a) => a.effect && a.effect.target === el && a.playState === 'running')).length;
  return {
    rings: names('[data-ring]').length,
    ringsRunning: running('.ring-run'),
    connectors: names('[data-connector]').length,
    flowing: running('.connector-flow'),
    band: names('.shine-band').length,
    bandRunning: running('.shine-band'),
    patch: names('[data-blink]').length,
    patchOpacity: Number(getComputedStyle(document.querySelector('[data-blink]')).opacity),
    moving: !!document.querySelector('.portrait-stage[data-moving]'),
    pausedAnims: anims.filter((a) => a.playState === 'paused').length,
  };
}"""


def set_state(page, scenario: dict, agent: str, state: str) -> None:
    scenario["ws"].send(json.dumps({"t": "agent_state", "agent": agent, "state": state,
                                    "task": "tidy", "tool": "disk_usage", "since": time.time()}))
    page.wait_for_timeout(300)


OFFSETS = """() => [...document.querySelectorAll('.ring-run, .connector-flow')].map(
  (el) => getComputedStyle(el).strokeDashoffset).join()"""


def motion_checks(browser, port: int) -> None:
    """The v3 motion: it exists, it runs, and it stops when it should."""
    print("motion")
    # 1. Idle: dashes are still, shine and blink run. Thinking/working: dashes move.
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="no-preference")
    page = ctx.new_page()
    scenario: dict = {}
    install(page, [], scenario)
    goto(page, port)
    r = page.evaluate(RUNNING)
    before = page.evaluate(OFFSETS)
    page.wait_for_timeout(1200)
    expect(r["rings"] == 6 and r["connectors"] == 3 and r["ringsRunning"] == 0 and r["flowing"] == 0
           and page.evaluate(OFFSETS) == before, f"idle: rings and connectors are still ({r})")
    for state in ("thinking", "working"):
        set_state(page, scenario, "research", state)
        r = page.evaluate(RUNNING)
        a = page.evaluate(OFFSETS)
        page.wait_for_timeout(600)
        expect(r["ringsRunning"] == 6 and r["flowing"] == 3 and page.evaluate(OFFSETS) != a,
               f"{state}: 6 rings/arcs and 3 connectors move ({r['ringsRunning']}, {r['flowing']})")
    dur = page.evaluate("getComputedStyle(document.querySelector('[data-connector=research]'))"
                        ".getPropertyValue('--dur').trim()")
    expect(dur == "4.5s", f"working: that agent's connector flows faster ({dur})")
    for state in ("waiting", "done"):
        set_state(page, scenario, "research", state)
        r = page.evaluate(RUNNING)
        a = page.evaluate(OFFSETS)
        page.wait_for_timeout(600)
        expect(r["ringsRunning"] == 0 and r["flowing"] == 0 and page.evaluate(OFFSETS) == a,
               f"{state}: dashes stop again")
    expect(r["band"] == 1, "motion: the forehead shine layer exists")
    lit = page.evaluate("""() => new Promise((resolve) => {
      const el = document.querySelector('.shine-band'); let max = 0; const t0 = performance.now();
      const tick = () => { max = Math.max(max, Number(getComputedStyle(el).opacity));
        if (performance.now() - t0 > 6500) return resolve(max); requestAnimationFrame(tick); };
      tick(); })""")
    expect(lit > 0.9, f"motion: the forehead shines within 6.5 s (peak {lit:.2f})")
    expect(r["patch"] == 1 and r["patchOpacity"] == 0, "motion: the blink patch exists and is invisible at rest")
    # Directions alternate between neighbouring rings: read the keyframe direction vars.
    dirs = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('[data-ring]')].map(
      (el) => [el.dataset.ring, getComputedStyle(el).getPropertyValue('--dir').trim()]))""")
    expect(dirs["thin-outer"] != dirs["arc-outer-a"] and dirs["thin-inner"] != dirs["arc-inner-a"]
           and dirs["thin-outer"] != dirs["thin-inner"], f"motion: neighbouring rings alternate direction {dirs}")
    # The arcs travel but never change length: dasharray is not animated.
    arc = page.evaluate("""() => { const el = document.querySelector('[data-ring=arc-outer-a]');
      return getComputedStyle(el).strokeDasharray; }""")
    expect("3.4" in arc, f"motion: arcs keep their length ({arc})")
    # The blink: wait for one (3-7 s gap + 330 ms) and see the patch opacity rise then fall.
    seen = page.evaluate("""() => new Promise((resolve) => {
      const el = document.querySelector('[data-blink]');
      let max = 0, closedAt = null, done = false;
      const t0 = performance.now();
      const tick = () => {
        const o = Number(getComputedStyle(el).opacity);
        if (o > max) max = o;
        if (o > 0.95 && closedAt === null) closedAt = performance.now() - t0;
        if (performance.now() - t0 > 9500) return resolve({max, closedAt});
        requestAnimationFrame(tick);
      };
      tick();
    })""")
    expect(seen["max"] > 0.95, f"motion: the eyes blink within 9.5 s (peak opacity {seen['max']:.2f})")
    # Position: the patch box is inside the picture box, in the picture's own proportions.
    geo = page.evaluate("""() => { const p = document.querySelector('[data-picture]').getBoundingClientRect();
      const b = document.querySelector('[data-blink]').getBoundingClientRect();
      return {px: (b.left - p.left) / p.width, py: (b.top - p.top) / p.height,
              pw: b.width / p.width, ph: b.height / p.height}; }""")
    expect(abs(geo["px"] - 388 / 1205) < 0.002 and abs(geo["py"] - 365 / 1306) < 0.002
           and abs(geo["pw"] - 431 / 1205) < 0.002, f"motion: patch sits at its measured spot in the picture {geo}")
    ctx.close()

    # 2. Reduced motion: nothing animates, no blink, the picture is complete.
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    page = ctx.new_page()
    scenario = {}
    install(page, [], scenario)
    goto(page, port)
    set_state(page, scenario, "research", "working")
    r = page.evaluate(RUNNING)
    expect(r["ringsRunning"] == 0 and r["flowing"] == 0 and r["bandRunning"] == 0,
           f"reduced motion: no dash, connector or shine animation runs ({r})")
    page.wait_for_timeout(7500)
    opened = page.evaluate("Number(getComputedStyle(document.querySelector('[data-blink]')).opacity)")
    expect(opened == 0, f"reduced motion: no blink in 7.5 s (opacity {opened})")
    expect(page.locator("img[src$='bot-open.webp']").count() == 1, "reduced motion: the picture is still there")
    ctx.close()

    # 3. A hidden page pauses everything it animates and stops the blink timer.
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    scenario = {}
    install(page, [], scenario)
    goto(page, port)
    set_state(page, scenario, "research", "working")
    page.evaluate("""() => { Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true});
      document.dispatchEvent(new Event('visibilitychange')); }""")
    page.wait_for_timeout(300)
    r = page.evaluate(RUNNING)
    expect(not r["moving"] and r["ringsRunning"] == 0 and r["flowing"] == 0 and r["bandRunning"] == 0,
           f"hidden: the stage pauses its animations ({r['pausedAnims']} paused)")
    page.wait_for_timeout(7500)
    expect(page.evaluate("Number(getComputedStyle(document.querySelector('[data-blink]')).opacity)") == 0,
           "hidden: no blink while hidden")
    ctx.close()


def wav(seconds: float = 4.0, rate: int = 24000) -> bytes:
    """Syllable-like bursts with pauses, so the mouth has something to follow."""
    samples = []
    for i in range(int(seconds * rate)):
        t = i / rate
        loud = max(0.0, math.sin(t * math.pi * 3.1)) * (0.15 + 0.25 * abs(math.sin(t * 2.3)))
        samples.append(int(32767 * loud * math.sin(2 * math.pi * 220 * t)))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out.getvalue()


WATCH_MOUTH = """(ms) => new Promise((resolve) => {
  const el = document.querySelector('[data-mouth]'); const seen = new Set(); const t0 = performance.now();
  const tick = () => { seen.add(Number(el.dataset.frame));
    if (performance.now() - t0 > ms) return resolve([...seen].sort()); requestAnimationFrame(tick); };
  tick(); })"""


def speech_checks(browser, port: int, shots) -> None:
    """A typed reply is played, the lips follow it, Stop silences it."""
    print("speech")
    seconds = 30.0 if shots else 4.0  # screenshots are slow
    audio = wav(seconds)
    # What the one part says: about as much text as the clip is long.
    said = "Mama, we are open now. You see both papers. " * int(seconds / 3)
    for motion in ("no-preference", "reduce"):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion=motion)
        page = ctx.new_page()
        install(page, [], {})
        asked: list = []

        def speak(route):
            asked.append(route.request.post_data_json)
            route.fulfill(body=audio, content_type="audio/wav")

        page.route("**/api/speak", speak)  # registered last, so it wins over **/api/**
        page.route("**/api/speak/parts", lambda route: route.fulfill(
            json={"parts": [said]}))
        goto(page, port)
        expect(page.evaluate("document.querySelector('[data-mouth]').dataset.frame") == "0",
               f"{motion}: the mouth rests closed")
        page.locator("[data-composer]").fill("how full is the disk?")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        stop = page.get_by_role("button", name="Stop", exact=True)
        expect(asked == [{"text": said}], f"{motion}: the part is spoken ({len(asked)} request)")
        expect(stop.count() == 1, f"{motion}: Stop is offered while speaking")
        frames = page.evaluate(WATCH_MOUTH, 1500)
        if motion == "reduce":
            expect(frames == [0], f"reduce: the lips never move ({frames})")
        else:
            expect(0 in frames and len(frames) >= 3, f"the lips follow the level ({frames})")
            if shots:
                box = page.locator("[data-mouth]").bounding_box()
                clip = {"x": box["x"] - 20, "y": box["y"] - 15, "width": box["width"] + 40, "height": box["height"] + 30}
                got: set = set()
                for _ in range(60):
                    f = page.evaluate("document.querySelector('[data-mouth]').dataset.frame")
                    if f not in got:
                        got.add(f)
                        page.screenshot(path=str(shots / f"mouth-live-{f}.png"), clip=clip)
                    page.wait_for_timeout(35)
                page.screenshot(path=str(shots / "speaking-home.png"))
        stop.click()
        page.wait_for_timeout(200)
        expect(stop.count() == 0 and page.evaluate(WATCH_MOUTH, 500) == [0], f"{motion}: Stop silences and closes")
        ctx.close()


def main() -> int:
    shots = pathlib.Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    port = start_server()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        for (w, h) in SIZES:
            phone = w < 640
            for theme in THEMES:
                tag = f"{w}x{h} {theme}"
                print(f"{tag}")
                ctx = browser.new_context(viewport={"width": w, "height": h})
                if theme == "dark":
                    ctx.add_init_script("localStorage.setItem('kraveil.theme','dark')")
                page = ctx.new_page()
                sent: list = []
                scenario: dict = {}
                install(page, sent, scenario)
                errors: list[str] = []
                page.on("pageerror", lambda e: errors.append(str(e)[:160]))
                goto(page, port)

                expect(page.evaluate("document.documentElement.dataset.theme") == theme, f"{tag}: starts in {theme}")
                r = page.evaluate(cpl.PROBE, [cpl.MIN_TARGET, phone])
                expect(r["pageOverflow"] <= 1 and not r["stickout"] and not r["small"],
                       f"{tag}: home fits ({r['pageOverflow']}px, {r['stickout']}, {r['small']})")
                dock = page.locator("nav[aria-label=Modules] button[data-dock]")
                expect(dock.count() == 14, f"{tag}: 14 dock buttons ({dock.count()})")
                names = [dock.nth(i).get_attribute("aria-label") or "" for i in range(dock.count())]
                expect(all(names), f"{tag}: every dock icon has an accessible name")
                nodes = page.locator("[data-agent-node]")
                expect(nodes.count() == 4, f"{tag}: 4 agent buttons ({nodes.count()})")
                if shots:
                    page.screenshot(path=str(shots / f"{w}x{h}-{theme}-home.png"))

                # TRY ASKING sends the prompt, not the label.
                page.get_by_role("button", name="What's eating CPU?").click()
                page.wait_for_timeout(500)
                asks = [m for m in sent if m.get("t") == "ask"]
                expect(bool(asks) and asks[-1]["text"] == "Which processes are eating CPU right now?",
                       f"{tag}: TRY ASKING sends the prompt ({asks[-1]['text'][:30] if asks else None})")
                expect("You are using 42 GB." in page.inner_text("body"), f"{tag}: the answer is shown after a turn")
                expect(page.get_by_text("Try asking").count() == 0, f"{tag}: TRY ASKING gives way to the transcript")
                r = page.evaluate(cpl.PROBE, [cpl.MIN_TARGET, phone])
                expect(r["pageOverflow"] <= 1 and not r["stickout"] and not r["small"],
                       f"{tag}: home with a conversation fits ({r['stickout']}, {r['small']})")
                if shots:
                    page.screenshot(path=str(shots / f"{w}x{h}-{theme}-conversation.png"))

                # Agent node opens the agent pane.
                page.locator("[data-agent-node=research]").click()
                page.wait_for_timeout(400)
                expect(page.locator("[role=dialog]").count() == 1, f"{tag}: an agent node opens its pane")
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
                expect(page.locator("[role=dialog]").count() == 0, f"{tag}: Esc closes it")

                # Every dock icon opens a pane that fits.
                for i, mod in enumerate(MODULES):
                    page.locator(f"nav[aria-label=Modules] button[data-dock={mod}]").click()
                    page.wait_for_timeout(450)
                    r = page.evaluate(cpl.PROBE, [cpl.MIN_TARGET, phone])
                    ok = r["dialog"] and r["pageOverflow"] <= 1 and not r["stickout"] and not r["small"] and not r["unscrollable"]
                    expect(ok, f"{tag}: dock '{mod}' opens a pane that fits {'' if ok else r}")
                    if shots and mod in ("settings", "apps", "models", "activity", "phones", "brain"):
                        page.screenshot(path=str(shots / f"{w}x{h}-{theme}-pane-{mod}.png"))
                page.keyboard.press("Escape")
                expect(not errors, f"{tag}: no page errors {errors[:2]}")
                ctx.close()

            # Pending confirmation stays on top, even with a pane open.
            tag = f"{w}x{h} confirm"
            ctx = browser.new_context(viewport={"width": w, "height": h})
            page = ctx.new_page()
            sent = []
            scenario = {"confirm": True}
            install(page, sent, scenario)
            goto(page, port)
            page.get_by_role("button", name="List open windows").click()
            page.wait_for_timeout(600)
            page.locator("nav[aria-label=Modules] button[data-dock=settings]").click()
            page.wait_for_timeout(500)
            top = page.evaluate("""() => {
              // The OVERLAY card, not the inline one behind the pane: with a pane
              // open the approval must be lifted above it.
              const overlay = document.querySelector('[data-confirm-overlay]');
              if (!overlay) return {inside: false, missing: true};
              const card = overlay.querySelector('[data-confirm-card]') || overlay.firstElementChild;
              const r = card.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 20));
              return {inside: !!hit && !!hit.closest('[data-confirm-overlay]'),
                      top: r.top, bottom: r.bottom, vh: innerHeight};
            }""")
            expect(bool(top) and top["inside"], f"{tag}: a pending confirmation is topmost with a pane open ({top})")
            if shots:
                page.screenshot(path=str(shots / f"{w}x{h}-confirm-over-pane.png"))
            ctx.close()

        motion_checks(browser, port)
        speech_checks(browser, port, shots)

        # Theme: default light, toggle to dark persists across a reload.
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        install(page, [], {})
        goto(page, port, "settings")
        expect(page.evaluate("document.documentElement.dataset.theme") == "light", "theme: first visit is light")
        page.get_by_role("button", name="Dark").click()
        page.wait_for_timeout(300)
        expect(page.evaluate("document.documentElement.dataset.theme") == "dark", "theme: Dark applies at once")
        goto(page, port, "settings")
        expect(page.evaluate("document.documentElement.dataset.theme") == "dark", "theme: dark persists across a reload")
        page.get_by_role("button", name="Light").click()
        page.wait_for_timeout(200)
        goto(page, port, "settings")
        expect(page.evaluate("document.documentElement.dataset.theme") == "light", "theme: back to light persists")
        ctx.close()
        browser.close()

    print()
    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
