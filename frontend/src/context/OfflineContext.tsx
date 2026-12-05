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
import { setOnNetworkStatusChange } from "../api/client";
import { type VaultRef, vaultKey } from "../lib/vaultRef";
import { readAllLastSyncedAt } from "../offline/sync";

interface OfflineContextValue {
  /** True when either the browser reports no network interface at all
   * (`navigator.onLine`, via the `online`/`offline` window events -- KTD6),
   * or the most recent real API request failed at the network layer (see
   * `setOnNetworkStatusChange` in `../api/client`). Both signals are
   * needed: `navigator.onLine` only reflects the OS's network-interface
   * state, not whether *this configured server* is reachable -- verified
   * live against the real desktop app, a docker container going down
   * while the host's wifi stays up left `navigator.onLine` `true` the
   * whole time, so a flag driven by it alone never noticed the server was
   * actually unreachable. A genuine request failure is the more reliable
   * signal for "can I reach my server"; the browser event is kept as a
   * fast, cheap first line for the more obvious fully-offline case. */
  isOffline: boolean;
  /** ISO-8601 timestamp of `vault`'s last successful `syncVault()` run
   * (see `lastSyncedAtKey` in `../offline/sync`), or `null` if that vault
   * has never synced on this device (R11). Read from `localStorage` so it
   * survives a reload -- the flagship offline flow is "go offline,
   * reload, still see the vault". */
  lastSyncedAt: (vault: VaultRef) => string | null;
}

const OfflineContext = createContext<OfflineContextValue | null>(null);

/** Every vault's last-synced time as stored now, or `prev` itself when
 * nothing changed, so a connectivity flip alone doesn't hand every
 * `useOffline()` consumer a new `lastSyncedAt`. */
function rereadLastSyncedAt(prev: Record<string, string>): Record<string, string> {
  const next = readAllLastSyncedAt();
  const keys = Object.keys(next);
  const unchanged =
    keys.length === Object.keys(prev).length &&
    keys.every((key) => Object.hasOwn(prev, key) && prev[key] === next[key]);
  return unchanged ? prev : next;
}

export function OfflineProvider({ children }: { children: ReactNode }) {
  const [isOffline, setIsOffline] = useState(() => !navigator.onLine);
  // Every vault's time, by `vaultKey()`: this provider sits above the
  // router, so it doesn't know which vault the page shows.
  const [syncedAt, setSyncedAt] = useState(readAllLastSyncedAt);
  // `handleOnline`/`handleOffline` also run as `onNetworkStatusChange`
  // callbacks (below), which fire on *every* API call this app makes, not
  // just genuine connectivity transitions -- most of those calls succeed
  // while already online. Without this guard, each one would still pay
  // for a `localStorage` read (`readAllLastSyncedAt`) purely to reconfirm
  // "still online". A ref, not `isOffline` itself, because these closures
  // are created once in the effect below and need the current value at
  // call time, not the value from whichever render created them.
  const isOfflineRef = useRef(isOffline);
  isOfflineRef.current = isOffline;

  useEffect(() => {
    function handleOnline() {
      if (!isOfflineRef.current) return;
      setIsOffline(false);
      // A sync may have completed while this tab was backgrounded/offline
      // (another tab, or this tab's own main.tsx sync firing again on a
      // later load) -- re-read so the banner/auth-restore logic always see
      // the freshest known-good timestamp, not a stale mount-time snapshot.
      setSyncedAt(rereadLastSyncedAt);
    }
    function handleOffline() {
      if (isOfflineRef.current) return;
      setIsOffline(true);
      // A sync can complete during this session after the mount-time seed
      // above (main.tsx fires syncAllVaults() on load, in parallel with this
      // provider mounting) without anything else prompting a re-read --
      // the "online" handler above catches that on the *next* reconnect,
      // but without also reading here, going offline for the first time
      // in a session that saw a sync land after mount would show the
      // banner a sync behind the data actually cached.
      setSyncedAt(rereadLastSyncedAt);
    }
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);

    // The other half of the signal (see the isOffline doc comment above):
    // a real request's own success/failure, since navigator.onLine alone
    // misses "device online, this specific server unreachable". Reuses
    // the exact same handlers -- a network-layer failure means the same
    // thing here as a browser "offline" event, and a successful request
    // means the same thing as a browser "online" event.
    setOnNetworkStatusChange({ onFailure: handleOffline, onRecovery: handleOnline });

    return () => {
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
      setOnNetworkStatusChange(null);
    };
  }, []);

  const lastSyncedAt = useCallback(
    (vault: VaultRef) => syncedAt[vaultKey(vault)] ?? null,
    [syncedAt],
  );
  const value = useMemo(() => ({ isOffline, lastSyncedAt }), [isOffline, lastSyncedAt]);

  return <OfflineContext.Provider value={value}>{children}</OfflineContext.Provider>;
}

export function useOffline(): OfflineContextValue {
  const context = useContext(OfflineContext);
  if (!context) {
    throw new Error("useOffline must be used within an OfflineProvider");
  }
  return context;
}
