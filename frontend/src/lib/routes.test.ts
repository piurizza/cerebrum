// @vitest-environment node
import { describe, expect, it } from "vitest";
import { noteRoute, parseVaultPath, vaultRoute } from "./routes";
import { MAIN_VAULT } from "./vaultRef";

describe("vaultRoute", () => {
  it("keeps the main vault's bare addresses", () => {
    expect(vaultRoute(MAIN_VAULT, "/")).toBe("/");
    expect(vaultRoute(MAIN_VAULT, "/graph")).toBe("/graph");
    expect(vaultRoute(MAIN_VAULT, "/tasks")).toBe("/tasks");
  });

  it("puts any other vault under /v/<name>/", () => {
    expect(vaultRoute("work", "/")).toBe("/v/work/");
    expect(vaultRoute("work", "/graph")).toBe("/v/work/graph");
    expect(vaultRoute("work", "/tasks")).toBe("/v/work/tasks");
  });

  it("encodes the vault name", () => {
    expect(vaultRoute("a b", "/")).toBe("/v/a%20b/");
  });
});

describe("noteRoute", () => {
  it("links a main-vault note at /notes/...", () => {
    expect(noteRoute(MAIN_VAULT, "daily/a b.md")).toBe("/notes/daily/a%20b.md");
  });

  it("links an extra vault's note under its vault", () => {
    expect(noteRoute("work", "a.md")).toBe("/v/work/notes/a.md");
  });
});

describe("parseVaultPath", () => {
  it("reads a bare address as the main vault's", () => {
    expect(parseVaultPath("/notes/a.md")).toEqual({ name: null, rest: "/notes/a.md" });
    expect(parseVaultPath("/")).toEqual({ name: null, rest: "/" });
    expect(parseVaultPath("/settings")).toEqual({ name: null, rest: "/settings" });
  });

  it("reads the vault name and the rest of a /v/ address", () => {
    expect(parseVaultPath("/v/work/notes/a.md")).toEqual({
      name: "work",
      rest: "/notes/a.md",
    });
    expect(parseVaultPath("/v/work/")).toEqual({ name: "work", rest: "/" });
    expect(parseVaultPath("/v/work")).toEqual({ name: "work", rest: "/" });
    expect(parseVaultPath("/v/a%20b/graph")).toEqual({ name: "a b", rest: "/graph" });
  });

  it("round-trips what vaultRoute builds", () => {
    expect(parseVaultPath(noteRoute("work", "x/y.md"))).toEqual({
      name: "work",
      rest: "/notes/x/y.md",
    });
  });
});
