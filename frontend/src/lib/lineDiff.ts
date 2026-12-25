import { diffArrays } from "diff";

export interface DiffLine {
  kind: "same" | "removed" | "added" | "gap";
  text: string;
}

// The time grows with the note's lines times the changed ones: this many keep
// it short of a second, and nobody reads more.
const MOST_CHANGED = 2000;

/** How `after` differs from `before`, line by line, with `context` unchanged
 * lines around each change; a `gap` stands for the ones left out. Empty when
 * nothing differs, null when too much does to compare. */
export function lineDiff(
  before: string,
  after: string,
  context = 2,
): DiffLine[] | null {
  const parts = diffArrays(before.split("\n"), after.split("\n"), {
    maxEditLength: MOST_CHANGED,
  });
  if (parts === undefined) return null;
  if (parts.every((part) => !part.added && !part.removed)) return [];
  const lines: DiffLine[] = [];
  const add = (kind: DiffLine["kind"], texts: string[]) => {
    for (const text of texts) lines.push({ kind, text });
  };
  parts.forEach(({ added, removed, value }, index) => {
    if (added || removed) {
      add(added ? "added" : "removed", value);
      return;
    }
    const head = index === 0 ? 0 : context;
    const tail = index === parts.length - 1 ? 0 : context;
    if (value.length <= head + tail) {
      add("same", value);
      return;
    }
    add("same", value.slice(0, head));
    lines.push({ kind: "gap", text: "" });
    add("same", value.slice(value.length - tail));
  });
  return lines;
}
