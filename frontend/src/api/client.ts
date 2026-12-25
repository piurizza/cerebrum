import { MAIN_VAULT, type VaultRef } from "../lib/vaultRef";
import type {
  AccessRole,
  AccountDirectoryEntry,
  AccountSummary,
  ActivityPage,
  ApiTokenMeta,
  AuthMethods,
  CreateAgentRequest,
  CreateAgentResult,
  CreateApiTokenResult,
  CreateInviteResult,
  DefaultAccess,
  EmergencyAccess,
  GroupRole,
  GroupRule,
  InstanceSettings,
  LinkedIdentity,
  LoginResponse,
  OidcStartRequest,
  OidcStartResult,
  PasswordReset,
  VaultPolicy,
  VaultRule,
} from "../types/auth";
import type {
  AcceptRequest,
  AddTaskRequest,
  AttachmentLocation,
  AttachmentUploadResult,
  Board,
  DeletedNotes,
  GraphResponse,
  MovedFolder,
  Note,
  NoteHistory,
  NoteMeta,
  NoteProblems,
  NoteVersion,
  NoteVersionText,
  PropertyKey,
  Proposal,
  Proposals,
  ProposalToReview,
  RenamedTag,
  ReviewLists,
  SearchHit,
  SetTaskDoneRequest,
  TaskItem,
  TaskWriteResult,
  TrashedNotes,
} from "../types/note";
import type {
  InstanceSettingsUpdate,
  VaultPreferences,
  VaultPreferencesUpdate,
} from "../types/settings";
import type {
  CreatedVault,
  RemovedVault,
  VaultInfo,
  VaultSettings,
} from "../types/vault";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

// Every `catch (err: unknown)` block in this app that displays a caught
// error to the user should read `err.message` through this, not
// `String(err)` -- `Error.prototype.toString()` (what `String()` calls)
// prepends the error's `name` (e.g. "ApiError: Invalid registration
// token"), which is exactly the kind of technical noise a user-facing
// error message shouldn't carry.
export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

// The access token lives in memory only -- never localStorage/sessionStorage.
// An in-memory store is more XSS-resistant than persisting a JWT to disk;
// the trade-off is that it doesn't survive a page reload on its own --
// AuthContext's silent refresh on mount (via the httpOnly refresh-token
// cookie) is what restores a session across a reload. `localStorage` does
// hold a few non-credential `cerebrum:` flags (`lastSyncedAt` in
// offline/sync.ts; `sessionEstablished` + the one-shot `loggedOut`
// tombstone in lib/sessionEstablished.ts) -- none is a token or secret, and
// forging `sessionEstablished` via XSS grants no auth, since no access
// token is persisted and the mount refresh flow still adjudicates the
// session.
let accessToken: string | null = null;

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

// Lets `AuthContext` learn when a *post-mount* refresh attempt (triggered
// by `request()`'s 401-retry path below, not the initial mount-time one it
// drives directly) definitively fails, so it can flip `isAuthenticated` to
// `false` and let `RequireAuth` redirect to `/login` -- without this, a
// session that dies mid-use left the authenticated shell mounted with
// every subsequent call throwing, instead of a clean redirect. A plain
// module-level callback, not an event system: this client has exactly one
// consumer (`AuthContext`) and no need for multiple subscribers.
let onRefreshFailure: (() => void) | null = null;

export function setOnRefreshFailure(callback: (() => void) | null): void {
  onRefreshFailure = callback;
}

// Lets `OfflineContext` learn when a live request genuinely fails at the
// network layer (`fetch()` itself never got a response), vs. succeeding
// (even with a non-2xx status -- that still proves the network reached the
// server). `navigator.onLine` only reliably reports the OS's network-
// interface state, not whether *this* configured server is reachable --
// verified live against the real desktop app: a docker container going
// down while the host machine's wifi stays up leaves `navigator.onLine`
// `true` the whole time, so a banner driven by it alone never appears even
// though the user is silently viewing a stale cached snapshot (exactly the
// scenario R5 exists to surface). Plain module-level callbacks, mirroring
// `onRefreshFailure` above: one consumer, no need for an event system.
let onNetworkFailure: (() => void) | null = null;
let onNetworkRecovery: (() => void) | null = null;

export function setOnNetworkStatusChange(
  callbacks: { onFailure: () => void; onRecovery: () => void } | null,
): void {
  onNetworkFailure = callbacks?.onFailure ?? null;
  onNetworkRecovery = callbacks?.onRecovery ?? null;
}

// The two endpoints that must never trigger a refresh-and-retry on 401:
// `/auth/login` (a failed login is a real 401 the caller needs to see, not
// something a token refresh could ever fix) and `/auth/refresh` itself
// (retrying a failed refresh with another refresh would loop forever).
function isAuthBootstrapPath(path: string): boolean {
  return path === "/auth/login" || path === "/auth/refresh";
}

// How long a single request through fetchWithToken() gets before it's
// treated as failed. Every other authenticated call (notes CRUD, tasks,
// search, uploads, admin) funnels through here, so without this a silently
// hanging connection (dropped wifi, a firewall swallowing packets --
// "hanging, not refusing", the same case vite.config.ts's
// networkTimeoutSeconds exists for) would leave fetch() never resolving:
// no error, no onNetworkFailure signal, and the calling UI (e.g. a save
// button) stuck indefinitely. Longer than refreshSession()'s
// REFRESH_TIMEOUT_MS since this path also carries attachment uploads,
// which can legitimately take longer than a bare auth POST (review finding
// #5, 2026-08-31 code review).
const FETCH_TIMEOUT_MS = 15_000;

/** For what changes many notes one after another. The server goes on whatever
 * the browser does, so giving up early would only hide the result. */
const LONG_TIMEOUT_MS = 60 * 60 * 1000;

interface RequestOptions extends RequestInit {
  timeoutMs?: number;
}

async function fetchWithToken(
  path: string,
  init: RequestOptions | undefined,
  token: string | null,
): Promise<Response> {
  const headers = new Headers(init?.headers);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const controller = new AbortController();
  const timeout = window.setTimeout(
    () => controller.abort(),
    init?.timeoutMs ?? FETCH_TIMEOUT_MS,
  );
  // No caller currently passes its own `signal`, but respect one if it ever
  // does -- abort our own controller when theirs fires, rather than
  // silently overwriting it with ours below.
  init?.signal?.addEventListener("abort", () => controller.abort());
  try {
    const response = await fetch(`${API_BASE}/api${path}`, {
      ...init,
      headers,
      // Needed so the httpOnly refresh-token cookie is sent to
      // `/api/auth/refresh` -- harmless on every other request since they
      // don't read cookies at all.
      credentials: "include",
      signal: controller.signal,
    });
    // Deciding what a response means for the "can I reach my server" signal:
    //  - `X-SW-Cache-Fallback` header: the service worker served this from
    //    cache during an outage (vite.config.ts). It looks like a live 200
    //    but the server is unreachable -- treat as a failure so the offline
    //    banner and write-gating stay engaged while sync.ts's pool of
    //    proactive GETs settles.
    //  - a 5xx on a GET: nginx up, backend unreachable -- same as a dropped
    //    connection. Scoped to GET (which is what the SW cache-fallback
    //    rules cover): a one-off 5xx on a write must stay a plain error, not
    //    strand the whole app read-only.
    //  - anything else (2xx, or a 4xx -- the server answering): recovery.
    const method = (init?.method ?? "GET").toUpperCase();
    if (
      response.headers.get("X-SW-Cache-Fallback") ||
      (method === "GET" && response.status >= 500)
    ) {
      onNetworkFailure?.();
    } else {
      onNetworkRecovery?.();
    }
    return response;
  } catch (err) {
    onNetworkFailure?.();
    throw err;
  } finally {
    window.clearTimeout(timeout);
  }
}

// Thrown instead of a plain `Error` on any non-2xx response, so callers
// that need the status code (e.g. distinguishing a validation failure
// from an auth failure) don't have to string-match the message -- see
// `LoginPage.tsx`, which used to check `String(err).includes("401")`
// before this existed.
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

// A conditional `putNote()` refused with 412: the note changed or was
// deleted since it was loaded (`baseVersion`), or already exists
// (`createOnly`). Still an `ApiError` with `status` 412, so callers that
// only show the message need no change.
export class NoteConflictError extends ApiError {
  constructor(message: string) {
    super(message, 412);
    this.name = "NoteConflictError";
  }
}

// Rejected instead of a saved or deleted note when the server made a proposal
// of the change, which an account with propose access gets. Not an `ApiError`:
// nothing went wrong. It rejects so that no caller takes it for a saved note.
export class ProposedError extends Error {
  readonly proposal: Proposal;

  constructor(proposal: Proposal) {
    super("Proposed: the note stays as it is until someone accepts the change.");
    this.name = "ProposedError";
    this.proposal = proposal;
  }
}

// Every backend error response is FastAPI's default `{"detail": "..."}`
// shape (confirmed across every route in this codebase) -- and that
// `detail` text is already the right, specific, user-facing message
// (e.g. "password must be at least 12 characters", "Invalid registration
// token"). Discarding it in favor of a generic "POST /path failed: 400"
// forced every form on this page to show a useless error no matter what
// actually went wrong. Falls back to the generic message only when the
// body isn't the expected shape (a network-level failure, a non-JSON
// response, or a future endpoint that doesn't follow the convention).
async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const body: unknown = await response.clone().json();
    if (
      body !== null &&
      typeof body === "object" &&
      "detail" in body &&
      typeof body.detail === "string"
    ) {
      return body.detail;
    }
  } catch {
    // Not JSON (or no body at all) -- fall through to the generic message.
  }
  return null;
}

async function toResult<T>(
  response: Response,
  path: string,
  init?: RequestInit,
): Promise<T> {
  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new ApiError(
      detail ?? `${init?.method ?? "GET"} ${path} failed: ${response.status}`,
      response.status,
    );
  }
  if (response.status === 204) {
    return undefined as T;
  }
  if (response.status === 202) {
    throw new ProposedError((await response.json()) as Proposal);
  }
  return (await response.json()) as T;
}

// The shared 401-detect-refresh-retry logic, factored out from `request()`
// so `fetchAttachmentBlobUrl()` below can reuse it without either calling
// bare `fetchWithToken()` (which has no retry -- a stale access token would
// just fail) or duplicating this retry logic ad-hoc (two copies of "detect
// 401, refresh, retry once" drifting apart over time). Returns the raw
// `Response`; each caller does its own response-to-value conversion
// (`toResult()`'s JSON parsing here, blob reading in the attachments case).
async function fetchWithRetry(path: string, init?: RequestOptions): Promise<Response> {
  let response = await fetchWithToken(path, init, accessToken);

  if (response.status === 401 && !isAuthBootstrapPath(path)) {
    const refreshedToken = await refreshAccessToken();
    if (refreshedToken) {
      response = await fetchWithToken(path, init, refreshedToken);
    }
    // On refresh failure `refreshAccessToken()` has already cleared the
    // access token; `response` here is still the original 401, which the
    // caller's response handling below turns into a thrown error -- no
    // second retry, no navigation (this module has no router access;
    // `AuthContext` is responsible for redirecting to /login once it
    // observes this).
  }

  return response;
}

async function request<T>(path: string, init?: RequestOptions): Promise<T> {
  const response = await fetchWithRetry(path, init);
  return toResult<T>(response, path, init);
}

// How long a single `/api/auth/refresh` attempt gets before it's treated
// as failed. Without this, a hung network call would never resolve --
// and since this fetch runs inside the `navigator.locks` critical section
// below, a hang here blocks every tab's refresh indefinitely, which in
// turn leaves `AuthContext`'s mount-time `loading` flag stuck `true`
// forever (its `.finally()` never fires).
const REFRESH_TIMEOUT_MS = 10_000;

// The actual `/api/auth/refresh` POST call, factored out from
// `refreshAccessToken()`'s locking/dedup logic below so that logic isn't
// duplicated fetch plumbing `request()` already provides. Deliberately NOT
// built on `request()`/`fetchWithToken()`: this call must never send an
// `Authorization` header, even if `accessToken` happens to be stale or set
// -- refresh authenticates via the httpOnly cookie only, and a stray bearer
// token here would be misleading to anyone reading this code later. Not
// exported: every caller, in-tab or cross-tab, must go through the
// `navigator.locks`-guarded `refreshAccessToken()` below, never this raw
// fetch directly -- see that function's docstring for why.
// Set by refreshSession() below, distinguishing a network-layer failure
// (the fetch itself never got a response back -- DNS failure, connection
// refused, this call's own timeout aborting it) from an explicit HTTP
// rejection (a response DID come back, e.g. a 401 -- the server was
// reached and said no). AuthContext's offline-restore fallback (KTD0)
// needs exactly this distinction: a network failure with a previously
// synced snapshot is offline continuity; an explicit rejection must still
// log the user out even when a snapshot exists, or a genuinely revoked
// session would never actually get logged out while a stale snapshot sits
// in localStorage. Module-scoped rather than thrown/returned from
// refreshSession() to avoid changing that function's or performRefresh()'s
// external contract for their other callers.
let lastRefreshFailureWasNetworkError = false;

export function refreshFailureWasNetworkError(): boolean {
  return lastRefreshFailureWasNetworkError;
}

// Set by refreshSession() below: true ONLY when the last refresh got a
// response whose status was 401 or 403 -- a reachable server explicitly
// rejecting the session. False for a network-layer failure, this call's own
// timeout, a 5xx, or a success. AuthContext (KTD-A) uses this to decide
// whether a failed mount refresh means "the session is genuinely dead --
// redirect to /login and clear the session-established marker" or "the
// server is just unreachable -- fall back to the cached vault". This is a
// finer distinction than `lastRefreshFailureWasNetworkError`, which stays
// false for both a 5xx and a 401; after U4 lands, AuthContext consumes this
// one instead and `refreshFailureWasNetworkError()` has no remaining
// consumer (kept for now to avoid churning its tests).
let lastRefreshFailureWasAuthRejection = false;

export function refreshFailureWasAuthRejection(): boolean {
  return lastRefreshFailureWasAuthRejection;
}

async function refreshSession(): Promise<string> {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), REFRESH_TIMEOUT_MS);
  let response: Response;
  try {
    try {
      response = await fetch(`${API_BASE}/api/auth/refresh`, {
        method: "POST",
        credentials: "include",
        signal: controller.signal,
      });
    } catch (err) {
      // fetch() itself rejected -- no HTTP response was ever received.
      // Never a real server verdict, regardless of the underlying cause.
      // But NOT every rejection here means "genuinely offline": this same
      // catch also fires when our own AbortController above aborts fetch()
      // after REFRESH_TIMEOUT_MS -- a reachable-but-slow-or-blocked server
      // (a captive network device, or an adversary on the same LAN who can
      // merely delay/drop this one request for 10s) looks identical to a
      // dead network here unless distinguished. Since
      // `lastRefreshFailureWasNetworkError` gates KTD0's offline-restore
      // concession -- an unverified session being treated as authenticated
      // -- only a genuine network-layer failure (DNS, connection refused,
      // no route) may set it; our own timeout firing must not (review
      // finding #4, 2026-08-31 code review). `AbortError` is the standard
      // DOM exception name fetch() throws when its AbortSignal fires.
      // Still surfaced via onNetworkFailure -- a hang is real degradation
      // worth reflecting in the UI-facing offline banner -- just not
      // trusted for the auth decision.
      const isOwnTimeout = err instanceof DOMException && err.name === "AbortError";
      lastRefreshFailureWasNetworkError = !isOwnTimeout;
      lastRefreshFailureWasAuthRejection = false;
      onNetworkFailure?.();
      throw err;
    }
    // A response came back, so the network layer reached *something*. But a
    // 5xx here means the backend is down behind a still-up nginx -- for the
    // offline signal that is "unreachable", same as a dropped connection
    // (this is refreshSession()'s deliberate carve-out from the GET-only 5xx
    // rule in fetchWithToken(): the mount refresh is the reliable
    // onNetworkFailure trigger, and it is never SW-cached). A <500 response
    // is the server answering -- recovery.
    if (response.status >= 500) {
      onNetworkFailure?.();
    } else {
      onNetworkRecovery?.();
    }
    lastRefreshFailureWasNetworkError = false;
    if (!response.ok) {
      // A response came back and the server said no. A 401/403 is a
      // definitive auth rejection (KTD-A -- redirect to /login); anything
      // else (a 5xx especially) is not.
      lastRefreshFailureWasAuthRejection =
        response.status === 401 || response.status === 403;
      throw new Error(`POST /auth/refresh failed: ${response.status}`);
    }
    lastRefreshFailureWasAuthRejection = false;
    const data = (await response.json()) as LoginResponse;
    return data.access_token;
  } finally {
    window.clearTimeout(timeout);
  }
}

async function performRefresh(): Promise<string | null> {
  try {
    const token = await refreshSession();
    setAccessToken(token);
    return token;
  } catch {
    setAccessToken(null);
    onRefreshFailure?.();
    return null;
  }
}

// Cross-tab single-flight guard: the refresh-token cookie is shared
// browser-wide, so two tabs racing to refresh at the same moment would
// otherwise both call `/api/auth/refresh` -- the second one would look
// identical to token-theft (an already-rotated refresh token being reused)
// and get rejected, force-logging out a legitimate session.
// `navigator.locks.request()` serializes this not just within one tab's
// in-page state but across every open tab of the same origin.
//
// Exported and the ONLY entry point into refreshing a session -- this
// includes `AuthContext`'s mount-time silent-refresh attempt (restoring a
// session on page reload), which is exactly the moment several tabs are
// most likely to hit this concurrently (reopening a window, waking from
// sleep). Calling the raw `refreshSession()` from there instead would
// skip this guard entirely and reintroduce the false-positive-theft race
// this function exists to prevent.
export async function refreshAccessToken(): Promise<string | null> {
  const tokenBeforeRefresh = accessToken;

  return navigator.locks.request("auth-refresh", async () => {
    // Another tab (or another caller in this tab) may have already won
    // the lock race and refreshed by the time we get in here -- if the
    // in-memory token moved on from what we saw before requesting the
    // lock, use that instead of hitting `/auth/refresh` again.
    if (accessToken !== tokenBeforeRefresh) {
      return accessToken;
    }
    return performRefresh();
  });
}

export function encodeNotePath(path: string): string {
  return path.split("/").map(encodeURIComponent).join("/");
}

// The API base of `vault`, relative to `/api` (KTD8): empty for the main
// vault, whose paths stay the v0.5.0 ones, so a single-vault install sees
// no change in its requests or its offline cache; `/v/<name>` for any
// other. Every vault-scoped function below takes the vault explicitly
// (KTD9): an editor keeps writing to the vault its note came from even
// after the user switches.
function vaultApiBase(vault: VaultRef): string {
  return vault === MAIN_VAULT ? "" : `/v/${encodeURIComponent(vault)}`;
}

function noteApiPath(vault: VaultRef, path: string): string {
  return `${vaultApiBase(vault)}/notes/${encodeNotePath(path)}`;
}

// The vaults this account may use, the main vault first. Not vault-scoped.
/** With `all`, for an admin, also the vaults it manages but may not read. */
export function listVaults(all = false): Promise<VaultInfo[]> {
  return request<VaultInfo[]>(all ? "/vaults?all=true" : "/vaults");
}

// Vaults created, removed and restored while the server runs (admin).
export function createVault(name: string): Promise<CreatedVault> {
  return request<CreatedVault>("/vaults", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export function removeVault(name: string): Promise<void> {
  return request<void>(`/vaults/${encodeURIComponent(name)}`, { method: "DELETE" });
}

export function restoreVault(name: string): Promise<CreatedVault> {
  return request<CreatedVault>(`/vaults/${encodeURIComponent(name)}/restore`, {
    method: "POST",
  });
}

export function listRemovedVaults(): Promise<RemovedVault[]> {
  return request<RemovedVault[]>("/vaults/removed");
}

export function listNotes(vault: VaultRef): Promise<NoteMeta[]> {
  return request<NoteMeta[]>(`${vaultApiBase(vault)}/notes`);
}

export function getVaultSettings(vault: VaultRef): Promise<VaultSettings> {
  return request<VaultSettings>(`${vaultApiBase(vault)}/vault-settings`);
}

/** The notes that need repair, such as broken frontmatter. */
export function getNoteProblems(vault: VaultRef): Promise<NoteProblems> {
  return request<NoteProblems>(`${vaultApiBase(vault)}/note-problems`);
}

/** Sets frontmatter keys of the note loaded as `baseVersion` (null takes a key
 * out), refused with 412 when it changed since. */
export function setNoteProperties(
  vault: VaultRef,
  path: string,
  set: Record<string, string | number | boolean | null>,
  baseVersion: string,
): Promise<Note> {
  return request<Note>(`${noteApiPath(vault, path)}/properties`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ set, base_version: baseVersion }),
  });
}

/** The board every vault has, or the one the note at `path` describes. */
export function getBoard(vault: VaultRef, path: string | null): Promise<Board> {
  const query = path === null ? "" : `?${new URLSearchParams({ path })}`;
  return request<Board>(`${vaultApiBase(vault)}/board${query}`);
}

export function getReviews(vault: VaultRef): Promise<ReviewLists> {
  return request<ReviewLists>(`${vaultApiBase(vault)}/reviews`);
}

export function getProperties(vault: VaultRef, limit: number): Promise<PropertyKey[]> {
  return request<PropertyKey[]>(`${vaultApiBase(vault)}/properties?limit=${limit}`);
}

export function getNote(vault: VaultRef, path: string): Promise<Note> {
  return request<Note>(noteApiPath(vault, path));
}

/** getNote() for the offline copy, which a vault that logs who reads its notes
 * tells from a person opening one. */
export function getNoteForOffline(vault: VaultRef, path: string): Promise<Note> {
  return request<Note>(noteApiPath(vault, path), {
    headers: { "X-Offline-Copy": "true" },
  });
}

// Rejected by getLiveNote() and the live task lists when the service
// worker answered from its cache because the server couldn't be reached
// (`X-SW-Cache-Fallback`).
export class CachedNoteError extends Error {
  constructor() {
    super("The server can't be reached right now.");
    this.name = "CachedNoteError";
  }
}

// A GET that refuses the service worker's cached answer.
// fetchWithToken() has already reported the outage either way.
async function liveRequest<T>(path: string): Promise<T> {
  const response = await fetchWithRetry(path);
  if (response.headers.get("X-SW-Cache-Fallback")) {
    throw new CachedNoteError();
  }
  return toResult<T>(response, path);
}

// getNote() for when only the file as it is now will do, such as merging a
// save the server refused: a cached copy may be older than the file that
// refused it.
export function getLiveNote(vault: VaultRef, path: string): Promise<Note> {
  return liveRequest<Note>(noteApiPath(vault, path));
}

/** The note's version as it is now, without its text. */
export async function getCurrentVersion(
  vault: VaultRef,
  path: string,
): Promise<string> {
  const { version } = await liveRequest<{ version: string }>(
    `${noteApiPath(vault, path)}/version`,
  );
  return version;
}

/** The id of the signed-in account, to tell accounts apart in what this browser
 * keeps; null without a token. Not checked, so good for nothing else. */
export function signedInUser(): string | null {
  try {
    const claims = accessToken?.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return claims ? String(JSON.parse(window.atob(claims)).sub) : null;
  } catch {
    return null;
  }
}

// Without options the save is unconditional. `baseVersion` is the `version`
// the note had when it was loaded, so a note changed elsewhere since is
// refused instead of overwritten; `createOnly` refuses the save if a note
// already exists. Either refusal rejects with a `NoteConflictError`. Custom
// headers rather than If-Match/If-None-Match, which nginx evaluates itself.
export async function putNote(
  vault: VaultRef,
  path: string,
  content: string,
  options: { baseVersion?: string; createOnly?: boolean } = {},
): Promise<Note> {
  const headers: Record<string, string> = { "Content-Type": "text/markdown" };
  if (options.baseVersion !== undefined) {
    headers["X-Base-Version"] = options.baseVersion;
  }
  if (options.createOnly) {
    headers["X-Create-Only"] = "1";
  }
  try {
    return await request<Note>(noteApiPath(vault, path), {
      method: "PUT",
      headers,
      body: content,
    });
  } catch (err) {
    if (err instanceof ApiError && err.status === 412) {
      throw new NoteConflictError(err.message);
    }
    throw err;
  }
}

export function deleteNote(vault: VaultRef, path: string): Promise<void> {
  return request<void>(noteApiPath(vault, path), { method: "DELETE" });
}

/** The proposed changes, the newest first: everyone's for who may write,
 * otherwise one's own. `path` narrows them to one note. */
export function getProposals(
  vault: VaultRef,
  state: "open" | "decided",
  path?: string,
): Promise<Proposals> {
  const query = new URLSearchParams({ state });
  if (path !== undefined) query.set("path", path);
  return request<Proposals>(`${vaultApiBase(vault)}/proposals?${query}`);
}

export function getProposal(vault: VaultRef, id: number): Promise<ProposalToReview> {
  return request<ProposalToReview>(`${vaultApiBase(vault)}/proposals/${id}`);
}

function sendToProposal<T>(
  vault: VaultRef,
  id: number,
  end: string,
  body?: object,
  method = "POST",
): Promise<T> {
  return request<T>(`${vaultApiBase(vault)}/proposals/${id}${end}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
}

/** Saves what was proposed, or deletes the note. `version` is the note's when
 * the two were compared, null for none. */
export function acceptProposal(
  vault: VaultRef,
  id: number,
  body: AcceptRequest,
): Promise<Proposal> {
  return sendToProposal(vault, id, "/accept", body);
}

export function rejectProposal(
  vault: VaultRef,
  id: number,
  body: { revision: number; reason: string },
): Promise<Proposal> {
  return sendToProposal(vault, id, "/reject", body);
}

export function reviseProposal(
  vault: VaultRef,
  id: number,
  body: { revision: number; version: string | null; text: string },
): Promise<Proposal> {
  return sendToProposal(vault, id, "", body, "PUT");
}

export function withdrawProposal(vault: VaultRef, id: number): Promise<Proposal> {
  return sendToProposal(vault, id, "/withdraw");
}

/** The deleted notes that can be restored, the last deleted first. */
export function getTrash(vault: VaultRef, limit: number): Promise<TrashedNotes> {
  return request<TrashedNotes>(`${vaultApiBase(vault)}/trash?limit=${limit}`);
}

/** Puts a deleted note back. `path` is its path in the trash. */
export async function restoreNote(vault: VaultRef, path: string): Promise<void> {
  await request<unknown>(`${vaultApiBase(vault)}/trash/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
}

/** A page of the note's versions, the newest first. */
export function getNoteHistory(
  vault: VaultRef,
  path: string,
  cursor: string | null = null,
): Promise<NoteHistory> {
  const query = cursor === null ? "" : `?cursor=${encodeURIComponent(cursor)}`;
  return request<NoteHistory>(`${noteApiPath(vault, path)}/history${query}`);
}

/** The text of one version, at the path the note had then. */
export function getNoteVersion(
  vault: VaultRef,
  version: Pick<NoteVersion, "id" | "path">,
): Promise<NoteVersionText> {
  return request<NoteVersionText>(
    `${noteApiPath(vault, version.path)}/history/${version.id}`,
  );
}

/** Saves an older version as the note at `path`. `baseVersion` is the note's
 * version as the caller sees it, null when there is no note. */
export function restoreNoteVersion(
  vault: VaultRef,
  path: string,
  version: Pick<NoteVersion, "id" | "path">,
  baseVersion: string | null,
): Promise<Note> {
  return request<Note>(`${noteApiPath(vault, path)}/history/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id: version.id,
      path: version.path,
      base_version: baseVersion,
    }),
  });
}

/** The deleted notes that only the history still has. */
export function getDeletedNotes(vault: VaultRef, limit: number): Promise<DeletedNotes> {
  return request<DeletedNotes>(`${vaultApiBase(vault)}/deleted-notes?limit=${limit}`);
}

/** Deletes a note in the trash for good. */
export function purgeNote(vault: VaultRef, path: string): Promise<void> {
  return request<void>(`${vaultApiBase(vault)}/trash/${encodeNotePath(path)}`, {
    method: "DELETE",
  });
}

export function moveNote(
  vault: VaultRef,
  path: string,
  newPath: string,
  title?: string,
): Promise<Note> {
  return request<Note>(`${noteApiPath(vault, path)}/move`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ new_path: newPath, title: title ?? null }),
  });
}

export function getGraph(vault: VaultRef): Promise<GraphResponse> {
  return request<GraphResponse>(`${vaultApiBase(vault)}/graph`);
}

export function getTasks(vault: VaultRef): Promise<TaskItem[]> {
  return request<TaskItem[]>(`${vaultApiBase(vault)}/tasks`);
}

// Tasks ticked with a done date on or after `since` (YYYY-MM-DD), newest
// first. A task ticked without a date isn't listed.
export function getDoneTasks(vault: VaultRef, since: string): Promise<TaskItem[]> {
  return request<TaskItem[]>(doneTasksPath(vault, since));
}

// The task lists for right after a write: the service worker's cache may
// still hold the lists from before it, so a cached answer is refused with
// a CachedNoteError rather than shown.
export function getLiveTasks(vault: VaultRef): Promise<TaskItem[]> {
  return liveRequest<TaskItem[]>(`${vaultApiBase(vault)}/tasks`);
}

export function getLiveDoneTasks(vault: VaultRef, since: string): Promise<TaskItem[]> {
  return liveRequest<TaskItem[]>(doneTasksPath(vault, since));
}

function doneTasksPath(vault: VaultRef, since: string): string {
  return `${vaultApiBase(vault)}/tasks/done?since=${encodeURIComponent(since)}`;
}

// Appends `- [ ] <text>` to the daily note for `date`, which the server
// creates first, headed `heading`, when it doesn't exist. Rejects with an
// ApiError: 422 for text that is empty once trimmed.
export function addTask(
  vault: VaultRef,
  body: AddTaskRequest,
): Promise<TaskWriteResult> {
  return request<TaskWriteResult>(`${vaultApiBase(vault)}/tasks`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// Ticks (`done` with the local `date`) or unticks the task on `line` of
// `path`, a 1-based line of the raw file. Rejects with an ApiError: 409 when
// that line no longer holds a task with this text, 404 when the note is
// gone. Resolves with the note as written, whose content and version
// replace any copy the caller holds.
export function setTaskDone(
  vault: VaultRef,
  body: SetTaskDoneRequest,
): Promise<TaskWriteResult> {
  return request<TaskWriteResult>(`${vaultApiBase(vault)}/tasks/done`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Moves a folder with everything in it; the links to its notes follow. */
export function moveFolder(
  vault: VaultRef,
  folder: string,
  newFolder: string,
  intoExisting: boolean,
): Promise<MovedFolder> {
  return request<MovedFolder>(`${vaultApiBase(vault)}/folders/move`, {
    method: "POST",
    timeoutMs: LONG_TIMEOUT_MS,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      folder,
      new_folder: newFolder,
      into_existing: intoExisting,
    }),
  });
}

/** Renames a tag, and those under it, in every note that has it. */
export function renameTag(
  vault: VaultRef,
  tag: string,
  newTag: string,
): Promise<RenamedTag> {
  return request<RenamedTag>(`${vaultApiBase(vault)}/tags/rename`, {
    method: "POST",
    timeoutMs: LONG_TIMEOUT_MS,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tag, new_tag: newTag }),
  });
}

export function getBacklinks(vault: VaultRef, path: string): Promise<NoteMeta[]> {
  return request<NoteMeta[]>(`${noteApiPath(vault, path)}/backlinks`);
}

export interface SearchAnswer {
  hits: SearchHit[];
  /** The query the hits are for, when no note matched the one asked. */
  corrected: string | null;
}

export async function searchNotes(
  vault: VaultRef,
  query: string,
): Promise<SearchAnswer> {
  const path = `${vaultApiBase(vault)}/search?q=${encodeURIComponent(query)}`;
  const response = await fetchWithRetry(path);
  const corrected = response.headers.get("X-Search-Corrected");
  return {
    hits: await toResult<SearchHit[]>(response, path),
    corrected: corrected === null ? null : decodeURIComponent(corrected),
  };
}

// Uploads raw bytes (not `FormData`/multipart) matching the backend's
// `POST /api/attachments` contract, which reads the request body directly
// and infers the type from `Content-Type`. Built on `request()`
// rather than a bespoke `fetch()` call so a paste that races an expired
// access token still gets the same 401-refresh-and-retry handling every
// other authenticated call gets, instead of silently failing.
export function uploadAttachment(
  vault: VaultRef,
  notePath: string,
  file: File,
  contentType: string,
): Promise<AttachmentUploadResult> {
  return request<AttachmentUploadResult>(
    `${vaultApiBase(vault)}/attachments?note_path=${encodeURIComponent(notePath)}`,
    {
      method: "POST",
      headers: { "Content-Type": contentType },
      body: file,
    },
  );
}

// Finds the image an Obsidian-style embed (`![[cat.png]]`) in `fromNote`
// refers to, anywhere in the vault: the server picks among same-named
// images the way wikilinks pick among notes. Rejects with a 404 `ApiError`
// when nothing matches.
export function findAttachment(
  vault: VaultRef,
  name: string,
  fromNote: string,
): Promise<AttachmentLocation> {
  const query = `name=${encodeURIComponent(name)}&from=${encodeURIComponent(fromNote)}`;
  return request<AttachmentLocation>(
    `${vaultApiBase(vault)}/attachments/find?${query}`,
  );
}

// Fetches an attachment's raw image bytes through `GET
// /api/attachments/{path}` and returns an object URL for the resulting
// blob, so `<img>` tags can reference it without embedding the access
// token in a URL (which `<img src>` can't attach an `Authorization` header
// to anyway, and a URL-embedded token would leak into browser history/
// logs). Built on `fetchWithRetry()` -- not `request()` -- because
// `request()`/`toResult()` always parses the response as JSON; image bytes
// need `response.blob()` instead. Still throws the same `ApiError` shape as
// `request()` on a non-2xx response so callers can `.catch()` it the same
// way as everywhere else in this codebase. Callers are responsible for
// `URL.revokeObjectURL()`-ing the result once it's no longer displayed.
export async function fetchAttachmentBlobUrl(
  vault: VaultRef,
  attachmentPath: string,
): Promise<string> {
  const path = `${vaultApiBase(vault)}/attachments/${encodeNotePath(attachmentPath)}`;
  const response = await fetchWithRetry(path);

  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new ApiError(
      detail ?? `GET ${path} failed: ${response.status}`,
      response.status,
    );
  }

  const blob = await response.blob();
  return URL.createObjectURL(blob);
}

// --- Auth ---

export async function login(username: string, password: string): Promise<void> {
  await finishLogout();
  const data = await request<LoginResponse>("/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  setAccessToken(data.access_token);
}

// The logout request in flight. `login()` waits for it: its answer clears the
// refresh cookie, and landing after a login's it would clear the new one.
let pendingLogout: Promise<void> = Promise.resolve();
// The last logout never reached the server, so its session still works.
let logoutUnconfirmed = false;

/** Run before a sign-in, whose new cookie would replace the old one: after
 * that, nothing could end the old session any more. Never rejects, so a
 * failure doesn't stop the sign-in. */
async function finishLogout(): Promise<void> {
  await pendingLogout;
  if (logoutUnconfirmed) await endSession();
}

/** Ends the session on the server: its refresh cookie works no more, not even
 * a copy of it. Resolves to whether the server confirmed. Takes the refresh
 * lock, so a refresh in flight in any tab finishes first and its new cookie
 * is the one that is ended. `keepalive` lets it finish when the page is
 * closed or left. A plain HTTP address has no locks: sent without one. */
export function endSession(): Promise<boolean> {
  const send = async () => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), REFRESH_TIMEOUT_MS);
    try {
      const response = await fetch(`${API_BASE}/api/auth/refresh/logout`, {
        method: "POST",
        credentials: "include",
        keepalive: true,
        signal: controller.signal,
      });
      return response.ok;
    } finally {
      window.clearTimeout(timeout);
    }
  };
  const answer = navigator.locks
    ? navigator.locks.request("auth-refresh", send)
    : send();
  const ended = answer.catch(() => false);
  pendingLogout = ended.then((confirmed) => {
    logoutUnconfirmed = !confirmed;
  });
  return ended;
}

// Changing the password revokes every session the account holds, this
// one's included, and the response hands back a fresh session the same way
// login does (new access token here, new refresh-token cookie set by the
// response). Adopting the new access token immediately keeps this device
// signed in; every other device is signed out on its next refresh.
export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  const data = await request<LoginResponse>("/account/password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
  setAccessToken(data.access_token);
}

export function register(
  username: string,
  password: string,
  token: string,
): Promise<void> {
  return request<void>("/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password, token }),
  });
}

/** With the token of an admin's link; returns the username to sign in with. */
export async function resetPassword(token: string, password: string): Promise<string> {
  const { username } = await request<{ username: string }>("/auth/reset-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, password }),
  });
  return username;
}

// --- Sign-in provider (OpenID Connect) ---

// Which sign-in methods this server offers: whether password login is on,
// and the configured provider's display name (null when there is none).
// Unauthenticated, like login -- the login and register pages need it
// before anyone is signed in.
export function getAuthMethods(): Promise<AuthMethods> {
  return request<AuthMethods>("/auth/methods");
}

// Starts a provider round trip. The server sets a short-lived HttpOnly
// flow cookie and returns the provider's authorization URL; the caller then
// navigates the whole page there (`window.location.assign`), and the
// provider sends the browser back to the server's callback. `login` and
// `register` need no session; `link` needs this tab's access token (sent by
// `request()` like any authenticated call) and, for an account with a
// password, `current_password` -- a wrong one is a 403, not a 401, so it
// never triggers the refresh-and-retry path.
export async function startOidc(body: OidcStartRequest): Promise<OidcStartResult> {
  await finishLogout();
  return request<OidcStartResult>("/auth/oidc/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function getLinkedIdentity(): Promise<LinkedIdentity> {
  return request<LinkedIdentity>("/account/identity");
}

// 409 when unlinking would leave the account with no password it can sign
// in with -- surfaced through `ApiError` like every other refusal.
export function unlinkIdentity(): Promise<void> {
  return request<void>("/account/identity", { method: "DELETE" });
}

// --- Personal API tokens ---

/** When a new token ends, and the only vaults it is for; null is no limit. */
export interface TokenLimits {
  expires_in_days?: number | null;
  vaults?: string[] | null;
}

// A read-only token may only read notes: the server refuses it every write,
// every admin action and these token routes.
export function createApiToken(
  name: string,
  readOnly = false,
  limits: TokenLimits = {},
): Promise<CreateApiTokenResult> {
  return request<CreateApiTokenResult>("/tokens", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, read_only: readOnly, ...limits }),
  });
}

export function listApiTokens(): Promise<ApiTokenMeta[]> {
  return request<ApiTokenMeta[]>("/tokens");
}

export function revokeApiToken(id: number): Promise<void> {
  return request<void>(`/tokens/${id}`, { method: "DELETE" });
}

// --- Admin ---

export function createInvite(): Promise<CreateInviteResult> {
  return request<CreateInviteResult>("/invites", { method: "POST" });
}

export function listAccounts(): Promise<AccountSummary[]> {
  return request<AccountSummary[]>("/accounts");
}

export function deactivateAccount(id: number): Promise<void> {
  return request<void>(`/accounts/${id}/deactivate`, { method: "POST" });
}

export function reactivateAccount(id: number): Promise<void> {
  return request<void>(`/accounts/${id}/reactivate`, { method: "POST" });
}

/** For good. Only a deactivated account. */
export function eraseAccount(id: number): Promise<void> {
  return request<void>(`/accounts/${id}/erase`, { method: "POST" });
}

export function createPasswordReset(id: number): Promise<PasswordReset> {
  return request<PasswordReset>(`/accounts/${id}/password-reset`, { method: "POST" });
}

// Who may use which vault (KTD1). Every vault is named by its current name,
// the main vault's included. All admin-only: a 403 tells a member apart.
export function listVaultRules(): Promise<VaultRule[]> {
  return request<VaultRule[]>("/vault-rules");
}

export function setVaultRule(
  userId: number,
  vault: string,
  role: AccessRole,
): Promise<VaultRule> {
  return request<VaultRule>(`/vault-rules/${userId}/${encodeURIComponent(vault)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role }),
  });
}

export function deleteVaultRule(userId: number, vault: string): Promise<void> {
  return request<void>(`/vault-rules/${userId}/${encodeURIComponent(vault)}`, {
    method: "DELETE",
  });
}

// The same for one vault, by the vault's own people (KTD17, KTD20): an owner
// sets the rules and the default, a maintainer the review period. A 403 says
// the account is not that, a 404 that it may not use the vault at all.
function vaultAccessPath(vault: string): string {
  return `/vaults/${encodeURIComponent(vault)}`;
}

export function listRulesOfVault(vault: string): Promise<VaultRule[]> {
  return request<VaultRule[]>(`${vaultAccessPath(vault)}/rules`);
}

export function setRuleOfVault(
  vault: string,
  userId: number,
  role: AccessRole,
): Promise<VaultRule> {
  return request<VaultRule>(`${vaultAccessPath(vault)}/rules/${userId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role }),
  });
}

export function deleteRuleOfVault(vault: string, userId: number): Promise<void> {
  return request<void>(`${vaultAccessPath(vault)}/rules/${userId}`, {
    method: "DELETE",
  });
}

/** The admins who read the vault now without a rule. */
export function listEmergencyAccess(vault: string): Promise<EmergencyAccess[]> {
  return request<EmergencyAccess[]>(`${vaultAccessPath(vault)}/emergency-access`);
}

export function takeEmergencyAccess(
  vault: string,
  reason: string,
  hours: number,
): Promise<EmergencyAccess[]> {
  return request<EmergencyAccess[]>(`${vaultAccessPath(vault)}/emergency-access`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason, hours }),
  });
}

export function endEmergencyAccess(vault: string, userId: number): Promise<void> {
  return request<void>(`${vaultAccessPath(vault)}/emergency-access/${userId}`, {
    method: "DELETE",
  });
}

export function listGroupRules(vault: string): Promise<GroupRule[]> {
  return request<GroupRule[]>(`${vaultAccessPath(vault)}/group-rules`);
}

/** Answers with every group rule of the vault. */
export function setGroupRule(
  vault: string,
  group: string,
  role: GroupRole,
): Promise<GroupRule[]> {
  return request<GroupRule[]>(`${vaultAccessPath(vault)}/group-rules`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group, role }),
  });
}

export function deleteGroupRule(vault: string, group: string): Promise<void> {
  const query = new URLSearchParams({ group });
  return request<void>(`${vaultAccessPath(vault)}/group-rules?${query}`, {
    method: "DELETE",
  });
}

export function getVaultPolicy(vault: string): Promise<VaultPolicy> {
  return request<VaultPolicy>(`${vaultAccessPath(vault)}/policy`);
}

/** `null` goes back to the instance default. */
export function setVaultDefaultAccess(
  vault: string,
  level: DefaultAccess | null,
): Promise<VaultPolicy> {
  return request<VaultPolicy>(`${vaultAccessPath(vault)}/access-default`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ access_without_rule: level }),
  });
}

/** Log who reads which note of a vault, or stop. */
export function setReadLog(vault: string, logsReads: boolean): Promise<void> {
  return request<void>(`${vaultAccessPath(vault)}/read-log`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ logs_reads: logsReads }),
  });
}

/** `null` turns the period off. */
export function setReviewPeriod(
  vault: string,
  days: number | null,
): Promise<VaultPolicy> {
  return request<VaultPolicy>(`${vaultAccessPath(vault)}/review-period`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ review_period_days: days }),
  });
}

/** The usernames a vault owner picks from when giving access. */
export function listAccountDirectory(): Promise<AccountDirectoryEntry[]> {
  return request<AccountDirectoryEntry[]>("/account-directory");
}

// An account that cannot sign in, made for one vault, with its first token
// (KTD6). The response carries that token's plaintext, shown once.
export function createAgent(body: CreateAgentRequest): Promise<CreateAgentResult> {
  return request<CreateAgentResult>("/accounts/agents", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// Any account's tokens, for an admin (KTD7). Minting works only for an
// account that cannot sign in, so an admin never holds a person's token.
export function listAccountTokens(accountId: number): Promise<ApiTokenMeta[]> {
  return request<ApiTokenMeta[]>(`/accounts/${accountId}/tokens`);
}

export function createAccountToken(
  accountId: number,
  name: string,
  readOnly = false,
  limits: TokenLimits = {},
): Promise<CreateApiTokenResult> {
  return request<CreateApiTokenResult>(`/accounts/${accountId}/tokens`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, read_only: readOnly, ...limits }),
  });
}

export function revokeAccountToken(accountId: number, tokenId: number): Promise<void> {
  return request<void>(`/accounts/${accountId}/tokens/${tokenId}`, {
    method: "DELETE",
  });
}

// The instance-wide switches: each field says where its value came from, and
// one a server variable sets is locked (R3).
export function getInstanceSettings(): Promise<InstanceSettings> {
  return request<InstanceSettings>("/instance-settings");
}

/** Only the fields in `change` are touched; `null` clears a saved value,
 * even on a locked field. A new value on a locked field is refused (409). */
export function updateInstanceSettings(
  change: InstanceSettingsUpdate,
): Promise<InstanceSettings> {
  return request<InstanceSettings>("/instance-settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change),
  });
}

/** What applies in `vault` now: daily-note folder, templates folder, link
 * format and home note, each with where it came from. */
export function getVaultPreferences(vault: string): Promise<VaultPreferences> {
  return request<VaultPreferences>(`${vaultAccessPath(vault)}/preferences`);
}

/** Only the fields in `change` are touched; `null` or a blank text clears
 * a saved value, even on a locked field. */
export function updateVaultPreferences(
  vault: string,
  change: VaultPreferencesUpdate,
): Promise<VaultPreferences> {
  return request<VaultPreferences>(`${vaultAccessPath(vault)}/preferences`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change),
  });
}

// --- Activity log (admin) ---

/** What the activity log is narrowed to: a vault, an account, and a time
 * range as UTC ISO timestamps (`since` included, `until` excluded). */
export interface ActivityFilters {
  vault?: string;
  userId?: number;
  since?: string;
  until?: string;
  action?: string;
}

function activityQuery(filters: ActivityFilters, extra: Record<string, string> = {}) {
  const params = new URLSearchParams(extra);
  if (filters.vault) params.set("vault", filters.vault);
  if (filters.userId !== undefined) params.set("user_id", String(filters.userId));
  if (filters.since) params.set("since", filters.since);
  if (filters.until) params.set("until", filters.until);
  if (filters.action) params.set("action", filters.action);
  const query = params.toString();
  return query ? `?${query}` : "";
}

/** One page of the log, newest first; `cursor` is the previous page's
 * `next_cursor`. */
export function getActivity(
  filters: ActivityFilters,
  cursor?: number | null,
): Promise<ActivityPage> {
  const extra: Record<string, string> =
    cursor == null ? {} : { cursor: String(cursor) };
  return request<ActivityPage>(`/activity${activityQuery(filters, extra)}`);
}

/** The log as a CSV file, fetched through the signed-in client (a plain
 * link would carry no login) and returned as a blob to save, as
 * `fetchAttachmentBlobUrl` does for an attachment. */
export async function downloadActivityCsv(filters: ActivityFilters): Promise<Blob> {
  const path = `/activity.csv${activityQuery(filters)}`;
  const response = await fetchWithRetry(path);

  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new ApiError(
      detail ?? `GET ${path} failed: ${response.status}`,
      response.status,
    );
  }

  return response.blob();
}
