// @vitest-environment node
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { formatDate } from "./dateFormat";

const cases = JSON.parse(
  readFileSync(new URL("../../../fixtures/date-format.json", import.meta.url), "utf-8"),
) as { format: string; text: string }[];

describe("formatDate", () => {
  it.each(cases)("writes $format as the server does", ({ format, text }) => {
    expect(formatDate(format, new Date(2026, 8, 5, 8, 4), "en-US")).toBe(text);
  });

  it("gives a long word that is almost a date back at once", () => {
    const word = `${"M".repeat(90)}x`;
    expect(formatDate(word, new Date(2026, 8, 5))).toBe(word);
  });

  it.each([
    ["ja", "10月"],
    ["fa", "اکتبر"],
    ["ru", "октября"],
  ])("has a month's name in %s", (locale, name) => {
    expect(formatDate("MMMM", new Date(2026, 9, 5), locale)).toBe(name);
  });

  it("has a short name where the language writes a number in a date", () => {
    expect(formatDate("MMM", new Date(2026, 9, 5), "cs")).toMatch(/\p{L}/u);
  });

  it("uses the names of the browser's language", () => {
    expect(formatDate("dddd D MMMM", new Date(2026, 8, 5), "it")).toBe(
      "sabato 5 settembre",
    );
  });
});
