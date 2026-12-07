/** Timing and keyframes of the forehead shine (pure; the timer lives in useShine). */

export const SHINE_MS = 1600;
export const SHINE_EVERY_MS = 4800;

/** The light band crosses the triangle, fading in and out so it never flashes. */
export function bandKeyframes(): Keyframe[] {
  return [
    { transform: "translateX(-100%)", opacity: 0, offset: 0 },
    { opacity: 1, offset: 0.18 },
    { opacity: 1, offset: 0.82 },
    { transform: "translateX(260%)", opacity: 0, offset: 1 },
  ];
}

/** The faint glow rises and falls with the passing light. */
export function glowKeyframes(): Keyframe[] {
  return [{ opacity: 0 }, { opacity: 0.6, offset: 0.45 }, { opacity: 0 }];
}
