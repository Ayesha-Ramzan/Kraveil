import assert from "node:assert/strict";
import { test } from "node:test";

import { BOOT_SCRIPT, DEFAULT_THEME, THEME_KEY, parseTheme, readTheme } from "./theme.ts";

test("light is the default and only an exact dark is dark", () => {
  assert.equal(DEFAULT_THEME, "light");
  assert.equal(parseTheme("dark"), "dark");
  for (const v of ["light", "", "Dark", "DARK", null, undefined, 1, {}, "darkness"]) {
    assert.equal(parseTheme(v), "light");
  }
});

test("readTheme reads the attribute on <html>, falling back to light", () => {
  const doc = (v: string | null) =>
    ({ documentElement: { getAttribute: () => v } }) as unknown as Pick<Document, "documentElement">;
  assert.equal(readTheme(doc("dark")), "dark");
  assert.equal(readTheme(doc("light")), "light");
  assert.equal(readTheme(doc(null)), "light");
  assert.equal(readTheme(undefined), "light");
});

test("the boot script sets the stored theme and survives blocked storage", () => {
  const run = (stored: string | null, throws = false) => {
    let attr = "";
    const fake = {
      localStorage: {
        getItem: (k: string) => {
          assert.equal(k, THEME_KEY);
          if (throws) throw new Error("blocked");
          return stored;
        },
      },
      document: { documentElement: { setAttribute: (_: string, v: string) => (attr = v) } },
    };
    new Function("localStorage", "document", BOOT_SCRIPT)(fake.localStorage, fake.document);
    return attr;
  };
  assert.equal(run("dark"), "dark");
  assert.equal(run("light"), "light");
  assert.equal(run(null), "light");
  assert.equal(run("junk"), "light");
  // Storage throws: the attribute is left to the server-rendered default (light).
  assert.equal(run(null, true), "");
});
