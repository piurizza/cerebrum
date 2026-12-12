import { describe, expect, it } from "vitest";
import { ACCESS_LADDER, atLeast } from "./accessLadder";

describe("atLeast", () => {
  it("orders none, read, propose, write, maintainer, owner", () => {
    expect(ACCESS_LADDER).toEqual([
      "none",
      "read",
      "propose",
      "write",
      "maintainer",
      "owner",
    ]);
  });

  it("includes every level below the one held", () => {
    expect(atLeast("owner", "read")).toBe(true);
    expect(atLeast("maintainer", "write")).toBe(true);
    expect(atLeast("write", "write")).toBe(true);
    expect(atLeast("propose", "write")).toBe(false);
    expect(atLeast("read", "propose")).toBe(false);
    expect(atLeast("write", "owner")).toBe(false);
  });

  it("never counts an unknown level as enough", () => {
    expect(atLeast(undefined, "read")).toBe(false);
  });
});
