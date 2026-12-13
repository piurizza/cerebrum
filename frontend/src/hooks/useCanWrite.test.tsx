import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT, type VaultRef } from "../lib/vaultRef";
import {
  loadVaultSettings,
  resetVaultFoldersForTests,
  VAULT_SETTINGS_KEY,
} from "../lib/vaultSettings";

const { mockGetVaultSettings } = vi.hoisted(() => ({ mockGetVaultSettings: vi.fn() }));
vi.mock("../api/client", () => ({ getVaultSettings: mockGetVaultSettings }));

// Shaped like the real context: `lastSyncedAt` is a per-vault lookup.
const mockUseOffline =
  vi.fn<
    () => { isOffline: boolean; lastSyncedAt: (vault: VaultRef) => string | null }
  >();
vi.mock("../context/OfflineContext", () => ({
  useOffline: () => mockUseOffline(),
}));

// The main vault with no list loaded yet, as outside a provider, unless a
// test gives one.
const mockUseVaults =
  vi.fn<
    () => {
      vault: VaultRef;
      vaults: VaultInfo[];
      shownName: string | null;
      unavailable: boolean;
    }
  >();
vi.mock("../context/VaultContext", () => ({
  useVaults: () => mockUseVaults(),
}));

const neverSynced = () => null;

import { makeVaultInfo } from "../test/renderWithVault";
import type { VaultInfo, VaultRole } from "../types/vault";
import {
  useCanEdit,
  useCanWrite,
  useVaultNoDirectWrite,
  useVaultReadOnly,
} from "./useCanWrite";

type VaultState = "writable" | "read-only" | "unknown";

function seedVault(state: VaultState) {
  if (state !== "unknown") {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ read_only: state === "read-only" }),
    );
  }
  resetVaultFoldersForTests();
}

beforeEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
  mockGetVaultSettings.mockReset();
  mockUseOffline.mockReset();
  mockUseVaults.mockReset();
  mockUseVaults.mockReturnValue({
    vault: MAIN_VAULT,
    vaults: [],
    shownName: null,
    unavailable: false,
  });
});

afterEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
});

describe("useCanWrite", () => {
  // Unknown (vault settings not resolved yet, nothing cached) counts as
  // writable -- the server 403s regardless, and a failed first request
  // must not lock writes for the whole session.
  it.each<[boolean, VaultState, boolean]>([
    [false, "writable", true],
    [false, "read-only", false],
    [false, "unknown", true],
    [true, "writable", false],
    [true, "read-only", false],
    [true, "unknown", false],
  ])("isOffline=%s, vault %s -> canWrite=%s", (isOffline, vault, expected) => {
    mockUseOffline.mockReturnValue({ isOffline, lastSyncedAt: neverSynced });
    seedVault(vault);

    const { result } = renderHook(() => useCanWrite());

    expect(result.current).toBe(expected);
  });

  it("re-renders when the vault settings load reports read-only", async () => {
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: neverSynced });
    mockGetVaultSettings.mockResolvedValue({ read_only: true });

    const { result } = renderHook(() => ({
      canWrite: useCanWrite(),
      vaultReadOnly: useVaultReadOnly(),
    }));
    expect(result.current).toEqual({ canWrite: true, vaultReadOnly: false });

    await act(async () => {
      await loadVaultSettings(MAIN_VAULT);
    });

    expect(result.current).toEqual({ canWrite: false, vaultReadOnly: true });
  });
});

describe("useVaultReadOnly", () => {
  function openVault(vaults: VaultInfo[]) {
    mockUseVaults.mockReturnValue({
      vault: "work",
      vaults,
      shownName: "work",
      unavailable: false,
    });
  }

  it("is true when the list says this account may only read the vault", () => {
    openVault([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work", { role: "read" }),
    ]);

    const { result } = renderHook(() => useVaultReadOnly());

    // The vault itself is writable (`read_only` false): the role decides.
    expect(result.current).toBe(true);
  });

  it("is false while the vault list isn't loaded yet", () => {
    openVault([]);

    const { result } = renderHook(() => useVaultReadOnly());

    expect(result.current).toBe(false);
  });

  it("is false for a vault this account may write", () => {
    openVault([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work", { role: "write" }),
    ]);

    const { result } = renderHook(() => useVaultReadOnly());

    expect(result.current).toBe(false);
  });
});

describe("access levels", () => {
  function openVault(role: VaultRole) {
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: neverSynced });
    mockUseVaults.mockReturnValue({
      vault: "work",
      vaults: [makeVaultInfo("work", { role })],
      shownName: "work",
      unavailable: false,
    });
  }

  // [role, read-only, no direct write, can edit, can write]
  it.each<[VaultRole, boolean, boolean, boolean, boolean]>([
    ["read", true, true, false, false],
    ["propose", false, true, true, false],
    ["write", false, false, true, true],
    ["maintainer", false, false, true, true],
    ["owner", false, false, true, true],
  ])("%s: readOnly=%s noDirectWrite=%s canEdit=%s canWrite=%s", (role, ...expected) => {
    openVault(role);

    const { result } = renderHook(() => [
      useVaultReadOnly(),
      useVaultNoDirectWrite(),
      useCanEdit(),
      useCanWrite(),
    ]);

    expect(result.current).toEqual(expected);
  });

  it("offline, nothing can be attempted whatever the level", () => {
    openVault("owner");
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: neverSynced });

    const { result } = renderHook(() => [useCanEdit(), useCanWrite()]);

    expect(result.current).toEqual([false, false]);
  });

  it("a read-only vault stays read-only for a level that would write", () => {
    openVault("owner");
    mockUseVaults.mockReturnValue({
      vault: MAIN_VAULT,
      vaults: [makeVaultInfo("default", { is_default: true, role: "owner" })],
      shownName: null,
      unavailable: false,
    });
    seedVault("read-only");

    const { result } = renderHook(() => [
      useVaultReadOnly(),
      useVaultNoDirectWrite(),
      useCanEdit(),
    ]);

    expect(result.current).toEqual([true, true, false]);
  });
});
