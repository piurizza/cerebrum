import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { listVaults } from "../api/client";
import { parseVaultPath, vaultRoute } from "../lib/routes";
import {
  currentVaultInfo,
  MAIN_VAULT,
  VAULTS_KEY,
  type VaultRef,
} from "../lib/vaultRef";
import { loadVaultSettings } from "../lib/vaultSettings";
import type { VaultInfo } from "../types/vault";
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
}

// Outside a provider (most component tests, and nothing in the app) the
// main vault, as a single-vault install has it.
const VaultContext = createContext<VaultContextValue>({
  vault: MAIN_VAULT,
  vaults: [],
  shownName: null,
  unavailable: false,
});

const NO_VAULTS: VaultInfo[] = [];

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
 * `/v/<main-name>/...` redirects to the bare address (KTD8). */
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

  const known = loaded ?? cached;
  const { name, rest } = parseVaultPath(pathname);
  const info = name === null ? null : (known?.find((v) => v.name === name) ?? null);
  const vault: VaultRef = name === null || info?.is_default ? MAIN_VAULT : name;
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
    name !== null && info === null && loaded !== null && opened.current.has(name);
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
    () => ({ vault, vaults, shownName, unavailable }),
    [vault, vaults, shownName, unavailable],
  );

  if (name !== null && info?.is_default) {
    return <Navigate to={`${rest}${search}${hash}`} replace />;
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
