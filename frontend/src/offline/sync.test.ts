// Uses the default jsdom environment (see vite.config.ts) for
// `window.localStorage` -- this module writes to it directly, unlike
// src/lib/'s pure-logic tests that opt out of jsdom entirely.
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeNoteMeta } from "../test/factories";

const mockListNotes = vi.fn();
const mockGetNote = vi.fn();
const mockGetTasks = vi.fn();
const mockGetDoneTasks = vi.fn();
const mockListVaults = vi.fn();
const mockGetVaultSettings = vi.fn();
vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    listVaults: () => mockListVaults(),
    listNotes: (vault: unknown) => mockListNotes(vault),
    getNote: (vault: unknown, path: string) => mockGetNote(path, vault),
    getTasks: (vault: unknown) => mockGetTasks(vault),
    getDoneTasks: (vault: unknown, since: string) => mockGetDoneTasks(since, vault),
    getVaultSettings: (vault: unknown) => mockGetVaultSettings(vault),
  };
});

import { doneListSince } from "../lib/taskList";
import { MAIN_VAULT, VAULTS_KEY } from "../lib/vaultRef";
import {
  loadVaultSettings,
  resetVaultFoldersForTests,
  VAULT_SETTINGS_KEY,
  vaultFolders,
  vaultLinkFormat,
} from "../lib/vaultSettings";
import { makeVaultInfo } from "../test/renderWithVault";
import { VAULT_SCOPED_API_CACHES } from "./cacheRoutes";
import {
  forgetOtherVaultsOffline,
  LAST_SYNCED_AT_KEY,
  syncAllVaults,
  syncVault,
} from "./sync";

beforeEach(() => {
  mockListNotes.mockReset();
  mockGetNote.mockReset();
  mockGetTasks.mockReset().mockResolvedValue([]);
  mockGetDoneTasks.mockReset().mockResolvedValue([]);
  mockListVaults.mockReset();
  // No server settings unless a test sends some, so nothing is stored.
  mockGetVaultSettings.mockReset().mockRejectedValue(new Error("not mocked"));
  window.localStorage.clear();
  resetVaultFoldersForTests();
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

describe("syncVault", () => {
  it("fetches every note returned by listNotes so each is cached", async () => {
    const notes = [makeNoteMeta("a.md"), makeNoteMeta("b.md"), makeNoteMeta("c.md")];
    mockListNotes.mockResolvedValue(notes);
    mockGetNote.mockResolvedValue({
      path: "x",
      title: "x",
      tags: [],
      created: null,
      updated: null,
      content: "",
    });

    await syncVault(MAIN_VAULT);

    expect(mockGetNote).toHaveBeenCalledTimes(notes.length);
    for (const note of notes) {
      expect(mockGetNote).toHaveBeenCalledWith(note.path, MAIN_VAULT);
    }
  });

  it("does not throw and still fetches the rest when one note's fetch rejects", async () => {
    const notes = [makeNoteMeta("a.md"), makeNoteMeta("b.md"), makeNoteMeta("c.md")];
    mockListNotes.mockResolvedValue(notes);
    mockGetNote.mockImplementation((path: string) =>
      path === "b.md"
        ? Promise.reject(new Error("connection dropped"))
        : Promise.resolve({
            path,
            title: path,
            tags: [],
            created: null,
            updated: null,
            content: "",
          }),
    );

    await expect(syncVault(MAIN_VAULT)).resolves.toBeUndefined();

    expect(mockGetNote).toHaveBeenCalledTimes(notes.length);
    for (const note of notes) {
      expect(mockGetNote).toHaveBeenCalledWith(note.path, MAIN_VAULT);
    }
  });

  it("does not throw when listNotes itself fails, and leaves lastSyncedAt unset", async () => {
    mockListNotes.mockRejectedValue(new Error("network error"));

    await expect(syncVault(MAIN_VAULT)).resolves.toBeUndefined();

    expect(mockGetNote).not.toHaveBeenCalled();
    expect(window.localStorage.getItem(LAST_SYNCED_AT_KEY)).toBeNull();
  });

  it("persists a parseable ISO timestamp to localStorage on success", async () => {
    mockListNotes.mockResolvedValue([makeNoteMeta("a.md")]);
    mockGetNote.mockResolvedValue({
      path: "a.md",
      title: "a.md",
      tags: [],
      created: null,
      updated: null,
      content: "",
    });

    await syncVault(MAIN_VAULT);

    const stored = window.localStorage.getItem(LAST_SYNCED_AT_KEY);
    expect(stored).not.toBeNull();
    expect(Number.isNaN(new Date(stored as string).getTime())).toBe(false);
  });

  it("still persists lastSyncedAt even when some individual note fetches fail", async () => {
    mockListNotes.mockResolvedValue([makeNoteMeta("a.md"), makeNoteMeta("b.md")]);
    mockGetNote.mockImplementation((path: string) =>
      path === "b.md"
        ? Promise.reject(new Error("connection dropped"))
        : Promise.resolve({
            path,
            title: path,
            tags: [],
            created: null,
            updated: null,
            content: "",
          }),
    );

    await syncVault(MAIN_VAULT);

    expect(window.localStorage.getItem(LAST_SYNCED_AT_KEY)).not.toBeNull();
  });

  it("fetches the open and done task lists once so Tasks opens offline", async () => {
    mockListNotes.mockResolvedValue([makeNoteMeta("a.md")]);
    mockGetNote.mockResolvedValue({});

    await syncVault(MAIN_VAULT);

    expect(mockGetTasks).toHaveBeenCalledTimes(1);
    expect(mockGetDoneTasks).toHaveBeenCalledTimes(1);
    expect(mockGetDoneTasks).toHaveBeenCalledWith(doneListSince(), MAIN_VAULT);
  });

  it("still persists lastSyncedAt when the task lists fail to fetch", async () => {
    mockListNotes.mockResolvedValue([makeNoteMeta("a.md")]);
    mockGetNote.mockResolvedValue({});
    mockGetTasks.mockRejectedValue(new Error("connection dropped"));
    mockGetDoneTasks.mockRejectedValue(new Error("connection dropped"));

    await expect(syncVault(MAIN_VAULT)).resolves.toBeUndefined();

    expect(mockGetNote).toHaveBeenCalledWith("a.md", MAIN_VAULT);
    expect(window.localStorage.getItem(LAST_SYNCED_AT_KEY)).not.toBeNull();
  });
});

/** A stand-in for the browser's `CacheStorage`, holding requests by URL in
 * caches by name -- enough for the clean-up to list and delete entries. */
class FakeCacheStorage {
  readonly stores = new Map<string, Map<string, { url: string }>>();

  seed(cacheName: string, ...urls: string[]): void {
    const store = this.stores.get(cacheName) ?? new Map();
    for (const url of urls) store.set(url, { url });
    this.stores.set(cacheName, store);
  }

  urls(cacheName: string): string[] {
    return [...(this.stores.get(cacheName)?.keys() ?? [])];
  }

  async has(cacheName: string): Promise<boolean> {
    return this.stores.has(cacheName);
  }

  async delete(cacheName: string): Promise<boolean> {
    return this.stores.delete(cacheName);
  }

  async open(cacheName: string) {
    const store = this.stores.get(cacheName) ?? new Map<string, { url: string }>();
    this.stores.set(cacheName, store);
    return {
      keys: async () => [...store.values()],
      delete: async (request: { url: string }) => store.delete(request.url),
    };
  }
}

function installCaches(fake: FakeCacheStorage | undefined): void {
  Object.defineProperty(window, "caches", {
    configurable: true,
    writable: true,
    value: fake,
  });
}

describe("syncAllVaults", () => {
  const origin = "https://cerebrum.test";

  beforeEach(() => {
    mockListNotes.mockImplementation((vault: string | null) =>
      Promise.resolve([makeNoteMeta(vault === MAIN_VAULT ? "main.md" : `${vault}.md`)]),
    );
    mockGetNote.mockResolvedValue({});
    installCaches(undefined);
  });

  it("prefetches every visible vault's note list, notes and task lists", async () => {
    mockListVaults.mockResolvedValue([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work"),
    ]);

    await syncAllVaults();

    expect(mockListNotes).toHaveBeenCalledWith(MAIN_VAULT);
    expect(mockListNotes).toHaveBeenCalledWith("work");
    expect(mockGetNote).toHaveBeenCalledWith("main.md", MAIN_VAULT);
    expect(mockGetNote).toHaveBeenCalledWith("work.md", "work");
    expect(mockGetTasks).toHaveBeenCalledWith(MAIN_VAULT);
    expect(mockGetTasks).toHaveBeenCalledWith("work");
    expect(mockGetDoneTasks).toHaveBeenCalledWith(doneListSince(), MAIN_VAULT);
    expect(mockGetDoneTasks).toHaveBeenCalledWith(doneListSince(), "work");
  });

  it("records each vault's last-synced time under its own key", async () => {
    mockListVaults.mockResolvedValue([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work"),
    ]);

    await syncAllVaults();

    expect(window.localStorage.getItem(LAST_SYNCED_AT_KEY)).not.toBeNull();
    expect(window.localStorage.getItem(`${LAST_SYNCED_AT_KEY}:work`)).not.toBeNull();
  });

  it("syncs the main vault alone when the vault list can't be fetched", async () => {
    mockListVaults.mockRejectedValue(new Error("network error"));
    window.localStorage.setItem(
      `${LAST_SYNCED_AT_KEY}:work`,
      "2026-12-01T00:00:00.000Z",
    );

    await expect(syncAllVaults()).resolves.toBeUndefined();

    expect(mockListNotes).toHaveBeenCalledTimes(1);
    expect(mockListNotes).toHaveBeenCalledWith(MAIN_VAULT);
    // Without a list nothing is known to be gone, so nothing is deleted.
    expect(window.localStorage.getItem(`${LAST_SYNCED_AT_KEY}:work`)).not.toBeNull();
  });

  // AE5: `work` was removed from the configuration.
  it("deletes the cached requests and stored keys of a vault no longer listed, keeping the main vault's", async () => {
    const fake = new FakeCacheStorage();
    fake.seed(
      "api-notes",
      `${origin}/api/notes`,
      `${origin}/api/notes/a.md`,
      `${origin}/api/v/work/notes`,
      `${origin}/api/v/work/notes/a.md`,
      `${origin}/api/v/archive/notes/b.md`,
    );
    fake.seed("api-graph", `${origin}/api/graph`, `${origin}/api/v/work/graph`);
    fake.seed(
      "api-tasks",
      `${origin}/api/tasks`,
      `${origin}/api/v/work/tasks`,
      `${origin}/api/v/work/tasks/done?since=2026-11-01`,
    );
    fake.seed("api-vaults", `${origin}/api/vaults`);
    installCaches(fake);
    window.localStorage.setItem(VAULT_SETTINGS_KEY, "{}");
    window.localStorage.setItem(`${VAULT_SETTINGS_KEY}:work`, "{}");
    window.localStorage.setItem(`${VAULT_SETTINGS_KEY}:archive`, "{}");
    window.localStorage.setItem(
      `${LAST_SYNCED_AT_KEY}:work`,
      "2026-12-01T00:00:00.000Z",
    );
    window.localStorage.setItem(
      `${LAST_SYNCED_AT_KEY}:archive`,
      "2026-12-01T00:00:00.000Z",
    );
    mockListVaults.mockResolvedValue([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("archive", { read_only: true }),
    ]);

    await syncAllVaults();

    expect(fake.urls("api-notes")).toEqual([
      `${origin}/api/notes`,
      `${origin}/api/notes/a.md`,
      `${origin}/api/v/archive/notes/b.md`,
    ]);
    expect(fake.urls("api-graph")).toEqual([`${origin}/api/graph`]);
    expect(fake.urls("api-tasks")).toEqual([`${origin}/api/tasks`]);
    expect(fake.urls("api-vaults")).toEqual([`${origin}/api/vaults`]);
    expect(window.localStorage.getItem(`${VAULT_SETTINGS_KEY}:work`)).toBeNull();
    expect(window.localStorage.getItem(`${LAST_SYNCED_AT_KEY}:work`)).toBeNull();
    expect(window.localStorage.getItem(VAULT_SETTINGS_KEY)).toBe("{}");
    expect(window.localStorage.getItem(LAST_SYNCED_AT_KEY)).not.toBeNull();
    expect(window.localStorage.getItem(`${VAULT_SETTINGS_KEY}:archive`)).toBe("{}");
    expect(window.localStorage.getItem(`${LAST_SYNCED_AT_KEY}:archive`)).not.toBeNull();
  });

  it("with a single vault, keeps the v0.5.0 keys and cache names and deletes nothing", async () => {
    const fake = new FakeCacheStorage();
    for (const cacheName of VAULT_SCOPED_API_CACHES) {
      fake.seed(cacheName, `${origin}/api/${cacheName.slice("api-".length)}`);
    }
    installCaches(fake);
    window.localStorage.setItem(VAULT_SETTINGS_KEY, "{}");
    mockListVaults.mockResolvedValue([makeVaultInfo("default", { is_default: true })]);

    await syncAllVaults();

    expect(mockListNotes).toHaveBeenCalledTimes(1);
    expect(mockListNotes).toHaveBeenCalledWith(MAIN_VAULT);
    expect([...fake.stores.keys()]).toEqual(["api-notes", "api-graph", "api-tasks"]);
    expect(fake.urls("api-notes")).toEqual([`${origin}/api/notes`]);
    expect(fake.urls("api-graph")).toEqual([`${origin}/api/graph`]);
    expect(fake.urls("api-tasks")).toEqual([`${origin}/api/tasks`]);
    expect(Object.keys(window.localStorage).sort()).toEqual([
      LAST_SYNCED_AT_KEY,
      VAULT_SETTINGS_KEY,
    ]);
  });

  // A Today, template or `[[` pick in a vault not opened yet must already
  // follow that vault's own settings, not the frontend defaults.
  it("loads every other visible vault's settings", async () => {
    mockListVaults.mockResolvedValue([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work"),
    ]);
    mockGetVaultSettings.mockImplementation((vault: string | null) =>
      vault === "work"
        ? Promise.resolve({
            daily_note_folder: "journal",
            templates_folder: "meta/templates",
            link_format: "wikilink",
            read_only: false,
          })
        : Promise.reject(new Error("only work's settings are expected")),
    );

    await syncAllVaults();

    expect(mockGetVaultSettings).toHaveBeenCalledWith("work");
    expect(vaultFolders("work")).toEqual({
      dailyNoteFolder: "journal",
      templatesFolder: "meta/templates",
    });
    expect(vaultLinkFormat("work")).toBe("wikilink");
  });

  // Logging out while a sync is still fetching: the service worker caches
  // each response as it lands, so a sync that kept going would put another
  // vault's notes and last-synced time back after logout cleared them.
  it("stops when logout clears the other vaults mid-sync, leaving nothing of theirs behind", async () => {
    const fake = new FakeCacheStorage();
    installCaches(fake);
    mockListVaults.mockResolvedValue([
      makeVaultInfo("default", { is_default: true }),
      makeVaultInfo("work"),
      makeVaultInfo("archive"),
    ]);
    mockListNotes.mockImplementation((vault: string | null) =>
      Promise.resolve(
        vault === "work"
          ? Array.from({ length: 8 }, (_, i) => makeNoteMeta(`w${i}.md`))
          : [makeNoteMeta(vault === MAIN_VAULT ? "main.md" : `${vault}.md`)],
      ),
    );
    // Stands in for the service worker: a note fetch caches its response
    // when it succeeds.
    const pending: Array<() => void> = [];
    mockGetNote.mockImplementation((path: string, vault: string | null) => {
      if (vault !== "work") return Promise.resolve({});
      return new Promise((resolve) => {
        pending.push(() => {
          fake.seed("api-notes", `${origin}/api/v/work/notes/${path}`);
          resolve({});
        });
      });
    });

    const syncing = syncAllVaults();
    await vi.waitFor(() => expect(pending.length).toBeGreaterThan(0));
    const calledBeforeLogout = mockGetNote.mock.calls.length;

    const forgetting = forgetOtherVaultsOffline();
    await new Promise((resolve) => setTimeout(resolve, 0));
    for (const finish of pending.splice(0)) finish();
    await forgetting;
    // Lets anything the sync still fetches after logout finish too.
    let synced = false;
    void syncing.then(() => {
      synced = true;
    });
    while (!synced) {
      for (const finish of pending.splice(0)) finish();
      await new Promise((resolve) => setTimeout(resolve, 0));
    }

    expect(fake.urls("api-notes")).toEqual([]);
    expect(window.localStorage.getItem(`${LAST_SYNCED_AT_KEY}:work`)).toBeNull();
    expect(mockGetNote).toHaveBeenCalledTimes(calledBeforeLogout);
    expect(mockListNotes).not.toHaveBeenCalledWith("archive");
  });

  it("never throws when the Cache API is missing or storage throws", async () => {
    mockListVaults.mockResolvedValue([makeVaultInfo("default", { is_default: true })]);
    const keySpy = vi.spyOn(Storage.prototype, "key").mockImplementation(() => {
      throw new Error("SecurityError");
    });

    await expect(syncAllVaults()).resolves.toBeUndefined();

    keySpy.mockRestore();
  });
});

describe("forgetOtherVaultsOffline (on logout)", () => {
  const origin = "https://cerebrum.test";

  beforeEach(() => {
    installCaches(undefined);
  });

  it("deletes every other vault's offline data and the vault list, keeping only the main vault's", async () => {
    const fake = new FakeCacheStorage();
    fake.seed(
      "api-notes",
      `${origin}/api/notes`,
      `${origin}/api/notes/a.md`,
      `${origin}/api/v/work/notes`,
      `${origin}/api/v/work/notes/a.md`,
      `${origin}/api/v/archive/notes/b.md`,
    );
    fake.seed("api-graph", `${origin}/api/graph`, `${origin}/api/v/work/graph`);
    fake.seed(
      "api-tasks",
      `${origin}/api/tasks`,
      `${origin}/api/tasks/done?since=2026-11-01`,
      `${origin}/api/v/archive/tasks`,
    );
    fake.seed("api-vaults", `${origin}/api/vaults`);
    fake.seed("lazy-chunks", `${origin}/assets/v/work/chunk.js`);
    installCaches(fake);
    window.localStorage.setItem(VAULT_SETTINGS_KEY, "{}");
    window.localStorage.setItem(LAST_SYNCED_AT_KEY, "2026-12-01T00:00:00.000Z");
    window.localStorage.setItem(`${VAULT_SETTINGS_KEY}:work`, "{}");
    window.localStorage.setItem(`${VAULT_SETTINGS_KEY}:archive`, "{}");
    window.localStorage.setItem(
      `${LAST_SYNCED_AT_KEY}:work`,
      "2026-12-01T00:00:00.000Z",
    );
    window.localStorage.setItem(VAULTS_KEY, "[]");
    window.localStorage.setItem("cerebrum:theme", "dark");

    await forgetOtherVaultsOffline();

    expect(fake.urls("api-notes")).toEqual([
      `${origin}/api/notes`,
      `${origin}/api/notes/a.md`,
    ]);
    expect(fake.urls("api-graph")).toEqual([`${origin}/api/graph`]);
    expect(fake.urls("api-tasks")).toEqual([
      `${origin}/api/tasks`,
      `${origin}/api/tasks/done?since=2026-11-01`,
    ]);
    expect(fake.stores.has("api-vaults")).toBe(false);
    // Only the API caches are this clean-up's business.
    expect(fake.urls("lazy-chunks")).toEqual([`${origin}/assets/v/work/chunk.js`]);
    expect(Object.keys(window.localStorage).sort()).toEqual(
      [LAST_SYNCED_AT_KEY, VAULT_SETTINGS_KEY, "cerebrum:theme"].sort(),
    );
  });

  it("never throws when the Cache API is missing or storage throws", async () => {
    const keySpy = vi.spyOn(Storage.prototype, "key").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    const removeSpy = vi
      .spyOn(Storage.prototype, "removeItem")
      .mockImplementation(() => {
        throw new Error("SecurityError");
      });

    await expect(forgetOtherVaultsOffline()).resolves.toBeUndefined();

    keySpy.mockRestore();
    removeSpy.mockRestore();
  });

  it("forgets other vaults' settings held in memory, keeping the main vault's", async () => {
    mockGetVaultSettings.mockResolvedValue({
      daily_note_folder: "journal",
      templates_folder: "tpl",
      link_format: "wikilink",
      read_only: false,
    });
    await loadVaultSettings(MAIN_VAULT);
    await loadVaultSettings("work");

    await forgetOtherVaultsOffline();

    expect(vaultLinkFormat("work")).toBe("markdown");
    expect(vaultFolders("work").dailyNoteFolder).toBe("daily");
    expect(vaultLinkFormat(MAIN_VAULT)).toBe("wikilink");
  });

  it("drops another vault's settings load still in flight at logout", async () => {
    let answer: (value: unknown) => void = () => {};
    mockGetVaultSettings.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const loading = loadVaultSettings("work");

    await forgetOtherVaultsOffline();
    answer({ link_format: "wikilink" });
    await loading;

    expect(vaultLinkFormat("work")).toBe("markdown");
    expect(window.localStorage.getItem(`${VAULT_SETTINGS_KEY}:work`)).toBeNull();
  });

  it("never throws when a cache operation fails", async () => {
    const fake = new FakeCacheStorage();
    fake.seed("api-vaults", `${origin}/api/vaults`);
    fake.delete = () => Promise.reject(new Error("SecurityError"));
    installCaches(fake);

    await expect(forgetOtherVaultsOffline()).resolves.toBeUndefined();
  });
});
