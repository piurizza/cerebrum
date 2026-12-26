import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Note } from "../types/note";
import {
  isDraftRemoval,
  loadDraft,
  moveDrafts,
  removeAllDrafts,
  removeDraft,
  restoreDraft,
  saveDraft,
} from "./drafts";

let user: string | null = "1";
vi.mock("../api/client", () => ({ signedInUser: () => user }));

const draft = { text: "mine", base: "note", version: "v" };

describe("drafts", () => {
  beforeEach(() => {
    window.localStorage.clear();
    user = "1";
  });

  it("keeps one for each note and vault", () => {
    saveDraft(null, "a.md", draft);
    saveDraft("work", "a.md", { ...draft, text: "other" });
    expect(loadDraft(null, "a.md")).toMatchObject(draft);
    expect(loadDraft("work", "a.md")?.text).toBe("other");
    removeDraft(null, "a.md");
    expect(loadDraft(null, "a.md")).toBeNull();
    expect(loadDraft("work", "a.md")).not.toBeNull();
  });

  it("keeps each account's apart", () => {
    saveDraft(null, "a.md", draft);
    user = "2";
    expect(loadDraft(null, "a.md")).toBeNull();
    removeDraft(null, "a.md");
    user = "1";
    expect(loadDraft(null, "a.md")).not.toBeNull();
    user = null; // Offline: the last one here.
    expect(loadDraft(null, "a.md")).not.toBeNull();
    removeAllDrafts();
    expect(saveDraft(null, "a.md", draft)).toBe(false);
  });

  it("follows a folder that moved", () => {
    for (const path of ["x/a.md", "x/stays.md", "xy/b.md"]) {
      saveDraft("work", path, draft);
    }
    moveDrafts("work", "x", "y/z", ["x/stays.md"]);
    const found = ["y/z/a.md", "x/a.md", "x/stays.md", "xy/b.md"].map(
      (path) => loadDraft("work", path) !== null,
    );
    expect(found).toEqual([true, false, true, true]);
  });

  it("tells another tab's removal of a note's draft from a logout", () => {
    saveDraft(null, "a.md", draft);
    const key = Object.keys(window.localStorage).find((one) => one.endsWith("/a.md"));
    const removal = new StorageEvent("storage", { key, newValue: null });
    expect(isDraftRemoval(removal, null, "a.md")).toBe(true);
    expect(isDraftRemoval(removal, null, "b.md")).toBe(false);
    const change = new StorageEvent("storage", { key, newValue: "{}" });
    expect(isDraftRemoval(change, null, "a.md")).toBe(false);
    removeAllDrafts();
    expect(isDraftRemoval(removal, null, "a.md")).toBe(false);
  });

  it("never saves over a newer note unasked", () => {
    const note = { content: "newer", version: "v2" } as Note;
    const old = { ...draft, version: undefined, savedAt: "" };
    expect(restoreDraft(old, note)).toMatchObject({ text: "mine", version: "unknown" });
  });

  it("removes them all, and nothing else", () => {
    window.localStorage.setItem("other", "1");
    saveDraft(null, "a.md", draft);
    saveDraft("work", "b.md", draft);
    removeAllDrafts();
    expect(Object.keys(window.localStorage)).toEqual(["other"]);
  });

  it("gets over a full storage and broken data", () => {
    window.localStorage.setItem("cerebrum:draft:1//a.md", "{");
    expect(loadDraft(null, "a.md")).toBeNull();
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    expect(saveDraft(null, "a.md", draft)).toBe(false);
    full.mockRestore();
  });
});
