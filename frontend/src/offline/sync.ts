import {
  getDoneTasks,
  getNoteForOffline,
  getTasks,
  listNotes,
  listVaults,
} from "../api/client";
import { removeAllDrafts } from "../lib/drafts";
import { doneListSince } from "../lib/taskList";
import {
  MAIN_VAULT,
  VAULTS_KEY,
  type VaultRef,
  vaultKey,
  vaultRefOf,
} from "../lib/vaultRef";
import {
  forgetOtherVaultSettings,
  loadVaultSettings,
  VAULT_SETTINGS_KEY,
} from "../lib/vaultSettings";
import {
  API_VAULTS_CACHE,
  VAULT_SCOPED_API_CACHES,
  vaultNameOfApiUrl,
} from "./cacheRoutes";

/** localStorage key this module owns -- read at mount by U4's offline
 * banner as its initial "last known good" timestamp, which is why this
 * has to be `localStorage`, not in-memory state: the flagship offline
 * flow is "go offline, reload, still see the vault", and in-memory state
 * doesn't survive that reload. This is the main vault's key, its v0.5.0
 * name (R2); another vault's is `lastSyncedAtKey(name)`. */
export const LAST_SYNCED_AT_KEY = "cerebrum:lastSyncedAt";

/** Where `vault`'s last-synced time is stored: the main vault keeps its
 * v0.5.0 key, any other vault gets its own `:<name>` suffix (KTD12). */
export function lastSyncedAtKey(vault: VaultRef): string {
  return vault === MAIN_VAULT ? LAST_SYNCED_AT_KEY : `${LAST_SYNCED_AT_KEY}:${vault}`;
}

// Small worker pool, not one `fetch` per note in parallel -- a vault can
// have hundreds of notes, and firing them all at once would hammer the
// backend (and, on a slow link, likely blow past the service worker's own
// per-request `networkTimeoutSeconds` in vite.config.ts before most of
// them even get a turn). 5 is an arbitrary middle ground between "fast
// enough to finish a sync in reasonable time" and "polite to the server".
const SYNC_CONCURRENCY = 5;

// Bumped by `forgetOtherVaultsOffline()` when the session ends. A sync
// started before it stops at its next step: the service worker caches
// every response a sync fetches, so one that kept going after logout
// would put another vault's offline copy back right after it was deleted.
let syncGeneration = 0;
// The `syncAllVaults()` runs in flight (one from `main.tsx`, one from
// `login()` can overlap), awaited by `forgetOtherVaultsOffline()` before it
// deletes a second time, so nothing a run was already fetching stays after.
const runningSyncs = new Set<Promise<void>>();
// How many `syncAllVaults()` runs have started, so `forgetOtherVaultsOffline()`
// can tell a run started after it (a quick re-login) whose data it must keep.
let syncStarts = 0;

function isCurrent(generation: number): boolean {
  return generation === syncGeneration;
}

/**
 * Proactively fetches the entire vault -- the note list and every note's
 * content -- while the app has a live connection (R1: the offline snapshot
 * must cover the whole vault, not just notes the user happened to open).
 *
 * This function doesn't write to any cache itself; it relies entirely on
 * `vite.config.ts`'s `NetworkFirst` runtime-caching rule to intercept each
 * successful `getNote`/`listNotes` fetch and cache the response as a side
 * effect of it succeeding. That also explains the failure handling below:
 * there's no explicit rollback or cleanup for a sync interrupted partway,
 * because Workbox only ever caches responses that actually succeeded --
 * whatever was fetched before the interruption is already safely cached,
 * and the next successful sync naturally supersedes it.
 *
 * Never throws: this is called fire-and-forget from `main.tsx` on
 * successful load (KTD3), and a sync failure must never surface as an
 * unhandled rejection or block the app from rendering. Callers that want
 * to know whether it actually completed should check `lastSyncedAt()`
 * (via `LAST_SYNCED_AT_KEY`) instead.
 */
export function syncVault(vault: VaultRef): Promise<void> {
  return syncVaultIn(vault, syncGeneration);
}

/** `syncVault()` for a run started in `generation`, stopping before each
 * further request, and without recording a last-synced time, once the
 * session has ended since. */
async function syncVaultIn(vault: VaultRef, generation: number): Promise<void> {
  let notePaths: string[];
  try {
    notePaths = (await listNotes(vault)).map((note) => note.path);
  } catch (err) {
    // Couldn't even get the note list -- nothing to cache this run. Most
    // likely cause is the server being unreachable, which is exactly the
    // condition this whole feature exists to tolerate, so this is an
    // expected, non-exceptional outcome, not a bug -- log at a level that
    // doesn't page anyone but stays visible for debugging.
    console.warn("Vault sync: could not list notes", err);
    return;
  }
  // The session ended while the list loaded: the task lists below would be
  // cached too, putting another vault's offline copy back after logout.
  if (!isCurrent(generation)) return;

  // Alongside the notes rather than after them: it never throws, so it is
  // only awaited before the sync counts as done.
  const taskLists = syncTaskLists(vault);

  await runWithConcurrency(notePaths, SYNC_CONCURRENCY, async (path) => {
    if (!isCurrent(generation)) return;
    try {
      await getNoteForOffline(vault, path);
    } catch (err) {
      // One note failing to fetch (e.g. the connection drops mid-sync)
      // must not affect any other note in this batch -- see the
      // docstring above on why no special partial-sync handling is
      // needed beyond simply not letting this rejection propagate.
      console.warn(`Vault sync: could not cache note "${path}"`, err);
    }
  });

  await taskLists;

  if (isCurrent(generation)) persistLastSyncedAt(vault);
}

/**
 * Syncs every vault this account can see (R11), one after another so the
 * server sees the same load as a single vault's sync, then deletes what is
 * kept offline for vaults no longer in the list (AE5). When the list can't
 * be fetched (an older server, no session yet, no connection) only the
 * main vault is synced and nothing is deleted: without a list nothing is
 * known to be gone.
 *
 * Also loads each other vault's settings (folders, link format, read-only),
 * so Today, templates and the `[[` picker follow them in a vault not
 * opened yet. The main vault's load runs next to this call already.
 *
 * Stops at its next step once the session ends (`forgetOtherVaultsOffline()`).
 *
 * Never throws, like `syncVault()`: called fire-and-forget from `main.tsx`
 * on load and from `AuthContext.login()`.
 */
export async function syncAllVaults(): Promise<void> {
  syncStarts += 1;
  const run = syncAllVaultsIn(syncGeneration);
  runningSyncs.add(run);
  try {
    await run;
  } finally {
    runningSyncs.delete(run);
  }
}

async function syncAllVaultsIn(generation: number): Promise<void> {
  let visible: string[];
  let vaults: VaultRef[];
  let mainListed: boolean;
  try {
    const listed = await listVaults();
    // A vault the server can't serve right now (`ok: false`) answers with
    // an empty index, which would replace the note list kept offline from
    // its last good sync. It stays visible, so nothing of it is deleted.
    // The same holds for a vault still building its first index.
    vaults = listed
      .filter((info) => info.ok !== false && (info.status ?? "ready") === "ready")
      .map(vaultRefOf);
    visible = listed.filter((info) => !info.is_default).map((info) => info.name);
    mainListed = listed.some((info) => info.is_default);
  } catch (err) {
    console.warn("Vault sync: could not list vaults", err);
    if (isCurrent(generation)) await syncVaultIn(MAIN_VAULT, generation);
    return;
  }
  if (!isCurrent(generation)) return;

  // Alongside the notes: `loadVaultSettings()` never throws, and drops an
  // answer that lands after the session ended.
  const settings = Promise.all(visible.map((name) => loadVaultSettings(name)));

  for (const vault of vaults) {
    if (!isCurrent(generation)) break;
    await syncVaultIn(vault, generation);
  }
  await settings;

  if (isCurrent(generation)) await forgetHiddenVaults(new Set(visible), mainListed);
}

/** Deletes another vault's cached `/api/v/<name>/` responses and its stored
 * settings and last-synced time for every name not in `visible`. The main
 * vault's bare-path entries and unsuffixed keys go too only when
 * `mainListed` is false: a list the server just sent lacks it, so this
 * account may no longer read it (KTD15). A failed or offline list request
 * never gets here, so it never deletes them. */
async function forgetHiddenVaults(
  visible: Set<string>,
  mainListed: boolean,
): Promise<void> {
  removeStoredKeys(visible);
  if (!mainListed) removeMainVaultKeys();
  try {
    await deleteCachedRequests(visible, !mainListed);
  } catch (err) {
    // No Cache API (an insecure origin, some private modes) or a storage
    // error: the next sync tries again.
    console.warn("Vault sync: could not clear removed vaults' offline copies", err);
  }
}

/** When a session ends: deletes what is kept offline for every vault but the
 * main one -- their cached `/api/v/<name>/` responses, stored settings and
 * last-synced times -- and the vault list, cached and stored. With `mainToo`,
 * an explicit logout, the main vault's goes as well, and the unsaved text of
 * every vault; a session that ended by itself keeps them. Also forgets their settings held in memory, and stops any
 * sync still running.
 *
 * Deletes at once, so closing the tab right after logout leaves nothing
 * behind, and storage goes before memory, so a component re-reading
 * another vault's settings when told they changed gets the defaults rather
 * than the stored copy back. A sync already running may still land
 * responses it had requested, so once those are back everything is
 * deleted again -- unless a sync started since (a quick re-login), whose
 * data must stay; that sync deletes vaults its own list lacks when done.
 *
 * Never throws: called fire-and-forget from `AuthContext` when the session
 * ends, by logout or not, and from `syncOnAppStart()`. */
export async function forgetOtherVaultsOffline({
  mainToo = false,
}: {
  mainToo?: boolean;
} = {}): Promise<void> {
  syncGeneration += 1;
  const startsBefore = syncStarts;
  const draining = [...runningSyncs];
  removeOtherVaultsStoredData();
  if (mainToo) {
    removeMainVaultKeys();
    removeAllDrafts();
  }
  forgetOtherVaultSettings();
  await deleteOtherVaultsCachedData(mainToo);
  // Never rejects (see `syncAllVaults()`); `allSettled` only to be sure.
  await Promise.allSettled(draining);
  if (syncStarts !== startsBefore) return;
  removeOtherVaultsStoredData();
  if (mainToo) removeMainVaultKeys();
  await deleteOtherVaultsCachedData(mainToo);
}

/** Starts the app's sync on load (`main.tsx`).
 *
 * With no session on record (logged out, or never logged in), first deletes
 * what is kept offline for vaults but the main one, as logout does: a
 * request made after logout (a page still open, the login page's own) can
 * have cached another vault's responses again. Nothing is synced then: the
 * sync's first request would refresh the session a logout is still ending
 * (one made offline), and cache the notes it deleted. A session that is
 * restored without a record syncs from `AuthContext`. The one exception is a
 * provider sign-in landing on this load (`providerLanding`), which is a fresh
 * login and syncs every vault; its forget starts first, so it doesn't stop
 * that sync.
 *
 * Never throws. */
export async function syncOnAppStart(
  sessionOnRecord: boolean,
  providerLanding: boolean,
): Promise<void> {
  if (sessionOnRecord) {
    await syncAllVaults();
    return;
  }
  const forgetting = forgetOtherVaultsOffline();
  await Promise.all([forgetting, providerLanding ? syncAllVaults() : undefined]);
}

function removeOtherVaultsStoredData(): void {
  removeStoredKeys(new Set());
  try {
    window.localStorage.removeItem(VAULTS_KEY);
  } catch {
    // Storage unavailable: nothing was stored there to delete.
  }
}

async function deleteOtherVaultsCachedData(mainToo: boolean): Promise<void> {
  try {
    await deleteCachedRequests(new Set(), mainToo);
  } catch (err) {
    console.warn("Logout: could not clear other vaults' offline copies", err);
  }
  try {
    await cacheStorage()?.delete(API_VAULTS_CACHE);
  } catch (err) {
    console.warn("Logout: could not clear the cached vault list", err);
  }
}

/** The main vault's stored settings and last-synced time, its v0.5.0 keys. */
function removeMainVaultKeys(): void {
  try {
    window.localStorage.removeItem(VAULT_SETTINGS_KEY);
    window.localStorage.removeItem(LAST_SYNCED_AT_KEY);
  } catch {
    // Storage unavailable: nothing was stored there to delete.
  }
}

function removeStoredKeys(visible: Set<string>): void {
  const prefixes = [`${VAULT_SETTINGS_KEY}:`, `${LAST_SYNCED_AT_KEY}:`];
  try {
    const storage = window.localStorage;
    const stale: string[] = [];
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key === null) continue;
      const prefix = prefixes.find((p) => key.startsWith(p));
      if (prefix && !visible.has(key.slice(prefix.length))) stale.push(key);
    }
    for (const key of stale) storage.removeItem(key);
  } catch {
    // Storage unavailable: nothing was stored there to delete.
  }
}

/** The Cache API, or undefined where there is none (an insecure origin,
 * some private modes). */
function cacheStorage(): CacheStorage | undefined {
  return typeof window.caches === "undefined" ? undefined : window.caches;
}

/** Deletes each cached vault-scoped response of another vault not in
 * `visible`, and the main vault's bare-path ones too with `includeMain`.
 * Every bare path in these caches is the main vault's. */
async function deleteCachedRequests(
  visible: Set<string>,
  includeMain = false,
): Promise<void> {
  const storage = cacheStorage();
  if (!storage) return;
  for (const cacheName of VAULT_SCOPED_API_CACHES) {
    // `open()` would create a cache that isn't there.
    if (!(await storage.has(cacheName))) continue;
    const cache = await storage.open(cacheName);
    for (const request of await cache.keys()) {
      const name = vaultNameOfApiUrl(request.url);
      const stale = name === null ? includeMain : !visible.has(name);
      if (stale) await cache.delete(request);
    }
  }
}

/** Fetches the open and done task lists so the Tasks page opens offline
 * too, cached the same way as the notes above. A failure here doesn't
 * fail the sync: the notes are what the offline snapshot is for. */
async function syncTaskLists(vault: VaultRef): Promise<void> {
  const results = await Promise.allSettled([
    getTasks(vault),
    getDoneTasks(vault, doneListSince()),
  ]);
  for (const result of results) {
    if (result.status === "rejected") {
      console.warn("Vault sync: could not cache the task lists", result.reason);
    }
  }
}

function persistLastSyncedAt(vault: VaultRef): void {
  try {
    window.localStorage.setItem(lastSyncedAtKey(vault), new Date().toISOString());
  } catch {
    // Persistence is a nice-to-have for this run -- storage can throw
    // (Safari's "Block all cookies", sandboxed iframes, etc.), same
    // rationale as ThemeContext's localStorage write.
  }
}

/** The single reader for the last-synced keys, owned by this module
 * alongside the writer above, guarded against the same storage-denied
 * conditions the write side already defends against. Every vault's
 * last-synced time on this device, by `vaultKey()` (`""` for the main
 * vault); a vault never synced here has no entry. */
export function readAllLastSyncedAt(): Record<string, string> {
  const result: Record<string, string> = {};
  const prefix = `${LAST_SYNCED_AT_KEY}:`;
  try {
    const storage = window.localStorage;
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key === null) continue;
      let name: string;
      if (key === LAST_SYNCED_AT_KEY) name = vaultKey(MAIN_VAULT);
      else if (key.startsWith(prefix)) name = key.slice(prefix.length);
      else continue;
      const value = storage.getItem(key);
      if (value !== null) result[name] = value;
    }
  } catch {
    // Storage unavailable: as if nothing had ever synced.
  }
  return result;
}

/** Runs `worker` over `items` with at most `limit` calls in flight at
 * once, by having `limit` "lanes" each pull the next item off a shared
 * index as soon as they finish their current one -- simpler than a
 * chunked `Promise.all` over fixed-size batches, and keeps all `limit`
 * lanes continuously busy instead of the whole batch waiting on its
 * slowest member before starting the next one. */
async function runWithConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<void>,
): Promise<void> {
  let nextIndex = 0;

  async function lane(): Promise<void> {
    while (nextIndex < items.length) {
      const item = items[nextIndex];
      nextIndex += 1;
      await worker(item);
    }
  }

  const lanes = Array.from({ length: Math.min(limit, items.length) }, () => lane());
  await Promise.all(lanes);
}
