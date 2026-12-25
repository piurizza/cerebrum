import { type FormEvent, useEffect, useState } from "react";
import {
  endEmergencyAccess,
  errorMessage,
  listEmergencyAccess,
  takeEmergencyAccess,
} from "../../api/client";
import { useVaults } from "../../context/VaultContext";
import { formatTimestamp } from "../../lib/formatDate";
import type { EmergencyAccess as Access } from "../../types/auth";

const HOURS = [1, 4, 8, 24];

/** The admins who read a vault for some hours without a rule, or did in the last
 * 30 days, and why. With
 * `canTake` (an admin who may not read it), also the way to do so. */
export function EmergencyAccess({
  vault,
  canTake,
}: {
  vault: string;
  canTake: boolean;
}) {
  const { refreshVaults } = useVaults();
  const [current, setCurrent] = useState<Access[]>([]);
  const [isAsking, setIsAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [hours, setHours] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    listEmergencyAccess(vault).then(
      (list) => {
        if (!cancelled) setCurrent(list);
      },
      (err: unknown) => {
        if (!cancelled) setError(errorMessage(err));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [vault]);

  const hasOwn = current.some((one) => one.is_mine && one.is_active);

  async function run(change: () => Promise<Access[]>) {
    setBusy(true);
    setError(null);
    try {
      setCurrent(await change());
      setIsAsking(false);
      setReason("");
      refreshVaults();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function take(event: FormEvent) {
    event.preventDefault();
    void run(() => takeEmergencyAccess(vault, reason, hours));
  }

  return (
    <>
      {current.length > 0 && (
        <ul className="settings-list" aria-label={`Emergency access to ${vault}`}>
          {current.map((one) => (
            <li key={`${one.user_id} ${one.granted_at}`} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{one.username}</span>
                <span className="tag-pill">
                  {one.is_active ? "Emergency access" : "Ended emergency access"}
                </span>
              </div>
              {one.is_active && (
                <button
                  type="button"
                  className="btn btn-sm btn-danger-outline"
                  aria-label={`End the emergency access of ${one.username} to ${vault}`}
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await endEmergencyAccess(vault, one.user_id);
                      return listEmergencyAccess(vault);
                    })
                  }
                >
                  End
                </button>
              )}
              <div className="settings-list-item-meta">
                {one.is_active
                  ? `Reads this vault until ${formatTimestamp(one.expires_at)}`
                  : `Could read this vault from ${formatTimestamp(one.granted_at)} until ${formatTimestamp(one.expires_at)}`}
                : {one.reason}
              </div>
            </li>
          ))}
        </ul>
      )}
      {canTake && !hasOwn && !isAsking && (
        <div>
          <p className="empty-hint">
            You can't read this vault: no rule gives it to you.
          </p>
          <button
            type="button"
            className="btn btn-sm"
            aria-label={`Emergency access to ${vault}...`}
            onClick={() => setIsAsking(true)}
          >
            Emergency access...
          </button>
        </div>
      )}
      {isAsking && (
        <form onSubmit={take} className="settings-inline-form">
          <label className="rename-field">
            Why, for the vault's owners to read
            <input
              type="text"
              value={reason}
              maxLength={500}
              // The button that opened this is gone.
              // biome-ignore lint/a11y/noAutofocus: see above
              autoFocus
              disabled={busy}
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          <label className="rename-field">
            For
            <select
              value={hours}
              disabled={busy}
              onChange={(event) => setHours(Number(event.target.value))}
            >
              {HOURS.map((count) => (
                <option key={count} value={count}>
                  {count === 1 ? "1 hour" : `${count} hours`}
                </option>
              ))}
            </select>
          </label>
          <button
            type="submit"
            className="btn btn-sm"
            disabled={busy || reason.trim() === ""}
          >
            Read this vault
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={busy}
            onClick={() => setIsAsking(false)}
          >
            Cancel
          </button>
          <p className="empty-hint">
            Its owners see this, and it stays in the activity log.
          </p>
        </form>
      )}
      {error !== null && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </>
  );
}
