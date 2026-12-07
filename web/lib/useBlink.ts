"use client";

import { useEffect, type RefObject } from "react";

import { BLINK_MS, DOUBLE_GAP_MS, blinkKeyframes, isDoubleBlink, nextBlinkDelay } from "./blink";

/**
 * Blink the eye patch: one `setTimeout` chain, one Web Animations call per
 * blink, nothing per frame. The patch's opacity is the ONLY thing that changes,
 * so the rest of the face never moves. While `active` is false (reduced motion
 * or a hidden tab) no timer exists at all, and any blink in flight is cancelled
 * so the open eyes are what is left.
 */
export function useBlink(patch: RefObject<HTMLElement | null>, active: boolean): void {
  useEffect(() => {
    const el = patch.current;
    if (!active || !el || typeof el.animate !== "function") return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let running: Animation | undefined;

    const blinkOnce = () => {
      running = el.animate(blinkKeyframes(), { duration: BLINK_MS });
    };
    const schedule = () => {
      timer = setTimeout(() => {
        blinkOnce();
        if (isDoubleBlink(Math.random())) {
          timer = setTimeout(() => {
            blinkOnce();
            schedule();
          }, BLINK_MS + DOUBLE_GAP_MS);
        } else {
          schedule();
        }
      }, nextBlinkDelay(Math.random()));
    };
    schedule();

    return () => {
      if (timer !== undefined) clearTimeout(timer);
      running?.cancel();
    };
  }, [patch, active]);
}
