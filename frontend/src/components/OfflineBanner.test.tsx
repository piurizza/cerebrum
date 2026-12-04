import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { formatTimestamp } from "../lib/formatDate";
import { MAIN_VAULT, type VaultRef } from "../lib/vaultRef";

const mockUseOffline =
  vi.fn<() => { isOffline: boolean; lastSyncedAt: string | null }>();
// The time stored for each vault, by name ("" for the main vault).
let syncedAtByVault: Record<string, string> = {};
vi.mock("../context/OfflineContext", () => ({
  useOffline: () => {
    const { isOffline, lastSyncedAt } = mockUseOffline();
    return {
      isOffline,
      lastSyncedAt: (vault: VaultRef) =>
        vault === MAIN_VAULT ? lastSyncedAt : (syncedAtByVault[vault] ?? null),
    };
  },
}));
let mockVault: VaultRef = MAIN_VAULT;
vi.mock("../context/VaultContext", () => ({
  useVault: () => mockVault,
}));

import { OfflineBanner } from "./OfflineBanner";

// Regression coverage for review finding #3 (2026-08-31 code review): this
// file did not exist before -- the entire R5 offline-signal component had
// no test, across all three of its render branches (hidden while online,
// stale-since copy, and the no-sync-yet fallback).
beforeEach(() => {
  mockVault = MAIN_VAULT;
  syncedAtByVault = {};
});

describe("OfflineBanner (R5)", () => {
  it("renders nothing while online", () => {
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: null });

    const { container } = render(<OfflineBanner />);

    expect(container).toBeEmptyDOMElement();
  });

  it("shows the formatted last-synced time when offline with a prior sync", () => {
    const lastSyncedAt = "2026-08-15T01:53:00.000Z";
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt });

    render(<OfflineBanner />);

    const banner = screen.getByRole("status");
    expect(banner).toHaveTextContent(
      `Offline -- showing notes as of ${formatTimestamp(lastSyncedAt)}`,
    );
  });

  it("shows the no-sync-yet copy when offline before any sync has completed", () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });

    render(<OfflineBanner />);

    expect(screen.getByRole("status")).toHaveTextContent(
      "Offline -- some notes may be unavailable",
    );
  });

  it("shows the current vault's own last-synced time (R11)", () => {
    const mainSyncedAt = "2026-08-15T01:53:00.000Z";
    const workSyncedAt = "2026-08-16T09:30:00.000Z";
    syncedAtByVault = { work: workSyncedAt };
    mockVault = "work";
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: mainSyncedAt });

    render(<OfflineBanner />);

    expect(screen.getByRole("status")).toHaveTextContent(
      `Offline -- showing notes as of ${formatTimestamp(workSyncedAt)}`,
    );
  });

  it("says a vault never synced on this device is not available offline yet", () => {
    mockVault = "work";
    mockUseOffline.mockReturnValue({
      isOffline: true,
      lastSyncedAt: "2026-08-15T01:53:00.000Z",
    });

    render(<OfflineBanner />);

    expect(screen.getByRole("status")).toHaveTextContent("Not available offline yet");
  });
});
