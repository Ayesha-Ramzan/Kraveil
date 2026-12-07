"use client";

/**
 * Drives the mouth strip from `lips`. A 50 ms timer that exists only while
 * audio is playing, writing styles directly: no React render per frame. Opening
 * from and closing to rest is cross-faded by the element's CSS transition.
 */

import { useEffect, type RefObject } from "react";

import { lips } from "./lips";
import { STEP_MS, ease } from "./visemes";

export function useLips(ref: RefObject<HTMLElement | null>, frames: number, active: boolean): void {
  useEffect(() => {
    const element = ref.current;
    if (!element || !active) return;
    let timer: ReturnType<typeof setInterval> | null = null;
    let shown = 0;
    const show = (shape: number) => {
      shown = shape;
      element.dataset.frame = String(shape);
      element.style.opacity = shape ? "1" : "0";
      // Closed keeps the last picture while it fades out.
      if (shape) element.style.backgroundPositionX = `${((shape - 1) / (frames - 1)) * 100}%`;
    };
    const rest = () => {
      show(0);
      if (timer !== null) clearInterval(timer);
      timer = null;
    };
    const draw = () => (lips.active ? show(ease(shown, lips.shape())) : rest());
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
