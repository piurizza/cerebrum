/** Which API responses the service worker keeps for offline use, and in
 * which cache (`vite.config.ts`'s `runtimeCaching`). Shared with
 * `sync.ts`, which deletes a removed vault's entries from the same caches.
 *
 * KTD12: one cache per category for every vault. The main vault's bare
 * paths (`/api/notes/...`) and another vault's (`/api/v/<name>/notes/...`)
 * land in the same cache, so a single-vault install keeps its v0.5.0 cache
 * names and entries (R2).
 *
 * Each matcher must stay self-contained -- a regex literal and nothing
 * from outside its own body. vite-plugin-pwa copies a `urlPattern` into the
 * generated service worker as source text, where no import or module
 * constant exists. They match on `url.pathname` alone so they keep working
 * when `VITE_API_BASE_URL` points at another origin (the desktop app). */

export const API_NOTES_CACHE = "api-notes";
export const API_GRAPH_CACHE = "api-graph";
export const API_TASKS_CACHE = "api-tasks";
export const API_VAULTS_CACHE = "api-vaults";

/** The caches that hold vault-scoped responses. */
export const VAULT_SCOPED_API_CACHES = [
  API_NOTES_CACHE,
  API_GRAPH_CACHE,
  API_TASKS_CACHE,
];

interface MatchOptions {
  url: URL;
  request: { method: string };
}

/** `listNotes()` (`GET /api/notes`) and `getNote(path)`
 * (`GET /api/notes/<path>`, `path` possibly holding further encoded `/`s),
 * bare or under `/api/v/<name>/`. Not a note's older versions
 * (`GET /api/notes/<path>/history...`): text removed from a note would stay
 * in the browser. Nor its version, asked for to see whether it changed. */
export const matchNotesRequest = ({ url, request }: MatchOptions): boolean =>
  request.method === "GET" &&
  /^\/api\/(?:v\/[^/]+\/)?notes(?:\/.*)?$/.test(url.pathname) &&
  !/\.md\/(?:version|history(?:\/[0-9a-f]+)?)$/.test(url.pathname);

export const matchGraphRequest = ({ url, request }: MatchOptions): boolean =>
  request.method === "GET" && /^\/api\/(?:v\/[^/]+\/)?graph$/.test(url.pathname);

/** The open list (`GET /api/tasks`) and the done list
 * (`GET /api/tasks/done?since=...`), bare or under `/api/v/<name>/`. */
export const matchTasksRequest = ({ url, request }: MatchOptions): boolean =>
  request.method === "GET" &&
  /^\/api\/(?:v\/[^/]+\/)?tasks(?:\/done)?$/.test(url.pathname);

/** `listVaults()` (`GET /api/vaults`) only, so the vault switcher works
 * offline, not the admin's list with `all`. Not vault-scoped. */
export const matchVaultListRequest = ({ url, request }: MatchOptions): boolean =>
  request.method === "GET" && url.pathname === "/api/vaults" && url.search === "";

/** The vault a cached API URL belongs to: its name for `/api/v/<name>/...`,
 * null for the main vault's bare paths and anything else. */
export function vaultNameOfApiUrl(url: string): string | null {
  let pathname: string;
  try {
    pathname = new URL(url, "http://localhost").pathname;
  } catch {
    return null;
  }
  const match = /^\/api\/v\/([^/]+)\//.exec(pathname);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return match[1];
  }
}
