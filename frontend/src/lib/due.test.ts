import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { describeDue, splitDue } from "./due";

describe("splitDue", () => {
  it.each([
    ["Backup due 2026-12-20", "Backup", "2026-12-20"],
    ["Backup Due: 2026-12-20 ", "Backup", "2026-12-20"],
    ["Backup 📅 2026-12-20", "Backup", "2026-12-20"],
  ])("takes the day off the end of %j", (text, rest, due) => {
    expect(splitDue(text)).toEqual({ text: rest, due });
  });

  it.each([
    "Residue 2026-12-20",
    "Move what is due 2026-12-20 to Ann",
    "due 2026-12-20",
    "Backup due 2026-02-30",
    "Backup due soon",
  ])("leaves %j as it is", (text) => {
    expect(splitDue(text)).toEqual({ text, due: null });
  });
});

describe("describeDue", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: new Date(2026, 11, 26, 23, 30) });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("goes by the local day", () => {
    expect(describeDue("2026-12-26", false)).toEqual({
      text: "Due today",
      isLate: false,
    });
    expect(describeDue("2026-12-25", false).text).toMatch(/^Overdue: .*2026/);
    expect(describeDue("2026-12-25", false).isLate).toBe(true);
    expect(describeDue("2026-12-27", false).text).toMatch(/^Due .*2026/);
  });

  it("isn't late once it is done", () => {
    expect(describeDue("2026-12-25", true)).toMatchObject({ isLate: false });
  });

  it("shows what isn't a date as it is", () => {
    expect(describeDue("next week", false)).toEqual({
      text: "Due next week",
      isLate: false,
    });
  });
});
