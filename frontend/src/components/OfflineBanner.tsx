import { useOffline } from "../context/OfflineContext";
import { useVault } from "../context/VaultContext";
import { formatTimestamp } from "../lib/formatDate";
import { MAIN_VAULT } from "../lib/vaultRef";

/** R5: a clear, glanceable signal that the app is showing a cached
 * snapshot rather than live data, and roughly how stale it is. `role`
 * "status" carries an implicit `aria-live="polite"` so screen readers
 * announce it appearing/disappearing in place (KTD6 -- this is a live UI
 * transition, not a page navigation, so it needs its own live region).
 * The time is the current vault's own (R11). Another vault never synced on
 * this device says so; the main vault keeps its v0.5.0 wording (R2). */
export function OfflineBanner() {
  const vault = useVault();
  const { isOffline, lastSyncedAt } = useOffline();

  if (!isOffline) return null;

  const formatted = formatTimestamp(lastSyncedAt(vault));
  let message: string;
  if (formatted) message = `Offline -- showing notes as of ${formatted}`;
  else if (vault === MAIN_VAULT) message = "Offline -- some notes may be unavailable";
  else message = "Not available offline yet";

  return (
    <p className="offline-banner" role="status">
      {message}
    </p>
  );
}
