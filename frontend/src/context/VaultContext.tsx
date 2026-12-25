import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { ApiError, listVaults } from "../api/client";
import { parseVaultPath, vaultRoute } from "../lib/routes";
import {
  currentVaultInfo,
  MAIN_VAULT,
  VAULTS_KEY,
  type VaultRef,
} from "../lib/vaultRef";
import { loadVaultSettings } from "../lib/vaultSettings";
import type { VaultInfo } from "../types/vault";
import { useAuth } from "./AuthContext";
import { useOffline } from "./OfflineContext";

interface VaultContextValue {
  /** The vault the page is about. */
  vault: VaultRef;
  /** The vaults this account can see, main first, as last known: empty
   * until a list has ever loaded. */
  vaults: VaultInfo[];
  /** The vault's name when there is more than one vault to tell apart,
   * otherwise null: a single-vault install shows no vault name (R2, R9). */
  shownName: string | null;
  /** The vault opened earlier in this session, but the list the server
   * just sent no longer has it (removed, or this account's access to it).
   * The page stays (an editor may hold unsaved text) under a banner. */
  unavailable: boolean;
  /** The main vault may be one this account can't use (KTD15): no list
   * has come yet in this session to say, or the last one lacked it. A
   * main-vault 404 then shows no error (`useIsHiddenVaultMiss`), as the
   * list on its way moves the page to a vault the account has. */
  mainMayBeHidden: boolean;
  /** Asks for the vault list again now, after the vaults changed (one
   * created, removed or restored in Settings). */
  refreshVaults: () => void;
}

const NO_REFRESH = () => {};

// Outside a provider (most component tests, and nothing in the app) the
// main vault, as a single-vault install has it.
const VaultContext = createContext<VaultContextValue>({
  vault: MAIN_VAULT,
  vaults: [],
  shownName: null,
  unavailable: false,
  mainMayBeHidden: false,
  refreshVaults: NO_REFRESH,
});

const NO_VAULTS: VaultInfo[] = [];

// How often the list is asked for again while a vault is indexing (KTD13).
const INDEXING_POLL_MS = 2000;

// Pages that belong to no vault (`vaultRoute`'s docstring). The others at a
// bare address are the main vault's.
const GLOBAL_PAGES = ["/settings"];

function isGlobalPage(pathname: string): boolean {
  return GLOBAL_PAGES.some(
    (page) => pathname === page || pathname.startsWith(`${page}/`),
  );
}

function readCachedVaults(): VaultInfo[] | null {
  try {
    const stored = window.localStorage.getItem(VAULTS_KEY);
    const parsed: unknown = stored ? JSON.parse(stored) : null;
    return Array.isArray(parsed) ? (parsed as VaultInfo[]) : null;
  } catch {
    // No storage (private window) or a corrupt value: as if never cached.
    return null;
  }
}

function writeCachedVaults(vaults: VaultInfo[]): void {
  try {
    window.localStorage.setItem(VAULTS_KEY, JSON.stringify(vaults));
  } catch {
    // Storage unavailable: this session's list still serves.
  }
}

/** Resolves the vault the address names (R8). A bare address is the main
 * vault at once, never waiting on `listVaults()`, so a single-vault install,
 * offline or not, behaves as before (R2). A `/v/<name>/` address needs the
 * list: this session's, or the last one cached while it loads or when it
 * can't. "Vault not found" is only said when a list the server just sent
 * lacks the name, so a slow or offline start never claims a vault is gone,
 * and only for a vault not opened earlier in this session from such a list
 * (a cached list doesn't count): one dropped from a later list keeps its page (and an editor's unsaved text, with
 * its guard) under a banner instead.
 * `/v/<main-name>/...` redirects to the bare address (KTD8).
 *
 * The main vault can be hidden from an account like any other (KTD15).
 * The bare address still opens it at once, and once this session's list
 * arrives without it, a bare vault address goes to the first listed
 * vault's home (a deep link too: that vault has no such note), or to a
 * "No vaults available" page when the list is empty. Global pages
 * (Settings) stay, working in the first listed vault. A main vault opened
 * from an earlier list in this session that a later one drops keeps its
 * page under the banner instead, as another vault does. */
export function VaultProvider({ children }: { children: ReactNode }) {
  const { pathname, search, hash } = useLocation();
  const { isOffline } = useOffline();
  const [cached] = useState(readCachedVaults);
  // This session's list, once one has loaded.
  const [loaded, setLoaded] = useState<VaultInfo[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // Every `/v/<name>/` vault opened in this session from a list the server
  // sent, by name. Written after render, read by the next one.
  const opened = useRef(new Set<string>());
  // Whether a list loaded in this session had the main vault, so a later
  // one without it keeps the open page under a banner.
  const mainOpened = useRef(false);

  // Asked again on Retry and when the connection comes back. A failure
  // keeps a list already loaded.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` and `isOffline` only trigger a refetch
  useEffect(() => {
    let cancelled = false;
    listVaults()
      .then((vaults) => {
        if (cancelled) return;
        setLoaded(vaults);
        setFailed(false);
        writeCachedVaults(vaults);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt, isOffline]);

  // A vault building its first index changes status without anything the
  // page did: ask again every 2 seconds until none is indexing. A failed
  // poll keeps the list and the next one tries again.
  const anyIndexing = loaded?.some((v) => v.status === "indexing") ?? false;
  useEffect(() => {
    if (!anyIndexing) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      listVaults()
        .then((vaults) => {
          if (cancelled) return;
          setLoaded(vaults);
          writeCachedVaults(vaults);
        })
        .catch(() => {});
    }, INDEXING_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [anyIndexing]);
  const refreshVaults = useCallback(() => setAttempt((n) => n + 1), []);
  // What an admin changed meanwhile, such as whether the vault logs its readers,
  // shows when a tab left open is looked at again.
  useEffect(() => {
    function refreshWhenVisible() {
      if (document.visibilityState === "visible") refreshVaults();
    }
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => document.removeEventListener("visibilitychange", refreshWhenVisible);
  }, [refreshVaults]);

  const known = loaded ?? cached;
  const { name, rest } = parseVaultPath(pathname);
  const info = name === null ? null : (known?.find((v) => v.name === name) ?? null);
  const mainListed = loaded === null ? null : loaded.some((v) => v.is_default);
  useEffect(() => {
    if (mainListed) mainOpened.current = true;
  }, [mainListed]);
  // This session's list lacks the main vault, which wasn't open before.
  const mainHidden = mainListed === false && !mainOpened.current;
  const onGlobalPage = name === null && isGlobalPage(pathname);
  const firstListed = loaded?.[0] ?? null;
  let vault: VaultRef = name === null || info?.is_default ? MAIN_VAULT : name;
  if (onGlobalPage && mainHidden && firstListed !== null) vault = firstListed.name;
  // Opened only once a list loaded in this session has it: a cached list
  // from an earlier session may still name a vault since removed, which
  // the first loaded list then answers with "Vault not found".
  const openedFromLoaded = name !== null && info !== null && loaded !== null;
  useEffect(() => {
    if (openedFromLoaded && name !== null) opened.current.add(name);
  }, [openedFromLoaded, name]);
  // Unmounting the page here would drop an editor's unsaved text past its
  // unsaved-changes guard: a vault already open stays, under a banner.
  const unavailable =
    (name !== null && info === null && loaded !== null && opened.current.has(name)) ||
    (name === null && vault === MAIN_VAULT && mainListed === false && !mainHidden);
  const mainMayBeHidden = (loaded === null && !failed) || mainListed === false;
  const resolved = name === null || info !== null || unavailable;

  // Another vault's own conventions (folders, link format, read-only).
  // The main vault's load on app start and on login stays as it was.
  useEffect(() => {
    if (resolved && vault !== MAIN_VAULT) void loadVaultSettings(vault);
  }, [resolved, vault]);

  const vaults = known ?? NO_VAULTS;
  const current = currentVaultInfo(vaults, vault);
  const shownName = vaults.length > 1 ? (current?.name ?? null) : null;

  useEffect(() => {
    if (shownName === null) return;
    const previous = document.title;
    document.title = `${shownName} - ${previous}`;
    return () => {
      document.title = previous;
    };
  }, [shownName]);

  const value = useMemo(
    () => ({ vault, vaults, shownName, unavailable, mainMayBeHidden, refreshVaults }),
    [vault, vaults, shownName, unavailable, mainMayBeHidden, refreshVaults],
  );

  if (name !== null && info?.is_default) {
    return <Navigate to={`${rest}${search}${hash}`} replace />;
  }

  if (name === null && !onGlobalPage && mainHidden) {
    if (firstListed === null) return <NoVaultsPage />;
    return <Navigate to={vaultRoute(firstListed.name, "/")} replace />;
  }

  if (!resolved) {
    if (loaded !== null) {
      return (
        <VaultStatePage title="Vault not found">
          <p>There is no vault named “{name}” that this account can open.</p>
          <Link className="btn" to={vaultRoute(MAIN_VAULT, "/")}>
            Go to the main vault
          </Link>
        </VaultStatePage>
      );
    }
    if (failed) {
      return (
        <VaultStatePage title="Couldn't open this vault">
          <p role="alert">
            {isOffline
              ? "This vault isn't available offline."
              : "The list of vaults couldn't be loaded."}
          </p>
          <button
            type="button"
            className="btn"
            onClick={() => {
              setFailed(false);
              setAttempt((n) => n + 1);
            }}
          >
            Retry
          </button>
        </VaultStatePage>
      );
    }
    return <p className="loading-indicator vault-state">Loading...</p>;
  }

  return <VaultContext.Provider value={value}>{children}</VaultContext.Provider>;
}

/** An account no admin has given a vault yet: nothing to open, so the way
 * on is Settings (its tokens, its password) or signing out. Its own
 * component, as `useAuth` needs the provider the app mounts above. */
function NoVaultsPage() {
  const { logout } = useAuth();
  return (
    <VaultStatePage title="No vaults available">
      <p>An admin hasn't given this account access to a vault yet.</p>
      <div className="modal-actions">
        <Link className="btn" to="/settings">
          Settings
        </Link>
        <button type="button" className="btn" onClick={logout}>
          Log out
        </button>
      </div>
    </VaultStatePage>
  );
}

function VaultStatePage({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="vault-state">
      <h1>{title}</h1>
      {children}
    </main>
  );
}

/** The vault the page is about: `MAIN_VAULT` for the main vault. An editor
 * keeps the value it opened its note with, so its writes stay in that
 * vault (KTD9). */
export function useVault(): VaultRef {
  return useContext(VaultContext).vault;
}

/** The vaults this account can see, the name to show for the current
 * one (null with a single vault), and whether it has stopped being
 * available since it was opened. */
export function useVaults(): VaultContextValue {
  return useContext(VaultContext);
}

/** Whether a failed request for the current vault is the main vault being
 * hidden from this account, which shows no error (KTD15): a 404 from the
 * main vault while `mainMayBeHidden`. Show loading instead; the vault list
 * on its way moves the page, or, when it has the main vault after all,
 * ends this and the error shows. */
export function useIsHiddenVaultMiss(): (err: unknown) => boolean {
  const { vault, mainMayBeHidden } = useContext(VaultContext);
  return useCallback(
    (err: unknown) =>
      vault === MAIN_VAULT &&
      mainMayBeHidden &&
      err instanceof ApiError &&
      err.status === 404,
    [vault, mainMayBeHidden],
  );
}
