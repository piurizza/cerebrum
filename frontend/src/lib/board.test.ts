import { describe, expect, it } from "vitest";
import { cardFileName, newCardText } from "./board";

describe("cardFileName", () => {
  it.each([
    ["Buy a disk", "tasks/Buy a disk.md"],
    ["a/b: c?", "tasks/a b c.md"],
    ["../..", ".md"],
    ["  ", ".md"],
    ["CON", "tasks/Task CON.md"],
    ["aux.x", "tasks/Task aux.x.md"],
    ["console", "tasks/console.md"],
    ["я".repeat(150), `tasks/${"я".repeat(100)}.md`],
    ["😀".repeat(75), `tasks/${"😀".repeat(50)}.md`],
  ])("%s", (title, path) => {
    expect(cardFileName(title)).toBe(path);
  });
});

describe("newCardText", () => {
  it("has what the board looks for, quoted", () => {
    const board = {
      card_properties: { type: "task", project: "web" },
      card_tags: ["work"],
      group_by: "status",
    };
    expect(newCardText('Say "hi": now', board, "todo")).toBe(
      '---\ntitle: "Say \\"hi\\": now"\ntype: "task"\nproject: "web"\nstatus: "todo"\ntags: ["work"]\n---\n',
    );
    // As the server compares names: a second `status` would be another key.
    const same = { ...board, card_properties: { status: "doing" }, group_by: "Status" };
    expect(newCardText("a", same, "todo")).not.toContain("todo");
    expect(newCardText("a", { ...board, card_tags: [] }, null)).toBe(
      '---\ntitle: "a"\ntype: "task"\nproject: "web"\n---\n',
    );
  });
});
