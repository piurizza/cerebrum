import { describe, expect, it } from "vitest";
import { lineDiff } from "./lineDiff";

const SIGNS = { same: " ", removed: "-", added: "+", gap: "~" };

function shown(before: string, after: string): string[] {
  return (lineDiff(before, after, 1) ?? []).map(
    (line) => `${SIGNS[line.kind]}${line.text}`,
  );
}

describe("lineDiff", () => {
  it("is empty for the same text", () => {
    expect(shown("a\nb\n", "a\nb\n")).toEqual([]);
  });

  it("shows a change with the lines around it", () => {
    expect(shown("1\n2\n3\n4\n5", "1\n2\nthree\n4\n5")).toEqual([
      "~",
      " 2",
      "-3",
      "+three",
      " 4",
      "~",
    ]);
  });

  it("repeats no line between two close changes", () => {
    expect(shown("a\nb\nc", "A\nb\nC")).toEqual(["-a", "+A", " b", "-c", "+C"]);
    expect(shown("a\nb\nc\nd", "A\nb\nc\nD")).toEqual([
      "-a",
      "+A",
      " b",
      " c",
      "-d",
      "+D",
    ]);
  });

  it("shows added and removed ends", () => {
    expect(shown("a", "a\nb")).toEqual([" a", "+b"]);
    expect(shown("a\nb", "b")).toEqual(["-a", " b"]);
  });

  it("compares a long note with two distant edits at once", () => {
    // A blank line after each paragraph made another algorithm take 44 s.
    const lines = Array.from({ length: 8000 }, (_, i) => (i % 2 ? "" : `line ${i}`));
    const edited = lines.with(10, "first").with(7990, "last");
    const started = performance.now();
    const diff = lineDiff(lines.join("\n"), edited.join("\n"), 0);
    expect(performance.now() - started).toBeLessThan(2000);
    expect(diff?.filter((line) => line.kind === "added").map((l) => l.text)).toEqual([
      "first",
      "last",
    ]);
  });

  it("gives up on two long texts with little in common", () => {
    const text = (word: string) =>
      Array.from({ length: 5000 }, (_, i) => `${word} ${i}`).join("\n");
    expect(lineDiff(text("a"), text("b"))).toBeNull();
  });
});
