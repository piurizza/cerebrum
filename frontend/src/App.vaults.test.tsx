import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api/client";
import type { VaultRef } from "./lib/vaultRef";
import { resetVaultFoldersForTests } from "./lib/vaultSettings";
import { makeNoteMeta, setNavigatorOnLine } from "./test/factories";
import { makeVaultInfo, renderWithVault } from "./test/renderWithVault";
import type { Note, NoteMeta } from "./types/note";
import type { VaultInfo } from "./types/vault";

// The whole vault shell (VaultProvider, the keyed NotesProvider, AppShell,
// the real note page, sidebar and switcher), with the network mocked at the
// client. Every mock records the vault it was called for.
const mockListVaults = vi.fn<() => Promise<VaultInfo[]>>();
const mockListNotes = vi.fn<(vault: VaultRef) => Promise<NoteMeta[]>>();
const mockGetNote = vi.fn<(vault: VaultRef, path: string) => Promise<Note>>();
const mockPutNote =
  vi.fn<
    (vault: VaultRef, path: string, content: string, options?: unknown) => Promise<Note>
  >();
const mockGetBacklinks =
  vi.fn<(vault: VaultRef, path: string) => Promise<NoteMeta[]>>();
const mockGetVaultSettings = vi.fn<(vault: VaultRef) => Promise<unknown>>();
vi.mock("./api/client", async () => {
  const actual = await vi.importActual<typeof import("./api/client")>("./api/client");
  return {
    ...actual,
    listVaults: () => mockListVaults(),
    listNotes: (vault: VaultRef) => mockListNotes(vault),
    getNote: (vault: VaultRef, path: string) => mockGetNote(vault, path),
    putNote: (vault: VaultRef, path: string, content: string, options?: unknown) =>
      mockPutNote(vault, path, content, options),
    getBacklinks: (vault: VaultRef, path: string) => mockGetBacklinks(vault, path),
    getVaultSettings: (vault: VaultRef) => mockGetVaultSettings(vault),
    searchNotes: async () => ({ hits: [], corrected: null }),
  };
});

const mockLogout = vi.fn();
vi.mock("./context/AuthContext", () => ({ useAuth: () => ({ logout: mockLogout }) }));
vi.mock("./pages/GraphViewPage", () => ({
  GraphViewPage: () => <div>graph page</div>,
}));
vi.mock("./pages/TasksPage", () => ({ TasksPage: () => <div>tasks page</div> }));
// CodeMirror can't be typed into under jsdom: a textarea stands in.
vi.mock("./components/Editor/MarkdownEditor", () => ({
  MarkdownEditor: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (value: string) => void;
  }) => (
    <textarea
      aria-label="Note text"
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  ),
}));

import { VaultShell } from "./App";

const MAIN = makeVaultInfo("default", { is_default: true });
const WORK = makeVaultInfo("work");
const ARCHIVE = makeVaultInfo("archive", { read_only: true });

function makeNote(path: string): Note {
  return {
    path,
    title: path,
    tags: [],
    created: null,
    updated: null,
    content: "Hello",
    version: "v1",
  };
}

function setViewport(isMobile: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: isMobile && query.includes("max-width: 768px"),
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => false),
  })) as unknown as typeof window.matchMedia;
}

const switcher = () => screen.queryByRole("combobox", { name: "Vault" });

beforeEach(() => {
  mockLogout.mockReset();
  window.localStorage.clear();
  resetVaultFoldersForTests();
  document.title = "Cerebrum";
  mockListVaults.mockReset();
  mockListNotes.mockReset();
  mockListNotes.mockResolvedValue([makeNoteMeta("a.md")]);
  mockGetNote.mockReset();
  mockGetNote.mockImplementation(async (_vault, path) => makeNote(path));
  mockPutNote.mockReset();
  mockPutNote.mockImplementation(async (_vault, path, content) => ({
    ...makeNote(path),
    content,
    version: "v2",
  }));
  mockGetBacklinks.mockReset();
  mockGetBacklinks.mockResolvedValue([makeNoteMeta("b.md")]);
  mockGetVaultSettings.mockReset();
  mockGetVaultSettings.mockImplementation(async (vault) => ({
    read_only: vault === "archive",
  }));
});

afterEach(() => {
  window.localStorage.clear();
  setViewport(false);
  setNavigatorOnLine(true);
});

describe("a single vault (AE2)", () => {
  it("keeps every address, API call and the title as they were, with no switcher", async () => {
    mockListVaults.mockResolvedValue([MAIN]);

    renderWithVault(<VaultShell />, { path: "/notes/a.md" });

    expect(await screen.findByRole("link", { name: "b.md" })).toHaveAttribute(
      "href",
      "/notes/b.md",
    );
    await waitFor(() => expect(mockListVaults).toHaveBeenCalled());
    expect(mockGetNote).toHaveBeenCalledWith(null, "a.md");
    expect(mockListNotes).toHaveBeenCalledWith(null);
    expect(mockGetBacklinks).toHaveBeenCalledWith(null, "a.md");
    expect(switcher()).toBeNull();
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: "Graph" })).toHaveAttribute(
      "href",
      "/graph",
    );
    expect(screen.getByRole("link", { name: "Tasks" })).toHaveAttribute(
      "href",
      "/tasks",
    );
    const notes = screen.getByRole("navigation", { name: "Notes" });
    expect(within(notes).getByRole("link", { name: "a.md" })).toHaveAttribute(
      "href",
      "/notes/a.md",
    );
    expect(document.title).toBe("Cerebrum");
    expect(document.querySelector(".app-topbar-vault")).toBeNull();
  });
});

describe("several vaults", () => {
  it("lists every vault in the switcher, marking read-only ones", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK, ARCHIVE]);

    renderWithVault(<VaultShell />, { path: "/" });

    await waitFor(() => expect(switcher()).not.toBeNull());
    const options = within(switcher() as HTMLElement).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "default",
      "work",
      "archive (read-only)",
    ]);
    expect(switcher()).toHaveValue("default");
  });

  it("marks nothing as unavailable offline while online, synced or not", async () => {
    window.localStorage.setItem("cerebrum:lastSyncedAt", "2026-12-01T00:00:00.000Z");
    mockListVaults.mockResolvedValue([MAIN, WORK, ARCHIVE]);

    renderWithVault(<VaultShell />, { path: "/" });

    await waitFor(() => expect(switcher()).not.toBeNull());
    const options = within(switcher() as HTMLElement).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "default",
      "work",
      "archive (read-only)",
    ]);
  });

  it("offline, marks the vaults never synced on this device", async () => {
    setNavigatorOnLine(false);
    window.localStorage.setItem("cerebrum:lastSyncedAt", "2026-12-01T00:00:00.000Z");
    window.localStorage.setItem(
      "cerebrum:lastSyncedAt:work",
      "2026-12-01T00:00:00.000Z",
    );
    const notes = makeVaultInfo("notes");
    mockListVaults.mockResolvedValue([MAIN, WORK, ARCHIVE, notes]);

    renderWithVault(<VaultShell />, { path: "/" });

    await waitFor(() => expect(switcher()).not.toBeNull());
    const options = within(switcher() as HTMLElement).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "default",
      "work",
      "archive (read-only) (not available offline)",
      "notes (not available offline)",
    ]);
  });

  it("goes to the picked vault's front page, and back to the bare one for main", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    const { router } = renderWithVault(<VaultShell />, { path: "/" });

    await waitFor(() => expect(switcher()).not.toBeNull());
    await userEvent.selectOptions(switcher() as HTMLElement, "work");

    expect(router.state.location.pathname).toBe("/v/work/");
    await waitFor(() => expect(mockListNotes).toHaveBeenCalledWith("work"));
    expect(switcher()).toHaveValue("work");

    await userEvent.selectOptions(switcher() as HTMLElement, "default");
    expect(router.state.location.pathname).toBe("/");
  });

  it("loads an extra vault's note from its API and keeps its links in the vault", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<VaultShell />, { path: "/v/work/notes/a.md" });

    expect(await screen.findByRole("link", { name: "b.md" })).toHaveAttribute(
      "href",
      "/v/work/notes/b.md",
    );
    expect(mockGetNote).toHaveBeenCalledWith("work", "a.md");
    expect(mockGetBacklinks).toHaveBeenCalledWith("work", "a.md");
    const notes = screen.getByRole("navigation", { name: "Notes" });
    expect(within(notes).getByRole("link", { name: "a.md" })).toHaveAttribute(
      "href",
      "/v/work/notes/a.md",
    );
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/v/work/",
    );
    expect(screen.getByRole("link", { name: "Graph" })).toHaveAttribute(
      "href",
      "/v/work/graph",
    );
    expect(screen.getByRole("link", { name: "Tasks" })).toHaveAttribute(
      "href",
      "/v/work/tasks",
    );
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute(
      "href",
      "/settings",
    );
    expect(document.querySelector(".app-topbar-vault")).toHaveTextContent("work");
    // An effect sets it, after the page shows the name.
    await waitFor(() => expect(document.title).toBe("work - Cerebrum"));
  });

  it("hides the write controls in a read-only extra vault", async () => {
    mockListVaults.mockResolvedValue([MAIN, ARCHIVE]);

    renderWithVault(<VaultShell />, { path: "/v/archive/notes/a.md" });

    expect(await screen.findByText("This vault is read-only")).toBeInTheDocument();
    // The vault list's role can show the banner before the settings load
    // is even asked for (the provider's effect).
    await waitFor(() => expect(mockGetVaultSettings).toHaveBeenCalledWith("archive"));
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.queryByRole("button", { name: "+ New note" })).toBeNull();
  });

  it("hides the write controls in a vault this account can only read", async () => {
    const shared = makeVaultInfo("shared", { role: "read" });
    mockListVaults.mockResolvedValue([MAIN, shared]);

    renderWithVault(<VaultShell />, { path: "/v/shared/notes/a.md" });

    expect(await screen.findByText("This vault is read-only")).toBeInTheDocument();
    // The vault list's role can show the banner before the settings load
    // is even asked for (the provider's effect).
    await waitFor(() => expect(mockGetVaultSettings).toHaveBeenCalledWith("shared"));
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.queryByRole("button", { name: "+ New note" })).toBeNull();
  });

  it("shows the write controls in the main vault beside a read-only one", async () => {
    mockListVaults.mockResolvedValue([MAIN, ARCHIVE]);

    renderWithVault(<VaultShell />, { path: "/notes/a.md" });

    expect(await screen.findByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "+ New note" })).toBeInTheDocument();
    expect(screen.queryByText("This vault is read-only")).toBeNull();
  });

  it("offers the switcher in the mobile drawer", async () => {
    setViewport(true);
    mockListVaults.mockResolvedValue([MAIN, WORK]);

    renderWithVault(<VaultShell />, { path: "/" });
    await waitFor(() => expect(mockListVaults).toHaveBeenCalled());

    await userEvent.click(screen.getByRole("button", { name: "Menu" }));

    const drawer = document.getElementById("app-sidebar") as HTMLElement;
    expect(
      await within(drawer).findByRole("combobox", { name: "Vault" }),
    ).toBeVisible();
  });
});

describe("switching with unsaved changes (AE4)", () => {
  async function editNoteThenSwitch() {
    mockListVaults.mockResolvedValue([MAIN, WORK]);
    const rendered = renderWithVault(<VaultShell />, { path: "/notes/a.md" });
    await waitFor(() => expect(switcher()).not.toBeNull());
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Note text"), {
      target: { value: "Changed" },
    });

    await userEvent.selectOptions(switcher() as HTMLElement, "work");

    return rendered;
  }

  it("asks before leaving, without touching the other vault yet", async () => {
    const { router } = await editNoteThenSwitch();

    expect(
      await screen.findByRole("dialog", { name: "Unsaved changes" }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/notes/a.md");
    expect(mockListNotes).not.toHaveBeenCalledWith("work");
  });

  it("saves to the vault the note came from, then goes to the picked vault", async () => {
    const { router } = await editNoteThenSwitch();
    const dialog = await screen.findByRole("dialog", { name: "Unsaved changes" });

    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(router.state.location.pathname).toBe("/v/work/"));
    expect(mockPutNote).toHaveBeenCalledTimes(1);
    expect(mockPutNote).toHaveBeenCalledWith(null, "a.md", "Changed", {
      baseVersion: "v1",
    });
    await waitFor(() => expect(mockListNotes).toHaveBeenCalledWith("work"));
  });

  it("stays on the note, unsaved and in its vault, on Cancel", async () => {
    const { router } = await editNoteThenSwitch();
    const dialog = await screen.findByRole("dialog", { name: "Unsaved changes" });

    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog", { name: "Unsaved changes" })).toBeNull();
    expect(router.state.location.pathname).toBe("/notes/a.md");
    expect(switcher()).toHaveValue("default");
    expect(screen.getByLabelText("Note text")).toHaveValue("Changed");
    expect(mockPutNote).not.toHaveBeenCalled();
  });
});

describe("a write that lands after switching vaults", () => {
  it("leaves the user in the vault they switched to when Today's note is created", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);
    let finishPut: () => void = () => {};
    mockPutNote.mockImplementation(
      (_vault, path, content) =>
        new Promise((resolve) => {
          finishPut = () => resolve({ ...makeNote(path), content });
        }),
    );
    const { router } = renderWithVault(<VaultShell />, { path: "/v/work/" });
    await waitFor(() => expect(switcher()).not.toBeNull());

    await userEvent.click(await screen.findByRole("button", { name: "Today" }));
    await waitFor(() => expect(mockPutNote).toHaveBeenCalled());
    expect(mockPutNote.mock.calls[0][0]).toBe("work");
    await userEvent.selectOptions(switcher() as HTMLElement, "default");
    await waitFor(() => expect(router.state.location.pathname).toBe("/"));

    await act(async () => finishPut());

    expect(router.state.location.pathname).toBe("/");
  });
});

describe("the open vault dropped from a refetched list", () => {
  it("keeps a dirty note mounted and guarded, with a banner back to the main vault", async () => {
    mockListVaults.mockResolvedValue([MAIN, WORK]);
    const { router } = renderWithVault(<VaultShell />, { path: "/v/work/notes/a.md" });
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Note text"), {
      target: { value: "Changed" },
    });

    // The connection drops and comes back; the list asked for again no
    // longer has `work` (removed from the configuration meanwhile).
    mockListVaults.mockResolvedValue([MAIN]);
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent("This vault is no longer available");
    expect(screen.queryByRole("heading", { name: "Vault not found" })).toBeNull();
    expect(screen.getByLabelText("Note text")).toHaveValue("Changed");
    // Nothing to dismiss it with: the vault stays gone.
    expect(within(banner).queryByRole("button")).toBeNull();

    await userEvent.click(within(banner).getByRole("link", { name: /main vault/ }));

    expect(
      await screen.findByRole("dialog", { name: "Unsaved changes" }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/v/work/notes/a.md");
  });
});

// AE7: an account the main vault is hidden from (KTD15).
describe("an account without the main vault", () => {
  const SALES = makeVaultInfo("sales");
  const HIDDEN = new ApiError("Vault not found", 404);

  function deferredVaultList() {
    let answer!: (vaults: VaultInfo[]) => void;
    mockListVaults.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    return (vaults: VaultInfo[]) => act(async () => answer(vaults));
  }

  beforeEach(() => {
    mockListNotes.mockImplementation(async (vault) => {
      if (vault === null) throw HIDDEN;
      return [makeNoteMeta("a.md")];
    });
    mockGetNote.mockImplementation(async (vault, path) => {
      if (vault === null) throw HIDDEN;
      return makeNote(path);
    });
  });

  it("goes from / to the first listed vault, with no error for the main vault's 404s", async () => {
    const answer = deferredVaultList();
    const { router } = renderWithVault(<VaultShell />, { path: "/" });

    await waitFor(() => expect(mockListNotes).toHaveBeenCalledWith(null));
    // Let the rejected requests land before looking for their errors.
    await act(async () => {});
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Failed to load notes/)).toBeNull();

    await answer([SALES]);

    await waitFor(() => expect(router.state.location.pathname).toBe("/v/sales/"));
    await waitFor(() => expect(mockListNotes).toHaveBeenCalledWith("sales"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Failed to load notes/)).toBeNull();
  });

  it("sends a bare deep link to the first vault's home, not the same note", async () => {
    const answer = deferredVaultList();
    const { router } = renderWithVault(<VaultShell />, { path: "/notes/a.md" });

    await waitFor(() => expect(mockGetNote).toHaveBeenCalledWith(null, "a.md"));
    await act(async () => {});
    expect(screen.queryByRole("alert")).toBeNull();

    await answer([SALES]);

    await waitFor(() => expect(router.state.location.pathname).toBe("/v/sales/"));
    expect(mockGetNote).not.toHaveBeenCalledWith("sales", "a.md");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows a main-vault note's 404 once the list says the main vault is there", async () => {
    mockListNotes.mockResolvedValue([makeNoteMeta("a.md")]);
    mockGetNote.mockRejectedValue(new ApiError("Note not found", 404));
    const answer = deferredVaultList();
    renderWithVault(<VaultShell />, { path: "/notes/gone.md" });

    await waitFor(() => expect(mockGetNote).toHaveBeenCalledWith(null, "gone.md"));
    await act(async () => {});
    expect(screen.queryByRole("alert")).toBeNull();

    await answer([MAIN, SALES]);

    expect(await screen.findByRole("alert")).toHaveTextContent("Note not found");
  });

  it("says no vault is available with an empty list, offering Settings and sign-out", async () => {
    mockListVaults.mockResolvedValue([]);
    renderWithVault(<VaultShell />, { path: "/" });

    expect(
      await screen.findByRole("heading", { name: "No vaults available" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("An admin hasn't given this account access to a vault yet."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute(
      "href",
      "/settings",
    );
    expect(screen.queryByText(/Failed to load notes/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Log out" }));

    expect(mockLogout).toHaveBeenCalled();
  });
});
