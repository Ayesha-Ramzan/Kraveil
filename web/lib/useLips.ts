"use client";

/**
 * Drives the mouth strip from `lips`. A 50 ms timer that exists only while
 * audio is playing, writing styles directly: no React render per frame.
 */

import { useEffect, type RefObject } from "react";

import { STEP_MS, lips, mouthFrame } from "./lips";

export function useLips(ref: RefObject<HTMLElement | null>, frames: number, active: boolean): void {
  useEffect(() => {
    const element = ref.current;
    if (!element || !active) return;
    let timer: ReturnType<typeof setInterval> | null = null;
    const rest = () => {
      element.style.opacity = "0";
      element.dataset.frame = "0";
      if (timer !== null) clearInterval(timer);
      timer = null;
    };
    const draw = () => {
      if (!lips.active) return rest();
      const frame = mouthFrame(lips.level(), frames);
      element.dataset.frame = String(frame);
      element.style.opacity = frame ? "1" : "0";
      if (frame) element.style.backgroundPositionX = `${((frame - 1) / (frames - 1)) * 100}%`;
    };
    const wake = () => {
      if (!lips.active) return rest();
      if (timer === null) timer = setInterval(draw, STEP_MS);
      draw();
    };
    const unsubscribe = lips.subscribe(wake);
    wake(); // audio may already be playing (tab shown again)
    return () => {
      unsubscribe();
      rest();
    };
  }, [ref, frames, active]);
}
