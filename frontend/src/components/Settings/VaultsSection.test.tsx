import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import type { InstanceSettings } from "../../types/auth";
import type { CreatedVault, RemovedVault, VaultInfo } from "../../types/vault";

const mockGetInstanceSettings = vi.fn<() => Promise<InstanceSettings>>();
const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
const mockListRemovedVaults = vi.fn<() => Promise<RemovedVault[]>>();
const mockCreateVault = vi.fn<(name: string) => Promise<CreatedVault>>();
const mockRemoveVault = vi.fn<(name: string) => Promise<void>>();
const mockRestoreVault = vi.fn<(name: string) => Promise<CreatedVault>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    getInstanceSettings: () => mockGetInstanceSettings(),
    listVaults: () => mockListVaults(),
    listRemovedVaults: () => mockListRemovedVaults(),
    createVault: (name: string) => mockCreateVault(name),
    removeVault: (name: string) => mockRemoveVault(name),
    restoreVault: (name: string) => mockRestoreVault(name),
  };
});

import { ApiError } from "../../api/client";
import { VaultsSection } from "./VaultsSection";

const MAIN = makeVaultInfo("shared", { is_default: true });
const ALPHA = makeVaultInfo("alpha", { source: "runtime" });

function settings(overrides: Partial<InstanceSettings> = {}): InstanceSettings {
  return {
    main_vault_access: "none",
    activity_log: false,
    activity_retention_days: null,
    vaults_dir: "/data/vaults",
    vaults_dir_not_mounted: false,
    ...overrides,
  };
}

function created(name: string, adopted: boolean, status: VaultInfo["status"]) {
  return {
    vault: makeVaultInfo(name, { source: "runtime", status }),
    adopted,
  } satisfies CreatedVault;
}

beforeEach(() => {
  mockGetInstanceSettings.mockReset().mockResolvedValue(settings());
  mockListVaults.mockReset().mockResolvedValue([MAIN, ALPHA]);
  mockListRemovedVaults.mockReset().mockResolvedValue([]);
  mockCreateVault.mockReset();
  mockRemoveVault.mockReset();
  mockRestoreVault.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

async function openSection() {
  render(<VaultsSection />);
  return screen.findByRole("region", { name: /^Vaults/ });
}

describe("VaultsSection", () => {
  it("lists each vault with its source and status", async () => {
    mockListVaults.mockResolvedValue([
      MAIN,
      ALPHA,
      makeVaultInfo("beta", {
        source: "runtime",
        status: "indexing",
      }),
      makeVaultInfo("support", {
        ok: false,
        unavailable_reason: "The folder is missing",
      }),
    ]);
    const section = await openSection();

    const alpha = within(section).getByText("alpha").closest("li") as HTMLElement;
    expect(within(alpha).getByText("Ready")).toBeInTheDocument();
    expect(within(alpha).getByText("Created in the app")).toBeInTheDocument();
    const beta = within(section).getByText("beta").closest("li") as HTMLElement;
    expect(within(beta).getByText("Indexing")).toBeInTheDocument();
    const support = within(section).getByText("support").closest("li") as HTMLElement;
    expect(within(support).getByText("Unavailable")).toBeInTheDocument();
    expect(within(support).getByText("The folder is missing")).toBeInTheDocument();
    const main = within(section).getByText("shared").closest("li") as HTMLElement;
    expect(within(main).getByText("Set in the environment")).toBeInTheDocument();
  });

  it("is hidden for a member", async () => {
    mockGetInstanceSettings.mockRejectedValue(new ApiError("Admins only", 403));
    const { container } = render(<VaultsSection />);
    await waitFor(() => expect(mockGetInstanceSettings).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("says a load failed and retries", async () => {
    mockGetInstanceSettings.mockRejectedValueOnce(new ApiError("boom", 500));
    render(<VaultsSection />);
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("region", { name: /^Vaults/ })).toBeInTheDocument();
  });

  it("shows no remove action for an env vault", async () => {
    await openSection();
    expect(screen.getByRole("button", { name: "Remove alpha" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove shared" })).toBeNull();
  });

  it("adds a created vault as Indexing, and turns it Ready after the next poll", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const section = await openSection();
    mockCreateVault.mockResolvedValue(created("support", false, "indexing"));
    mockListVaults.mockResolvedValue([
      MAIN,
      ALPHA,
      makeVaultInfo("support", { source: "runtime", status: "indexing" }),
    ]);

    await user.type(screen.getByLabelText("New vault name"), "support");
    await user.click(screen.getByRole("button", { name: "Create vault" }));

    const row = (await within(section).findByText("support")).closest(
      "li",
    ) as HTMLElement;
    expect(within(row).getByText("Indexing")).toBeInTheDocument();
    expect(mockCreateVault).toHaveBeenCalledWith("support");

    mockListVaults.mockResolvedValue([
      MAIN,
      ALPHA,
      makeVaultInfo("support", { source: "runtime" }),
    ]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(within(row).getByText("Ready")).toBeInTheDocument();
    // The change is announced.
    expect(screen.getAllByRole("status").map((s) => s.textContent)).toContain(
      "Vault support is ready",
    );
  });

  it("stops polling once no vault is indexing", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("beta", { source: "runtime", status: "indexing" }),
    ]);
    await openSection();
    const loaded = mockListVaults.mock.calls.length;

    mockListVaults.mockResolvedValue([
      MAIN,
      makeVaultInfo("beta", { source: "runtime" }),
    ]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(loaded + 1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(mockListVaults).toHaveBeenCalledTimes(loaded + 1);
  });

  it("disables the button with progress while creating", async () => {
    await openSection();
    let finish: (v: CreatedVault) => void = () => {};
    mockCreateVault.mockReturnValue(
      new Promise<CreatedVault>((resolve) => {
        finish = resolve;
      }),
    );

    await userEvent.type(screen.getByLabelText("New vault name"), "support");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));

    expect(screen.getByRole("button", { name: "Creating..." })).toBeDisabled();
    await act(async () => finish(created("support", false, "indexing")));
    expect(
      await screen.findByRole("button", { name: "Create vault" }),
    ).toBeInTheDocument();
  });

  it("shows a 400 reason under the field", async () => {
    await openSection();
    mockCreateVault.mockRejectedValue(
      new ApiError("vault name 'a/b' must be a single folder name", 400),
    );

    await userEvent.type(screen.getByLabelText("New vault name"), "a/b");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));

    const field = screen.getByLabelText("New vault name");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("must be a single folder name");
    expect(field).toHaveAccessibleDescription(/single folder name/);
  });

  it("shows a 409 for a taken name", async () => {
    await openSection();
    mockCreateVault.mockRejectedValue(new ApiError("vault name 'alpha' is taken", 409));

    await userEvent.type(screen.getByLabelText("New vault name"), "alpha");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("is taken");
    expect(screen.queryByRole("button", { name: "Restore alpha" })).toBeNull();
  });

  it("offers Restore for a removed name, and restoring brings it back as Indexing", async () => {
    mockListRemovedVaults.mockResolvedValue([
      { name: "beta", removed_at: "2026-12-01T10:00:00Z" },
    ]);
    const section = await openSection();
    mockCreateVault.mockRejectedValue(
      new ApiError(
        "vault name 'beta' belongs to a removed vault: restore it instead",
        409,
      ),
    );

    await userEvent.type(screen.getByLabelText("New vault name"), "beta");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("restore it instead");

    mockRestoreVault.mockResolvedValue(created("beta", true, "indexing"));
    mockListVaults.mockResolvedValue([
      MAIN,
      ALPHA,
      makeVaultInfo("beta", { source: "runtime", status: "indexing" }),
    ]);
    mockListRemovedVaults.mockResolvedValue([]);
    await userEvent.click(within(alert).getByRole("button", { name: "Restore beta" }));

    const row = (
      await within(section).findByRole("button", { name: "Remove beta" })
    ).closest("li") as HTMLElement;
    expect(within(row).getByText("Indexing")).toBeInTheDocument();
    expect(mockRestoreVault).toHaveBeenCalledWith("beta");
    expect(screen.queryByRole("region", { name: "Removed vaults" })).toBeNull();
  });

  it("restores from the Removed group", async () => {
    mockListRemovedVaults.mockResolvedValue([
      { name: "beta", removed_at: "2026-12-01T10:00:00Z" },
    ]);
    await openSection();
    const removed = screen.getByRole("region", { name: "Removed vaults" });
    mockRestoreVault.mockResolvedValue(created("beta", true, "indexing"));
    mockListRemovedVaults.mockResolvedValue([]);

    await userEvent.click(
      within(removed).getByRole("button", { name: "Restore beta" }),
    );

    await waitFor(() => expect(mockRestoreVault).toHaveBeenCalledWith("beta"));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Removed vaults" })).toBeNull(),
    );
  });

  it("says a new folder was created, and links to the vault's access block", async () => {
    await openSection();
    mockCreateVault.mockResolvedValue(created("support", false, "indexing"));

    await userEvent.type(screen.getByLabelText("New vault name"), "support");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));

    const line = await screen.findByText(/Created vault support/);
    expect(line).toHaveTextContent("new, empty folder");
    expect(line).toHaveTextContent("Only admins can use it until you add access");
    expect(within(line).getByRole("link")).toHaveAttribute(
      "href",
      "#vault-access-support",
    );
  });

  it("says an existing folder was adopted", async () => {
    await openSection();
    mockCreateVault.mockResolvedValue(created("support", true, "indexing"));

    await userEvent.type(screen.getByLabelText("New vault name"), "support");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));

    expect(await screen.findByText(/Adopted the existing folder/)).toBeInTheDocument();
  });

  it("confirms a removal naming the folder, then moves the row to Removed", async () => {
    await openSection();
    await userEvent.click(screen.getByRole("button", { name: "Remove alpha" }));

    const dialog = screen.getByRole("dialog", { name: "Remove alpha" });
    expect(dialog).toHaveTextContent("/data/vaults/alpha");
    expect(dialog).toHaveTextContent("stays on disk");
    expect(dialog).toHaveTextContent("restore the vault later");

    mockRemoveVault.mockResolvedValue(undefined);
    mockListVaults.mockResolvedValue([MAIN]);
    mockListRemovedVaults.mockResolvedValue([
      { name: "alpha", removed_at: "2026-12-10T10:00:00Z" },
    ]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove vault" }));

    const removed = await screen.findByRole("region", { name: "Removed vaults" });
    expect(within(removed).getByText("alpha")).toBeInTheDocument();
    expect(mockRemoveVault).toHaveBeenCalledWith("alpha");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove alpha" })).toBeNull();
  });

  it("says a restore failed and leaves the removed vault listed", async () => {
    mockListRemovedVaults.mockResolvedValue([
      { name: "beta", removed_at: "2026-12-01T10:00:00Z" },
    ]);
    await openSection();
    const removed = screen.getByRole("region", { name: "Removed vaults" });
    mockRestoreVault.mockRejectedValue(new ApiError("folder is missing", 409));

    await userEvent.click(
      within(removed).getByRole("button", { name: "Restore beta" }),
    );

    expect(
      await screen.findByText(/Could not restore beta: folder is missing/),
    ).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Removed vaults" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove beta" })).toBeNull();
  });

  it("keeps the dialog open with the error when a removal fails", async () => {
    await openSection();
    await userEvent.click(screen.getByRole("button", { name: "Remove alpha" }));
    const dialog = screen.getByRole("dialog", { name: "Remove alpha" });
    mockRemoveVault.mockRejectedValue(new ApiError("database is locked", 500));

    await userEvent.click(within(dialog).getByRole("button", { name: "Remove vault" }));

    expect(await within(dialog).findByText(/database is locked/)).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Remove alpha" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove alpha" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Removed vaults" })).toBeNull();
  });

  it("drops an old create error once a vault is removed", async () => {
    await openSection();
    mockCreateVault.mockRejectedValue(new ApiError("vault name 'alpha' is taken", 409));
    await userEvent.type(screen.getByLabelText("New vault name"), "alpha");
    await userEvent.click(screen.getByRole("button", { name: "Create vault" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("is taken");

    await userEvent.click(screen.getByRole("button", { name: "Remove alpha" }));
    const dialog = screen.getByRole("dialog", { name: "Remove alpha" });
    mockRemoveVault.mockResolvedValue(undefined);
    mockListVaults.mockResolvedValue([MAIN]);
    mockListRemovedVaults.mockResolvedValue([
      { name: "alpha", removed_at: "2026-12-10T10:00:00Z" },
    ]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove vault" }));

    await screen.findByRole("region", { name: "Removed vaults" });
    expect(screen.queryByText(/is taken/)).toBeNull();
  });

  it("replaces the form with a hint when the base folder is blank", async () => {
    mockGetInstanceSettings.mockResolvedValue(settings({ vaults_dir: "" }));
    await openSection();

    expect(
      screen.getByText("Set CEREBRUM_VAULTS_DIR to create vaults here."),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("New vault name")).toBeNull();
  });

  it("warns above the form when the base folder is not a mounted volume", async () => {
    mockGetInstanceSettings.mockResolvedValue(
      settings({ vaults_dir_not_mounted: true }),
    );
    await openSection();

    const warning = screen.getByText(/will be lost when the container is recreated/);
    expect(warning).toHaveTextContent("/data/vaults");
    const form = screen.getByLabelText("New vault name");
    expect(
      warning.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows no warning when the base folder is mounted", async () => {
    await openSection();
    expect(screen.queryByText(/will be lost when the container/)).toBeNull();
  });
});
