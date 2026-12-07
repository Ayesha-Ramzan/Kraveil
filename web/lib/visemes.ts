// Which mouth shape for each 50 ms of speech.
//
// The audio says WHEN the mouth is open and how far (level, brightness); the
// text, when we have it, says WHICH shape (vowel, closed lips on m/b/p). Text is
// spread only over the sounding windows, so a pause never eats words.

export const STEP_MS = 50;
/** Shape numbers: 0 is the picture's own closed mouth, the rest index the strip
 *  exported by make_bot_assets.py. */
export const SHAPE = { closed: 0, small: 1, mid: 2, wide: 3, round: 4, teeth: 5 } as const;

/** Speech RMS rarely passes 0.25 of full scale; the server uses the same gain. */
const GAIN = 4;
/** Below this the mouth stays closed: room noise and tails are not speech. */
const FLOOR = 0.06;
const LOUD = 0.55;
const SOFT = 0.22;
/** Brightness (see `analyse`): hissy sounds above, dark rounded ones below. */
const HISS = 0.7;
const DARK = 0.12;
/** Rough speaking rate, for text without audio and to trim unspoken text. */
const CHARS_PER_SECOND = 14;

export interface Heard {
  levels: number[];
  /** Mean sample-to-sample change over RMS, as at 24 kHz. */
  bright: number[];
}

export function analyse(samples: Float32Array, rate: number): Heard {
  const size = Math.max(1, Math.round((rate * STEP_MS) / 1000));
  const heard: Heard = { levels: [], bright: [] };
  for (let at = 0; at < samples.length; at += size) {
    const end = Math.min(at + size, samples.length);
    let sum = 0;
    let change = 0;
    for (let i = at; i < end; i += 1) {
      sum += samples[i] * samples[i];
      if (i > at) change += Math.abs(samples[i] - samples[i - 1]);
    }
    const rms = Math.sqrt(sum / (end - at));
    heard.levels.push(Math.min(1, rms * GAIN));
    heard.bright.push(rms > 0 ? (change / (end - at) / rms) * (rate / 24000) : 0);
  }
  return heard;
}

interface Unit {
  shape: number;
  weight: number;
}

function unit(letter: string): Unit {
  if ("mbp".includes(letter)) return { shape: SHAPE.closed, weight: 1.4 };
  if (letter === "a") return { shape: SHAPE.wide, weight: 2 };
  if ("ei".includes(letter)) return { shape: SHAPE.teeth, weight: 1.8 };
  if ("ouw".includes(letter)) return { shape: SHAPE.round, weight: 1.8 };
  if ("fvszjxc".includes(letter)) return { shape: SHAPE.teeth, weight: 1 };
  if (/[0-9]/.test(letter)) return { shape: SHAPE.mid, weight: 3 };
  return { shape: SHAPE.small, weight: 1 };
}

/** What is actually read out of a reply: no code blocks, links or markup. */
export function spokenText(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/g, " ")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

/** The text's shapes spread over `windows` sounding windows. */
function fromText(text: string, windows: number): number[] {
  const units = [...text.replace(/ /g, "")].map(unit);
  const total = units.reduce((sum, u) => sum + u.weight, 0);
  const shapes: number[] = [];
  let next = 0;
  let passed = 0;
  for (let w = 0; w < windows && units.length; w += 1) {
    const until = ((w + 1) / windows) * total;
    const here: Unit[] = [];
    // A letter belongs to the window its middle falls in.
    while (next < units.length && passed + units[next].weight / 2 < until) {
      here.push(units[next]);
      passed += units[next].weight;
      next += 1;
    }
    if (!here.length) shapes.push(shapes[w - 1] ?? SHAPE.small);
    // Lips closing on m/b/p is what the eye catches, so it is never skipped.
    else if (here.some((u) => u.shape === SHAPE.closed)) shapes.push(SHAPE.closed);
    else shapes.push(here.reduce((a, b) => (b.weight > a.weight ? b : a)).shape);
  }
  return shapes;
}

function fromSound(level: number, bright: number): number {
  if (bright > HISS) return SHAPE.teeth;
  if (level >= LOUD) return SHAPE.wide;
  if (bright < DARK) return SHAPE.round;
  return level >= SOFT ? SHAPE.mid : SHAPE.small;
}

export function shapesFor(heard: Heard, text = ""): number[] {
  const voiced = heard.levels.map((level) => level > FLOOR);
  const count = voiced.filter(Boolean).length;
  // The engine reads only the first part of a long reply: do not squeeze the
  // whole of it into the clip.
  const said = spokenText(text).replace(/ /g, "").slice(0, Math.ceil((count * STEP_MS * CHARS_PER_SECOND * 1.4) / 1000));
  const words = fromText(said, count);
  let at = 0;
  return heard.levels.map((level, i) => {
    if (!voiced[i]) return SHAPE.closed;
    const shape = words.length ? words[at++] : fromSound(level, heard.bright[i] ?? 0.3);
    // A quiet syllable does not drop the jaw.
    if (level < SOFT && (shape === SHAPE.wide || shape === SHAPE.mid)) return SHAPE.small;
    return shape;
  });
}

/** Text with no audio to measure (the local pipeline plays through mpv). */
export function shapesFromText(text: string): number[] {
  return spokenText(text)
    .split(" ")
    .filter(Boolean)
    .flatMap((word) => [
      ...fromText(word, Math.max(1, Math.round((word.length / CHARS_PER_SECOND) * (1000 / STEP_MS)))),
      SHAPE.closed,
    ]);
}

/** One step of movement per tick: closed to wide passes through half open. */
export function ease(from: number, to: number): number {
  if (to === SHAPE.wide && (from === SHAPE.closed || from === SHAPE.small)) return SHAPE.mid;
  if (from === SHAPE.wide && to === SHAPE.small) return SHAPE.mid;
  return to;
}
