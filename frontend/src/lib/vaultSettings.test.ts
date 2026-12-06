import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "./vaultRef";
import {
  loadVaultSettings,
  resetVaultFoldersForTests,
  subscribeVaultSettings,
  VAULT_SETTINGS_KEY,
  vaultFolders,
  vaultHomeNote,
  vaultLinkFormat,
  vaultReadOnly,
  vaultSettingsKey,
} from "./vaultSettings";

const { mockGetVaultSettings } = vi.hoisted(() => ({
  mockGetVaultSettings: vi.fn(),
}));
vi.mock("../api/client", () => ({ getVaultSettings: mockGetVaultSettings }));

const DEFAULTS = { dailyNoteFolder: "daily", templatesFolder: "templates" };

beforeEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
  mockGetVaultSettings.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  resetVaultFoldersForTests();
});

describe("vaultFolders", () => {
  it("uses the defaults when the server has never been reached", () => {
    expect(vaultFolders(MAIN_VAULT)).toEqual(DEFAULTS);
  });

  it("uses the last values the server sent, before this session's load finishes", () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({
        daily_note_folder: "journal",
        templates_folder: "meta/templates",
      }),
    );
    expect(vaultFolders(MAIN_VAULT)).toEqual({
      dailyNoteFolder: "journal",
      templatesFolder: "meta/templates",
    });
  });

  it("falls back to the defaults for a corrupt stored value", () => {
    window.localStorage.setItem(VAULT_SETTINGS_KEY, "{not json");
    expect(vaultFolders(MAIN_VAULT)).toEqual(DEFAULTS);
  });

  it("falls back per field for missing, non-string or slash-only stored values", () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ daily_note_folder: 42, templates_folder: "//" }),
    );
    expect(vaultFolders(MAIN_VAULT)).toEqual(DEFAULTS);
  });
});

describe("loadVaultSettings", () => {
  it("applies and remembers what the server sends", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "journal/daily",
      templates_folder: "meta/templates",
    });

    await loadVaultSettings(MAIN_VAULT);

    expect(vaultFolders(MAIN_VAULT)).toEqual({
      dailyNoteFolder: "journal/daily",
      templatesFolder: "meta/templates",
    });
    resetVaultFoldersForTests();
    expect(vaultFolders(MAIN_VAULT).dailyNoteFolder).toBe("journal/daily");
  });

  it("trims slashes from what the server sends", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "/journal/",
      templates_folder: "templates",
    });

    await loadVaultSettings(MAIN_VAULT);

    expect(vaultFolders(MAIN_VAULT).dailyNoteFolder).toBe("journal");
  });

  it("keeps the values in use when the server can't be reached", async () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({
        daily_note_folder: "journal",
        templates_folder: "templates",
      }),
    );
    mockGetVaultSettings.mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(loadVaultSettings(MAIN_VAULT)).resolves.toBeUndefined();

    expect(vaultFolders(MAIN_VAULT).dailyNoteFolder).toBe("journal");
    expect(window.localStorage.getItem(VAULT_SETTINGS_KEY)).toContain("journal");
  });
});

describe("vaultLinkFormat", () => {
  it("is markdown until the server says otherwise", () => {
    expect(vaultLinkFormat(MAIN_VAULT)).toBe("markdown");
  });

  it("follows the server and remembers it", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "daily",
      templates_folder: "templates",
      link_format: "wikilink",
    });

    await loadVaultSettings(MAIN_VAULT);

    expect(vaultLinkFormat(MAIN_VAULT)).toBe("wikilink");
    resetVaultFoldersForTests();
    expect(vaultLinkFormat(MAIN_VAULT)).toBe("wikilink");
  });

  it("treats a missing or unknown stored value as markdown", () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ link_format: "Wikilink" }),
    );
    expect(vaultLinkFormat(MAIN_VAULT)).toBe("markdown");
  });
});

describe("vaultReadOnly", () => {
  it("counts an unknown vault as writable before the server has ever answered", () => {
    expect(vaultReadOnly(MAIN_VAULT)).toBe(false);
  });

  it("uses the cached value before this session's load finishes (reload, offline)", () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ read_only: true }),
    );
    expect(vaultReadOnly(MAIN_VAULT)).toBe(true);
  });

  it("treats anything but a literal true as writable", () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ read_only: "true" }),
    );
    expect(vaultReadOnly(MAIN_VAULT)).toBe(false);
  });

  it("follows the server and remembers it across a reload", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "daily",
      templates_folder: "templates",
      link_format: "markdown",
      read_only: true,
    });

    await loadVaultSettings(MAIN_VAULT);

    expect(vaultReadOnly(MAIN_VAULT)).toBe(true);
    resetVaultFoldersForTests();
    expect(vaultReadOnly(MAIN_VAULT)).toBe(true);
  });

  it("keeps a cached read-only flag when the server can't be reached", async () => {
    window.localStorage.setItem(
      VAULT_SETTINGS_KEY,
      JSON.stringify({ read_only: true }),
    );
    mockGetVaultSettings.mockRejectedValue(new TypeError("Failed to fetch"));

    await loadVaultSettings(MAIN_VAULT);

    expect(vaultReadOnly(MAIN_VAULT)).toBe(true);
  });
});

describe("subscribeVaultSettings", () => {
  it("notifies subscribers once the server's settings are applied", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "daily",
      templates_folder: "templates",
      link_format: "markdown",
      read_only: true,
    });
    const listener = vi.fn(() => {
      // Already applied by the time subscribers hear about it.
      expect(vaultReadOnly(MAIN_VAULT)).toBe(true);
    });
    const unsubscribe = subscribeVaultSettings(listener);

    await loadVaultSettings(MAIN_VAULT);

    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it("does not notify when the server can't be reached", async () => {
    mockGetVaultSettings.mockRejectedValue(new TypeError("Failed to fetch"));
    const listener = vi.fn();
    const unsubscribe = subscribeVaultSettings(listener);

    await loadVaultSettings(MAIN_VAULT);

    expect(listener).not.toHaveBeenCalled();
    unsubscribe();
  });

  it("stops notifying after unsubscribe", async () => {
    mockGetVaultSettings.mockResolvedValue({ read_only: true });
    const listener = vi.fn();
    subscribeVaultSettings(listener)();

    await loadVaultSettings(MAIN_VAULT);

    expect(listener).not.toHaveBeenCalled();
  });
});

describe("settings per vault (R10)", () => {
  it("keeps the main vault's v0.5.0 key and gives another vault its own", () => {
    expect(vaultSettingsKey(MAIN_VAULT)).toBe("cerebrum:vaultSettings");
    expect(vaultSettingsKey("work")).toBe("cerebrum:vaultSettings:work");
  });

  it("loads a vault's settings from its own endpoint into its own key", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "journal",
      templates_folder: "tpl",
      link_format: "wikilink",
      read_only: true,
    });

    await loadVaultSettings("work");

    expect(mockGetVaultSettings).toHaveBeenCalledWith("work");
    expect(vaultReadOnly("work")).toBe(true);
    expect(vaultLinkFormat("work")).toBe("wikilink");
    expect(vaultFolders("work").dailyNoteFolder).toBe("journal");
    expect(window.localStorage.getItem("cerebrum:vaultSettings:work")).toContain(
      "journal",
    );
    // The main vault is untouched.
    expect(vaultReadOnly(MAIN_VAULT)).toBe(false);
    expect(vaultFolders(MAIN_VAULT)).toEqual(DEFAULTS);
    expect(window.localStorage.getItem(VAULT_SETTINGS_KEY)).toBeNull();
  });

  it("reads each vault's cached settings from its own key", () => {
    window.localStorage.setItem(
      "cerebrum:vaultSettings:archive",
      JSON.stringify({ read_only: true }),
    );

    expect(vaultReadOnly("archive")).toBe(true);
    expect(vaultReadOnly("work")).toBe(false);
    expect(vaultReadOnly(MAIN_VAULT)).toBe(false);
  });
});

describe("vaultHomeNote", () => {
  it("is blank until the server names one", () => {
    expect(vaultHomeNote(MAIN_VAULT)).toBe("");
  });

  it("follows the server and is remembered across a reload", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "daily",
      templates_folder: "templates",
      link_format: "markdown",
      home_note: "indice.md",
      read_only: false,
    });

    await loadVaultSettings(MAIN_VAULT);
    expect(vaultHomeNote(MAIN_VAULT)).toBe("indice.md");

    resetVaultFoldersForTests();
    expect(vaultHomeNote(MAIN_VAULT)).toBe("indice.md");
  });

  it("treats a missing or non-text value as none", () => {
    window.localStorage.setItem(VAULT_SETTINGS_KEY, JSON.stringify({ home_note: 7 }));
    expect(vaultHomeNote(MAIN_VAULT)).toBe("");
  });
});
