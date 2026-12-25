import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeVaultInfo } from "../../test/renderWithVault";
import { makeSettingField, makeVaultPreferences } from "../../test/vaultPreferences";
import type { VaultPreferences, VaultPreferencesUpdate } from "../../types/settings";
import type { VaultSettings } from "../../types/vault";

const mockGet = vi.fn<(vault: string) => Promise<VaultPreferences>>();
const mockUpdate =
  vi.fn<(vault: string, change: VaultPreferencesUpdate) => Promise<VaultPreferences>>();
const mockGetVaultSettings = vi.fn<(vault: string | null) => Promise<VaultSettings>>();
vi.mock("../../api/client", async () => {
  const actual =
    await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    getVaultPreferences: (vault: string) => mockGet(vault),
    updateVaultPreferences: (vault: string, change: VaultPreferencesUpdate) =>
      mockUpdate(vault, change),
    getVaultSettings: (vault: string | null) => mockGetVaultSettings(vault),
  };
});

const mockUseOffline = vi.fn<() => { isOffline: boolean; lastSyncedAt: null }>();
vi.mock("../../context/OfflineContext", () => ({
  useOffline: () => mockUseOffline(),
}));

import { ApiError } from "../../api/client";
import { MAIN_VAULT } from "../../lib/vaultRef";
import { resetVaultFoldersForTests, vaultFolders } from "../../lib/vaultSettings";
import { VaultPreferencesSection } from "./VaultPreferencesSection";

const NOTES = makeVaultInfo("notes", { is_default: true, role: "owner" });
const HR = makeVaultInfo("hr", { role: "maintainer" });

const stored = <T,>(
  value: T,
  fallback: T,
  fallback_source: "env" | "inherited" | "default" = "default",
) =>
  makeSettingField(value, {
    source: "stored",
    fallback_value: fallback,
    fallback_source,
  });
const locked = <T,>(value: T, env_var: string, shadowed: T | null = null) =>
  makeSettingField(value, { source: "env", env_var, locked: true, shadowed });
const inherited = <T,>(value: T, env_var: string) =>
  makeSettingField(value, { source: "inherited", env_var });

function block(name: string) {
  return screen.findByRole("region", { name: new RegExp(`^${name}`) });
}

beforeEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
  mockGet.mockReset().mockResolvedValue(makeVaultPreferences());
  mockUpdate.mockReset();
  mockGetVaultSettings.mockReset().mockRejectedValue(new Error("not reached"));
  mockUseOffline.mockReset().mockReturnValue({ isOffline: false, lastSyncedAt: null });
});

afterEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
});

describe("VaultPreferencesSection", () => {
  it("shows a block per vault, main first, with what applies now", async () => {
    mockGet.mockImplementation(async (vault) =>
      vault === "hr"
        ? makeVaultPreferences({
            templates_folder: stored("tpl", "templates"),
            link_format: stored("wikilink", "markdown"),
            home_note: stored("index.md", ""),
          })
        : makeVaultPreferences(),
    );
    render(<VaultPreferencesSection vaults={[HR, NOTES]} />);

    const regions = await screen.findAllByRole("region", { name: /^(notes|hr)/ });
    expect(regions.map((r) => r.querySelector("h3")?.textContent)).toEqual([
      "notesMain vault",
      "hr",
    ]);
    const hr = await block("hr");
    expect(within(hr).getByRole("textbox", { name: "Daily note folder" })).toHaveValue(
      "daily",
    );
    expect(within(hr).getByRole("textbox", { name: "Templates folder" })).toHaveValue(
      "tpl",
    );
    expect(within(hr).getByRole("combobox", { name: "Link format" })).toHaveValue(
      "wikilink",
    );
    expect(within(hr).getByRole("textbox", { name: "Home note" })).toHaveValue(
      "index.md",
    );
    expect(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    ).toBeDisabled();
  });

  it("offers the two link formats", async () => {
    render(<VaultPreferencesSection vaults={[NOTES]} />);

    const select = await screen.findByRole("combobox", { name: "Link format" });
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Markdown links", "Wikilinks"]);
  });

  it("sends only the changed fields, then shows what the server says", async () => {
    mockUpdate.mockResolvedValue(
      makeVaultPreferences({ templates_folder: stored("meta/tpl", "templates") }),
    );
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    const templates = within(hr).getByRole("textbox", { name: "Templates folder" });
    await userEvent.clear(templates);
    await userEvent.type(templates, "meta/tpl");
    await userEvent.selectOptions(
      within(hr).getByRole("combobox", { name: "Link format" }),
      "wikilink",
    );
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );

    expect(mockUpdate).toHaveBeenCalledWith("hr", {
      templates_folder: "meta/tpl",
      link_format: "wikilink",
    });
    expect(await within(hr).findByRole("status")).toHaveTextContent("Saved.");
    // What the server answered, not what was typed.
    expect(within(hr).getByRole("combobox", { name: "Link format" })).toHaveValue(
      "markdown",
    );
    expect(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    ).toBeDisabled();
  });

  it("shows Saving... while the save is in flight", async () => {
    let finish: (value: VaultPreferences) => void = () => {};
    mockUpdate.mockReturnValue(
      new Promise<VaultPreferences>((resolve) => {
        finish = resolve;
      }),
    );
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    await userEvent.type(
      within(hr).getByRole("textbox", { name: "Home note" }),
      "index",
    );
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );

    expect(await within(hr).findByRole("button", { name: "Saving..." })).toBeDisabled();
    finish(makeVaultPreferences({ home_note: stored("index.md", "") }));
    expect(await within(hr).findByRole("status")).toHaveTextContent("Saved.");
    // The home note was given without `.md`; the server added it.
    expect(within(hr).getByRole("textbox", { name: "Home note" })).toHaveValue(
      "index.md",
    );
  });

  it("sends an emptied home note as blank, which clears it", async () => {
    mockGet.mockResolvedValue(
      makeVaultPreferences({ home_note: stored("index.md", "") }),
    );
    mockUpdate.mockResolvedValue(makeVaultPreferences());
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    await userEvent.clear(within(hr).getByRole("textbox", { name: "Home note" }));
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );

    expect(mockUpdate).toHaveBeenCalledWith("hr", { home_note: "" });
  });

  it("refreshes the vault's cached settings, so note creation follows without a reload", async () => {
    mockUpdate.mockResolvedValue(
      makeVaultPreferences({ daily_note_folder: stored("journal", "daily") }),
    );
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "journal",
      templates_folder: "templates",
      link_format: "markdown",
      home_note: "",
      daily_heading: "",
      read_only: false,
    });
    render(<VaultPreferencesSection vaults={[NOTES]} />);
    expect(vaultFolders(MAIN_VAULT).dailyNoteFolder).toBe("daily");

    const notes = await block("notes");
    const daily = within(notes).getByRole("textbox", { name: "Daily note folder" });
    await userEvent.clear(daily);
    await userEvent.type(daily, "journal");
    await userEvent.click(
      within(notes).getByRole("button", { name: "Save preferences of notes" }),
    );

    // The main vault is reached by its bare address, not its name.
    await waitFor(() => expect(mockGetVaultSettings).toHaveBeenCalledWith(MAIN_VAULT));
    await waitFor(() =>
      expect(vaultFolders(MAIN_VAULT).dailyNoteFolder).toBe("journal"),
    );
  });

  it("refreshes another vault's settings by its name", async () => {
    mockUpdate.mockResolvedValue(
      makeVaultPreferences({ templates_folder: stored("tpl", "templates") }),
    );
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "daily",
      templates_folder: "tpl",
      link_format: "markdown",
      home_note: "",
      daily_heading: "",
      read_only: false,
    });
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    const templates = within(hr).getByRole("textbox", { name: "Templates folder" });
    await userEvent.clear(templates);
    await userEvent.type(templates, "tpl");
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );

    await waitFor(() => expect(mockGetVaultSettings).toHaveBeenCalledWith("hr"));
    await waitFor(() => expect(vaultFolders("hr").templatesFolder).toBe("tpl"));
  });

  it("keeps the edits and shows the server's reason for a path it refuses", async () => {
    mockUpdate.mockRejectedValue(
      new ApiError("templates_folder can't be inside a hidden folder", 422),
    );
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    const templates = within(hr).getByRole("textbox", { name: "Templates folder" });
    await userEvent.clear(templates);
    await userEvent.type(templates, ".git/tpl");
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );

    expect(await within(hr).findByRole("alert")).toHaveTextContent(
      "can't be inside a hidden folder",
    );
    expect(templates).toHaveValue(".git/tpl");
    expect(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    ).toBeEnabled();
    expect(mockGetVaultSettings).not.toHaveBeenCalled();
  });

  describe("a field a variable sets", () => {
    it("shows the value and the variable with no control, and the saved value under it", async () => {
      mockGet.mockResolvedValue(
        makeVaultPreferences({
          link_format: locked("wikilink", "CEREBRUM_LINK_FORMAT", "markdown"),
        }),
      );
      render(<VaultPreferencesSection vaults={[NOTES]} />);

      const notes = await block("notes");
      expect(within(notes).queryByRole("combobox", { name: "Link format" })).toBeNull();
      const value = within(notes).getByRole("group", { name: "Link format" });
      expect(value).toHaveTextContent("Wikilinks");
      expect(value).toHaveAccessibleDescription(
        "Set on the server by CEREBRUM_LINK_FORMAT. Your saved value (Markdown links) applies if CEREBRUM_LINK_FORMAT is removed.",
      );
      expect(
        within(notes).getByRole("textbox", { name: "Daily note folder" }),
      ).toBeEnabled();
    });

    it("clears the saved value under it by sending null", async () => {
      mockGet.mockResolvedValue(
        makeVaultPreferences({
          link_format: locked("wikilink", "CEREBRUM_LINK_FORMAT", "markdown"),
        }),
      );
      mockUpdate.mockResolvedValue(
        makeVaultPreferences({
          link_format: locked("wikilink", "CEREBRUM_LINK_FORMAT"),
        }),
      );
      render(<VaultPreferencesSection vaults={[NOTES]} />);

      const notes = await block("notes");
      await userEvent.click(
        within(notes).getByRole("button", { name: "Clear: Link format" }),
      );

      expect(mockUpdate).toHaveBeenCalledWith("notes", { link_format: null });
      await waitFor(() =>
        expect(within(notes).queryByRole("button", { name: /^Clear/ })).toBeNull(),
      );
    });

    it("names CEREBRUM_VAULTS for a field set in the vault's entry there", async () => {
      mockGet.mockResolvedValue(
        makeVaultPreferences({
          daily_note_folder: locked("journal", "CEREBRUM_VAULTS"),
        }),
      );
      render(<VaultPreferencesSection vaults={[HR]} />);
      const hr = await block("hr");
      expect(
        within(hr).getByRole("group", { name: "Daily note folder" }),
      ).toHaveAccessibleDescription("Set on the server by CEREBRUM_VAULTS.");
    });

    it("shows the server's message and loads the vault again on a 409", async () => {
      mockUpdate.mockRejectedValue(
        new ApiError(
          "templates_folder is set on the server by CEREBRUM_TEMPLATES_FOLDER: remove that variable to change it here",
          409,
        ),
      );
      render(<VaultPreferencesSection vaults={[NOTES]} />);
      const notes = await block("notes");
      mockGet.mockResolvedValue(
        makeVaultPreferences({
          templates_folder: locked("meta", "CEREBRUM_TEMPLATES_FOLDER"),
        }),
      );

      await userEvent.type(
        within(notes).getByRole("textbox", { name: "Templates folder" }),
        "x",
      );
      await userEvent.click(
        within(notes).getByRole("button", { name: "Save preferences of notes" }),
      );

      expect(await within(notes).findByRole("alert")).toHaveTextContent(
        "set on the server by CEREBRUM_TEMPLATES_FOLDER",
      );
      expect(
        await within(notes).findByRole("group", { name: "Templates folder" }),
      ).toHaveTextContent("meta");
      expect(mockGet).toHaveBeenCalledTimes(2);

      // The edit of the field now locked is not sent with a later save.
      mockUpdate.mockClear();
      await userEvent.type(
        within(notes).getByRole("textbox", { name: "Home note" }),
        "index.md",
      );
      await userEvent.click(
        within(notes).getByRole("button", { name: "Save preferences of notes" }),
      );
      expect(mockUpdate).toHaveBeenCalledWith("notes", { home_note: "index.md" });
    });
  });

  describe("a field inherited from the main vault", () => {
    beforeEach(() => {
      mockGet.mockImplementation(async (vault) =>
        vault === "notes"
          ? makeVaultPreferences({
              templates_folder: locked("meta/tpl", "CEREBRUM_TEMPLATES_FOLDER"),
            })
          : makeVaultPreferences({
              templates_folder: inherited("meta/tpl", "CEREBRUM_TEMPLATES_FOLDER"),
            }),
      );
    });

    it("is editable and says it follows the main vault's server setting", async () => {
      render(<VaultPreferencesSection vaults={[NOTES, HR]} />);

      const hr = await block("hr");
      expect(within(hr).getByRole("textbox", { name: "Templates folder" })).toHaveValue(
        "meta/tpl",
      );
      expect(
        within(hr).getByRole("textbox", { name: "Templates folder" }),
      ).toHaveAccessibleDescription(/Follows the main vault's server setting/);
      // Nothing is saved, so there is nothing to reset.
      expect(within(hr).queryByRole("button", { name: /^Reset/ })).toBeNull();
      // The main vault's own field is locked.
      const notes = await block("notes");
      expect(
        within(notes).queryByRole("textbox", { name: "Templates folder" }),
      ).toBeNull();
    });

    it("resets a saved value to the main vault's setting by sending null, and shows the resolved value", async () => {
      mockGet.mockImplementation(async (vault) =>
        vault === "notes"
          ? makeVaultPreferences({
              templates_folder: locked("meta/tpl", "CEREBRUM_TEMPLATES_FOLDER"),
            })
          : makeVaultPreferences({
              templates_folder: stored("mine", "meta/tpl", "inherited"),
            }),
      );
      mockUpdate.mockResolvedValue(
        makeVaultPreferences({
          templates_folder: inherited("meta/tpl", "CEREBRUM_TEMPLATES_FOLDER"),
        }),
      );
      render(<VaultPreferencesSection vaults={[NOTES, HR]} />);

      const hr = await block("hr");
      expect(
        within(hr).getByRole("button", {
          name: "Reset to the main vault's setting (meta/tpl): Templates folder",
        }),
      ).toBeInTheDocument();
      await userEvent.click(
        within(hr).getByRole("button", {
          name: "Reset to the main vault's setting (meta/tpl): Templates folder",
        }),
      );

      expect(mockUpdate).toHaveBeenCalledWith("hr", { templates_folder: null });
      expect(await within(hr).findByRole("status")).toHaveTextContent(
        "Reset to the main vault's setting.",
      );
      expect(within(hr).getByRole("textbox", { name: "Templates folder" })).toHaveValue(
        "meta/tpl",
      );
    });

    it("resets to the default where the server says so, even when the main vault sets a field, and for the home note", async () => {
      mockGet.mockImplementation(async (vault) =>
        vault === "notes"
          ? makeVaultPreferences({
              templates_folder: locked("meta/tpl", "CEREBRUM_TEMPLATES_FOLDER"),
            })
          : makeVaultPreferences({
              daily_note_folder: stored("journal", "daily"),
              home_note: stored("index.md", ""),
            }),
      );
      render(<VaultPreferencesSection vaults={[NOTES, HR]} />);

      const hr = await block("hr");
      expect(
        within(hr).getByRole("button", {
          name: "Reset to default (daily): Daily note folder",
        }),
      ).toBeInTheDocument();
      expect(
        within(hr).getByRole("button", { name: "Reset to default (None): Home note" }),
      ).toBeInTheDocument();
    });

    it("resets a main vault's saved value to the default", async () => {
      mockGet.mockResolvedValue(
        makeVaultPreferences({ daily_note_folder: stored("journal", "daily") }),
      );
      render(<VaultPreferencesSection vaults={[NOTES]} />);

      const notes = await block("notes");
      expect(
        within(notes).getByRole("button", {
          name: "Reset to default (daily): Daily note folder",
        }),
      ).toBeInTheDocument();
    });
  });

  it("shows a vault that is not served, with nothing to change, and the others as usual", async () => {
    mockGet.mockImplementation(async (vault) => {
      if (vault === "hr") throw new ApiError("Vault not found", 404);
      return makeVaultPreferences();
    });
    render(<VaultPreferencesSection vaults={[NOTES, HR]} />);

    const hr = await block("hr");
    expect(hr).toHaveTextContent("This vault isn't served right now");
    expect(within(hr).queryByRole("button", { name: /^Save/ })).toBeNull();
    expect(
      within(await block("notes")).getByRole("textbox", { name: "Daily note folder" }),
    ).toBeInTheDocument();
  });

  it("keeps a save's result when an older reload answers after it", async () => {
    mockUpdate
      .mockRejectedValueOnce(
        new ApiError("link_format is set on the server by CEREBRUM_LINK_FORMAT", 409),
      )
      .mockResolvedValueOnce(
        makeVaultPreferences({ templates_folder: stored("meta/tpl", "templates") }),
      );
    render(<VaultPreferencesSection vaults={[HR]} />);
    const hr = await block("hr");
    // The reload the 409 asks for is slow, and carries the old data.
    let answerReload: (value: VaultPreferences) => void = () => {};
    mockGet.mockReturnValueOnce(
      new Promise<VaultPreferences>((resolve) => {
        answerReload = resolve;
      }),
    );

    const templates = within(hr).getByRole("textbox", { name: "Templates folder" });
    await userEvent.clear(templates);
    await userEvent.type(templates, "meta/tpl");
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );
    await within(hr).findByRole("alert");
    expect(mockGet).toHaveBeenCalledTimes(2);
    await userEvent.click(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    );
    await within(hr).findByRole("status");

    await act(async () => {
      answerReload(makeVaultPreferences());
    });

    expect(within(hr).getByRole("textbox", { name: "Templates folder" })).toHaveValue(
      "meta/tpl",
    );
    expect(
      within(hr).getByRole("button", {
        name: "Reset to default (templates): Templates folder",
      }),
    ).toBeInTheDocument();
  });

  it("says a reload failed, keeps what it had, and retries", async () => {
    const { rerender } = render(<VaultPreferencesSection vaults={[HR]} />);
    await block("hr");
    mockGet.mockRejectedValue(new ApiError("Server error", 500));

    // A vault appeared in the list, and loading its preferences fails.
    rerender(<VaultPreferencesSection vaults={[HR, NOTES]} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
    expect(
      within(await block("hr")).getByRole("textbox", { name: "Home note" }),
    ).toBeInTheDocument();

    mockGet.mockResolvedValue(makeVaultPreferences());
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await within(await block("notes")).findByRole("textbox", { name: "Home note" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("drops an answer that a newer load has replaced", async () => {
    let answerFirst: (value: VaultPreferences) => void = () => {};
    mockGet.mockReturnValueOnce(
      new Promise<VaultPreferences>((resolve) => {
        answerFirst = resolve;
      }),
    );
    const { rerender } = render(<VaultPreferencesSection vaults={[HR]} />);
    // A vault appeared in the list: the section loads again.
    rerender(<VaultPreferencesSection vaults={[HR, NOTES]} />);
    const notes = await block("notes");

    await act(async () => {
      answerFirst(makeVaultPreferences({ daily_note_folder: stored("old", "daily") }));
    });

    expect(
      within(await block("hr")).getByRole("textbox", { name: "Daily note folder" }),
    ).toHaveValue("daily");
    expect(
      within(notes).getByRole("textbox", { name: "Daily note folder" }),
    ).toHaveValue("daily");
  });

  it("shows Loading... for a vault that has no answer yet, not 'not served'", async () => {
    const view = render(<VaultPreferencesSection vaults={[HR]} />);
    await block("hr");
    const pending: Array<(value: VaultPreferences) => void> = [];
    mockGet.mockImplementation(
      () =>
        new Promise<VaultPreferences>((resolve) => {
          pending.push(resolve);
        }),
    );

    // A new vault joins the list while the section already shows data.
    view.rerender(<VaultPreferencesSection vaults={[HR, NOTES]} />);

    const notes = await block("notes");
    expect(notes).toHaveTextContent("Loading...");
    expect(notes).not.toHaveTextContent("isn't served");
    await act(async () => {
      for (const resolve of pending) resolve(makeVaultPreferences());
    });
    expect(
      await within(await block("notes")).findByRole("textbox", {
        name: "Daily note folder",
      }),
    ).toBeInTheDocument();
  });

  it("sends a change once when Save is pressed twice at once", async () => {
    let finish: (value: VaultPreferences) => void = () => {};
    mockUpdate.mockReturnValue(
      new Promise<VaultPreferences>((resolve) => {
        finish = resolve;
      }),
    );
    render(<VaultPreferencesSection vaults={[HR]} />);
    const hr = await block("hr");
    await userEvent.type(within(hr).getByRole("textbox", { name: "Home note" }), "x");
    const save = within(hr).getByRole("button", { name: "Save preferences of hr" });

    await act(async () => {
      save.click();
      save.click();
    });

    expect(mockUpdate).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish(makeVaultPreferences({ home_note: stored("x.md", "") }));
    });
  });

  it("disables saving and resetting while offline, and says why", async () => {
    mockUseOffline.mockReturnValue({ isOffline: true, lastSyncedAt: null });
    mockGet.mockResolvedValue(
      makeVaultPreferences({ daily_note_folder: stored("journal", "daily") }),
    );
    render(<VaultPreferencesSection vaults={[HR]} />);

    const hr = await block("hr");
    await userEvent.type(within(hr).getByRole("textbox", { name: "Home note" }), "x");

    expect(
      within(hr).getByRole("button", { name: "Save preferences of hr" }),
    ).toBeDisabled();
    expect(
      within(hr).getByRole("button", {
        name: "Reset to default (daily): Daily note folder",
      }),
    ).toBeDisabled();
    expect(hr).toHaveTextContent("Reconnect to the server to change preferences.");
  });

  it("shows loading, then an error with a retry", async () => {
    mockGet.mockRejectedValueOnce(new ApiError("boom", 500));
    render(<VaultPreferencesSection vaults={[HR]} />);

    expect(screen.getByText("Loading...")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load vault preferences: boom",
    );
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await within(await block("hr")).findByRole("textbox", {
        name: "Daily note folder",
      }),
    ).toBeInTheDocument();
  });

  it("shows nothing when the server refuses the person (403)", async () => {
    mockGet.mockRejectedValue(new ApiError("Only a maintainer ...", 403));
    const { container } = render(<VaultPreferencesSection vaults={[HR]} />);

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
