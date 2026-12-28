import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VAULTS_KEY, type VaultRef } from "../lib/vaultRef";
import { resetVaultFoldersForTests } from "../lib/vaultSettings";
import { setNavigatorOnLine } from "../test/factories";
import { makeVaultInfo, renderWithVault } from "../test/renderWithVault";
import type { VaultInfo } from "../types/vault";

const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
const mockGetVaultSettings = vi.fn<(vault: VaultRef) => Promise<unknown>>();
vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    listVaults: () => mockListVaults(),
    getVaultSettings: (vault: VaultRef) => mockGetVaultSettings(vault),
  };
});

import { VaultUnavailableBanner } from "../components/VaultUnavailableBanner";
import { useVault, useVaults } from "./VaultContext";

const MAIN = makeVaultInfo("default", { is_default: true });
const WORK = makeVaultInfo("work");

function Probe() {
  const vault = useVault();
  const { shownName } = useVaults();
  return (
    <p>
      vault: {vault ?? "main"}, shown: {shownName ?? "none"}
    </p>
  );
}

function UnavailableProbe() {
  const vault = useVault();
  const { unavailable } = useVaults();
  return (
    <p>
      {vault ?? "main"}, unavailable: {unavailable ? "yes" : "no"}
    </p>
  );
}

function never<T>(): Promise<T> {
  return new Promise<T>(() => {});
}

function cacheVaults(vaults: VaultInfo[]) {
  window.localStorage.setItem(VAULTS_KEY, JSON.stringify(vaults));
}

beforeEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
  mockListVaults.mockReset();
  mockGetVaultSettings.mockReset();
  mockGetVaultSettings.mockResolvedValue({ read_only: false });
  setNavigatorOnLine(true);
  document.title = "Cerebrum";
});

afterEach(() => {
  window.localStorage.clear();
  setNavigatorOnLine(true);
});

describe("VaultProvider on a bare address", () => {
  it("is the main vault at once, without waiting for the vault list (R2)", () => {
    mockListVaults.mockReturnValue(never());

    renderWithVault(<Probe />, { path: "/notes/a.md" });

    expect(screen.getByText("vault: main, shown: none")).toBeInTheDocument();
  });

  it("still renders /notes/a.md when the list fails and none is cached", async () => {
    mockListVaults.mockRejectedValue(new TypeError("Failed to fetch"));

    renderWithVault(<Probe />, { path: "/notes/a.md" });

    await waitFor(() => expect(mockListVaults).toHaveBeenCalled());
    expect(screen.getByText("vault: main, shown: none")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("names no vault and leaves the title alone with a single vault (AE2)", async () => {
    mockListVaults.mockResolvedValue([MAIN]);

    renderWithVault(<Probe />, { path: "/" });

    await waitFor(() => expect(window.localStorage.getItem(VAULTS_KEY)).not.toBeNull());
    expect(screen.getByText("vault: main, shown: none")).toBeInTheDocument();
    expect(document.title).toBe("Cerebrum");
  });

  it("names the main vault in the title once there are two", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<Probe />, { path: "/" });

    expect(await screen.findByText("vault: main, shown: default")).toBeInTheDocument();
    // An effect sets it, after the page shows the name.
    await waitFor(() => expect(document.title).toBe("default - Cerebrum"));
  });
});

describe("VaultProvider on a /v/<name>/ address", () => {
  it("shows a loading state while the list is pending and none is cached", () => {
    mockListVaults.mockReturnValue(never());

    renderWithVault(<Probe />, { path: "/v/work/" });

    expect(screen.getByText("Loading...")).toBeInTheDocument();
    expect(screen.queryByText(/vault:/)).toBeNull();
  });

  it("opens the vault from the cached list while this session's list is pending", () => {
    cacheVaults([MAIN, WORK]);
    mockListVaults.mockReturnValue(never());

    renderWithVault(<Probe />, { path: "/v/work/notes/a.md" });

    expect(screen.getByText("vault: work, shown: work")).toBeInTheDocument();
    expect(document.title).toBe("work - Cerebrum");
  });

  it("opens the vault from the cached list when the list can't be loaded", async () => {
    cacheVaults([MAIN, WORK]);
    mockListVaults.mockRejectedValue(new TypeError("Failed to fetch"));

    renderWithVault(<Probe />, { path: "/v/work/" });

    await waitFor(() => expect(mockListVaults).toHaveBeenCalled());
    expect(screen.getByText("vault: work, shown: work")).toBeInTheDocument();
  });

  it("opens the vault once the list arrives, and remembers the list", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<Probe />, { path: "/v/work/" });

    expect(await screen.findByText("vault: work, shown: work")).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(VAULTS_KEY) ?? "[]")).toEqual([
      MAIN,
      WORK,
    ]);
  });

  it("loads that vault's own settings", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<Probe />, { path: "/v/work/" });

    await waitFor(() => expect(mockGetVaultSettings).toHaveBeenCalledWith("work"));
  });

  it("offers Retry when the list fails and none is cached, then opens the vault", async () => {
    mockListVaults.mockRejectedValueOnce(new Error("Server error"));
    mockListVaults.mockResolvedValueOnce([MAIN, WORK]);

    renderWithVault(<Probe />, { path: "/v/work/" });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The list of vaults couldn't be loaded.",
    );
    expect(screen.queryByText("Vault not found")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("vault: work, shown: work")).toBeInTheDocument();
  });

  it("says the vault isn't available offline when offline with no cached list", async () => {
    setNavigatorOnLine(false);
    mockListVaults.mockRejectedValue(new TypeError("Failed to fetch"));

    renderWithVault(<Probe />, { path: "/v/work/" });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This vault isn't available offline.",
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("says Vault not found, linking the main vault, when the loaded list lacks it", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<Probe />, { path: "/v/nope/notes/a.md" });

    expect(
      await screen.findByRole("heading", { name: "Vault not found" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the main vault" })).toHaveAttribute(
      "href",
      "/",
    );
  });

  it("never says Vault not found from a cached list alone", async () => {
    cacheVaults([MAIN]);
    let answer!: (vaults: VaultInfo[]) => void;
    mockListVaults.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );

    renderWithVault(<Probe />, { path: "/v/work/" });

    expect(screen.getByText("Loading...")).toBeInTheDocument();
    expect(screen.queryByText("Vault not found")).toBeNull();

    await act(async () => answer([MAIN, WORK]));

    expect(screen.getByText("vault: work, shown: work")).toBeInTheDocument();
  });

  // The cached list is from an earlier session: a vault only in it was
  // never opened from the server's say-so in this one.
  it("says Vault not found when only the cached list had it and the first loaded list lacks it", async () => {
    cacheVaults([MAIN, WORK]);
    let answer!: (vaults: VaultInfo[]) => void;
    mockListVaults.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );

    renderWithVault(<UnavailableProbe />, { path: "/v/work/" });
    expect(screen.getByText("work, unavailable: no")).toBeInTheDocument();

    await act(async () => answer([MAIN]));

    expect(
      screen.getByRole("heading", { name: "Vault not found" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/unavailable:/)).toBeNull();
  });

  it("marks a vault opened from a loaded list unavailable once a later list drops it", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<UnavailableProbe />, { path: "/v/work/" });
    expect(await screen.findByText("work, unavailable: no")).toBeInTheDocument();

    // Asked again when the connection comes back.
    mockListVaults.mockResolvedValue([MAIN]);
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    expect(await screen.findByText("work, unavailable: yes")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Vault not found" })).toBeNull();
  });

  it("redirects the main vault's /v/ address to its bare one", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    const { router } = renderWithVault(<Probe />, {
      path: "/v/default/notes/a.md?line=3",
    });

    await waitFor(() => expect(router.state.location.pathname).toBe("/notes/a.md"));
    expect(router.state.location.search).toBe("?line=3");
    expect(await screen.findByText("vault: main, shown: default")).toBeInTheDocument();
  });
});

// KTD15: the main vault hidden from this account.
describe("VaultProvider without the main vault", () => {
  const SALES = makeVaultInfo("sales");
  const HR = makeVaultInfo("hr");

  it("keeps Settings, working in the first listed vault", async () => {
    mockListVaults.mockResolvedValue([SALES, HR]);

    const { router } = renderWithVault(<Probe />, { path: "/settings" });

    expect(await screen.findByText("vault: sales, shown: sales")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/settings");
  });

  it("keeps the main vault's page under the banner when a later list drops it", async () => {
    mockListVaults.mockResolvedValue([MAIN, SALES]);
    const { router } = renderWithVault(
      <>
        <VaultUnavailableBanner />
        <UnavailableProbe />
      </>,
      { path: "/notes/a.md" },
    );
    await waitFor(() => expect(window.localStorage.getItem(VAULTS_KEY)).not.toBeNull());

    mockListVaults.mockResolvedValue([SALES]);
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    expect(await screen.findByText("main, unavailable: yes")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/notes/a.md");
    expect(screen.getByRole("link", { name: "Go to sales" })).toHaveAttribute(
      "href",
      "/v/sales/",
    );
  });

  it("does not redirect on a cached list alone", () => {
    cacheVaults([SALES]);
    mockListVaults.mockReturnValue(never());

    const { router } = renderWithVault(<Probe />, { path: "/" });

    expect(screen.getByText("vault: main, shown: none")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
  });
});

describe("VaultProvider while a vault is indexing", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks for the list every 2 seconds until no vault is indexing", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const indexing = makeVaultInfo("support", {
      status: "indexing",
      source: "runtime",
    });
    mockListVaults.mockResolvedValue([MAIN, indexing]);

    renderWithVault(<UnavailableProbe />, { path: "/v/support/" });
    expect(await screen.findByText("support, unavailable: no")).toBeInTheDocument();
    expect(mockListVaults).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(2);

    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("support", { source: "runtime" }),
    ]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(3);

    // Nothing indexing any more: no further requests.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(3);
  });

  it("never polls when no vault is indexing", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<UnavailableProbe />, { path: "/v/work/" });
    expect(await screen.findByText("work, unavailable: no")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(1);
  });

  it("shows the indexing message on an indexing vault, and none once it is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("support", { status: "indexing", source: "runtime" }),
    ]);

    renderWithVault(<VaultUnavailableBanner />, { path: "/v/support/" });
    expect(await screen.findByRole("status")).toHaveTextContent(/still indexing/i);

    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("support", { source: "runtime" }),
    ]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.queryByText(/still indexing/i)).toBeNull();
  });

  it("keeps today's banner for an unavailable vault", async () => {
    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("work", { ok: false, unavailable_reason: "folder missing" }),
    ]);

    renderWithVault(<VaultUnavailableBanner />, { path: "/v/work/" });
    await waitFor(() => expect(mockListVaults).toHaveBeenCalled());
    expect(screen.queryByText(/still indexing/i)).toBeNull();
  });
});
