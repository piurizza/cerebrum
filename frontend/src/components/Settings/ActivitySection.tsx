import { type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";
import {
  type ActivityFilters,
  downloadActivityCsv,
  errorMessage,
  getActivity,
  listVaults,
} from "../../api/client";
import type { AccountSummary, ActivityEntry, ActivityPage } from "../../types/auth";
import type { VaultInfo } from "../../types/vault";
import { describeChange } from "./activityChange";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";

type Entries = Pick<ActivityPage, "entries" | "next_cursor" | "enabled">;

/** `YYYY-MM-DD` (a date input's value) as the local midnight that starts that
 * day, `dayOffset` days later, in UTC ISO form -- what the API takes. */
function localDayToIso(day: string, dayOffset = 0): string | undefined {
  const [year, month, date] = day.split("-").map(Number);
  if (!year || !month || !date) return undefined;
  return new Date(year, month - 1, date + dayOffset).toISOString();
}

/** The filter fields as the API takes them. The "to" day is included, so
 * the range ends where the next day starts. */
function toFilters(
  vault: string,
  userId: string,
  from: string,
  to: string,
): ActivityFilters {
  return {
    vault: vault || undefined,
    userId: userId ? Number(userId) : undefined,
    since: from ? localDayToIso(from) : undefined,
    until: to ? localDayToIso(to, 1) : undefined,
  };
}

function accountLabel(entry: ActivityEntry): string {
  return entry.user_active ? entry.username : `${entry.username} (deactivated)`;
}

function tokenLabel(entry: ActivityEntry): string {
  if (entry.token_id === null) return "session";
  const name = entry.token_name ?? `token ${entry.token_id}`;
  if (!entry.token_revoked_at) return name;
  return `${name} (revoked ${new Date(entry.token_revoked_at).toLocaleDateString()})`;
}

/** Save `blob` as `filename` through a temporary link: the download itself
 * can't be a plain link, which would carry no login. */
function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** The activity log (R13): who changed what, filterable by vault, account
 * and day, and downloadable as CSV. Admins only: it hides itself on a 403
 * like the other admin sections. Times show in this browser's time zone;
 * the CSV carries UTC. While the log is off, earlier entries stay here. */
export function ActivitySection({
  accounts,
  settingsVersion = 0,
}: {
  accounts: AccountSummary[];
  /** Changes when the instance settings were saved: that adds an entry and
   * may switch the log on or off, so the list loads again. */
  settingsVersion?: number;
}) {
  const headingId = useId();
  const [vaults, setVaults] = useState<VaultInfo[]>([]);
  const [vault, setVault] = useState("");
  const [userId, setUserId] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [reads, setReads] = useState(false);
  const [data, setData] = useState<AdminLoad<Entries>>({ status: "loading" });
  const [moreError, setMoreError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [download, setDownload] = useState<
    { status: "idle" | "busy" } | { status: "error"; message: string }
  >({ status: "idle" });
  // Only the newest request may land: an older one finishing late must not
  // overwrite the list for the filters now shown.
  const requestId = useRef(0);

  const filters = {
    ...toFilters(vault, userId, from, to),
    ...(reads ? { action: "read" } : {}),
  };
  const loadKey = JSON.stringify({ filters, settingsVersion });

  useEffect(() => {
    listVaults(true)
      .then(setVaults)
      .catch(() => setVaults([]));
  }, []);

  const load = useCallback(() => {
    const id = ++requestId.current;
    setData({ status: "loading" });
    setMoreError(null);
    getActivity((JSON.parse(loadKey) as { filters: ActivityFilters }).filters)
      .then((page) => {
        if (id === requestId.current) setData({ status: "ready", value: page });
      })
      .catch((err: unknown) => {
        if (id === requestId.current) setData(adminLoadFailure(err));
      });
  }, [loadKey]);

  useEffect(() => {
    load();
  }, [load]);

  function loadMore(current: Entries) {
    if (current.next_cursor === null) return;
    const id = requestId.current;
    setLoadingMore(true);
    setMoreError(null);
    getActivity(filters, current.next_cursor)
      .then((page) => {
        if (id !== requestId.current) return;
        setData({
          status: "ready",
          value: { ...page, entries: [...current.entries, ...page.entries] },
        });
      })
      .catch((err: unknown) => {
        if (id === requestId.current) setMoreError(errorMessage(err));
      })
      .finally(() => setLoadingMore(false));
  }

  async function handleDownload() {
    setDownload({ status: "busy" });
    try {
      saveBlob(await downloadActivityCsv(filters), "activity.csv");
      setDownload({ status: "idle" });
    } catch (err) {
      setDownload({ status: "error", message: errorMessage(err) });
    }
  }

  if (data.status === "hidden") return null;

  let body: ReactNode;
  if (data.status === "loading") {
    body = <p className="loading-indicator">Loading activity...</p>;
  } else if (data.status === "error") {
    body = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          Could not load the activity log: {data.message}
        </p>
        <button type="button" className="btn btn-sm" onClick={load}>
          Retry
        </button>
      </div>
    );
  } else {
    const page = data.value;
    body = (
      <>
        {!page.enabled && !reads && (
          <p className="activity-off-notice" role="status">
            <strong>Activity log is off.</strong> No new changes are recorded until it
            is turned on in Instance settings above. Earlier entries stay below.
          </p>
        )}
        {page.entries.length === 0 ? (
          <p className="empty-hint">No activity in this range</p>
        ) : (
          <ActivityTable entries={page.entries} />
        )}
        {page.next_cursor !== null && (
          <div className="activity-more">
            <button
              type="button"
              className="btn btn-sm"
              disabled={loadingMore}
              onClick={() => loadMore(page)}
            >
              {loadingMore ? "Loading..." : "Load older entries"}
            </button>
            {moreError && (
              <p className="error-text" role="alert">
                Could not load more: {moreError}
              </p>
            )}
          </div>
        )}
      </>
    );
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Activity log (admin)</h2>
      <p className="empty-hint">
        Note changes and admin actions, newest first. Times are in your time zone; the
        download uses UTC.
        {reads && " Only vaults that log who reads their notes have entries here."}
      </p>
      <div className="settings-inline-form activity-filters">
        <label className="rename-field">
          Show
          <select
            value={reads ? "reads" : "changes"}
            onChange={(event) => setReads(event.target.value === "reads")}
          >
            <option value="changes">Changes</option>
            <option value="reads">Who read what</option>
          </select>
        </label>
        <label className="rename-field">
          Vault
          <select value={vault} onChange={(event) => setVault(event.target.value)}>
            <option value="">All vaults</option>
            {vaults.map((v) => (
              <option key={v.name} value={v.name}>
                {v.name}
              </option>
            ))}
          </select>
        </label>
        <label className="rename-field">
          Account
          <select value={userId} onChange={(event) => setUserId(event.target.value)}>
            <option value="">All accounts</option>
            {accounts.map((a) => (
              <option key={a.id} value={String(a.id)}>
                {a.is_active ? a.username : `${a.username} (deactivated)`}
              </option>
            ))}
          </select>
        </label>
        <label className="rename-field">
          From
          <input
            type="date"
            value={from}
            max={to || undefined}
            onChange={(event) => setFrom(event.target.value)}
          />
        </label>
        <label className="rename-field">
          To
          <input
            type="date"
            value={to}
            min={from || undefined}
            onChange={(event) => setTo(event.target.value)}
          />
        </label>
      </div>
      {body}
      <div className="activity-download">
        <button
          type="button"
          className="btn btn-sm"
          disabled={download.status === "busy"}
          onClick={handleDownload}
        >
          {download.status === "busy" ? "Preparing download..." : "Download CSV"}
        </button>
        {download.status === "error" && (
          <p className="error-text" role="alert">
            Could not download the log: {download.message}
          </p>
        )}
      </div>
    </section>
  );
}

function ActivityTable({ entries }: { entries: ActivityEntry[] }) {
  return (
    <table className="activity-table">
      <thead>
        <tr>
          <th scope="col">Time</th>
          <th scope="col">Account</th>
          <th scope="col">Token</th>
          <th scope="col">Channel</th>
          <th scope="col">Vault</th>
          <th scope="col">Action</th>
          <th scope="col">Path</th>
        </tr>
      </thead>
      <tbody>
        {entries.map((entry) => (
          <tr key={entry.id}>
            <td data-label="Time">
              <time dateTime={entry.at}>{new Date(entry.at).toLocaleString()}</time>
            </td>
            <td data-label="Account">{accountLabel(entry)}</td>
            <td data-label="Token">{tokenLabel(entry)}</td>
            <td data-label="Channel">{entry.channel}</td>
            <td data-label="Vault">{entry.vault ?? ""}</td>
            <td data-label="Action">
              <div>
                {entry.action}
                <ChangeLine entry={entry} />
              </div>
            </td>
            <td data-label="Path" className="activity-path">
              {entry.path ?? ""}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** What a settings change altered, under its action; nothing for any other
 * action. */
function ChangeLine({ entry }: { entry: ActivityEntry }) {
  const change = describeChange(entry.action, entry.detail);
  return change === null ? null : <span className="activity-change">{change}</span>;
}
