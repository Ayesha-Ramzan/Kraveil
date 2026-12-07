#!/usr/bin/env python
"""Idle CPU of the browser on the v3 home, from /proc (whole Chrome process tree).

Serves `kraveil/web-dist/` with the same mocked websocket/REST as
check_v3_home.py, loads the home, lets it settle, then reads utime+stime of every
process Chrome started (renderer, GPU, browser) before and after N seconds.
Reported as a percentage of ONE core, so "3.0" means three percent of a core.
Run it on the old and the new build to see what the motion costs:

    PYTHONPATH=. .venv/bin/python web/scripts/measure_cpu.py [seconds=30] [--hidden] [--reduced] [--working]

--working  one sub-agent is working (the dashes move); default is all idle
--css RULES inject CSS (ablation: switch parts off to see what each costs)
--hidden   open a second tab on top so the home tab is hidden (nothing may run)
--reduced  emulate prefers-reduced-motion: reduce
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import time

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("v3", str(ROOT / "web/scripts/check_v3_home.py"))
v3 = importlib.util.module_from_spec(spec)
sys.modules["v3"] = v3
spec.loader.exec_module(v3)

TICKS = os.sysconf("SC_CLK_TCK")


def descendants(root_pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as fh:
                stat = fh.read()
            # comm may contain spaces/parens: split after the last ')'.
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    out, todo = [], [root_pid]
    while todo:
        pid = todo.pop()
        out.append(pid)
        todo.extend(kids.get(pid, []))
    return out


def browser_pid() -> int:
    """The Chrome main process Playwright started: a descendant of THIS script.

    Not found by name: the owner's own Chrome is usually running too, and Chrome
    rewrites its command line, so only the parent chain tells ours apart.
    """
    for pid in descendants(os.getpid()):
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                cmd = fh.read()
        except OSError:
            continue
        if exe.endswith("/chrome") and b"--type=" not in cmd and b"crashpad" not in cmd:
            return pid
    raise RuntimeError("could not find the Chrome main process")


def cpu_ticks(pids: list[int]) -> int:
    total = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat") as fh:
                parts = fh.read().rsplit(")", 1)[1].split()
            total += int(parts[11]) + int(parts[12])  # utime + stime
        except (OSError, ValueError, IndexError):
            pass
    return total


def main() -> int:
    nums = [a for a in sys.argv[1:] if a.isdigit()]
    seconds = int(nums[0]) if nums else 30
    hidden = "--hidden" in sys.argv
    reduced = "--reduced" in sys.argv
    port = v3.start_server()
    with sync_playwright() as p:
        # Headless Chrome rasterises in software unless told otherwise, which makes
        # every 60 fps frame cost a core and hides what the page itself costs.
        # --gpu asks for the real GPU (what the owner's browser uses).
        gpu = ["--use-gl=angle", "--use-angle=gl", "--enable-gpu-rasterization", "--ignore-gpu-blocklist",
               "--enable-zero-copy"] if "--gpu" in sys.argv else []
        browser = p.chromium.launch(executable_path=v3.CHROME, args=["--no-sandbox", *gpu])
        ctx = browser.new_context(
            viewport={"width": 1440, "height": 900},
            reduced_motion="reduce" if reduced else "no-preference",
        )
        page = ctx.new_page()
        scenario: dict = {}
        v3.install(page, [], scenario)
        v3.goto(page, port)
        if "--working" in sys.argv:
            v3.set_state(page, scenario, "research", "working")
        # --css "<rules>": switch parts off to see what each costs, e.g.
        #   --css ".ring-run{animation:none!important}"
        if "--css" in sys.argv:
            page.add_style_tag(content=sys.argv[sys.argv.index("--css") + 1])
        if hidden:
            other = ctx.new_page()
            other.goto("about:blank")
            other.bring_to_front()
        time.sleep(4)  # settle: fonts, first paints
        root = browser_pid()
        pids = descendants(root)
        t0, c0 = time.time(), cpu_ticks(pids)
        time.sleep(seconds)
        pids = descendants(root)
        t1, c1 = time.time(), cpu_ticks(pids)
        browser.close()
    pct = 100.0 * (c1 - c0) / TICKS / (t1 - t0)
    mode = ("working, " if "--working" in sys.argv else "idle, ")
    mode += ("hidden tab" if hidden else "visible") + (", reduced motion" if reduced else "")
    print(f"CPU on the home ({mode}), {seconds}s: {pct:.2f}% of one core ({len(pids)} processes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
