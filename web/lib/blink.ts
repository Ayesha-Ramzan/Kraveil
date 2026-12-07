/**
 * The blink: timing as pure functions, so the schedule is testable and the
 * component only owns the timer and the Web Animations call.
 *
 * A person blinks the lids shut quickly, holds for an instant and opens more
 * slowly: close ~110 ms, hold ~40 ms, open ~180 ms. The gap between blinks is
 * random (3-7 s) and about one in six is a quick double blink.
 */

export const CLOSE_MS = 110;
export const HOLD_MS = 40;
export const OPEN_MS = 180;
export const BLINK_MS = CLOSE_MS + HOLD_MS + OPEN_MS;
/** Gap between the two halves of a double blink. */
export const DOUBLE_GAP_MS = 130;
export const MIN_GAP_MS = 3000;
export const MAX_GAP_MS = 7000;
export const DOUBLE_CHANCE = 1 / 6;

/** Delay until the next blink, from a uniform random number in [0, 1). */
export function nextBlinkDelay(r: number): number {
  const clamped = Math.min(Math.max(r, 0), 0.999999);
  return Math.round(MIN_GAP_MS + clamped * (MAX_GAP_MS - MIN_GAP_MS));
}

export function isDoubleBlink(r: number): boolean {
  return r < DOUBLE_CHANCE;
}

/** Keyframes of ONE blink for the patch's opacity (closed = 1). */
export function blinkKeyframes(): Keyframe[] {
  return [
    { opacity: 0, offset: 0, easing: "cubic-bezier(0.4, 0, 1, 1)" },
    { opacity: 1, offset: CLOSE_MS / BLINK_MS },
    { opacity: 1, offset: (CLOSE_MS + HOLD_MS) / BLINK_MS, easing: "cubic-bezier(0, 0, 0.3, 1)" },
    { opacity: 0, offset: 1 },
  ];
}
