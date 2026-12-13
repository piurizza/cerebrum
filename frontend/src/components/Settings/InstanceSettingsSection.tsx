import { useCallback, useEffect, useId, useState } from "react";
import { getInstanceSettings } from "../../api/client";
import type { InstanceSettings } from "../../types/auth";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";

/** One instance-wide switch: what it is called here, the environment
 * variable that sets it, and how its value reads. */
interface SettingRow {
  label: string;
  variable: string;
  value: (settings: InstanceSettings) => string;
}

const MAIN_VAULT_ACCESS_LABELS: Record<InstanceSettings["main_vault_access"], string> =
  {
    write: "Write",
    read: "Read",
    propose: "Propose",
    none: "No access",
  };

// Each setting a later change adds to `GET /api/instance-settings` gets a
// row here (KTD8).
const SETTINGS: SettingRow[] = [
  {
    label: "Main vault access without a rule",
    variable: "CEREBRUM_MAIN_VAULT_ACCESS",
    value: (s) => MAIN_VAULT_ACCESS_LABELS[s.main_vault_access],
  },
  {
    label: "Activity log",
    variable: "CEREBRUM_ACTIVITY_LOG",
    value: (s) => (s.activity_log ? "On" : "Off"),
  },
  {
    label: "Activity log retention",
    variable: "CEREBRUM_ACTIVITY_RETENTION_DAYS",
    value: (s) =>
      s.activity_retention_days === null
        ? "Kept for ever"
        : `${s.activity_retention_days} days`,
  },
  {
    label: "Folder for vaults created in the app",
    variable: "CEREBRUM_VAULTS_DIR",
    value: (s) => s.vaults_dir || "Not set",
  },
];

/** The instance-wide switches (KTD8), read-only: they are environment
 * settings, so each row names the variable to change. Hidden for a member
 * (403) and while loading; a failed load says so with a retry. */
export function InstanceSettingsSection() {
  const headingId = useId();
  const [settings, setSettings] = useState<AdminLoad<InstanceSettings>>({
    status: "loading",
  });

  const load = useCallback(() => {
    getInstanceSettings()
      .then((value) => setSettings({ status: "ready", value }))
      .catch((err: unknown) => setSettings(adminLoadFailure(err)));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  if (settings.status === "hidden" || settings.status === "loading") return null;

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Instance settings (admin)</h2>
      <p className="empty-hint">
        Set in the server's environment. To change one, set its variable and restart
        Cerebrum.
      </p>
      {settings.status === "error" ? (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the instance settings: {settings.message}
          </p>
          <button type="button" className="btn btn-sm" onClick={load}>
            Retry
          </button>
        </div>
      ) : (
        <ul className="settings-list">
          {SETTINGS.map((row) => (
            <li key={row.variable} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{row.label}</span>
              </div>
              <span className="settings-row-value">{row.value(settings.value)}</span>
              <div className="settings-list-item-meta">
                <code>{row.variable}</code>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
