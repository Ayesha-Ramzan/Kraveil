"use client";

import { useEffect, type RefObject } from "react";

import { SHINE_EVERY_MS, SHINE_MS, bandKeyframes, glowKeyframes } from "./shine";

/**
 * The forehead sweep: one timer, and two short Web Animations per sweep.
 * Between sweeps NO animation exists, so the page produces no frames for it
 * (a looping CSS animation ticked through its rest too and cost about three
 * times as much). Inactive (reduced motion, hidden tab) means no timer at all.
 */
export function useShine(root: RefObject<HTMLElement | null>, active: boolean): void {
  useEffect(() => {
    const el = root.current;
    const band = el?.querySelector<HTMLElement>(".shine-band");
    const glow = el?.querySelector<HTMLElement>(".shine-glow");
    if (!active || !band || !glow || typeof band.animate !== "function") return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let running: Animation[] = [];
    const sweep = () => {
      running = [
        band.animate(bandKeyframes(), { duration: SHINE_MS, easing: "ease-in-out" }),
        glow.animate(glowKeyframes(), { duration: SHINE_MS, easing: "ease-in-out" }),
      ];
      timer = setTimeout(sweep, SHINE_EVERY_MS);
    };
    timer = setTimeout(sweep, 1200);
    return () => {
      if (timer !== undefined) clearTimeout(timer);
      running.forEach((a) => a.cancel());
    };
  }, [root, active]);
}
