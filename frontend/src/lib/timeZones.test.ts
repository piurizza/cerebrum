import { afterEach, describe, expect, it, vi } from "vitest";
import { supportedTimeZones } from "./timeZones";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("supportedTimeZones", () => {
  it("lists the browser's zones, sorted, with UTC once", () => {
    vi.spyOn(Intl, "supportedValuesOf").mockReturnValue([
      "Europe/Rome",
      "America/New_York",
      "UTC",
    ]);
    expect(supportedTimeZones()).toEqual(["America/New_York", "Europe/Rome", "UTC"]);
  });

  it("adds UTC when the browser leaves it out", () => {
    vi.spyOn(Intl, "supportedValuesOf").mockReturnValue(["Europe/Rome"]);
    expect(supportedTimeZones()).toEqual(["Europe/Rome", "UTC"]);
  });

  it("falls back to UTC when the browser cannot list zones", () => {
    vi.spyOn(Intl, "supportedValuesOf").mockImplementation(() => {
      throw new RangeError("unsupported");
    });
    expect(supportedTimeZones()).toEqual(["UTC"]);
  });
});
