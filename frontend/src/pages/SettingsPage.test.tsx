import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "../context/ThemeContext";
import { makeAccount, makeApiToken } from "../test/factories";
import { makeInstanceSettings } from "../test/instanceSettings";
import { makeVaultInfo } from "../test/renderWithVault";
import type {
  AccountSummary,
  ActivityPage,
  ApiTokenMeta,
  AuthMethods,
  CreateApiTokenResult,
  InstanceSettings,
  LinkedIdentity,
  OidcStartRequest,
  OidcStartResult,
  VaultPolicy,
  VaultRule,
} from "../types/auth";
import type { TrashedNotes } from "../types/note";
import type { VaultPreferences } from "../types/settings";
import type { VaultInfo } from "../types/vault";

const mockChangePassword =
  vi.fn<(currentPassword: string, newPassword: string) => Promise<void>>();
const mockGetAuthMethods = vi.fn<() => Promise<AuthMethods>>();
const mockGetLinkedIdentity = vi.fn<() => Promise<LinkedIdentity>>();
const mockStartOidc = vi.fn<(body: OidcStartRequest) => Promise<OidcStartResult>>();
const mockUnlinkIdentity = vi.fn<() => Promise<void>>();
const mockListApiTokens = vi.fn<() => Promise<ApiTokenMeta[]>>();
const mockListAccounts = vi.fn<() => Promise<AccountSummary[]>>();
const mockCreateApiToken =
  vi.fn<(name: string, readOnly: boolean) => Promise<CreateApiTokenResult>>();
const mockListAccountTokens = vi.fn<(id: number) => Promise<ApiTokenMeta[]>>();
const mockListVaultRules = vi.fn<() => Promise<VaultRule[]>>();
const mockListAccountDirectory =
  vi.fn<() => Promise<{ id: number; username: string }[]>>();
const mockListRulesOfVault = vi.fn<(vault: string) => Promise<VaultRule[]>>();
const mockGetVaultPolicy = vi.fn<(vault: string) => Promise<VaultPolicy>>();
const mockGetInstanceSettings = vi.fn<() => Promise<InstanceSettings>>();
const mockGetTrash = vi.fn<(vault: string | null) => Promise<TrashedNotes>>();
const mockGetVaultPreferences = vi.fn<(vault: string) => Promise<VaultPreferences>>();
const mockUpdateInstanceSettings = vi.fn<() => Promise<InstanceSettings>>();
const mockGetActivity = vi.fn<() => Promise<ActivityPage>>();
vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    changePassword: (currentPassword: string, newPassword: string) =>
      mockChangePassword(currentPassword, newPassword),
    getAuthMethods: () => mockGetAuthMethods(),
    getLinkedIdentity: () => mockGetLinkedIdentity(),
    startOidc: (body: OidcStartRequest) => mockStartOidc(body),
    unlinkIdentity: () => mockUnlinkIdentity(),
    listApiTokens: () => mockListApiTokens(),
    listAccounts: () => mockListAccounts(),
    createApiToken: (name: string, readOnly: boolean) =>
      mockCreateApiToken(name, readOnly),
    listAccountTokens: (id: number) => mockListAccountTokens(id),
    listVaultRules: () => mockListVaultRules(),
    listAccountDirectory: () => mockListAccountDirectory(),
    listRulesOfVault: (vault: string) => mockListRulesOfVault(vault),
    getVaultPolicy: (vault: string) => mockGetVaultPolicy(vault),
    listVaults: async () => mockVaultList(),
    getInstanceSettings: () => mockGetInstanceSettings(),
    updateInstanceSettings: () => mockUpdateInstanceSettings(),
    getActivity: () => mockGetActivity(),
    getVaultPreferences: (vault: string) => mockGetVaultPreferences(vault),
    getTrash: (vault: string | null) => mockGetTrash(vault),
    getNoteProblems: () => Promise.resolve({ total: 0, notes: [] }),
    getProperties: () => Promise.resolve([]),
  };
});

// The vaults the signed-in account may use, as the vault provider lists
// them; the page reads which ones it owns from the roles.
const mockVaultList = vi.fn<() => VaultInfo[]>();
vi.mock("../context/VaultContext", async () => {
  const actual = await vi.importActual<typeof import("../context/VaultContext")>(
    "../context/VaultContext",
  );
  return {
    ...actual,
    useVaults: () => ({
      ...actual.useVaults(),
      vaults: mockVaultList(),
    }),
  };
});

beforeEach(() => {
  mockVaultList.mockReset().mockReturnValue([]);
  mockListAccountDirectory.mockReset();
  mockGetActivity.mockReset().mockRejectedValue(new Error("not under test"));
  mockGetTrash.mockReset();
  mockGetVaultPreferences.mockReset().mockResolvedValue(makeVaultPreferences());
});

const mockUseOffline =
  vi.fn<() => { isOffline: boolean; lastSyncedAt: string | null }>();
vi.mock("../context/OfflineContext", () => ({
  useOffline: () => mockUseOffline(),
}));

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ username: null }),
}));

const mockRedirectTo = vi.fn<(url: string) => void>();
vi.mock("../lib/redirect", () => ({
  redirectTo: (url: string) => mockRedirectTo(url),
}));

import { ApiError } from "../api/client";
import { oidcErrorMessage } from "../lib/oidcErrors";
import { makeVaultPolicy } from "../test/vaultPolicy";
import { makeVaultPreferences } from "../test/vaultPreferences";
import { ChangePasswordSection, InstallSection, SettingsPage } from "./SettingsPage";

const realMatchMedia = window.matchMedia;

function setStandalone(standalone: boolean) {
  window.matchMedia = ((query: string) =>
    ({
      matches: standalone && query.includes("display-mode: standalone"),
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }) as unknown as MediaQueryList) as typeof window.matchMedia;
}

function fireBeforeInstallPrompt(outcome: "accepted" | "dismissed" = "accepted") {
  const event = new Event("beforeinstallprompt");
  Object.assign(event, {
    prompt: vi.fn().mockResolvedValue(undefined),
    userChoice: Promise.resolve({ outcome }),
  });
  act(() => {
    window.dispatchEvent(event);
  });
  return event as Event & { prompt: ReturnType<typeof vi.fn> };
}

beforeEach(() => {
  setStandalone(false);
});

afterEach(() => {
  act(() => {
    window.dispatchEvent(new Event("appinstalled"));
  });
  window.matchMedia = realMatchMedia;
});

describe("InstallSection (U9)", () => {
  it("renders nothing before a beforeinstallprompt event", () => {
    const { container } = render(<InstallSection />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the Install button after the event fires", () => {
    render(<InstallSection />);
    fireBeforeInstallPrompt();
    expect(screen.getByRole("button", { name: "Install" })).toBeInTheDocument();
  });

  it("renders nothing when already running standalone", () => {
    setStandalone(true);
    render(<InstallSection />);
    fireBeforeInstallPrompt();
    expect(screen.queryByRole("button", { name: "Install" })).not.toBeInTheDocument();
  });

  it("click prompts and hides the button once installed", async () => {
    render(<InstallSection />);
    const event = fireBeforeInstallPrompt("accepted");

    await userEvent.click(screen.getByRole("button", { name: "Install" }));

    expect(event.prompt).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Install" })).not.toBeInTheDocument();
  });

  it("keeps the button after a dismissal", async () => {
    render(<InstallSection />);
    fireBeforeInstallPrompt("dismissed");

    await userEvent.click(screen.getByRole("button", { name: "Install" }));

    expect(screen.getByRole("button", { name: "Install" })).toBeInTheDocument();
  });
});

describe("ChangePasswordSection", () => {
  beforeEach(() => {
    mockChangePassword.mockReset();
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: null });
  });

  async function fill(
    user: ReturnType<typeof userEvent.setup>,
    current: string,
    next: string,
    confirm: string,
  ) {
    await user.type(screen.getByLabelText("Current password"), current);
    await user.type(screen.getByLabelText("New password"), next);
    await user.type(screen.getByLabelText("Confirm new password"), confirm);
    await user.click(screen.getByRole("button", { name: "Change password" }));
  }

  it("changes the password, clears the form, and says other devices were signed out", async () => {
    const user = userEvent.setup();
    mockChangePassword.mockResolvedValue(undefined);
    render(<ChangePasswordSection />);

    await fill(user, "old password here", "new password here", "new password here");

    expect(mockChangePassword).toHaveBeenCalledWith(
      "old password here",
      "new password here",
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Every other device has been signed out",
    );
    expect(screen.getByLabelText("Current password")).toHaveValue("");
    expect(screen.getByLabelText("New password")).toHaveValue("");
  });

  it("rejects mismatched new passwords without calling the server", async () => {
    const user = userEvent.setup();
    render(<ChangePasswordSection />);

    await fill(
      user,
      "old password here",
      "new password here",
      "something else entirely",
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("don't match");
    expect(mockChangePassword).not.toHaveBeenCalled();
  });

  it("rejects a new password under 12 characters without calling the server", async () => {
    const user = userEvent.setup();
    render(<ChangePasswordSection />);

    await fill(user, "old password here", "short", "short");

    expect(await screen.findByRole("alert")).toHaveTextContent("at least 12");
    expect(mockChangePassword).not.toHaveBeenCalled();
  });

  it("shows the server's error and keeps the form filled when the current password is wrong", async () => {
    const user = userEvent.setup();
    mockChangePassword.mockRejectedValue(new Error("Current password is incorrect"));
    render(<ChangePasswordSection />);

    await fill(user, "wrong password", "new password here", "new password here");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Current password is incorrect",
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByLabelText("New password")).toHaveValue("new password here");
  });

  it("is disabled while offline", async () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });
    const user = userEvent.setup();
    render(<ChangePasswordSection />);

    await user.type(screen.getByLabelText("Current password"), "old password here");
    await user.type(screen.getByLabelText("New password"), "new password here");
    await user.type(screen.getByLabelText("Confirm new password"), "new password here");

    expect(screen.getByRole("button", { name: "Change password" })).toBeDisabled();
    expect(screen.getByText(/Reconnect to the server/)).toBeInTheDocument();
  });
});

const KEYCLOAK: AuthMethods = {
  password_login: true,
  oidc: { provider_name: "Keycloak" },
  setup_required: false,
};

function identity(overrides: Partial<LinkedIdentity> = {}): LinkedIdentity {
  return {
    linked: false,
    provider_name: "Keycloak",
    display_name: null,
    has_password: true,
    password_usable: true,
    group_access_ends: null,
    ...overrides,
  };
}

const LINKED_WITH_PASSWORD = identity({
  linked: true,
  display_name: "ana@example.com",
});
// Created through the provider: no password at all.
const PROVIDER_ONLY = identity({
  linked: true,
  display_name: "bea@example.com",
  has_password: false,
  password_usable: false,
  group_access_ends: null,
});
// A linked non-admin while password login is switched off: the password
// exists but no longer signs them in.
const PASSWORD_SWITCHED_OFF = identity({
  linked: true,
  display_name: "cal@example.com",
  has_password: true,
  password_usable: false,
  group_access_ends: null,
});

function renderSettings(entry = "/settings") {
  const router = createMemoryRouter(
    [{ path: "/settings", element: <SettingsPage /> }],
    {
      initialEntries: [entry],
    },
  );
  render(
    <ThemeProvider>
      <RouterProvider router={router} />
    </ThemeProvider>,
  );
  return router;
}

function providerSection() {
  return screen.getByRole("region", { name: "Sign-in provider" });
}

async function findProviderSection() {
  return screen.findByRole("region", { name: "Sign-in provider" });
}

describe("SettingsPage sign-in provider section", () => {
  beforeEach(() => {
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: null });
    mockGetAuthMethods.mockReset();
    mockGetLinkedIdentity.mockReset();
    mockStartOidc.mockReset();
    mockUnlinkIdentity.mockReset();
    mockRedirectTo.mockReset();
    mockListApiTokens.mockReset();
    mockListApiTokens.mockResolvedValue([]);
    mockListAccounts.mockReset();
    mockListAccounts.mockRejectedValue(new ApiError("Forbidden", 403));
    mockGetInstanceSettings.mockReset();
    mockGetInstanceSettings.mockRejectedValue(new ApiError("Forbidden", 403));
    mockGetAuthMethods.mockResolvedValue(KEYCLOAK);
  });

  it("is hidden when no provider is configured, and change-password stays", async () => {
    mockGetAuthMethods.mockResolvedValue({
      password_login: true,
      oidc: null,
      setup_required: false,
    });
    mockGetLinkedIdentity.mockResolvedValue(identity({ provider_name: null }));
    renderSettings();

    await waitFor(() => expect(mockGetLinkedIdentity).toHaveBeenCalled());
    await waitFor(() => expect(mockGetAuthMethods).toHaveBeenCalled());
    expect(screen.queryByRole("region", { name: "Sign-in provider" })).toBeNull();
    expect(screen.queryByText(/Keycloak/)).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Change password" }),
    ).toBeInTheDocument();
  });

  it("shows a loading placeholder until the identity call resolves", async () => {
    let resolve!: (value: LinkedIdentity) => void;
    mockGetLinkedIdentity.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }),
    );
    renderSettings();

    const section = await findProviderSection();
    expect(within(section).getByText("Loading...")).toBeInTheDocument();
    expect(within(section).queryByRole("button")).toBeNull();

    await act(async () => {
      resolve(LINKED_WITH_PASSWORD);
    });
    expect(within(section).queryByText("Loading...")).toBeNull();
    expect(within(section).getByText("ana@example.com")).toBeInTheDocument();
  });

  it("shows the linked display name and an enabled Unlink for a password account", async () => {
    mockGetLinkedIdentity.mockResolvedValue(LINKED_WITH_PASSWORD);
    renderSettings();

    const section = await findProviderSection();
    expect(await within(section).findByText("ana@example.com")).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Unlink" })).toBeEnabled();
    expect(within(section).queryByRole("button", { name: /^Link/ })).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Change password" }),
    ).toBeInTheDocument();
  });

  it("unlinks after confirmation and reloads the identity", async () => {
    mockGetLinkedIdentity
      .mockResolvedValueOnce(LINKED_WITH_PASSWORD)
      .mockResolvedValue(identity());
    mockUnlinkIdentity.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    await user.click(await within(section).findByRole("button", { name: "Unlink" }));
    expect(mockUnlinkIdentity).not.toHaveBeenCalled();

    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Unlink" }));

    expect(mockUnlinkIdentity).toHaveBeenCalledTimes(1);
    expect(
      await within(section).findByRole("button", { name: "Link Keycloak account" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows an unlink refusal inline in an alert", async () => {
    mockGetLinkedIdentity.mockResolvedValue(LINKED_WITH_PASSWORD);
    mockUnlinkIdentity.mockRejectedValue(
      new ApiError("You need a password you can sign in with before unlinking", 409),
    );
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    await user.click(await within(section).findByRole("button", { name: "Unlink" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Unlink" }),
    );

    expect(
      await within(screen.getByRole("dialog")).findByRole("alert"),
    ).toHaveTextContent("You need a password you can sign in with before unlinking");
  });

  it("provider-only account: Unlink disabled with an explanation, and no change-password section", async () => {
    mockGetLinkedIdentity.mockResolvedValue(PROVIDER_ONLY);
    renderSettings();

    const section = await findProviderSection();
    expect(await within(section).findByText("bea@example.com")).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Unlink" })).toBeDisabled();
    expect(within(section).getByText(/would lock you out/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Change password" })).toBeNull();
  });

  it("linked non-admin with password login off: no change-password, Unlink disabled with its explanation", async () => {
    mockGetLinkedIdentity.mockResolvedValue(PASSWORD_SWITCHED_OFF);
    renderSettings();

    const section = await findProviderSection();
    expect(await within(section).findByText("cal@example.com")).toBeInTheDocument();
    const unlink = within(section).getByRole("button", { name: "Unlink" });
    expect(unlink).toBeDisabled();
    expect(unlink).toHaveAccessibleDescription(/would lock you out/);
    expect(screen.queryByRole("heading", { name: "Change password" })).toBeNull();
  });

  it("keeps the change-password section when the identity call fails", async () => {
    mockGetLinkedIdentity.mockRejectedValue(new Error("boom"));
    renderSettings();

    const section = await findProviderSection();
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Could not load your sign-in provider link",
    );
    expect(
      screen.getByRole("heading", { name: "Change password" }),
    ).toBeInTheDocument();
  });

  it("links after asking for the current password", async () => {
    mockGetLinkedIdentity.mockResolvedValue(identity());
    mockStartOidc.mockResolvedValue({ authorization_url: "https://idp.example/auth" });
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    const link = await within(section).findByRole("button", {
      name: "Link Keycloak account",
    });
    expect(link).toBeDisabled();

    await user.type(within(section).getByLabelText("Current password"), "my password");
    await user.click(link);

    expect(mockStartOidc).toHaveBeenCalledWith({
      intent: "link",
      current_password: "my password",
    });
    await waitFor(() =>
      expect(mockRedirectTo).toHaveBeenCalledWith("https://idp.example/auth"),
    );
  });

  it("links without a password prompt when the account has none", async () => {
    mockGetLinkedIdentity.mockResolvedValue(
      identity({ has_password: false, password_usable: false }),
    );
    mockStartOidc.mockResolvedValue({ authorization_url: "https://idp.example/auth" });
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    await user.click(
      await within(section).findByRole("button", { name: "Link Keycloak account" }),
    );

    expect(within(section).queryByLabelText("Current password")).toBeNull();
    expect(mockStartOidc).toHaveBeenCalledWith({ intent: "link" });
  });

  it("shows a wrong current password inline", async () => {
    mockGetLinkedIdentity.mockResolvedValue(identity());
    mockStartOidc.mockRejectedValue(new ApiError("Current password is incorrect", 403));
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    await user.type(
      await within(section).findByLabelText("Current password"),
      "wrong password",
    );
    await user.click(
      within(section).getByRole("button", { name: "Link Keycloak account" }),
    );

    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Current password is incorrect",
    );
    expect(mockRedirectTo).not.toHaveBeenCalled();
    expect(
      within(section).getByRole("button", { name: "Link Keycloak account" }),
    ).toBeEnabled();
  });

  it("shows ?oidc_error from a failed link and removes it from the URL", async () => {
    mockGetLinkedIdentity.mockResolvedValue(identity());
    const router = renderSettings("/settings?oidc_error=already_linked");

    const section = await findProviderSection();
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      oidcErrorMessage("already_linked") ?? "missing",
    );
    await waitFor(() => expect(router.state.location.search).toBe(""));
  });

  it("disables Link while offline, with the reconnect hint", async () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });
    mockGetLinkedIdentity.mockResolvedValue(identity());
    const user = userEvent.setup();
    renderSettings();

    const section = await findProviderSection();
    await user.type(await within(section).findByLabelText("Current password"), "pw");
    expect(
      within(section).getByRole("button", { name: "Link Keycloak account" }),
    ).toBeDisabled();
    expect(within(section).getByText(/Reconnect to the server/)).toBeInTheDocument();
  });

  it("disables Unlink while offline, with the reconnect hint", async () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });
    mockGetLinkedIdentity.mockResolvedValue(LINKED_WITH_PASSWORD);
    renderSettings();

    const section = await findProviderSection();
    expect(
      await within(section).findByRole("button", { name: "Unlink" }),
    ).toBeDisabled();
    expect(within(section).getByText(/Reconnect to the server/)).toBeInTheDocument();
    expect(providerSection()).toBe(section);
  });
});

describe("SettingsPage tokens and admin sections", () => {
  beforeEach(() => {
    mockUseOffline.mockReturnValue({ isOffline: false, lastSyncedAt: null });
    mockGetAuthMethods.mockReset().mockResolvedValue({
      password_login: true,
      oidc: null,
      setup_required: false,
    });
    mockGetLinkedIdentity
      .mockReset()
      .mockResolvedValue(identity({ provider_name: null }));
    mockListApiTokens.mockReset().mockResolvedValue([]);
    mockCreateApiToken.mockReset();
    mockListAccounts.mockReset().mockRejectedValue(new ApiError("Forbidden", 403));
    mockListAccountTokens.mockReset();
    mockListVaultRules.mockReset().mockRejectedValue(new ApiError("Forbidden", 403));
    mockGetInstanceSettings
      .mockReset()
      .mockRejectedValue(new ApiError("Forbidden", 403));
  });

  it("creates a read-only token and marks it in the list", async () => {
    mockCreateApiToken.mockResolvedValue({
      ...makeApiToken(3, "assistant", { read_only: true }),
      token: "ro_secret",
    });
    renderSettings();
    await screen.findByText("No API tokens yet.");
    mockListApiTokens.mockResolvedValue([
      makeApiToken(3, "assistant", { read_only: true }),
    ]);

    await userEvent.type(screen.getByLabelText("Name"), "assistant");
    await userEvent.click(screen.getByLabelText("Read-only"));
    await userEvent.click(screen.getByRole("button", { name: "Generate new token" }));

    expect(mockCreateApiToken).toHaveBeenCalledWith("assistant", true);
    expect(await screen.findByText("ro_secret")).toBeInTheDocument();
    const item = (await screen.findByText("assistant")).closest("li") as HTMLElement;
    expect(within(item).getByText("Read-only")).toBeInTheDocument();
    expect(screen.getByLabelText("Read-only")).not.toBeChecked();
  });

  it("creates a full token by default", async () => {
    mockCreateApiToken.mockResolvedValue({
      ...makeApiToken(3, "laptop"),
      token: "secret",
    });
    renderSettings();

    await userEvent.type(await screen.findByLabelText("Name"), "laptop");
    await userEvent.click(screen.getByRole("button", { name: "Generate new token" }));

    expect(mockCreateApiToken).toHaveBeenCalledWith("laptop", false);
  });

  it("shows no admin section to a member", async () => {
    renderSettings();

    await screen.findByText("No API tokens yet.");
    await waitFor(() => expect(mockListAccounts).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: /\(admin\)/ })).toBeNull();
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(mockListVaultRules).not.toHaveBeenCalled();
    // The admin sections are not even mounted, so they ask for nothing.
    expect(mockGetInstanceSettings).not.toHaveBeenCalled();
  });

  it("shows an admin every admin section", async () => {
    mockListAccounts.mockResolvedValue([makeAccount(1, "admin", { is_admin: true })]);
    mockListVaultRules.mockResolvedValue([]);
    mockGetInstanceSettings.mockResolvedValue(
      makeInstanceSettings({ main_vault_access: "none" }),
    );
    renderSettings("/settings#access");

    for (const name of ["Accounts (admin)", "Vault access (admin)", "Agents (admin)"]) {
      expect(await screen.findByRole("heading", { name })).toBeInTheDocument();
    }
    await userEvent.click(screen.getByRole("tab", { name: "Server" }));
    expect(
      await screen.findByRole("heading", { name: "Instance settings (admin)" }),
    ).toBeInTheDocument();
    const instance = screen.getByRole("region", { name: "Instance settings (admin)" });
    expect(within(instance).getByText(/Access tab/)).toBeInTheDocument();
    expect(within(instance).getByText("No access")).toBeInTheDocument();
  });

  it("loads the activity log again after the instance settings are saved", async () => {
    mockListAccounts.mockResolvedValue([makeAccount(1, "admin", { is_admin: true })]);
    mockListVaultRules.mockResolvedValue([]);
    mockGetInstanceSettings.mockResolvedValue(makeInstanceSettings());
    mockUpdateInstanceSettings.mockResolvedValue(makeInstanceSettings());
    mockGetActivity.mockResolvedValue({
      entries: [],
      next_cursor: null,
      enabled: false,
      retention_days: null,
    });
    renderSettings("/settings#server");
    const instance = await screen.findByRole("region", {
      name: "Instance settings (admin)",
    });
    await screen.findByText("Activity log is off.");
    const loads = mockGetActivity.mock.calls.length;

    await userEvent.click(
      within(instance).getByRole("checkbox", { name: "Activity log" }),
    );
    await userEvent.click(within(instance).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockGetActivity).toHaveBeenCalledTimes(loads + 1));
  });

  it("lists a person's tokens for an admin with revoke only", async () => {
    mockListAccounts.mockResolvedValue([
      makeAccount(1, "admin", { is_admin: true }),
      makeAccount(2, "ana"),
      makeAccount(4, "agent-sales", { can_sign_in: false }),
    ]);
    mockListAccountTokens.mockResolvedValue([
      makeApiToken(5, "phone", { read_only: true }),
    ]);
    renderSettings("/settings#access");

    // An agent's tokens are in the Agents section, not behind a toggle.
    expect(
      await screen.findByRole("button", { name: "Tokens of ana" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Tokens of agent-sales" })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Tokens of ana" }));

    const item = screen.getByText("ana").closest("li") as HTMLElement;
    expect(await within(item).findByText("phone")).toBeInTheDocument();
    expect(within(item).getByText("Read-only")).toBeInTheDocument();
    expect(mockListAccountTokens).toHaveBeenCalledWith(2);
    expect(
      within(item).getByRole("button", { name: "Revoke phone of ana" }),
    ).toBeInTheDocument();
    expect(within(item).queryByRole("button", { name: /Generate/ })).toBeNull();
    expect(within(item).queryByLabelText(/Token name/)).toBeNull();
  });

  describe("tabs", () => {
    function asAdmin() {
      mockListAccounts.mockResolvedValue([makeAccount(1, "admin", { is_admin: true })]);
      mockListVaultRules.mockResolvedValue([]);
      mockGetInstanceSettings.mockResolvedValue(
        makeInstanceSettings({ main_vault_access: "write" }),
      );
    }

    it("gives an admin Account, Access, Preferences, Vaults and Server, opening on Account", async () => {
      asAdmin();
      renderSettings();

      const tabs = await screen.findAllByRole("tab");
      expect(tabs.map((tab) => tab.textContent)).toEqual([
        "Account",
        "Access",
        "Preferences",
        "Vaults",
        "Server",
      ]);
      expect(screen.getByRole("tab", { name: "Account" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(
        screen.getByRole("heading", { name: "Personal API tokens" }),
      ).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Accounts (admin)" })).toBeNull();
    });

    describe("for a member who owns a vault", () => {
      beforeEach(() => {
        mockVaultList.mockReturnValue([
          makeVaultInfo("notes", { is_default: true, role: "write" }),
          makeVaultInfo("hr", { role: "owner" }),
        ]);
        mockListAccountDirectory.mockReset().mockResolvedValue([
          { id: 2, username: "ana" },
          { id: 3, username: "ben" },
        ]);
        mockListRulesOfVault
          .mockReset()
          .mockResolvedValue([{ user_id: 2, vault: "hr", role: "write" }]);
        mockGetVaultPolicy.mockReset().mockResolvedValue(makeVaultPolicy());
      });

      it("gives Account and an Access tab with the owned vaults only", async () => {
        renderSettings("/settings#access");

        const tabs = await screen.findAllByRole("tab");
        expect(tabs.map((tab) => tab.textContent)).toEqual([
          "Account",
          "Access",
          "Preferences",
          "Trash",
        ]);
        expect(await screen.findByRole("region", { name: /^hr/ })).toBeInTheDocument();
        expect(screen.queryByRole("region", { name: /^notes/ })).toBeNull();
        expect(await screen.findByLabelText("Role for ana on hr")).toHaveValue("write");
        expect(mockListRulesOfVault).toHaveBeenCalledTimes(1);
        expect(mockListRulesOfVault).toHaveBeenCalledWith("hr");
        expect(
          screen.queryByRole("heading", { name: /Accounts \(admin\)/ }),
        ).toBeNull();
      });

      it("offers the other accounts from the directory", async () => {
        renderSettings("/settings#access");

        const hr = await screen.findByRole("region", { name: /^hr/ });
        const account = await within(hr).findByLabelText("Account to add to hr");
        expect(
          within(account)
            .getAllByRole("option")
            .map((o) => o.textContent),
        ).toEqual(["Choose an account", "ben"]);
      });
    });

    it("shows the owner of a read-only vault its Access tab", async () => {
      mockVaultList.mockReturnValue([
        makeVaultInfo("notes", { is_default: true, role: "write" }),
        // `role` is capped at read on a read-only vault; `manages` is not.
        makeVaultInfo("archive", { read_only: true, manages: "owner" }),
      ]);
      mockListAccountDirectory
        .mockReset()
        .mockResolvedValue([{ id: 2, username: "ana" }]);
      mockListRulesOfVault.mockReset().mockResolvedValue([]);
      mockGetVaultPolicy.mockReset().mockResolvedValue(makeVaultPolicy());
      renderSettings("/settings#access");

      const tabs = await screen.findAllByRole("tab");
      expect(tabs.map((tab) => tab.textContent)).toEqual([
        "Account",
        "Access",
        "Preferences",
        "Trash",
      ]);
      expect(
        await screen.findByRole("region", { name: /^archive/ }),
      ).toBeInTheDocument();
      expect(mockListRulesOfVault).toHaveBeenCalledWith("archive");
    });

    it("gives a member who maintains a vault the Preferences tab, not Access", async () => {
      mockVaultList.mockReturnValue([
        makeVaultInfo("notes", { is_default: true, role: "maintainer" }),
        makeVaultInfo("hr"),
      ]);
      renderSettings("/settings#preferences");

      const tabs = await screen.findAllByRole("tab");
      expect(tabs.map((tab) => tab.textContent)).toEqual([
        "Account",
        "Preferences",
        "Trash",
      ]);
      expect(await screen.findByRole("region", { name: /^notes/ })).toBeInTheDocument();
      // Only the vault they maintain; nothing is asked of the others.
      expect(screen.queryByRole("region", { name: /^hr/ })).toBeNull();
      expect(mockGetVaultPreferences).toHaveBeenCalledTimes(1);
      expect(mockGetVaultPreferences).toHaveBeenCalledWith("notes");
      expect(mockListAccountDirectory).not.toHaveBeenCalled();
    });

    it("gives a member who writes to a vault its deleted notes only", async () => {
      mockGetTrash.mockResolvedValue({ total: 0, notes: [], retention_days: 30 });
      mockVaultList.mockReturnValue([
        makeVaultInfo("notes", { is_default: true, role: "write" }),
        makeVaultInfo("archive", { role: "read" }),
      ]);
      renderSettings("/settings#trash");

      const tabs = await screen.findAllByRole("tab");
      expect(tabs.map((tab) => tab.textContent)).toEqual(["Account", "Trash"]);
      expect(await screen.findByText(/^No deleted notes/)).toBeVisible();
      expect(mockGetTrash).toHaveBeenCalledTimes(1);
      expect(mockGetVaultPreferences).not.toHaveBeenCalled();
    });

    it("gives a member who only reads no tabs", async () => {
      mockVaultList.mockReturnValue([
        makeVaultInfo("notes", { is_default: true, role: "read" }),
      ]);
      renderSettings("/settings#trash");

      await waitFor(() => expect(mockListAccounts).toHaveBeenCalled());
      expect(
        await screen.findByRole("heading", { name: "Personal API tokens" }),
      ).toBeVisible();
      expect(screen.queryAllByRole("tab")).toEqual([]);
    });

    it("shows an admin the preferences of every vault, main first", async () => {
      asAdmin();
      mockVaultList.mockReturnValue([
        makeVaultInfo("notes", { is_default: true, role: "owner" }),
        makeVaultInfo("hr", { role: "owner" }),
      ]);
      renderSettings("/settings#preferences");

      const regions = await screen.findAllByRole("region", { name: /^(notes|hr)/ });
      expect(regions.map((r) => r.querySelector("h3")?.textContent)).toEqual([
        "notesMain vault",
        "hr",
      ]);
    });

    it("shows an admin the admin tabs even though they own every vault", async () => {
      asAdmin();
      mockVaultList.mockReturnValue([makeVaultInfo("notes", { role: "owner" })]);
      renderSettings();

      const tabs = await screen.findAllByRole("tab");
      expect(tabs.map((tab) => tab.textContent)).toEqual([
        "Account",
        "Access",
        "Preferences",
        "Vaults",
        "Server",
        "Trash",
      ]);
      expect(mockListAccountDirectory).not.toHaveBeenCalled();
    });

    it("shows one tab's sections at a time and keeps it in the URL", async () => {
      asAdmin();
      const router = renderSettings();

      await userEvent.click(await screen.findByRole("tab", { name: "Vaults" }));

      expect(router.state.location.hash).toBe("#vaults");
      expect(screen.getByRole("tab", { name: "Vaults" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByRole("tabpanel", { name: "Vaults" })).toBeVisible();
      expect(screen.queryByRole("heading", { name: "Personal API tokens" })).toBeNull();
    });

    it("opens the tab in the URL, and Account for an unknown one", async () => {
      asAdmin();
      renderSettings("/settings#server");
      expect(
        await screen.findByRole("heading", { name: "Instance settings (admin)" }),
      ).toBeVisible();

      cleanup();
      renderSettings("/settings#nonsense");
      expect(await screen.findByRole("tab", { name: "Account" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("moves between tabs with the arrow keys, Home and End", async () => {
      asAdmin();
      renderSettings();
      const account = await screen.findByRole("tab", { name: "Account" });
      account.focus();

      await userEvent.keyboard("{ArrowRight}");
      expect(screen.getByRole("tab", { name: "Access" })).toHaveFocus();
      expect(screen.getByRole("tab", { name: "Access" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await userEvent.keyboard("{End}");
      expect(screen.getByRole("tab", { name: "Server" })).toHaveFocus();
      await userEvent.keyboard("{ArrowRight}");
      expect(screen.getByRole("tab", { name: "Account" })).toHaveFocus();
      await userEvent.keyboard("{ArrowLeft}");
      expect(screen.getByRole("tab", { name: "Server" })).toHaveFocus();
    });

    it("keeps a hidden tab's sections mounted, so nothing typed is lost", async () => {
      asAdmin();
      renderSettings();
      await screen.findByRole("tab", { name: "Account" });
      await userEvent.type(screen.getByLabelText("Current password"), "typed");

      await userEvent.click(screen.getByRole("tab", { name: "Server" }));
      await userEvent.click(screen.getByRole("tab", { name: "Account" }));

      expect(screen.getByLabelText("Current password")).toHaveValue("typed");
    });

    it("sends a member who opens an admin tab's link to Account", async () => {
      renderSettings("/settings#vaults");

      await screen.findByText("No API tokens yet.");
      await waitFor(() => expect(mockListAccounts).toHaveBeenCalled());
      expect(
        screen.getByRole("heading", { name: "Personal API tokens" }),
      ).toBeVisible();
      expect(screen.queryByRole("tab")).toBeNull();
    });
  });
});
